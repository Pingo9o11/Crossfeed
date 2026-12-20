"""Point-in-time ("as-of") access to quotes.

This class is the only way simulation and metric code read quotes. Funnelling
every lookup through one small, well-tested class enforces the no-look-ahead
rule (CLAUDE.md rule 4) in one place, not in every caller.

Semantics
---------
``quote_at(t)`` returns the last quote whose ``receive_time <= t``: what the desk
could actually have known at ``t``. A quote received 1 ns later is invisible.
Before the first quote, results are NaN.

Design choices and trade-offs
-----------------------------
* **Keyed on receive time, not event time.** Receive time is the honest choice
  for decisions (what we knew). For ex-post measurement such as markouts it
  is slightly conservative, because the market had already moved by
  ``event_time``. With microsecond latencies the difference is negligible for
  the horizons used (1 s and longer), and one rule everywhere is safer than two.
* **Binary search on numpy arrays** (``np.searchsorted``) instead of
  ``pd.merge_asof``: O(log n) per query, vectorised, no DataFrame copies, and
  works for a scalar or an array of query times.
* **Requires sorted, clean input.** The constructor rejects non-monotonic
  receive times instead of silently sorting, because unsorted input means the
  quality checks were skipped.
"""

from __future__ import annotations

import numpy as np
import numpy.typing as npt
import pandas as pd

from crossfeed.core.orders import Side
from crossfeed.core.tape import Table, validate_table

TimeLike = int | np.integer | npt.NDArray[np.int64]


class PointInTimeQuotes:
    """Read-only, as-of view of a clean quote table, keyed on ``receive_time``."""

    def __init__(self, quotes: pd.DataFrame) -> None:
        validate_table(quotes, Table.QUOTES)
        if quotes.empty:
            raise ValueError("quote table is empty")
        receive = quotes["receive_time"].to_numpy(dtype=np.int64)
        if np.any(np.diff(receive) < 0):
            raise ValueError("receive_time must be non-decreasing; run the quality checks first")
        self._receive = receive
        self._bid = quotes["bid_px"].to_numpy(dtype=np.float64)
        self._ask = quotes["ask_px"].to_numpy(dtype=np.float64)
        self._bid_sz = quotes["bid_sz"].to_numpy(dtype=np.float64)
        self._ask_sz = quotes["ask_sz"].to_numpy(dtype=np.float64)

    @property
    def first_time(self) -> int:
        """Receive time of the first quote."""
        return int(self._receive[0])

    @property
    def last_time(self) -> int:
        """Receive time of the last quote. Nothing is known after this."""
        return int(self._receive[-1])

    def index_at(self, t: TimeLike) -> npt.NDArray[np.int64]:
        """Position of the last quote received at or before each ``t``, or -1 if none."""
        return np.searchsorted(self._receive, np.asarray(t, dtype=np.int64), side="right") - 1

    def mid_at(self, t: TimeLike) -> npt.NDArray[np.float64] | float:
        """Mid price as of ``t``. NaN where no quote had been received yet."""
        return self._pick((self._bid + self._ask) / 2.0, t)

    def touch_at(self, t: TimeLike, side: Side) -> tuple[np.ndarray | float, np.ndarray | float]:
        """Price and displayed size an aggressive order on ``side`` would take as of ``t``.

        A buy lifts the ask; a sell hits the bid.
        """
        if side is Side.BUY:
            return self._pick(self._ask, t), self._pick(self._ask_sz, t)
        return self._pick(self._bid, t), self._pick(self._bid_sz, t)

    def _pick(self, values: npt.NDArray[np.float64], t: TimeLike) -> npt.NDArray[np.float64] | float:
        idx = self.index_at(t)
        out = np.where(idx >= 0, values[np.clip(idx, 0, None)], np.nan)
        return float(out) if out.ndim == 0 else out
