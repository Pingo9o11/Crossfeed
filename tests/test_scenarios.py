"""Tests for crossfeed.simulation.scenarios: a simulated day with planted causes and an answer key."""

from __future__ import annotations

from collections import Counter

import numpy as np
import pytest

from crossfeed.core.orders import Side
from crossfeed.core.point_in_time import PointInTimeQuotes
from crossfeed.core.root_causes import EXPECTED_TOOLS, PLANTED_CAUSES, CauseLabel, ScenarioManifest
from crossfeed.data.quality_checks import CheckSuite
from crossfeed.simulation.scenarios import ScenarioConfig, ScenarioDay, ScenarioGenerator, write_scenario_day
from crossfeed.wake.shortfall import implementation_shortfall

C = CauseLabel


@pytest.fixture(scope="module")
def day() -> ScenarioDay:
    return ScenarioGenerator(ScenarioConfig(seed=7)).generate()


def _orders_with(day: ScenarioDay, cause: CauseLabel):
    gold = day.manifest.by_order()
    return [o for o in day.orders if gold[o.order_id].cause is cause]


class TestComposition:
    def test_counts_are_balanced(self, day: ScenarioDay):
        counts = Counter(g.cause for g in day.manifest.orders)
        assert len(day.orders) == 40
        assert counts[C.NONE] == 25
        assert all(counts[c] == 3 for c in PLANTED_CAUSES)

    def test_one_symbol_per_order(self, day: ScenarioDay):
        symbols = [o.symbol for o in day.orders]
        assert len(set(symbols)) == len(symbols)
        assert set(day.tapes) == set(symbols)

    def test_order_ids_are_unique_and_do_not_reveal_cause(self, day: ScenarioDay):
        ids = [o.order_id for o in day.orders]
        assert len(set(ids)) == len(ids)
        planted_positions = [i for i, o in enumerate(day.orders) if day.manifest.by_order()[o.order_id].cause is not C.NONE]
        assert planted_positions != list(range(15))   # not simply the first 15

    def test_spread_blowout_only_on_small_caps(self, day: ScenarioDay):
        assert {day.profiles[o.symbol] for o in _orders_with(day, C.SPREAD_BLOWOUT)} == {"small"}

    def test_other_causes_span_all_profiles(self, day: ScenarioDay):
        for cause in (C.ADVERSE_SELECTION_AFTER_EVENT, C.THINNING_DISPLAYED_SIZE, C.LIMIT_TOO_TIGHT, C.BROKER_DIFFERENCE):
            assert {day.profiles[o.symbol] for o in _orders_with(day, cause)} == {"large", "mid", "small"}

    def test_broker_group_uses_one_broker_nobody_else_uses(self, day: ScenarioDay):
        group = _orders_with(day, C.BROKER_DIFFERENCE)
        broker = {o.broker for o in group}
        assert len(broker) == 1
        assert all(o.broker not in broker for o in day.orders if o not in group)
        gold = day.manifest.by_order()
        for o in group:
            assert gold[o.order_id].broker in broker
            assert set(gold[o.order_id].group_order_ids) == {g.order_id for g in group}

    def test_order_windows_fit_the_session(self, day: ScenarioDay):
        for o in day.orders:
            minutes = (o.end_time - o.arrival_time) / 60e9
            assert 20 <= minutes <= 60
            assert day.profiles[o.symbol] in {"large", "mid", "small"}

    def test_decoy_events_exist_and_all_are_synthetic(self, day: ScenarioDay):
        assert len(day.events) == 6 + 3   # 6 decoys + one per adverse-selection order
        assert all(e.synthetic and "SYNTHETIC" in e.text for e in day.events)
        assert len({e.event_id for e in day.events}) == len(day.events)


class TestEffectSize:
    def test_every_planted_cost_is_in_band(self, day: ScenarioDay):
        bands = day.manifest.planted_cost_bps_bands
        assert bands[C.SPREAD_BLOWOUT] == (25.0, 50.0)
        assert all(bands[c] == (50.0, 100.0) for c in PLANTED_CAUSES if c is not C.SPREAD_BLOWOUT)
        for g in day.manifest.orders:
            if g.cause is C.NONE:
                assert g.planted_cost_bps is None
            else:
                lo, hi = bands[g.cause]
                assert -hi <= g.planted_cost_bps <= -lo, g

    def test_planted_cost_is_shortfall_minus_clean_shortfall(self, day: ScenarioDay):
        """Re-measure one planted order: its stored cost must equal the planted-world shortfall minus the clean one."""
        gold = day.manifest.by_order()
        o = _orders_with(day, C.LIMIT_TOO_TIGHT)[0]
        book = PointInTimeQuotes(day.tapes[o.symbol].quotes)
        fills = day.fills[o.order_id]
        planted = implementation_shortfall(
            side=o.side, quantity=o.quantity, arrival_price=float(book.mid_at(o.arrival_time)),
            end_price=float(book.mid_at(o.end_time)),
            fill_prices=[f.price for f in fills], fill_quantities=[f.quantity for f in fills],
        ).total_bps
        assert planted - day.clean_shortfall_bps[o.order_id] == pytest.approx(gold[o.order_id].planted_cost_bps)


