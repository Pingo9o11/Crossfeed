"""Scenario generator: one SIMULATED trading day with planted causes and an answer key.

The design is in ``docs/design/milestone-2.md`` (sections 1 to 4). In short:

* **40 orders**, one synthetic symbol each, across three liquidity profiles.
  15 carry a planted cause (3 per cause) and 25 are clean controls.
* **Effect size:** each planted cause makes its order 50 to 100 bps worse than
  the same order in the *clean world* (same seed, no overlays, no planted order
  settings). The generator measures that difference and keeps a case only if it
  lands in the band, calibrating the cause's strength and redrawing if needed.
  Spread blowout uses 25 to 50 bps: more would need spreads above 2% of the
  price for most of the order, which looks artificial.
* **Random-walk shape:** price effects are drift added to the random walk, and
  spread and size effects are noisy ramps, never steps.
* **Answer key:** a :class:`~crossfeed.core.root_causes.ScenarioManifest` with one
  :class:`~crossfeed.core.root_causes.GoldAnswer` per order.

Look-ahead is allowed here and only here: the generator plants the truth, so it
may see the whole day. Tools never can (CLAUDE.md rule 4).

Reproducibility: every random draw comes from a generator seeded with
``[seed, order_index, stream]``, so a day reproduces exactly from its seed.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, time
from pathlib import Path

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from crossfeed.core.events import MarketEvent
from crossfeed.core.hashing import combine_hashes, frame_hash
from crossfeed.core.orders import Fill, ParentOrder, Side
from crossfeed.core.point_in_time import PointInTimeQuotes
from crossfeed.core.root_causes import EXPECTED_TOOLS, PLANTED_CAUSES, CauseLabel, GoldAnswer, ScenarioManifest
from crossfeed.core.tape import Tape
from crossfeed.core.timeutils import NS_PER_SECOND, eastern_to_ns, to_eastern
from crossfeed.simulation.fill_simulator import TwapConfig, TwapFillSimulator
from crossfeed.simulation.synthetic_tape import Knots, SyntheticTapeGenerator, TapeConfig, TapeOverlay
from crossfeed.wake.shortfall import implementation_shortfall

GENERATOR_VERSION = "m2.0"
C = CauseLabel
MINUTE = 60 * NS_PER_SECOND

#: Realism caps (docs/design/milestone-2.md, section 1).
MAX_DRIFT_BPS = 250.0
MAX_SPREAD_FRACTION = 0.02
#: How close calibration tries to get to each case's drawn target cost.
TARGET_TOLERANCE_BPS = 3.0


class LiquidityProfile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    price_range: tuple[float, float]
    daily_vol: float
    spread_tick_probs: tuple[float, ...]
    mean_quote_interval_ms: float
    mean_quote_lots: float

    @property
    def mean_spread_ticks(self) -> float:
        return float(np.dot(np.arange(1, len(self.spread_tick_probs) + 1), self.spread_tick_probs))


PROFILES: dict[str, LiquidityProfile] = {
    "large": LiquidityProfile(name="large", price_range=(80, 300), daily_vol=0.015, spread_tick_probs=(1.0,),
                              mean_quote_interval_ms=200, mean_quote_lots=20),
    "mid": LiquidityProfile(name="mid", price_range=(30, 80), daily_vol=0.02, spread_tick_probs=(0.6, 0.3, 0.1),
                            mean_quote_interval_ms=400, mean_quote_lots=15),
    "small": LiquidityProfile(name="small", price_range=(10, 30), daily_vol=0.03,
                              spread_tick_probs=(0.0, 0.3, 0.3, 0.25, 0.15),
                              mean_quote_interval_ms=800, mean_quote_lots=10),
}
PROFILE_ORDER = ("large", "mid", "small")


class ScenarioConfig(BaseModel):
    """Everything that defines a scenario day. The seed is part of it, so config = dataset."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    seed: int = 7
    session_date: date = date(2025, 3, 3)
    n_orders: int = Field(default=40, ge=1)
    orders_per_cause: int = Field(default=3, ge=1)
    planted_cost_bps: tuple[float, float] = (50.0, 100.0)
    spread_blowout_cost_bps: tuple[float, float] = Field(
        default=(25.0, 50.0), description="Lower band: a 2% spread cap cannot reach 50-100 bps realistically."
    )
    n_decoy_events: int = Field(default=6, ge=0)
    brokers: tuple[str, ...] = ("BRK-A", "BRK-B", "BRK-C", "BRK-D")
    venues: tuple[str, ...] = ("VEN-1", "VEN-2", "VEN-3", "VEN-4")
    duration_minutes: tuple[int, int] = (20, 60)
    slice_seconds: float = 60.0
    children_per_slice: int = 2
    max_attempts: int = Field(default=8, ge=1)

    @model_validator(mode="after")
    def _check(self) -> ScenarioConfig:
        if self.n_orders < len(PLANTED_CAUSES) * self.orders_per_cause:
            raise ValueError("n_orders is too small for orders_per_cause of every cause")
        for lo, hi in (self.planted_cost_bps, self.spread_blowout_cost_bps):
            if not 0 < lo < hi:
                raise ValueError("cost bands must be (low, high) with 0 < low < high")
        if len(self.brokers) < 2 or len(self.venues) < 2:
            raise ValueError("need at least two brokers and two venues")
        return self

    def band(self, cause: CauseLabel) -> tuple[float, float]:
        """Planted-cost band in bps (positive = cost) for one cause."""
        return self.spread_blowout_cost_bps if cause is C.SPREAD_BLOWOUT else self.planted_cost_bps

    @property
    def scenario_id(self) -> str:
        return f"day-{self.seed:04d}"


