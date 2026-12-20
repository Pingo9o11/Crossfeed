"""Score one parent order: the Wake scorecard.

``OrderScorer`` reads benchmarks point-in-time, calls the pure kernels, and
returns an immutable :class:`OrderScore` that carries its own provenance: the
dataset hash it was computed from, and the honesty labels (simulated orders,
synthetic or Nasdaq-only tape).

Aggregation choices
-------------------
* Fill-level metrics are averaged **weighted by quantity**, so the figure is
  per share traded, which is what costs money.
* A markout aggregate is reported only when **every** fill has that horizon.
  If the last fills run past the end of data, a partial average would quietly
  drop the latest fills, which is exactly when an order is often most urgent.
  ``None`` is honest; a biased number is not (CLAUDE.md rule 9).
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
from pydantic import BaseModel, ConfigDict

from crossfeed.core.orders import Fill, ParentOrder
from crossfeed.core.point_in_time import PointInTimeQuotes
from crossfeed.wake.markouts import DEFAULT_HORIZONS_S, horizon_label, markouts_bps
from crossfeed.wake.shortfall import implementation_shortfall
from crossfeed.wake.spreads import effective_spread_bps

SIMULATED_ORDERS_NOTE = "Orders and fills are SIMULATED; there are no real desk orders."


class OrderScore(BaseModel):
    """Wake's result for one parent order. All costs in bps, positive = good for the desk."""

    model_config = ConfigDict(frozen=True)

    order_id: str
    symbol: str
    side: int
    quantity: int
    filled_quantity: int
    fill_rate: float
    n_fills: int
    arrival_price: float
    end_mid: float
    execution_bps: float
    opportunity_bps: float
    total_bps: float
    effective_spread_bps: float | None
    markout_bps: dict[str, float | None]
    broker: str
    venue: str
    algo: str
    dataset_hash: str
    provenance_notes: list[str]

    def to_flat_dict(self) -> dict[str, object]:
        """One flat row for the scorecard CSV: one column per markout horizon."""
        row = self.model_dump(exclude={"markout_bps", "provenance_notes"})
        row.update({f"markout_{h}_bps": v for h, v in self.markout_bps.items()})
        row["provenance_notes"] = " | ".join(self.provenance_notes)
        return row


class OrderScorer:
    """Computes :class:`OrderScore` for orders on one clean, point-in-time quote book."""

    def __init__(
        self,
        book: PointInTimeQuotes,
        provenance_notes: Sequence[str],
        dataset_hash: str,
        horizons_s: Sequence[int] = DEFAULT_HORIZONS_S,
    ) -> None:
        self._book = book
        self._notes = [SIMULATED_ORDERS_NOTE, *provenance_notes]
        self._dataset_hash = dataset_hash
        self._horizons = tuple(horizons_s)

    def score(self, order: ParentOrder, fills: Sequence[Fill]) -> OrderScore:
        self._validate(order, fills)
        arrival = self._known_mid(order.arrival_time, "arrival")
        end_mid = self._known_mid(order.end_time, "order end")

        times = np.array([f.time for f in fills], dtype=np.int64)
        prices = np.array([f.price for f in fills], dtype=np.float64)
        qtys = np.array([f.quantity for f in fills], dtype=np.int64)

        shortfall = implementation_shortfall(
            side=order.side, quantity=order.quantity, arrival_price=arrival, end_price=end_mid,
            fill_prices=prices, fill_quantities=qtys,
        )
        eff = effective_spread_bps(order.side, prices, self._book.mid_at(times)) if fills else np.array([])
        marks = markouts_bps(self._book, order.side, times, prices, self._horizons)

        return OrderScore(
            order_id=order.order_id,
            symbol=order.symbol,
            side=int(order.side),
            quantity=order.quantity,
            filled_quantity=shortfall.filled_quantity,
            fill_rate=shortfall.filled_quantity / order.quantity,
            n_fills=len(fills),
            arrival_price=arrival,
            end_mid=end_mid,
            execution_bps=shortfall.execution_bps,
            opportunity_bps=shortfall.opportunity_bps,
            total_bps=shortfall.total_bps,
            effective_spread_bps=_weighted_mean_or_none(eff, qtys),
            markout_bps={horizon_label(h): _weighted_mean_or_none(marks[h], qtys) for h in self._horizons},
            broker=order.broker,
            venue=order.venue,
            algo=order.algo,
            dataset_hash=self._dataset_hash,
            provenance_notes=self._notes,
        )

    # ------------------------------------------------------------------ helpers

    def _known_mid(self, t: int, what: str) -> float:
        mid = float(self._book.mid_at(t))
        if not np.isfinite(mid):
            raise ValueError(f"no quote had been received by {what} time {t}")
        return mid

    @staticmethod
    def _validate(order: ParentOrder, fills: Sequence[Fill]) -> None:
        stray = {f.order_id for f in fills} - {order.order_id}
        if stray:
            raise ValueError(f"fills with order_id {sorted(stray)} do not belong to {order.order_id}")
        if any(not (order.arrival_time <= f.time <= order.end_time) for f in fills):
            raise ValueError("a fill lies outside the order's [arrival, end] window")


def _weighted_mean_or_none(values: np.ndarray, weights: np.ndarray) -> float | None:
    """Quantity-weighted mean; ``None`` if there are no values or any value is missing."""
    if values.size == 0 or not np.all(np.isfinite(values)):
        return None
    return float(np.average(values, weights=weights))
