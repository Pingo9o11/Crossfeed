"""Seeded generator of a synthetic quote-and-trade tape.

Purpose
-------
Milestone 1 needs data whose properties are known exactly, so ingestion checks
and cost metrics can be tested before any vendor data is touched.

Model (deliberately simple; every assumption is a limitation)
-------------------------------------------------------------
* **Quote arrivals** form a Poisson process (exponential gaps, mean
  ``mean_quote_interval_ms``).
* **Latent price** follows a driftless log random walk, scaled so that daily
  volatility equals ``daily_vol`` over a regular 6.5-hour session.
* **Quotes** are built on an integer tick grid: the bid is the tick nearest to
  ``latent - spread/2`` and ``ask = bid + spread``, with a spread of 1-3 ticks.
  Working in integer ticks guarantees ``ask > bid`` exactly.
* **Displayed sizes** are geometric numbers of 100-share round lots.
* **Trades** are a separate Poisson process. Each prints at the prevailing bid
  or ask (by event time), buyer- or seller-initiated with equal odds.
* **Latency**: publish = event + uniform 20-200 us; receive = publish +
  log-normal (median about 300 us). Both are made non-decreasing, as a single
  in-order feed would be.

What this tape does NOT have (do not draw microstructure conclusions from it):
no market impact from our own orders, no volatility clustering or intraday
seasonality, no queue dynamics, and trades and quotes are not jointly modelled.
These gaps are why milestone 2 moves to real Nasdaq data.

Reproducibility: all randomness comes from one ``numpy.random.Generator``
seeded from :attr:`TapeConfig.seed`, consumed in a fixed order. The same config
gives a bit-identical tape.
"""

from __future__ import annotations

from datetime import date, time

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from tidemark.core.tape import SCHEMAS, Table, Tape, TapeSource
from tidemark.core.timeutils import (
    NS_PER_MS,
    NS_PER_SECOND,
    NS_PER_US,
    REGULAR_CLOSE,
    REGULAR_OPEN,
    REGULAR_SESSION_SECONDS,
    session_bounds_ns,
)