@dataclass(frozen=True)
class ScenarioDay:
    """A generated day: data, the answer key, and the clean-world shortfalls used to measure the plants."""

    config: ScenarioConfig
    manifest: ScenarioManifest
    orders: tuple[ParentOrder, ...]
    fills: dict[str, tuple[Fill, ...]]
    tapes: dict[str, Tape]
    events: tuple[MarketEvent, ...]
    profiles: dict[str, str]
    clean_shortfall_bps: dict[str, float]

    def orders_frame(self) -> pd.DataFrame:
        rows = [o.model_dump() | {"profile": self.profiles[o.symbol]} for o in self.orders]
        return pd.DataFrame(rows)

    def fills_frame(self) -> pd.DataFrame:
        rows = [f.model_dump() for oid in sorted(self.fills) for f in self.fills[oid]]
        return pd.DataFrame(rows, columns=list(Fill.model_fields))

    def events_frame(self) -> pd.DataFrame:
        return pd.DataFrame([e.model_dump() for e in self.events], columns=list(MarketEvent.model_fields))


# --------------------------------------------------------------------- internals


@dataclass
class _Slot:
    """One order's layout, before any tape exists."""

    index: int
    cause: CauseLabel
    profile: LiquidityProfile
    symbol: str
    order_id: str
    side: Side
    broker: str
    arrival: int
    end: int
    size_fraction: float
    start_price: float
    wide_limit_bps: float | None
    target_bps: float | None = None   # set for the broker group, else drawn per attempt


@dataclass
class _World:
    tape: Tape
    book: PointInTimeQuotes
    fills: list[Fill]
    total_bps: float


@dataclass
class _Plan:
    """What one attempt at planting a cause needs. ``strength`` is calibrated to hit the target cost."""

    order: ParentOrder
    clean_order: ParentOrder
    venues: list[str]
    overlay: Callable[[float], TapeOverlay]
    initial: float
    cap: float
    window: Callable[[_World], tuple[int, int] | None]
    venue: str | None = None
    event: dict | None = None
    extra: dict = field(default_factory=dict)


def _smoothstep(x: np.ndarray) -> np.ndarray:
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3 - 2 * x)


