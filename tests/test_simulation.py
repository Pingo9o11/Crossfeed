"""Tests for crossfeed.simulation: synthetic tape, defect injection, fill simulator."""

from __future__ import annotations

from collections import Counter

import numpy as np
import pandas as pd
import pytest

from crossfeed.core.data_defects import DEFECT_TABLES
from crossfeed.core.orders import ParentOrder, Side
from crossfeed.core.point_in_time import PointInTimeQuotes
from crossfeed.core.tape import Tape
from crossfeed.core.timeutils import NS_PER_SECOND, session_bounds_ns
from crossfeed.simulation.defect_injection import DefectInjector
from crossfeed.simulation.fill_simulator import TwapConfig, TwapFillSimulator
from crossfeed.simulation.synthetic_tape import SyntheticTapeGenerator, TapeConfig

from .test_core import _quotes


class TestSyntheticTape:
    def test_same_seed_reproduces_identical_tape(self, tape_config: TapeConfig, tape: Tape):
        again = SyntheticTapeGenerator(tape_config).generate()
        pd.testing.assert_frame_equal(tape.quotes, again.quotes)
        pd.testing.assert_frame_equal(tape.trades, again.trades)
        assert tape.content_hash() == again.content_hash()

    def test_different_seed_gives_different_tape(self, tape_config: TapeConfig, tape: Tape):
        other = SyntheticTapeGenerator(tape_config.model_copy(update={"seed": 12})).generate()
        assert tape.content_hash() != other.content_hash()

    def test_quotes_are_never_crossed_or_locked(self, tape: Tape):
        assert (tape.quotes["ask_px"] > tape.quotes["bid_px"]).all()

    def test_timestamps_are_ordered_event_publish_receive(self, tape: Tape):
        for df in (tape.quotes, tape.trades):
            assert (df["publish_time"] >= df["event_time"]).all()
            assert (df["receive_time"] >= df["publish_time"]).all()
            assert df["receive_time"].is_monotonic_increasing

    def test_all_events_inside_session(self, tape_config: TapeConfig, tape: Tape):
        open_ns, close_ns = session_bounds_ns(
            tape_config.session_date, tape_config.session_open, tape_config.session_close
        )
        for df in (tape.quotes, tape.trades):
            assert df["event_time"].between(open_ns, close_ns - 1).all()

    def test_trades_print_at_prevailing_bid_or_ask(self, tape: Tape):
        q = tape.quotes
        idx = np.searchsorted(q["event_time"].to_numpy(), tape.trades["event_time"].to_numpy(), "right") - 1
        price = tape.trades["price"].to_numpy()
        at_touch = np.isclose(price, q["bid_px"].to_numpy()[idx]) | np.isclose(price, q["ask_px"].to_numpy()[idx])
        assert at_touch.all()

    def test_sizes_are_positive_round_lots(self, tape: Tape):
        for col in ("bid_sz", "ask_sz"):
            assert ((tape.quotes[col] > 0) & (tape.quotes[col] % 100 == 0)).all()
        assert ((tape.trades["size"] > 0) & (tape.trades["size"] % 100 == 0)).all()


class TestDefectInjector:
    def test_default_plan_covers_every_defect_and_table(self):
        plan = DefectInjector.default_plan()
        expected = {(d, t) for d, tables in DEFECT_TABLES.items() for t in tables}
        assert {(s.defect, s.table) for s in plan} == expected

    def test_manifest_has_one_entry_per_spec(self, tape: Tape):
        result = DefectInjector(seed=3).inject(tape)
        planned = Counter((s.defect, s.table) for s in DefectInjector.default_plan())
        injected = Counter((d.defect, d.table) for d in result.injected)
        assert injected == planned

    def test_input_tape_is_not_mutated(self, tape: Tape):
        before = tape.content_hash()
        DefectInjector(seed=3).inject(tape)
        assert tape.content_hash() == before

    def test_injection_is_reproducible(self, tape: Tape):
        a = DefectInjector(seed=3).inject(tape)
        b = DefectInjector(seed=3).inject(tape)
        assert a.injected == b.injected
        assert a.tape.content_hash() == b.tape.content_hash()


