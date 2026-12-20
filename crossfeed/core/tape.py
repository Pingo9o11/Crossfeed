"""The market-data tape: quotes and trades for one symbol and one session.

Design choices
--------------
**DataFrames with a column contract, not row objects.** A day of quotes is
hundreds of thousands of rows, and every check and metric is vectorised. Each
table therefore has an explicit schema (column name and dtype kind) that is
checked when a :class:`Tape` is built. A wrong or missing column fails at the
boundary, not deep inside a metric.

**Three timestamps on every record** (CLAUDE.md rule 4):

* ``event_time``: when it happened at the exchange.
* ``publish_time``: when the source published it.
* ``receive_time``: when Crossfeed received it. Point-in-time logic keys on this.

**Feed sequence number** ``seq``: the record's identity. Quality issues refer to
records by ``seq``, never by DataFrame position, so reports stay meaningful
after rows are filtered.

**Provenance travels with the data.** A tape knows its source, and
:meth:`Tape.provenance_notes` gives the honesty labels every output must carry
(CLAUDE.md rule 6).

Trade-off: ``Tape`` is a frozen dataclass, but pandas DataFrames inside it are
still mutable objects. Code treats them as read-only by convention, and every
transform returns a new ``Tape`` via :meth:`Tape.replace`.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from enum import StrEnum

import pandas as pd
from pandas.api import types as ptypes

from crossfeed.core.hashing import combine_hashes, frame_hash


class Table(StrEnum):
    QUOTES = "quotes"
    TRADES = "trades"


class TapeSource(StrEnum):
    """Where a tape came from. Drives the provenance labels on every output."""

    SYNTHETIC = "synthetic"
    NASDAQ_ITCH = "nasdaq_itch"


class SchemaError(ValueError):
    """A table does not match its column contract."""


_INT, _FLOAT, _STR = "int", "float", "str"

_TIME_COLUMNS = {"event_time": _INT, "publish_time": _INT, "receive_time": _INT}

#: Column contracts, in canonical column order.
SCHEMAS: dict[Table, dict[str, str]] = {
    Table.QUOTES: {
        "seq": _INT,
        "symbol": _STR,
        **_TIME_COLUMNS,
        "bid_px": _FLOAT,
        "ask_px": _FLOAT,
        "bid_sz": _INT,
        "ask_sz": _INT,
    },
    Table.TRADES: {
        "seq": _INT,
        "symbol": _STR,
        **_TIME_COLUMNS,
        "price": _FLOAT,
        "size": _INT,
    },
}

_KIND_CHECKS = {
    _INT: ptypes.is_integer_dtype,
    _FLOAT: ptypes.is_float_dtype,
    _STR: lambda dtype: ptypes.is_string_dtype(dtype) or ptypes.is_object_dtype(dtype),
}

_PROVENANCE_NOTES: dict[TapeSource, tuple[str, ...]] = {
    TapeSource.SYNTHETIC: (
        "Market data is a SYNTHETIC tape generated from a seed, not real market data.",
    ),
    TapeSource.NASDAQ_ITCH: (
        "Tape is Nasdaq-only; its mid is a proxy for the national best bid and offer.",
    ),
}


def validate_table(df: pd.DataFrame, table: Table) -> None:
    """Raise :class:`SchemaError` if ``df`` is missing a column or has a wrong dtype kind.

    Only structure is checked here. Bad *values* (crossed quotes, zero prices and
    so on) are the job of :mod:`crossfeed.data.quality_checks`, which reports them
    instead of raising.
    """
    schema = SCHEMAS[table]
    missing = [c for c in schema if c not in df.columns]
    if missing:
        raise SchemaError(f"{table}: missing columns {missing}")
    wrong = [f"{c} ({df[c].dtype}, expected {kind})" for c, kind in schema.items() if not _KIND_CHECKS[kind](df[c].dtype)]
    if wrong:
        raise SchemaError(f"{table}: wrong dtypes {wrong}")


@dataclass(frozen=True)
class Tape:
    """Quotes and trades for one symbol over one session, with provenance."""

    symbol: str
    source: TapeSource
    quotes: pd.DataFrame
    trades: pd.DataFrame

    def __post_init__(self) -> None:
        validate_table(self.quotes, Table.QUOTES)
        validate_table(self.trades, Table.TRADES)

    def table(self, name: Table | str) -> pd.DataFrame:
        return self.quotes if Table(name) is Table.QUOTES else self.trades

    def replace(self, **tables: pd.DataFrame) -> Tape:
        """Return a new tape with some tables swapped, for example ``replace(quotes=df)``."""
        return dataclasses.replace(self, **tables)

    def content_hash(self) -> str:
        """Identity of this exact dataset: source, symbol and both tables' content."""
        return combine_hashes(self.source, self.symbol, frame_hash(self.quotes), frame_hash(self.trades))

    def provenance_notes(self) -> list[str]:
        return list(_PROVENANCE_NOTES[self.source])