def _noisy_ramp(rng: np.random.Generator, t0: int, t1: int, wobble: float = 0.1) -> tuple[np.ndarray, np.ndarray]:
    """Knot times and a shape that goes from 0 to 1 like a random walk leaning one way.

    The shape is a smooth ramp plus a Brownian bridge (pinned to 0 at both ends),
    sampled every 30 seconds. Multiply it by a strength to get a path.
    """
    k = max(int((t1 - t0) // (30 * NS_PER_SECOND)), 2) + 1
    times = _grid(t0, t1, k)
    x = np.linspace(0.0, 1.0, k)
    walk = np.concatenate([[0.0], np.cumsum(rng.standard_normal(k - 1))]) / np.sqrt(k - 1)
    bridge = walk - x * walk[-1]
    return times, _smoothstep(x) + wobble * bridge


def _grid(t0: int, t1: int, k: int) -> np.ndarray:
    """``k`` evenly spaced integer times from ``t0`` to ``t1`` inclusive (exact, unlike float linspace on epochs)."""
    return (int(t0) + (int(t1) - int(t0)) * np.arange(k, dtype=np.int64) // (k - 1)).astype(np.int64)


def _knots(times: np.ndarray, values: np.ndarray) -> Knots:
    return tuple((int(t), float(v)) for t, v in zip(times, values))


def _round_tick(price: float, tick: float = 0.01) -> float:
    return round(round(price / tick) * tick, 4)


def _et(ns: int) -> str:
    return to_eastern(ns).strftime("%H:%M:%S")


class ScenarioGenerator:
    """Builds a :class:`ScenarioDay` from a :class:`ScenarioConfig`."""

    def __init__(self, config: ScenarioConfig | None = None) -> None:
        self.config = config or ScenarioConfig()
        self._twap = TwapConfig(slice_seconds=self.config.slice_seconds,
                                children_per_slice=self.config.children_per_slice)

    # ------------------------------------------------------------------ public

    def generate(self) -> ScenarioDay:
        cfg = self.config
        slots = self._layout()
        orders: list[ParentOrder] = []
        fills: dict[str, tuple[Fill, ...]] = {}
        tapes: dict[str, Tape] = {}
        clean_totals: dict[str, float] = {}
        golds: dict[str, dict] = {}
        planted_events: list[dict] = []

        for slot in slots:
            result = self._build_order(slot)
            order, world, clean_total, gold, event = result
            orders.append(order)
            fills[order.order_id] = tuple(world.fills)
            tapes[order.symbol] = world.tape
            clean_totals[order.order_id] = clean_total
            golds[order.order_id] = gold
            if event:
                planted_events.append(event)

        group = tuple(s.order_id for s in slots if s.cause is C.BROKER_DIFFERENCE)
        for oid in group:
            golds[oid]["group_order_ids"] = group

        events = self._events(slots, planted_events, golds)
        answers = tuple(GoldAnswer(**golds[o.order_id]) for o in orders)
        day = ScenarioDay(
            config=cfg, manifest=None, orders=tuple(orders), fills=fills, tapes=tapes, events=events,  # type: ignore[arg-type]
            profiles={s.symbol: s.profile.name for s in slots}, clean_shortfall_bps=clean_totals,
        )
        manifest = ScenarioManifest(
            scenario_id=cfg.scenario_id, seed=cfg.seed, generator_version=GENERATOR_VERSION,
            dataset_hash=self._dataset_hash(day),
            planted_cost_bps_bands={c: cfg.band(c) for c in PLANTED_CAUSES}, orders=answers,
        )
        return ScenarioDay(**{**day.__dict__, "manifest": manifest})

    # ------------------------------------------------------------------ layout

    def _layout(self) -> list[_Slot]:
        cfg = self.config
        rng = np.random.default_rng([cfg.seed, 0, 0])
        n, k = cfg.n_orders, cfg.orders_per_cause

        # Causes and profiles: C2 on small caps only, other causes one per profile in turn, controls fill the rest.
        assigned: list[tuple[CauseLabel, str]] = []
        for cause in PLANTED_CAUSES:
            for j in range(k):
                profile = "small" if cause is C.SPREAD_BLOWOUT else PROFILE_ORDER[j % 3]
                assigned.append((cause, profile))
        target = {p: n // 3 + (1 if i < n % 3 else 0) for i, p in enumerate(PROFILE_ORDER)}
        used = {p: sum(1 for _, q in assigned if q == p) for p in PROFILE_ORDER}
        deficit = {p: max(target[p] - used[p], 0) for p in PROFILE_ORDER}
        controls = [p for p in PROFILE_ORDER for _ in range(deficit[p])]
        while len(controls) < n - len(assigned):
            controls.append(PROFILE_ORDER[len(controls) % 3])
        assigned += [(C.NONE, p) for p in controls[: n - len(assigned)]]
        assigned = [assigned[i] for i in rng.permutation(n)]

        ids = rng.choice(16**4, size=n, replace=False)
        group_broker = str(rng.choice(cfg.brokers))
        others = [b for b in cfg.brokers if b != group_broker]
        lo, hi = cfg.planted_cost_bps
        group_level = rng.uniform(lo + 0.2 * (hi - lo), hi - 0.2 * (hi - lo))
        spread = 0.2 * (hi - lo)

        slots = []
        for i, (cause, pname) in enumerate(assigned):
            dmin, dmax = cfg.duration_minutes
            if cause is C.SPREAD_BLOWOUT:
                dmax = min(dmax, 40)
            duration = int(rng.integers(dmin, dmax + 1))
            first = 9 * 60 + 45
            last = min(15 * 60, 15 * 60 + 50 - duration)
            start_minute = int(rng.integers(first, last + 1))
            arrival = eastern_to_ns(cfg.session_date, time(start_minute // 60, start_minute % 60))
            profile = PROFILES[pname]
            slots.append(_Slot(
                index=i, cause=cause, profile=profile, symbol=f"SYN-{i + 1:03d}", order_id=f"ORD-{ids[i]:04X}",
                side=Side.BUY if rng.random() < 0.5 else Side.SELL,
                broker=group_broker if cause is C.BROKER_DIFFERENCE else str(rng.choice(others)),
                arrival=arrival, end=arrival + duration * MINUTE,
                size_fraction=float(rng.uniform(0.2, 0.4)),
                start_price=_round_tick(float(rng.uniform(*profile.price_range))),
                wide_limit_bps=float(rng.uniform(300, 500)) if rng.random() < 0.5 else None,
                target_bps=float(group_level + rng.uniform(-spread / 2, spread / 2))
                if cause is C.BROKER_DIFFERENCE else None,
            ))
        return slots

    # ------------------------------------------------------------------ one order

    def _tape_config(self, slot: _Slot) -> TapeConfig:
        p = slot.profile
        seed = int(np.random.default_rng([self.config.seed, slot.index + 1, 0]).integers(2**31))
        return TapeConfig(
            seed=seed, symbol=slot.symbol, session_date=self.config.session_date, start_price=slot.start_price,
            daily_vol=p.daily_vol, spread_tick_probs=p.spread_tick_probs,
            mean_quote_interval_ms=p.mean_quote_interval_ms, mean_quote_lots=p.mean_quote_lots,
        )

    def _world(self, tape_cfg: TapeConfig, overlay: TapeOverlay | None, order: ParentOrder, venues: list[str]) -> _World:
        tape = SyntheticTapeGenerator(tape_cfg).generate(overlay=overlay)
        book = PointInTimeQuotes(tape.quotes)
        fills = TwapFillSimulator(book, self._twap).simulate(order, venues=venues)
        total = implementation_shortfall(
            side=order.side, quantity=order.quantity, arrival_price=float(book.mid_at(order.arrival_time)),
            end_price=float(book.mid_at(order.end_time)),
            fill_prices=[f.price for f in fills], fill_quantities=[f.quantity for f in fills],
        ).total_bps
        return _World(tape=tape, book=book, fills=fills, total_bps=total)

    def _base_order(self, slot: _Slot, book: PointInTimeQuotes) -> ParentOrder:
        n_children = TwapFillSimulator(book, self._twap).child_times(
            ParentOrder(order_id=slot.order_id, symbol=slot.symbol, side=slot.side, quantity=1,
                        arrival_time=slot.arrival, end_time=slot.end)).size
        quantity = max(100, int(round(n_children * slot.size_fraction * slot.profile.mean_quote_lots)) * 100)
        limit = None
        if slot.wide_limit_bps is not None:
            mid = float(book.mid_at(slot.arrival))
            limit = _round_tick(mid * (1 + int(slot.side) * slot.wide_limit_bps * 1e-4))
        return ParentOrder(
            order_id=slot.order_id, symbol=slot.symbol, side=slot.side, quantity=quantity,
            arrival_time=slot.arrival, end_time=slot.end, limit_price=limit,
            broker=slot.broker, venue=self.config.venues[0],
        )

    def _random_venues(self, rng: np.random.Generator, n: int) -> list[str]:
        return [str(v) for v in rng.choice(self.config.venues, size=n)]

    def _build_order(self, slot: _Slot):
        cfg = self.config
        tape_cfg = self._tape_config(slot)
        clean_tape = SyntheticTapeGenerator(tape_cfg).generate()
        clean_book = PointInTimeQuotes(clean_tape.quotes)
        order = self._base_order(slot, clean_book)
        n_children = TwapFillSimulator(clean_book, self._twap).child_times(order).size

        if slot.cause is C.NONE:
            venues = self._random_venues(np.random.default_rng([cfg.seed, slot.index + 1, 1]), n_children)
            world = self._world(tape_cfg, None, order, venues)
            return order, world, world.total_bps, {"order_id": order.order_id, "cause": C.NONE}, None

        lo, hi = cfg.band(slot.cause)
        for attempt in range(cfg.max_attempts):
            rng = np.random.default_rng([cfg.seed, slot.index + 1, attempt + 2])
            target = slot.target_bps if slot.target_bps is not None else float(rng.uniform(lo, hi))
            plan = self._plan(slot, order, clean_book, rng)
            clean = self._world(tape_cfg, None, plan.clean_order, plan.venues)
            found = self._calibrate(tape_cfg, plan, clean.total_bps, target, lo, hi)
            if found is None:
                continue
            world, window = found
            gold = {
                "order_id": order.order_id, "cause": slot.cause,
                "window_start_ns": window[0], "window_end_ns": window[1],
                "window_start_et": _et(window[0]), "window_end_et": _et(window[1]),
                "planted_cost_bps": world.total_bps - clean.total_bps,
                "expected_tools": EXPECTED_TOOLS[slot.cause], **plan.extra,
            }
            return plan.order, world, clean.total_bps, gold, plan.event
        raise RuntimeError(
            f"could not plant {slot.cause} on {slot.order_id} within {cfg.max_attempts} attempts; "
            "the realism caps may not allow the effect-size band"
        )

    def _calibrate(self, tape_cfg: TapeConfig, plan: _Plan, clean_total: float, target: float,
                   lo: float, hi: float) -> tuple[_World, tuple[int, int]] | None:
        """Scale the plan's strength so the planted cost lands near ``target`` bps, inside ``[lo, hi]``.

        Aims at the drawn target (within ``TARGET_TOLERANCE_BPS``) so costs spread across the band
        rather than bunching at whichever edge is reached first. Falls back to the closest in-band
        attempt, and returns ``None`` if no attempt was in band.
        """
        strength = min(plan.initial, plan.cap)
        best: tuple[float, _World, tuple[int, int]] | None = None
        for _ in range(12):
            world = self._world(tape_cfg, plan.overlay(strength), plan.order, plan.venues)
            cost = clean_total - world.total_bps          # positive = extra cost
            window = plan.window(world)
            if window is not None and lo <= cost <= hi:
                miss = abs(cost - target)
                if best is None or miss < best[0]:
                    best = (miss, world, window)
                if miss <= TARGET_TOLERANCE_BPS:
                    break
            nxt = strength * 2 if cost <= 1e-9 else strength * target / cost
            nxt = min(max(nxt, 1e-6), plan.cap)
            if nxt == strength:   # stuck at the cap, or converged
                break
            strength = nxt
        return None if best is None else (best[1], best[2])

    # ------------------------------------------------------------------ the five causes

    def _plan(self, slot: _Slot, order: ParentOrder, book: PointInTimeQuotes, rng: np.random.Generator) -> _Plan:
        n_children = TwapFillSimulator(book, self._twap).child_times(order).size
        venues = self._random_venues(rng, n_children)
        s = int(order.side)
        dur = order.end_time - order.arrival_time
        planner = {
            C.ADVERSE_SELECTION_AFTER_EVENT: self._plan_adverse_selection,
            C.SPREAD_BLOWOUT: self._plan_spread_blowout,
            C.THINNING_DISPLAYED_SIZE: self._plan_thinning,
            C.LIMIT_TOO_TIGHT: self._plan_limit_too_tight,
            C.BROKER_DIFFERENCE: self._plan_broker,
        }[slot.cause]
        return planner(slot, order, book, rng, venues, s, dur)

    def _plan_adverse_selection(self, slot, order, book, rng, venues, s, dur) -> _Plan:
        t_e = order.arrival_time + int(rng.uniform(2 * MINUTE, 0.6 * dur)) // NS_PER_SECOND * NS_PER_SECOND
        w = int(min(rng.uniform(5, 20) * MINUTE, order.end_time - t_e - MINUTE))
        t_end = t_e + w
        bad = str(rng.choice(self.config.venues))
        others = [v for v in self.config.venues if v != bad]
        times = TwapFillSimulator(book, self._twap).child_times(order)
        c = self.config.children_per_slice
        hits: list[int] = []
        for i, t in enumerate(times):
            if t_e <= t < t_end:
                if i % c == 0:
                    venues[i] = bad
                    hits.append(int(t))
                else:
                    venues[i] = str(rng.choice(others))
        weights = rng.gamma(2.0, size=max(len(hits), 1))
        weights = weights / weights.sum()

        def overlay(strength: float) -> TapeOverlay:
            # After each fill on the bad venue, the price steps against us within 1-20 s ("picked off").
            knots, cum = [], 0.0
            for t, wgt in zip(hits, weights):
                knots += [(t + NS_PER_SECOND, s * cum), (t + 20 * NS_PER_SECOND, s * (cum + strength * wgt))]
                cum += strength * wgt
            return TapeOverlay(drift_bps=tuple(knots))

        event = {"symbol": order.symbol, "event_time": int(t_e), "planted_for": order.order_id}
        return _Plan(order=order, clean_order=order, venues=venues, overlay=overlay, initial=150.0,
                     cap=MAX_DRIFT_BPS, window=lambda _w: (int(t_e), int(t_end)) if hits else None,
                     event=event, extra={"venue": bad})

    def _plan_spread_blowout(self, slot, order, book, rng, venues, s, dur) -> _Plan:
        w = int(rng.uniform(0.6, 0.9) * dur)
        t0 = order.arrival_time + MINUTE + int(rng.uniform(0, max(dur - w - MINUTE, 1)))
        t1 = min(t0 + w, order.end_time)
        k = max(int((t1 - t0) // (30 * NS_PER_SECOND)), 4) + 1
        times = _grid(t0, t1, k)
        x = np.linspace(0, 1, k)
        shape = np.minimum(_smoothstep(x / 0.15), _smoothstep((1 - x) / 0.15))
        noise = 1 + 0.15 * np.clip(rng.standard_normal(k), -2, 2)
        mid = float(book.mid_at(order.arrival_time))
        cap = (MAX_SPREAD_FRACTION * mid / (slot.profile.mean_spread_ticks * 0.01) - 1) / 1.3

        def overlay(strength: float) -> TapeOverlay:
            mult = 1 + strength * shape * noise
            return TapeOverlay(spread_multiplier=_knots(times, mult) + ((int(t1) + 1, 1.0),))

        return _Plan(order=order, clean_order=order, venues=venues, overlay=overlay, initial=min(4.0, cap),
                     cap=cap, window=lambda _w: (int(t0), int(t1)))

    def _plan_thinning(self, slot, order, book, rng, venues, s, dur) -> _Plan:
        t_s = order.arrival_time + int(rng.uniform(0.1, 0.4) * dur)
        floor = rng.uniform(0.1, 0.3)
        decay = int(rng.uniform(3, 5) * MINUTE)
        k = max(int((order.end_time - t_s) // (30 * NS_PER_SECOND)), 2) + 1
        times = _grid(t_s, order.end_time, k)
        level = 1 - (1 - floor) * _smoothstep((times - t_s) / decay)
        level = np.clip(level * (1 + 0.2 * np.clip(rng.standard_normal(k), -1.5, 1.5) * (times > t_s + decay)),
                        0.05, 1.0)
        size_knots = _knots(times, level) + ((int(order.end_time) + 5 * MINUTE, 1.0),)
        drift_t, drift_shape = _noisy_ramp(rng, t_s, order.end_time)
        clean = order.model_copy(update={"limit_price": None})

        def overlay(strength: float) -> TapeOverlay:
            drift = _knots(drift_t, s * strength * drift_shape)
            if order.side is Side.BUY:
                return TapeOverlay(drift_bps=drift, ask_size_multiplier=size_knots)
            return TapeOverlay(drift_bps=drift, bid_size_multiplier=size_knots)

        return _Plan(order=clean, clean_order=clean, venues=venues, overlay=overlay, initial=120.0,
                     cap=MAX_DRIFT_BPS, window=lambda _w: (int(t_s), int(order.end_time)))

    def _plan_limit_too_tight(self, slot, order, book, rng, venues, s, dur) -> _Plan:
        touch, _ = book.touch_at(order.arrival_time, order.side)
        offset = max(0.01, _round_tick(float(touch) * rng.uniform(5, 20) * 1e-4))
        tight = order.model_copy(update={"limit_price": _round_tick(float(touch) + s * offset)})
        clean = order.model_copy(update={"limit_price": None})
        t_d = order.arrival_time + int(rng.uniform(0.1, 0.35) * dur)
        drift_t, drift_shape = _noisy_ramp(rng, t_d, order.end_time)
        times = TwapFillSimulator(book, self._twap).child_times(order)

        def overlay(strength: float) -> TapeOverlay:
            return TapeOverlay(drift_bps=_knots(drift_t, s * strength * drift_shape))

        def window(world: _World) -> tuple[int, int] | None:
            # From the first child after which the touch stays through the limit to the end of the order.
            px, _ = world.book.touch_at(times, order.side)
            through = s * (tight.limit_price - np.asarray(px)) < 0
            if not through[-1]:
                return None
            ok = np.flatnonzero(~through)
            first = 0 if ok.size == 0 else ok[-1] + 1
            return (int(times[first]), int(order.end_time)) if times[first] > order.arrival_time else None

        return _Plan(order=tight, clean_order=clean, venues=venues, overlay=overlay, initial=120.0,
                     cap=MAX_DRIFT_BPS, window=window)

    def _plan_broker(self, slot, order, book, rng, venues, s, dur) -> _Plan:
        drift_t, drift_shape = _noisy_ramp(rng, order.arrival_time + MINUTE, order.end_time)

        def overlay(strength: float) -> TapeOverlay:
            # A predictable schedule leaks: the price leans against the order while it works.
            return TapeOverlay(drift_bps=_knots(drift_t, s * strength * drift_shape))

        return _Plan(order=order, clean_order=order, venues=venues, overlay=overlay, initial=120.0,
                     cap=MAX_DRIFT_BPS, window=lambda _w: (int(order.arrival_time), int(order.end_time)),
                     extra={"broker": order.broker})

    # ------------------------------------------------------------------ events and hashing

    def _events(self, slots: Sequence[_Slot], planted: list[dict], golds: dict[str, dict]) -> tuple[MarketEvent, ...]:
        """Planted events plus decoys placed inside other orders' windows, ids assigned in time order."""
        rng = np.random.default_rng([self.config.seed, 0, 1])
        drafts = [{"symbol": e["symbol"], "event_time": e["event_time"], "planted_for": e["planted_for"]}
                  for e in planted]
        candidates = [s for s in slots if s.cause is not C.ADVERSE_SELECTION_AFTER_EVENT]
        for _ in range(self.config.n_decoy_events):
            s = candidates[int(rng.integers(len(candidates)))]
            t = int(rng.integers(s.arrival, s.end)) // NS_PER_SECOND * NS_PER_SECOND
            drafts.append({"symbol": s.symbol, "event_time": t, "planted_for": None})
        drafts.sort(key=lambda d: (d["event_time"], d["symbol"]))

        events = []
        for i, d in enumerate(drafts, start=1):
            publish = d["event_time"] + int(rng.uniform(1, 3) * NS_PER_SECOND)
            receive = publish + int(rng.uniform(50, 500) * 1_000_000)
            ev = MarketEvent(
                event_id=f"EVT-{i:03d}", symbol=d["symbol"], kind="news",
                text=f"SYNTHETIC EVENT: unscheduled company headline for {d['symbol']}.",
                event_time=d["event_time"], publish_time=publish, receive_time=receive,
            )
            events.append(ev)
            if d["planted_for"]:
                golds[d["planted_for"]]["event_id"] = ev.event_id
        return tuple(events)

    @staticmethod
    def _dataset_hash(day: ScenarioDay) -> str:
        tape_hashes = [day.tapes[s].content_hash() for s in sorted(day.tapes)]
        return combine_hashes(*tape_hashes, frame_hash(day.orders_frame()), frame_hash(day.fills_frame()),
                              frame_hash(day.events_frame()))


# --------------------------------------------------------------------- output and CLI


def write_scenario_day(day: ScenarioDay, out_dir: Path | str) -> Path:
    """Write the answer key and the order, fill and event tables. Tapes go to Parquet once storage exists."""
    out = Path(out_dir) / day.manifest.scenario_id
    out.mkdir(parents=True, exist_ok=True)
    (out / "manifest.json").write_text(json.dumps(day.manifest.model_dump(mode="json"), indent=2) + "\n")
    day.orders_frame().to_csv(out / "orders.csv", index=False)
    day.fills_frame().to_csv(out / "fills.csv", index=False)
    day.events_frame().to_csv(out / "events.csv", index=False)
    return out


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate one SIMULATED scenario day with planted causes.")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", default="outputs/scenarios")
    args = parser.parse_args(argv)

    day = ScenarioGenerator(ScenarioConfig(seed=args.seed)).generate()
    out = write_scenario_day(day, args.out)
    gold = day.manifest.by_order()
    rows = [{"order_id": o.order_id, "symbol": o.symbol, "profile": day.profiles[o.symbol],
             "cause": gold[o.order_id].cause.value, "planted_cost_bps": gold[o.order_id].planted_cost_bps}
            for o in day.orders]
    table = pd.DataFrame(rows).sort_values(["cause", "order_id"])
    print("SIMULATED scenario day. Answer key below; synthetic data, not real trading.\n")
    print(table.to_string(index=False, float_format=lambda v: f"{v:.1f}"))
    print(f"\nWrote {out}  (dataset hash {day.manifest.dataset_hash[:12]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