def _order(book: PointInTimeQuotes, side: Side, quantity: int, minutes: int, limit: float | None = None):
    start = int(book.first_time) + 60 * NS_PER_SECOND
    return ParentOrder(
        order_id="ORD-SIM",
        symbol="SYN1",
        side=side,
        quantity=quantity,
        arrival_time=start,
        end_time=start + minutes * 60 * NS_PER_SECOND,
        limit_price=limit,
    )


class TestTwapFillSimulator:
    def test_fills_never_exceed_order_quantity(self, book: PointInTimeQuotes):
        order = _order(book, Side.BUY, 5_000, minutes=10)
        fills = TwapFillSimulator(book).simulate(order)
        assert sum(f.quantity for f in fills) <= order.quantity

    def test_buy_fills_at_ask_and_sell_fills_at_bid(self, book: PointInTimeQuotes):
        for side in (Side.BUY, Side.SELL):
            order = _order(book, side, 2_000, minutes=5)
            for fill in TwapFillSimulator(book).simulate(order):
                touch_px, _ = book.touch_at(fill.time, side)
                assert fill.price == pytest.approx(float(touch_px))

    def test_child_size_capped_by_displayed_size(self, book: PointInTimeQuotes):
        order = _order(book, Side.BUY, 10_000_000, minutes=5)
        for fill in TwapFillSimulator(book).simulate(order):
            _, displayed = book.touch_at(fill.time, Side.BUY)
            assert fill.quantity <= int(displayed)

    def test_no_look_ahead_uses_only_received_quotes(self):
        # A much better ask is *received* 1 ns after the decision time. It must not be used.
        book = PointInTimeQuotes(_quotes([100, 1_101], [99.0, 89.0], [99.2, 89.2]))
        order = ParentOrder(
            order_id="ORD-LA", symbol="SYN1", side=Side.BUY, quantity=100, arrival_time=1_100, end_time=1_200
        )
        fills = TwapFillSimulator(book, TwapConfig(slice_seconds=1)).simulate(order)
        assert [f.price for f in fills] == [99.2]

    def test_buy_limit_blocks_fills_above_limit(self, book: PointInTimeQuotes):
        order = _order(book, Side.BUY, 5_000, minutes=10, limit=1.0)
        assert TwapFillSimulator(book).simulate(order) == []

    def test_sell_limit_blocks_fills_below_limit(self, book: PointInTimeQuotes):
        order = _order(book, Side.SELL, 5_000, minutes=10, limit=1_000_000.0)
        assert TwapFillSimulator(book).simulate(order) == []

    def test_fill_times_inside_order_window(self, book: PointInTimeQuotes):
        order = _order(book, Side.SELL, 3_000, minutes=7)
        for fill in TwapFillSimulator(book).simulate(order):
            assert order.arrival_time <= fill.time < order.end_time


