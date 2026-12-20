"""Simulated execution of a parent order with a TWAP schedule.

Policy
------
The order window ``[arrival, end)`` is split into slices of ``slice_seconds``.
At the start of slice ``k`` of ``n`` the simulator:

1. sets the cumulative target to ``round(Q * (k + 1) / n)`` (the last slice
   targets ``Q``), so any shortfall from earlier slices is caught up;
2. reads the touch **as of that moment** through
   :class:`~crossfeed.core.point_in_time.PointInTimeQuotes` (no look-ahead);
3. skips the slice if the touch is through the order's limit price;
4. otherwise takes ``min(needed, displayed size)`` at the touch.

Assumptions (all optimistic; results are a method demo, not a cost forecast)
----------------------------------------------------------------------------
* No latency: the order hits the quote it saw, at the time it saw it.
* No market impact: our fills do not move the tape, which is replayed as is.
* The full displayed size is available to us, and only the top level is used.
* Only aggressive fills. Passive fills and queue position come with Order Watch
  (milestone 6), once a queue-position rule is chosen.

Child orders and venues
-----------------------
Each slice can be split into ``children_per_slice`` child orders, evenly spaced
inside the slice. Child ``j`` of slice ``k`` has a cumulative target of
``round(Q * (k + (j + 1) / c) / n)``, so with one child per slice the schedule
is exactly the milestone-1 one. Each child's fill is tagged with a venue: the
caller passes one venue per child (scenario days draw them at random), or every
fill goes to the order's default venue.

Design choice: the simulator is a class around a book so that later policies
(POV, passive-first, the Drydock "speed up" variant) can share the same
interface: ``simulate(order) -> list[Fill]``.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from crossfeed.core.orders import Fill, Liquidity, ParentOrder
from crossfeed.core.point_in_time import PointInTimeQuotes
from crossfeed.core.timeutils import NS_PER_SECOND


class TwapConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    slice_seconds: float = Field(default=60.0, gt=0)
    children_per_slice: int = Field(default=1, ge=1)


class TwapFillSimulator:
    """Works a parent order evenly over its window, crossing the spread each slice."""

    def __init__(self, book: PointInTimeQuotes, config: TwapConfig | None = None) -> None:
        self._book = book
        self._config = config or TwapConfig()

    def slice_times(self, order: ParentOrder) -> np.ndarray:
        """Decision times: the start of each slice inside ``[arrival, end)``."""
        step = int(self._config.slice_seconds * NS_PER_SECOND)
        n = math.ceil((order.end_time - order.arrival_time) / step)
        return order.arrival_time + step * np.arange(n, dtype=np.int64)

    def child_times(self, order: ParentOrder) -> np.ndarray:
        """Decision time of every child order, in schedule order, all inside ``[arrival, end)``."""
        c = self._config.children_per_slice
        offsets = int(self._config.slice_seconds * NS_PER_SECOND) // c * np.arange(c, dtype=np.int64)
        times = (self.slice_times(order)[:, None] + offsets[None, :]).ravel()
        return times[times < order.end_time]

    def simulate(self, order: ParentOrder, venues: Sequence[str] | None = None) -> list[Fill]:
        times = self.child_times(order)
        m = times.size
        if venues is not None and len(venues) != m:
            raise ValueError(f"need one venue per child order ({m}), got {len(venues)}")
        prices, sizes = self._book.touch_at(times, order.side)   # one vectorised as-of lookup
        s = int(order.side)
        c = self._config.children_per_slice
        n_slices = self.slice_times(order).size

        fills: list[Fill] = []
        filled = 0
        for i in range(m):
            k, j = divmod(i, c)
            last = i == m - 1
            target = order.quantity if last else round(order.quantity * (k + (j + 1) / c) / n_slices)
            needed = target - filled
            price, displayed = float(prices[i]), float(sizes[i])
            if needed <= 0 or not np.isfinite(price) or displayed <= 0:
                continue
            if order.limit_price is not None and s * (order.limit_price - price) < 0:
                continue   # touch is through the limit: buy above it, or sell below it
            qty = int(min(needed, displayed))
            fills.append(
                Fill(order_id=order.order_id, time=int(times[i]), price=price, quantity=qty,
                     liquidity=Liquidity.AGGRESSIVE, venue=order.venue if venues is None else venues[i])
            )
            filled += qty
        return fills
