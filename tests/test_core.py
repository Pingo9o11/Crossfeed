"""Tests for crossfeed.core: domain models, timestamps, hashing, point-in-time access."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from crossfeed.core.hashing import frame_hash
from crossfeed.core.orders import Fill, Liquidity, ParentOrder, Side
from crossfeed.core.point_in_time import PointInTimeQuotes
from crossfeed.core.tape import SchemaError, Table, Tape, TapeSource, validate_table
from crossfeed.core.timeutils import NS_PER_SECOND, session_bounds_ns


def _order(**overrides) -> ParentOrder:
    fields = dict(
        order_id="ORD-T",
        symbol="SYN1",
        side=Side.BUY,
        quantity=1_000,
        arrival_time=1_000,
        end_time=2_000,
    )
    fields.update(overrides)
    return ParentOrder(**fields)


def _quotes(receive_times: list[int], bids: list[float], asks: list[float]) -> pd.DataFrame:
    n = len(receive_times)
    return pd.DataFrame(
        {
            "seq": np.arange(1, n + 1, dtype=np.int64),
            "symbol": ["SYN1"] * n,
            "event_time": np.array(receive_times, dtype=np.int64) - 2,
            "publish_time": np.array(receive_times, dtype=np.int64) - 1,
            "receive_time": np.array(receive_times, dtype=np.int64),
            "bid_px": np.array(bids, dtype=np.float64),
            "ask_px": np.array(asks, dtype=np.float64),
            "bid_sz": np.full(n, 100, dtype=np.int64),
            "ask_sz": np.full(n, 200, dtype=np.int64),
        }
    )


class TestSide:
    def test_sign_values(self):
        assert int(Side.BUY) == 1
        assert int(Side.SELL) == -1


class TestParentOrder:
    def test_valid_order_defaults_to_simulated(self):
        assert _order().simulated is True

    @pytest.mark.parametrize("quantity", [0, -5])
    def test_rejects_non_positive_quantity(self, quantity):
        with pytest.raises(ValidationError):
            _order(quantity=quantity)

    def test_rejects_end_before_arrival(self):
        with pytest.raises(ValidationError):
            _order(end_time=500)

    def test_is_immutable(self):
        order = _order()
        with pytest.raises(ValidationError):
            order.quantity = 5


class TestFill:
    def test_rejects_non_positive_price(self):
        with pytest.raises(ValidationError):
            Fill(order_id="X", time=1, price=0.0, quantity=10, liquidity=Liquidity.AGGRESSIVE)

    def test_rejects_non_positive_quantity(self):
        with pytest.raises(ValidationError):
            Fill(order_id="X", time=1, price=10.0, quantity=0, liquidity=Liquidity.AGGRESSIVE)


class TestSessionBounds:
    def test_winter_open_is_1430_utc(self):
        open_ns, close_ns = session_bounds_ns(date(2025, 3, 3))
        assert pd.Timestamp(open_ns, unit="ns", tz="UTC") == pd.Timestamp("2025-03-03 14:30", tz="UTC")
        assert close_ns - open_ns == 6.5 * 3600 * NS_PER_SECOND

    def test_summer_open_is_1330_utc(self):
        open_ns, _ = session_bounds_ns(date(2025, 7, 1))
        assert pd.Timestamp(open_ns, unit="ns", tz="UTC") == pd.Timestamp("2025-07-01 13:30", tz="UTC")


class TestFrameHash:
    def test_equal_frames_hash_equal(self):
        df = _quotes([10, 20], [99.0, 99.1], [99.1, 99.2])
        assert frame_hash(df) == frame_hash(df.copy())

    def test_any_value_change_changes_hash(self):
        df = _quotes([10, 20], [99.0, 99.1], [99.1, 99.2])
        edited = df.copy()
        edited.loc[1, "bid_px"] = 99.05
        assert frame_hash(df) != frame_hash(edited)


class TestTapeSchema:
    def test_missing_column_raises(self):
        df = _quotes([10], [99.0], [99.1]).drop(columns=["ask_sz"])
        with pytest.raises(SchemaError, match="ask_sz"):
            validate_table(df, Table.QUOTES)

    def test_wrong_dtype_raises(self):
        df = _quotes([10], [99.0], [99.1])
        df["receive_time"] = df["receive_time"].astype(float)
        with pytest.raises(SchemaError, match="receive_time"):
            validate_table(df, Table.QUOTES)

    def test_synthetic_tape_provenance_says_synthetic(self, tape: Tape):
        assert tape.source is TapeSource.SYNTHETIC
        assert any("SYNTHETIC" in note for note in tape.provenance_notes())


class TestPointInTimeQuotes:
    def test_lookup_includes_quote_received_exactly_at_query_time(self):
        book = PointInTimeQuotes(_quotes([10, 20], [99.0, 100.0], [99.2, 100.2]))
        assert book.mid_at(20) == pytest.approx(100.1)

    def test_lookup_ignores_quote_received_after_query_time(self):
        book = PointInTimeQuotes(_quotes([10, 20], [99.0, 100.0], [99.2, 100.2]))
        assert book.mid_at(19) == pytest.approx(99.1)

    def test_lookup_before_first_quote_is_nan(self):
        book = PointInTimeQuotes(_quotes([10, 20], [99.0, 100.0], [99.2, 100.2]))
        assert np.isnan(book.mid_at(5))

    def test_vectorised_lookup(self):
        book = PointInTimeQuotes(_quotes([10, 20], [99.0, 100.0], [99.2, 100.2]))
        np.testing.assert_allclose(book.mid_at(np.array([10, 15, 25])), [99.1, 99.1, 100.1])

    def test_touch_is_ask_for_buy_and_bid_for_sell(self):
        book = PointInTimeQuotes(_quotes([10], [99.0], [99.2]))
        buy_px, buy_sz = book.touch_at(10, Side.BUY)
        sell_px, sell_sz = book.touch_at(10, Side.SELL)
        assert (float(buy_px), int(buy_sz)) == (99.2, 200)
        assert (float(sell_px), int(sell_sz)) == (99.0, 100)

    def test_unsorted_receive_times_rejected(self):
        with pytest.raises(ValueError, match="receive_time"):
            PointInTimeQuotes(_quotes([20, 10], [99.0, 100.0], [99.2, 100.2]))


class TestSyntheticLabels:
    def test_order_defaults_are_synthetic_labels_not_real_names(self):
        order = _order()
        assert order.broker == "BRK-A"
        assert order.venue == "VEN-1"

    def test_fill_carries_a_venue(self):
        fill = Fill(order_id="ORD-T", time=1_500, price=100.0, quantity=100, liquidity=Liquidity.AGGRESSIVE)
        assert fill.venue == "VEN-1"
        assert fill.model_copy(update={"venue": "VEN-3"}).venue == "VEN-3"


class TestMarketEvent:
    def test_times_must_be_event_then_publish_then_receive(self):
        from crossfeed.core.events import MarketEvent

        ok = MarketEvent(event_id="EVT-001", symbol="SYN-001", kind="news", text="SYNTHETIC EVENT",
                         event_time=10, publish_time=20, receive_time=30)
        assert ok.synthetic is True
        with pytest.raises(ValidationError):
            MarketEvent(event_id="EVT-002", symbol="SYN-001", kind="news", text="SYNTHETIC EVENT",
                        event_time=30, publish_time=20, receive_time=10)


class TestGoldAnswer:
    def _gold(self, **overrides):
        from crossfeed.core.root_causes import CauseLabel, GoldAnswer

        fields = dict(order_id="ORD-1", cause=CauseLabel.LIMIT_TOO_TIGHT, window_start_ns=1_000,
                      window_end_ns=2_000, window_start_et="10:00:00", window_end_et="10:30:00",
                      planted_cost_bps=-70.0, expected_tools=("shortfall",))
        fields.update(overrides)
        return GoldAnswer(**fields)

    def test_valid_planted_answer(self):
        assert self._gold().cause == "limit_too_tight"

    def test_control_must_have_no_planted_fields(self):
        from crossfeed.core.root_causes import CauseLabel, GoldAnswer

        GoldAnswer(order_id="ORD-2", cause=CauseLabel.NONE)
        with pytest.raises(ValidationError):
            GoldAnswer(order_id="ORD-2", cause=CauseLabel.NONE, venue="VEN-1")

    def test_planted_answer_needs_a_window(self):
        with pytest.raises(ValidationError):
            self._gold(window_start_ns=None)

    def test_window_must_be_ordered(self):
        with pytest.raises(ValidationError):
            self._gold(window_start_ns=3_000)

    def test_adverse_selection_needs_venue_and_event(self):
        from crossfeed.core.root_causes import CauseLabel

        with pytest.raises(ValidationError):
            self._gold(cause=CauseLabel.ADVERSE_SELECTION_AFTER_EVENT)
        assert self._gold(cause=CauseLabel.ADVERSE_SELECTION_AFTER_EVENT, venue="VEN-2", event_id="EVT-001")

    def test_broker_difference_needs_broker_and_group(self):
        from crossfeed.core.root_causes import CauseLabel

        with pytest.raises(ValidationError):
            self._gold(cause=CauseLabel.BROKER_DIFFERENCE, broker="BRK-B")
        assert self._gold(cause=CauseLabel.BROKER_DIFFERENCE, broker="BRK-B",
                          group_order_ids=("ORD-1", "ORD-2", "ORD-3"))
