"""Effective spread: the spread an execution actually paid (negative) or earned (positive).

Formula::

    effective_spread_bps = 2e4 * s * (mid_at_fill - fill_price) / mid_at_fill

The factor 2 expresses it as a full spread (round trip), so it is directly
comparable with the quoted spread. An aggressive buy at the ask with a 1-cent
spread on a $100 stock gives -1 bp.
"""

from __future__ import annotations

import numpy as np
import numpy.typing as npt

from crossfeed.core.orders import Side


def effective_spread_bps(
    side: Side, fill_price: npt.ArrayLike, mid_at_fill: npt.ArrayLike
) -> npt.NDArray[np.float64]:
    """Per-fill effective spread in bps (vectorised)."""
    p = np.asarray(fill_price, dtype=np.float64)
    m = np.asarray(mid_at_fill, dtype=np.float64)
    return 2e4 * int(side) * (m - p) / m