class TestTapeOverlay:
    """Overlays plant effects on top of the base randomness without changing it."""

    def _gen(self, cfg: TapeConfig, overlay=None) -> Tape:
        return SyntheticTapeGenerator(cfg).generate(overlay=overlay)

    def test_empty_overlay_changes_nothing(self, tape_config: TapeConfig, tape: Tape):
        from crossfeed.simulation.synthetic_tape import TapeOverlay

        assert self._gen(tape_config, TapeOverlay()).content_hash() == tape.content_hash()

    def test_drift_moves_mid_after_knots_only(self, tape_config: TapeConfig, tape: Tape):
        from crossfeed.simulation.synthetic_tape import TapeOverlay

        open_ns, _ = session_bounds_ns(tape_config.session_date, tape_config.session_open, tape_config.session_close)
        t0, t1 = open_ns + 600 * NS_PER_SECOND, open_ns + 900 * NS_PER_SECOND
        planted = self._gen(tape_config, TapeOverlay(drift_bps=((t0, 0.0), (t1, 200.0))))
        clean_mid = (tape.quotes["bid_px"] + tape.quotes["ask_px"]) / 2
        mid = (planted.quotes["bid_px"] + planted.quotes["ask_px"]) / 2
        before = tape.quotes["event_time"] < t0
        after = tape.quotes["event_time"] > t1
        pd.testing.assert_series_equal(mid[before], clean_mid[before])
        shift_bps = 1e4 * np.log(mid[after] / clean_mid[after])
        assert shift_bps.median() == pytest.approx(200.0, abs=2.0)
        assert (planted.quotes["event_time"] == tape.quotes["event_time"]).all()

    def test_spread_multiplier_widens_inside_window(self, tape_config: TapeConfig, tape: Tape):
        from crossfeed.simulation.synthetic_tape import TapeOverlay

        open_ns, _ = session_bounds_ns(tape_config.session_date, tape_config.session_open, tape_config.session_close)
        t0, t1 = open_ns + 600 * NS_PER_SECOND, open_ns + 900 * NS_PER_SECOND
        ov = TapeOverlay(spread_multiplier=((t0, 5.0), (t1, 5.0), (t1 + 1, 1.0)))
        planted = self._gen(tape_config, ov)
        spread = lambda q: (q["ask_px"] - q["bid_px"]).round(4)
        inside = tape.quotes["event_time"].between(t0, t1)
        outside = tape.quotes["event_time"] < t0
        assert (spread(planted.quotes)[inside] >= 5 * tape_config.tick_size - 1e-9).all()
        pd.testing.assert_series_equal(spread(planted.quotes)[outside], spread(tape.quotes)[outside])
        assert (planted.quotes["ask_px"] > planted.quotes["bid_px"]).all()

    def test_size_multiplier_on_one_side(self, tape_config: TapeConfig, tape: Tape):
        from crossfeed.simulation.synthetic_tape import TapeOverlay

        open_ns, _ = session_bounds_ns(tape_config.session_date, tape_config.session_open, tape_config.session_close)
        t0 = open_ns + 600 * NS_PER_SECOND
        planted = self._gen(tape_config, TapeOverlay(ask_size_multiplier=((t0, 0.2),)))
        after = tape.quotes["event_time"] > t0
        assert planted.quotes["ask_sz"][after].sum() < 0.35 * tape.quotes["ask_sz"][after].sum()
        assert (planted.quotes["ask_sz"] >= 100).all() and (planted.quotes["ask_sz"] % 100 == 0).all()
        pd.testing.assert_series_equal(planted.quotes["bid_sz"], tape.quotes["bid_sz"])


class TestTwapChildren:
    def test_one_child_per_slice_matches_default(self, book: PointInTimeQuotes):
        order = _order(book, Side.BUY, 5_000, minutes=10)
        assert TwapFillSimulator(book).simulate(order) == TwapFillSimulator(
            book, TwapConfig(children_per_slice=1)).simulate(order)

    def test_two_children_split_each_slice(self, book: PointInTimeQuotes):
        order = _order(book, Side.BUY, 2_000, minutes=3)
        sim = TwapFillSimulator(book, TwapConfig(children_per_slice=2))
        times = sim.child_times(order)
        assert list(np.diff(times)) == [30 * NS_PER_SECOND] * 5
        assert {f.time for f in sim.simulate(order)} <= set(times.tolist())

    def test_venues_assigned_per_child(self, book: PointInTimeQuotes):
        order = _order(book, Side.BUY, 600, minutes=1)
        sim = TwapFillSimulator(book, TwapConfig(children_per_slice=2))
        fills = sim.simulate(order, venues=["VEN-2", "VEN-4"])
        assert [f.venue for f in fills] == ["VEN-2", "VEN-4"][: len(fills)]
        with pytest.raises(ValueError):
            sim.simulate(order, venues=["VEN-2"])

    def test_default_venue_is_the_orders(self, book: PointInTimeQuotes):
        order = _order(book, Side.SELL, 1_000, minutes=2)
        assert {f.venue for f in TwapFillSimulator(book).simulate(order)} == {order.venue}
