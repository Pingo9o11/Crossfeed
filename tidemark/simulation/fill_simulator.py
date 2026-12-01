"""Simulated execution of a parent order with a TWAP schedule.

Policy
------
The order window ``[arrival, end)`` is split into slices of ``slice_seconds``.
At the start of slice ``k`` of ``n`` the simulator:

1. sets the cumulative target to ``round(Q * (k + 1) / n)`` (the last slice
   targets ``Q``), so any shortfall from earlier slices is caught up;
2. reads the touch **as of that moment** through
   :class:`~tidemark.core.point_in_time.PointInTimeQuotes` (no look-ahead);
3. skips the slice if the touch is through the order's limit price;
4. otherwise takes ``min(needed, displayed size)`` at the touch.

Assumptions (all optimistic; results are a method demo, not a cost forecast)
----------------------------------------------------------------------------
* No latency: the order hits the quote it saw, at the time it saw it.
* No market impact: our fills do not move the tape, which is replayed as is.
* The full displayed size is available to us, and only the top level is used.
* Only aggressive fills. Passive fills and queue position come with Order Watch
  (milestone 6), once a queue-position rule is chosen.

Design choice: the simulator is a class around a book so that later policies
(POV, passive-first, the Drydock "speed up" variant) can share the same
interface: ``simulate(order) -> list[Fill]``.
"""

from __future__ import annotations

import math

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from tidemark.core.orders import Fill, Liquidity, ParentOrder
from tidemark.core.point_in_time import PointInTimeQuotes
from tidemark.core.timeutils import NS_PER_SECOND


class TwapConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    slice_seconds: float = Field(default=60.0, gt=0)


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

    def simulate(self, order: ParentOrder) -> list[Fill]:
        times = self.slice_times(order)
        n = times.size
        prices, sizes = self._book.touch_at(times, order.side)   # one vectorised as-of lookup
        s = int(order.side)

        fills: list[Fill] = []
        filled = 0
        for k in range(n):
            target = order.quantity if k == n - 1 else round(order.quantity * (k + 1) / n)
            needed = target - filled
            price, displayed = float(prices[k]), float(sizes[k])
            if needed <= 0 or not np.isfinite(price) or displayed <= 0:
                continue
            if order.limit_price is not None and s * (order.limit_price - price) < 0:
                continue   # touch is through the limit: buy above it, or sell below it
            qty = int(min(needed, displayed))
            fills.append(
                Fill(order_id=order.order_id, time=int(times[k]), price=price, quantity=qty,
                     liquidity=Liquidity.AGGRESSIVE)
            )
            filled += qty
        return fills