class TapeConfig(BaseModel):
    """All parameters of the synthetic tape. The seed is part of the config, so config = dataset."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    seed: int = 7
    symbol: str = "SYN1"
    session_date: date = date(2025, 3, 3)
    session_open: time = REGULAR_OPEN
    session_close: time = REGULAR_CLOSE
    start_price: float = Field(default=100.0, gt=0)
    daily_vol: float = Field(default=0.02, ge=0, description="Std. dev. of the daily log return.")
    tick_size: float = Field(default=0.01, gt=0)
    spread_tick_probs: tuple[float, ...] = Field(
        default=(0.80, 0.15, 0.05), description="P(spread = 1, 2, 3, ... ticks)."
    )
    mean_quote_interval_ms: float = Field(default=200.0, gt=0)
    mean_trade_interval_ms: float = Field(default=1_500.0, gt=0)
    mean_quote_lots: float = Field(default=6.0, ge=1, description="Mean displayed size, in 100-share lots.")
    mean_trade_lots: float = Field(default=3.0, ge=1)
    publish_latency_us: tuple[int, int] = (20, 200)
    receive_latency_median_us: float = Field(default=300.0, gt=0)

    @model_validator(mode="after")
    def _check_probs(self) -> TapeConfig:
        if not np.isclose(sum(self.spread_tick_probs), 1.0):
            raise ValueError("spread_tick_probs must sum to 1")
        return self


class SyntheticTapeGenerator:
    """Builds a :class:`~tidemark.core.tape.Tape` from a :class:`TapeConfig`."""

    def __init__(self, config: TapeConfig | None = None) -> None:
        self.config = config or TapeConfig()

    def generate(self) -> Tape:
        cfg = self.config
        rng = np.random.default_rng(cfg.seed)
        open_ns, close_ns = session_bounds_ns(cfg.session_date, cfg.session_open, cfg.session_close)

        quote_times = self._poisson_times(rng, open_ns, close_ns, cfg.mean_quote_interval_ms)
        latent = self._latent_price(rng, quote_times, open_ns)
        quotes = self._build_quotes(rng, quote_times, latent)
        trades = self._build_trades(rng, quotes, open_ns, close_ns)
        return Tape(symbol=cfg.symbol, source=TapeSource.SYNTHETIC, quotes=quotes, trades=trades)

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _poisson_times(rng: np.random.Generator, start_ns: int, end_ns: int, mean_ms: float) -> np.ndarray:
        """Strictly increasing event times in ``[start_ns, end_ns)`` with exponential gaps."""
        mean_ns = mean_ms * NS_PER_MS
        expected = int((end_ns - start_ns) / mean_ns)
        gaps = np.empty(0, dtype=np.int64)
        while gaps.sum() < end_ns - start_ns:
            draw = rng.exponential(mean_ns, size=max(expected // 4, 1_000))
            gaps = np.concatenate([gaps, np.maximum(np.rint(draw), 1).astype(np.int64)])
        times = start_ns + np.cumsum(gaps)
        return times[times < end_ns]

    def _latent_price(self, rng: np.random.Generator, times: np.ndarray, open_ns: int) -> np.ndarray:
        """Driftless log random walk sampled at ``times``."""
        cfg = self.config
        dt_s = np.diff(times, prepend=open_ns) / NS_PER_SECOND
        step_sd = cfg.daily_vol * np.sqrt(dt_s / REGULAR_SESSION_SECONDS)
        return cfg.start_price * np.exp(np.cumsum(step_sd * rng.standard_normal(times.size)))

    def _latencies(self, rng: np.random.Generator, event: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Publish and receive times, each non-decreasing, with event <= publish <= receive."""
        cfg = self.config
        lo, hi = cfg.publish_latency_us
        publish = event + rng.integers(lo * NS_PER_US, hi * NS_PER_US + 1, size=event.size)
        publish = np.maximum.accumulate(publish)
        net = rng.lognormal(np.log(cfg.receive_latency_median_us * NS_PER_US), 0.5, size=event.size)
        receive = np.maximum.accumulate(publish + np.rint(net).astype(np.int64))
        return publish.astype(np.int64), receive.astype(np.int64)

    def _build_quotes(self, rng: np.random.Generator, times: np.ndarray, latent: np.ndarray) -> pd.DataFrame:
        cfg = self.config
        n = times.size
        spread_ticks = rng.choice(np.arange(1, len(cfg.spread_tick_probs) + 1), size=n, p=cfg.spread_tick_probs)
        bid_ticks = np.floor(latent / cfg.tick_size - spread_ticks / 2.0 + 0.5).astype(np.int64)
        ask_ticks = bid_ticks + spread_ticks
        lots_p = 1.0 / cfg.mean_quote_lots
        bid_sz = 100 * rng.geometric(lots_p, size=n)
        ask_sz = 100 * rng.geometric(lots_p, size=n)
        publish, receive = self._latencies(rng, times)
        frame = {
            "seq": np.arange(1, n + 1, dtype=np.int64),
            "symbol": np.full(n, cfg.symbol),
            "event_time": times.astype(np.int64),
            "publish_time": publish,
            "receive_time": receive,
            "bid_px": np.round(bid_ticks * cfg.tick_size, 4),
            "ask_px": np.round(ask_ticks * cfg.tick_size, 4),
            "bid_sz": bid_sz.astype(np.int64),
            "ask_sz": ask_sz.astype(np.int64),
        }
        return pd.DataFrame(frame, columns=list(SCHEMAS[Table.QUOTES]))

    def _build_trades(self, rng: np.random.Generator, quotes: pd.DataFrame, open_ns: int, close_ns: int) -> pd.DataFrame:
        cfg = self.config
        times = self._poisson_times(rng, open_ns, close_ns, cfg.mean_trade_interval_ms)
        q_event = quotes["event_time"].to_numpy()
        idx = np.searchsorted(q_event, times, side="right") - 1
        times, idx = times[idx >= 0], idx[idx >= 0]   # no trade before the first quote exists
        n = times.size
        buyer_initiated = rng.random(n) < 0.5
        price = np.where(buyer_initiated, quotes["ask_px"].to_numpy()[idx], quotes["bid_px"].to_numpy()[idx])
        size = 100 * rng.geometric(1.0 / cfg.mean_trade_lots, size=n)
        publish, receive = self._latencies(rng, times)
        frame = {
            "seq": np.arange(1, n + 1, dtype=np.int64),
            "symbol": np.full(n, cfg.symbol),
            "event_time": times.astype(np.int64),
            "publish_time": publish,
            "receive_time": receive,
            "price": price.astype(np.float64),
            "size": size.astype(np.int64),
        }
        return pd.DataFrame(frame, columns=list(SCHEMAS[Table.TRADES]))
