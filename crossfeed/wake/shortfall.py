"""Implementation shortfall, split into execution and opportunity cost.

Formula (CLAUDE.md core definitions)::

    IS_bps = 1e4 * s * ( sum_i q_i * (Pa - p_i)  +  Q_unfilled * (Pa - P_end) ) / (Q * Pa)

* ``s``: +1 buy, -1 sell.   ``Pa``: arrival mid.   ``P_end``: mid at order end.
* The first term is **execution cost** (what the filled shares paid against
  arrival). The second is **opportunity cost** (what the unfilled shares lost
  because the price moved while they waited).

Both parts share the denominator ``Q * Pa`` (the *whole* order's arrival
notional), so they add up exactly to the total. Dropping the unfilled term
would make slow, partial fills look cheap, so it is always reported.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
from pydantic import BaseModel, ConfigDict

from crossfeed.core.orders import Side

BPS = 1e4


class ShortfallResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    execution_bps: float
    opportunity_bps: float
    total_bps: float
    filled_quantity: int
    unfilled_quantity: int


def implementation_shortfall(
    *,
    side: Side,
    quantity: int,
    arrival_price: float,
    end_price: float,
    fill_prices: Sequence[float] | np.ndarray,
    fill_quantities: Sequence[int] | np.ndarray,
) -> ShortfallResult:
    """Implementation shortfall of one parent order, in bps of arrival notional.

    Raises ``ValueError`` if fills exceed the order quantity or inputs are not positive.
    """
    p = np.asarray(fill_prices, dtype=np.float64)
    q = np.asarray(fill_quantities, dtype=np.int64)
    if p.shape != q.shape:
        raise ValueError("fill_prices and fill_quantities must have the same length")
    if quantity <= 0 or arrival_price <= 0 or end_price <= 0:
        raise ValueError("quantity, arrival_price and end_price must be positive")
    filled = int(q.sum())
    if filled > quantity:
        raise ValueError(f"fills ({filled}) exceed order quantity ({quantity})")

    s = int(side)
    notional = quantity * arrival_price
    unfilled = quantity - filled
    execution = BPS * s * float(np.sum(q * (arrival_price - p))) / notional
    opportunity = BPS * s * unfilled * (arrival_price - end_price) / notional
    return ShortfallResult(
        execution_bps=execution,
        opportunity_bps=opportunity,
        total_bps=execution + opportunity,
        filled_quantity=filled,
        unfilled_quantity=unfilled,
    )
