"""Timestamp conventions.

Design choice
-------------
All timestamps are ``int64`` nanoseconds since the Unix epoch, in UTC.

* Exact: no floating-point rounding, and equality comparisons are safe. That
  matters for as-of joins, where "at or before" must be exact.
* Native to the feeds Crossfeed targets (Nasdaq ITCH and Databento DBN both
  carry integer nanoseconds).
* Fast and portable through numpy, pandas, Parquet and DuckDB, with no timezone
  or resolution surprises across pandas versions.

Trade-off: raw integers are hard to read, so use :func:`to_eastern` for display.
Convert only at the edges (CLI output, screens), never inside metric code.
"""

from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pandas as pd

NS_PER_SECOND: int = 1_000_000_000
NS_PER_MS: int = 1_000_000
NS_PER_US: int = 1_000

US_EASTERN = ZoneInfo("America/New_York")
REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
#: Length of a regular US equity session. Used to scale daily volatility.
REGULAR_SESSION_SECONDS: int = 23_400


def eastern_to_ns(day: date, clock: time) -> int:
    """Convert a US/Eastern wall-clock time on ``day`` to epoch nanoseconds (UTC).

    Daylight-saving time is handled by ``zoneinfo``.
    """
    local = datetime.combine(day, clock, tzinfo=US_EASTERN)
    return int(pd.Timestamp(local).value)


def session_bounds_ns(
    day: date, open_time: time = REGULAR_OPEN, close_time: time = REGULAR_CLOSE
) -> tuple[int, int]:
    """Return ``(open_ns, close_ns)`` for a session. The interval is half-open: [open, close)."""
    open_ns, close_ns = eastern_to_ns(day, open_time), eastern_to_ns(day, close_time)
    if close_ns <= open_ns:
        raise ValueError(f"session close {close_time} must be after open {open_time}")
    return open_ns, close_ns


def to_eastern(ns: int) -> pd.Timestamp:
    """Epoch nanoseconds to a US/Eastern timestamp, for display only."""
    return pd.Timestamp(int(ns), unit="ns", tz="UTC").tz_convert(US_EASTERN)
