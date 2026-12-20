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
Scenario days (milestone 2) plant effects on purpose through a :class:`TapeOverlay`.

Overlays (planted effects)
--------------------------
An overlay changes the tape **after** every random draw is made, so the same
seed gives the same base randomness with or without it. That makes the "clean
world" (no overlay) and the "planted world" directly comparable, and the
planted effect can be measured as the difference. Each overlay is a path of
``(time_ns, value)`` knots, linearly interpolated at each quote's event time:

* ``drift_bps``: added to the log of the latent price, in bps. Before the first
  knot it is 0; after the last it holds the last value (a lasting price move).
* ``spread_multiplier``: scales the spread in ticks (rounded, at least 1 tick).
* ``bid_size_multiplier`` / ``ask_size_multiplier``: scale displayed size
  (rounded to round lots, at least 1 lot).

Multipliers are 1 before their first knot and hold their last value after it.

Reproducibility: all randomness comes from one ``numpy.random.Generator``
seeded from :attr:`TapeConfig.seed`, consumed in a fixed order. The same config
gives a bit-identical tape.
"""

from __future__ import annotations

from datetime import date, time

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from crossfeed.core.tape import SCHEMAS, Table, Tape, TapeSource
from crossfeed.core.timeutils import (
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


Knots = tuple[tuple[int, float], ...]


class TapeOverlay(BaseModel):
    """Planted effects applied on top of the base tape. Empty means no change."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    drift_bps: Knots = ()
    spread_multiplier: Knots = ()
    bid_size_multiplier: Knots = ()
    ask_size_multiplier: Knots = ()

    @model_validator(mode="after")
    def _check_knots(self) -> TapeOverlay:
        for name in ("drift_bps", "spread_multiplier", "bid_size_multiplier", "ask_size_multiplier"):
            knots = getattr(self, name)
            if any(b[0] < a[0] for a, b in zip(knots, knots[1:])):
                raise ValueError(f"{name} knots must be in time order")
            if name != "drift_bps" and any(v <= 0 for _, v in knots):
                raise ValueError(f"{name} values must be positive")
        return self


def _path(knots: Knots, times: np.ndarray, before: float) -> np.ndarray:
    """Interpolate a knot path at ``times``: ``before`` ahead of the first knot, last value after the last."""
    if not knots:
        return np.full(times.size, before, dtype=np.float64)
    kt = np.array([k[0] for k in knots], dtype=np.float64)
    kv = np.array([k[1] for k in knots], dtype=np.float64)
    return np.interp(times.astype(np.float64), kt, kv, left=before, right=kv[-1])


class SyntheticTapeGenerator:
    """Builds a :class:`~crossfeed.core.tape.Tape` from a :class:`TapeConfig`."""

    def __init__(self, config: TapeConfig | None = None) -> None:
        self.config = config or TapeConfig()

    def generate(self, overlay: TapeOverlay | None = None) -> Tape:
        cfg = self.config
        overlay = overlay or TapeOverlay()
        rng = np.random.default_rng(cfg.seed)
        open_ns, close_ns = session_bounds_ns(cfg.session_date, cfg.session_open, cfg.session_close)

        quote_times = self._poisson_times(rng, open_ns, close_ns, cfg.mean_quote_interval_ms)
        latent = self._latent_price(rng, quote_times, open_ns)
        latent = latent * np.exp(_path(overlay.drift_bps, quote_times, 0.0) * 1e-4)
        quotes = self._build_quotes(rng, quote_times, latent, overlay)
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

    def _build_quotes(
        self, rng: np.random.Generator, times: np.ndarray, latent: np.ndarray, overlay: TapeOverlay
    ) -> pd.DataFrame:
        cfg = self.config
        n = times.size
        # Every random draw comes first, in a fixed order, so overlays never shift the random stream.
        spread_ticks = rng.choice(np.arange(1, len(cfg.spread_tick_probs) + 1), size=n, p=cfg.spread_tick_probs)
        lots_p = 1.0 / cfg.mean_quote_lots
        bid_lots = rng.geometric(lots_p, size=n)
        ask_lots = rng.geometric(lots_p, size=n)
        publish, receive = self._latencies(rng, times)

        if overlay.spread_multiplier:
            spread_ticks = np.maximum(1, np.rint(spread_ticks * _path(overlay.spread_multiplier, times, 1.0)))
        if overlay.bid_size_multiplier:
            bid_lots = np.maximum(1, np.rint(bid_lots * _path(overlay.bid_size_multiplier, times, 1.0)))
        if overlay.ask_size_multiplier:
            ask_lots = np.maximum(1, np.rint(ask_lots * _path(overlay.ask_size_multiplier, times, 1.0)))
        spread_ticks = spread_ticks.astype(np.int64)
        bid_ticks = np.floor(latent / cfg.tick_size - spread_ticks / 2.0 + 0.5).astype(np.int64)
        ask_ticks = bid_ticks + spread_ticks
        bid_sz, ask_sz = 100 * bid_lots.astype(np.int64), 100 * ask_lots.astype(np.int64)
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
