"""Tests for tidemark.simulation: synthetic tape, defect injection, fill simulator."""

from __future__ import annotations

from collections import Counter

import numpy as np
import pandas as pd
import pytest

from tidemark.core.data_defects import DEFECT_TABLES
from tidemark.core.orders import ParentOrder, Side
from tidemark.core.point_in_time import PointInTimeQuotes
from tidemark.core.tape import Tape
from tidemark.core.timeutils import NS_PER_SECOND, session_bounds_ns
from tidemark.simulation.defect_injection import DefectInjector
from tidemark.simulation.fill_simulator import TwapConfig, TwapFillSimulator
from tidemark.simulation.synthetic_tape import SyntheticTapeGenerator, TapeConfig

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
