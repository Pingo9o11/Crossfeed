"""The taxonomy of market-data defects that ingestion checks must catch.

Design choice
-------------
One shared enum is used by both the quality checks (``crossfeed.data``) and the
defect injector (``crossfeed.simulation``). That makes the test contract exact:
an injected ``Defect.CROSSED_QUOTE`` must come back as an issue with the same
``Defect.CROSSED_QUOTE`` label at the same record. Neither package imports the
other, because both depend only on this module.

Applicability (``DEFECT_TABLES``) is also defined once, here. If a new defect is
added without a matching check or injector, the default plan and the test suite
fail loudly.
"""

from __future__ import annotations

from enum import StrEnum
from types import MappingProxyType

from crossfeed.core.tape import Table


class Defect(StrEnum):
    """A kind of bad record. The value doubles as the check's name in reports."""

    # Record-level: decidable from one row alone (plus duplicate detection).
    NON_POSITIVE_PRICE = "non_positive_price"
    NON_POSITIVE_SIZE = "non_positive_size"
    TIMESTAMP_INVERSION = "timestamp_inversion"   # publish < event or receive < publish
    DUPLICATE_RECORD = "duplicate_record"         # repeated feed sequence number
    CROSSED_QUOTE = "crossed_quote"               # bid > ask
    LOCKED_QUOTE = "locked_quote"                 # bid == ask (impossible within one venue's book)
    # Sequence-level: need neighbouring rows in feed order.
    OUT_OF_ORDER = "out_of_order"                 # event time earlier than the previous record
    DATA_GAP = "data_gap"                         # no quote update for too long
    PRICE_SPIKE = "price_spike"                   # isolated jump in mid that immediately reverts


_BOTH = frozenset({Table.QUOTES, Table.TRADES})
_QUOTES = frozenset({Table.QUOTES})

#: Which tables each defect can occur in. Read-only.
DEFECT_TABLES = MappingProxyType(
    {
        Defect.NON_POSITIVE_PRICE: _BOTH,
        Defect.NON_POSITIVE_SIZE: _BOTH,
        Defect.TIMESTAMP_INVERSION: _BOTH,
        Defect.DUPLICATE_RECORD: _BOTH,
        Defect.CROSSED_QUOTE: _QUOTES,
        Defect.LOCKED_QUOTE: _QUOTES,
        Defect.OUT_OF_ORDER: _BOTH,
        # Trades are legitimately sparse in quiet names, so gaps are checked on quotes only.
        Defect.DATA_GAP: _QUOTES,
        Defect.PRICE_SPIKE: _QUOTES,
    }
)