class TestPlantsWork:
    """Each mechanism leaves the trace the catalogue promises. Full tool-level checks come in milestone 3."""

    def test_adverse_selection_event_and_venue(self, day: ScenarioDay):
        gold = day.manifest.by_order()
        events = {e.event_id: e for e in day.events}
        for o in _orders_with(day, C.ADVERSE_SELECTION_AFTER_EVENT):
            g = gold[o.order_id]
            ev = events[g.event_id]
            assert ev.symbol == o.symbol and ev.event_time == g.window_start_ns
            in_window = [f for f in day.fills[o.order_id] if g.window_start_ns <= f.time <= g.window_end_ns]
            share_v = sum(f.quantity for f in in_window if f.venue == g.venue) / sum(f.quantity for f in in_window)
            assert share_v >= 0.4

    def test_spread_blowout_widens_spread_in_window(self, day: ScenarioDay):
        gold = day.manifest.by_order()
        for o in _orders_with(day, C.SPREAD_BLOWOUT):
            g, q = gold[o.order_id], day.tapes[o.symbol].quotes
            spread = q["ask_px"] - q["bid_px"]
            before = spread[q["event_time"].between(o.arrival_time - 600e9, g.window_start_ns)].median()
            inside = spread[q["event_time"].between(g.window_start_ns, g.window_end_ns)].mean()
            assert inside >= 3 * before
            mid = (q["bid_px"] + q["ask_px"]) / 2
            in_w = q["event_time"].between(g.window_start_ns, g.window_end_ns)
            assert (spread[in_w] / mid[in_w]).median() <= 0.022   # typical spread at most about 2% of the mid

    def test_thinning_shrinks_far_side_size(self, day: ScenarioDay):
        gold = day.manifest.by_order()
        for o in _orders_with(day, C.THINNING_DISPLAYED_SIZE):
            g, q = gold[o.order_id], day.tapes[o.symbol].quotes
            col = "ask_sz" if o.side is Side.BUY else "bid_sz"
            before = q[col][q["event_time"].between(o.arrival_time, g.window_start_ns)].median()
            after = q[col][q["event_time"].between(g.window_start_ns + 300e9, g.window_end_ns)].median()
            assert after <= 0.4 * before
            assert day.fills[o.order_id]

    def test_limit_too_tight_stops_fills(self, day: ScenarioDay):
        gold = day.manifest.by_order()
        for o in _orders_with(day, C.LIMIT_TOO_TIGHT):
            g = gold[o.order_id]
            book = PointInTimeQuotes(day.tapes[o.symbol].quotes)
            touch, _ = book.touch_at(o.arrival_time, o.side)
            through_bps = 1e4 * int(o.side) * (o.limit_price - touch) / touch
            one_tick_bps = 1e4 * 0.01 / touch
            assert 0 < through_bps <= max(20.5, one_tick_bps + 0.5)   # 5-20 bps past the touch, at least 1 tick
            after = sum(f.quantity for f in day.fills[o.order_id] if f.time >= g.window_start_ns)
            assert after <= 0.1 * o.quantity

    def test_control_limits_are_wide_or_absent(self, day: ScenarioDay):
        for o in _orders_with(day, C.NONE):
            if o.limit_price is not None:
                mid = float(PointInTimeQuotes(day.tapes[o.symbol].quotes).mid_at(o.arrival_time))
                assert 1e4 * abs(o.limit_price / mid - 1) >= 299


class TestAnswerKey:
    def test_windows_lie_inside_the_order(self, day: ScenarioDay):
        orders = {o.order_id: o for o in day.orders}
        for g in day.manifest.orders:
            if g.cause is not C.NONE:
                o = orders[g.order_id]
                assert o.arrival_time <= g.window_start_ns < g.window_end_ns <= o.end_time
                assert g.expected_tools == EXPECTED_TOOLS[g.cause]

    def test_manifest_round_trips_through_json(self, day: ScenarioDay):
        again = ScenarioManifest.model_validate_json(day.manifest.model_dump_json())
        assert again == day.manifest
        assert again.simulated is True


class TestReproducibility:
    def test_same_seed_same_day(self, day: ScenarioDay):
        again = ScenarioGenerator(ScenarioConfig(seed=7)).generate()
        assert again.manifest == day.manifest

    def test_different_seed_different_day(self, day: ScenarioDay):
        other = ScenarioGenerator(ScenarioConfig(seed=8)).generate()
        assert other.manifest.dataset_hash != day.manifest.dataset_hash


class TestDataQuality:
    def test_planted_tapes_pass_the_ingestion_checks(self, day: ScenarioDay):
        """A planted effect must not look like bad data, or the checks would drop it."""
        planted_symbols = {o.symbol for o in day.orders if day.manifest.by_order()[o.order_id].cause is not C.NONE}
        for sym in sorted(planted_symbols):
            report = CheckSuite().run(day.tapes[sym])
            assert report.issues.empty, (sym, report.issues["defect"].value_counts().to_dict())


class TestOutput:
    def test_write_creates_manifest_and_tables(self, day: ScenarioDay, tmp_path):
        out = write_scenario_day(day, tmp_path)
        assert (out / "manifest.json").exists()
        assert ScenarioManifest.model_validate_json((out / "manifest.json").read_text()) == day.manifest
        for name in ("orders.csv", "fills.csv", "events.csv"):
            text = (out / name).read_text()
            assert "simulated" in text.lower() or "synthetic" in text.lower()
