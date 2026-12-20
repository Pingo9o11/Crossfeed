"""Tests for crossfeed.wake: cost metrics and the order scorecard.

Sign convention under test: positive = good for the desk, negative = cost.
"""

from __future__ import annotations

import numpy as np
import pytest

from crossfeed.core.orders import Fill, Liquidity, ParentOrder, Side
from crossfeed.core.point_in_time import PointInTimeQuotes
from crossfeed.core.timeutils import NS_PER_SECOND
from crossfeed.wake.markouts import markouts_bps, signed_markout_bps
from crossfeed.wake.scorecard import OrderScorer
from crossfeed.wake.shortfall import implementation_shortfall
from crossfeed.wake.spreads import effective_spread_bps

from .test_core import _quotes


class TestImplementationShortfall:
    """CLAUDE.md worked check: must stay in the test suite."""

    def test_worked_example_buy(self):
        r = implementation_shortfall(
            side=Side.BUY, quantity=10_000, arrival_price=100.00, end_price=100.40,
            fill_prices=[100.12], fill_quantities=[8_000],
        )
        assert r.execution_bps == pytest.approx(-9.6)
        assert r.opportunity_bps == pytest.approx(-8.0)
        assert r.total_bps == pytest.approx(-17.6)
        assert (r.filled_quantity, r.unfilled_quantity) == (8_000, 2_000)

    def test_worked_example_mirrored_sell(self):
        r = implementation_shortfall(
            side=Side.SELL, quantity=10_000, arrival_price=100.00, end_price=99.60,
            fill_prices=[99.88], fill_quantities=[8_000],
        )
        assert r.execution_bps == pytest.approx(-9.6)
        assert r.opportunity_bps == pytest.approx(-8.0)
        assert r.total_bps == pytest.approx(-17.6)

    def test_no_fills_is_all_opportunity_cost(self):
        r = implementation_shortfall(
            side=Side.BUY, quantity=1_000, arrival_price=50.0, end_price=50.5,
            fill_prices=[], fill_quantities=[],
        )
        assert r.execution_bps == 0.0
        assert r.opportunity_bps == pytest.approx(-100.0)

    def test_favourable_fills_are_positive(self):
        r = implementation_shortfall(
            side=Side.BUY, quantity=100, arrival_price=100.0, end_price=100.0,
            fill_prices=[99.9], fill_quantities=[100],
        )
        assert r.execution_bps == pytest.approx(10.0)

    def test_overfill_rejected(self):
        with pytest.raises(ValueError, match="exceed"):
            implementation_shortfall(
                side=Side.BUY, quantity=100, arrival_price=100.0, end_price=100.0,
                fill_prices=[100.0], fill_quantities=[101],
            )


class TestEffectiveSpread:
    def test_buy_at_ask_costs_the_full_quoted_spread(self):
        # mid 100.00, ask 100.01: quoted spread is 2 bps of mid; paying the ask costs it all.
        assert effective_spread_bps(Side.BUY, np.array([100.01]), np.array([100.0]))[0] == pytest.approx(-2.0)

    def test_sell_at_bid_costs_the_full_quoted_spread(self):
        assert effective_spread_bps(Side.SELL, np.array([99.99]), np.array([100.0]))[0] == pytest.approx(-2.0)


class TestMarkouts:
    def test_buy_followed_by_price_rise_is_positive(self):
        assert signed_markout_bps(Side.BUY, np.array([100.0]), np.array([100.1]))[0] == pytest.approx(10.0)

    def test_sell_followed_by_price_rise_is_negative(self):
        assert signed_markout_bps(Side.SELL, np.array([100.0]), np.array([100.1]))[0] == pytest.approx(-10.0)

    def test_horizon_past_end_of_data_is_not_computed(self):
        book = PointInTimeQuotes(_quotes([0, 2 * NS_PER_SECOND], [99.9, 100.0], [100.1, 100.2]))
        out = markouts_bps(book, Side.BUY, np.array([0]), np.array([100.1]), horizons_s=(1, 5))
        # 1 s after the fill the prevailing quote is still the one received at t=0 (mid 100.00).
        assert out[1][0] == pytest.approx(1e4 * (100.0 - 100.1) / 100.1)
        # 5 s after the fill is past the last quote (t=2 s), so it is not computed.
        assert np.isnan(out[5][0])


def _book_and_order():
    s = NS_PER_SECOND
    book = PointInTimeQuotes(
        _quotes(
            # The last quote is at 315 s, so a 5-minute markout exists for the fill at
            # 10 s (310 s) but not for the fill at 20 s (320 s).
            [0, 10 * s, 20 * s, 315 * s],
            [99.99, 100.04, 100.09, 100.39],
            [100.01, 100.06, 100.11, 100.41],
        )
    )
    order = ParentOrder(
        order_id="ORD-W", symbol="SYN1", side=Side.BUY, quantity=1_000, arrival_time=5 * s, end_time=300 * s
    )
    fills = [
        Fill(order_id="ORD-W", time=10 * s, price=100.06, quantity=400, liquidity=Liquidity.AGGRESSIVE),
        Fill(order_id="ORD-W", time=20 * s, price=100.11, quantity=400, liquidity=Liquidity.AGGRESSIVE),
    ]
    return book, order, fills


class TestOrderScorer:
    def test_score_matches_kernels(self):
        book, order, fills = _book_and_order()
        score = OrderScorer(book, provenance_notes=["test tape"], dataset_hash="abc").score(order, fills)
        expected = implementation_shortfall(
            side=Side.BUY, quantity=1_000, arrival_price=100.0, end_price=100.10,
            fill_prices=[100.06, 100.11], fill_quantities=[400, 400],
        )
        assert score.arrival_price == pytest.approx(100.0)
        assert score.end_mid == pytest.approx(100.10)
        assert score.execution_bps == pytest.approx(expected.execution_bps)
        assert score.opportunity_bps == pytest.approx(expected.opportunity_bps)
        assert score.total_bps == pytest.approx(score.execution_bps + score.opportunity_bps)
        assert score.fill_rate == pytest.approx(0.8)

    def test_score_is_labelled_simulated(self):
        book, order, fills = _book_and_order()
        score = OrderScorer(book, provenance_notes=["test tape"], dataset_hash="abc").score(order, fills)
        assert any("simulated" in note.lower() for note in score.provenance_notes)
        assert "test tape" in score.provenance_notes
        assert score.dataset_hash == "abc"

    def test_markout_aggregate_is_none_when_any_fill_runs_past_data(self):
        book, order, fills = _book_and_order()
        score = OrderScorer(book, provenance_notes=[], dataset_hash="abc").score(order, fills)
        # A partial average would silently drop the latest fills, so the aggregate is withheld.
        assert score.markout_bps["5min"] is None
        assert score.markout_bps["1s"] is not None

    def test_rejects_fills_from_another_order(self):
        book, order, fills = _book_and_order()
        stray = Fill(order_id="OTHER", time=10 * NS_PER_SECOND, price=100.0, quantity=1, liquidity=Liquidity.AGGRESSIVE)
        with pytest.raises(ValueError, match="order_id"):
            OrderScorer(book, provenance_notes=[], dataset_hash="abc").score(order, fills + [stray])

    def test_flat_row_has_one_column_per_markout_horizon(self):
        book, order, fills = _book_and_order()
        row = OrderScorer(book, provenance_notes=[], dataset_hash="abc").score(order, fills).to_flat_dict()
        assert {"markout_1s_bps", "markout_5s_bps", "markout_30s_bps", "markout_5min_bps"} <= row.keys()
