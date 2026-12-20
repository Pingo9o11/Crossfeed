"""Synthetic parent orders.

Milestone 1 needs one order. Milestone 3 extends this module with order sets
that carry planted effects (impact, broker differences) for Wake to recover.
"""

from __future__ import annotations

from datetime import time

from crossfeed.core.orders import ParentOrder, Side
from crossfeed.core.point_in_time import PointInTimeQuotes
from crossfeed.core.timeutils import NS_PER_SECOND, eastern_to_ns
from crossfeed.simulation.synthetic_tape import TapeConfig


def demo_order(
    book: PointInTimeQuotes,
    tape_config: TapeConfig,
    order_id: str = "ORD-1",
    side: Side = Side.BUY,
    quantity: int = 20_000,
    start: time = time(9, 45),
    duration_minutes: int = 30,
    limit_offset_bps: float = 10.0,
) -> ParentOrder:
    """A TWAP buy with a limit a few bps through the arrival mid.

    The limit is there on purpose: if the price runs away, part of the order goes
    unfilled, so the score shows both execution and opportunity cost.
    """
    arrival = eastern_to_ns(tape_config.session_date, start)
    end = arrival + duration_minutes * 60 * NS_PER_SECOND
    arrival_mid = book.mid_at(arrival)
    tick = tape_config.tick_size
    raw_limit = arrival_mid * (1 + int(side) * limit_offset_bps * 1e-4)
    limit = round(round(raw_limit / tick) * tick, 4)
    return ParentOrder(
        order_id=order_id,
        symbol=tape_config.symbol,
        side=side,
        quantity=quantity,
        arrival_time=arrival,
        end_time=end,
        limit_price=limit,
    )
