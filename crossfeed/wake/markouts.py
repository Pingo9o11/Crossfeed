"""Signed markouts: how the mid moved after each fill.

Formula::

    markout_bps(h) = 1e4 * s * (mid[t + h] - fill_price) / fill_price

Positive means the price moved in the desk's favour after the fill (a buy
followed by a rise). Persistently negative short-horizon markouts on passive
fills are the "getting picked off" signal.

A markout whose horizon runs past the last received quote is **not computed**
(NaN), because the mid at ``t + h`` is unknown (CLAUDE.md core definitions).
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import numpy.typing as npt

from crossfeed.core.orders import Side
from crossfeed.core.point_in_time import PointInTimeQuotes
from crossfeed.core.timeutils import NS_PER_SECOND

#: CLAUDE.md horizons, in seconds: 1 s, 5 s, 30 s, 5 min.
DEFAULT_HORIZONS_S: tuple[int, ...] = (1, 5, 30, 300)


def horizon_label(seconds: int) -> str:
    """``300 -> '5min'``, ``30 -> '30s'``."""
    return f"{seconds // 60}min" if seconds >= 60 and seconds % 60 == 0 else f"{seconds}s"


def signed_markout_bps(
    side: Side, fill_price: npt.ArrayLike, future_mid: npt.ArrayLike
) -> npt.NDArray[np.float64]:
    """Per-fill signed markout in bps (vectorised). NaN in ``future_mid`` stays NaN."""
    p = np.asarray(fill_price, dtype=np.float64)
    return 1e4 * int(side) * (np.asarray(future_mid, dtype=np.float64) - p) / p


def markouts_bps(
    book: PointInTimeQuotes,
    side: Side,
    fill_times: npt.ArrayLike,
    fill_prices: npt.ArrayLike,
    horizons_s: Sequence[int] = DEFAULT_HORIZONS_S,
) -> dict[int, npt.NDArray[np.float64]]:
    """Markouts for every fill at every horizon: ``{horizon_s: array over fills}``.

    The future mid is read as of ``t + h`` (receive-time basis). Entries whose
    ``t + h`` is after the last received quote are NaN.
    """
    t = np.asarray(fill_times, dtype=np.int64)
    out: dict[int, npt.NDArray[np.float64]] = {}
    for h in horizons_s:
        target = t + int(h * NS_PER_SECOND)
        future_mid = np.where(target <= book.last_time, book.mid_at(target), np.nan)
        out[h] = signed_markout_bps(side, fill_prices, future_mid)
    return out
