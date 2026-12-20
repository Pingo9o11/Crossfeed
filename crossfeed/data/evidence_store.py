"""Evidence store: Parquet files partitioned by date and symbol, queried read-only through DuckDB.

Layout
------
::

    <root>/<dataset_id>/<table>/date=YYYY-MM-DD/symbol=<SYMBOL>/part-0.parquet
    <root>/<dataset_id>/_dataset.json        # DatasetInfo: hash, row counts, provenance

Tables: ``quotes``, ``trades``, ``orders``, ``fills``, ``events``. Fills carry no
symbol column, so they are filed under their order's symbol. Files keep every
column, including ``symbol``; the partition folders exist for pruning, so a
one-symbol query opens only that symbol's files.

Design choices
--------------
* **One dataset per folder.** Every scenario day uses the same calendar date, so
  the dataset id (for example ``day-0007``) is the top-level key, not the date.
* **Parameterized queries only.** Values (times, ids) go in as ``?`` parameters.
  The only text built into SQL is fixed column lists and orderings from this
  module, and the file glob is passed as a parameter too. Symbols and dataset
  ids must match :data:`SAFE_NAME`, because they become folder names.
* **Read-only readers.** :class:`StoreReader` only runs ``SELECT`` on Parquet
  files through an in-memory DuckDB connection. Writing happens once, in
  :meth:`EvidenceStore.write_day`, which refuses to replace a dataset unless
  asked. It writes to a temporary folder and renames it, so a crash never
  leaves a half-written dataset.
* **Hash over stored bytes.** ``parquet_sha256`` covers every file's relative
  path and bytes. That is stronger than hashing DataFrames (the open item from
  milestone 1), and :meth:`StoreReader.verify` detects any later change. The
  bytes depend on the pyarrow version, which ``DatasetInfo`` records.
* **No look-ahead in lookups.** Quote and trade windows and event lookups are
  keyed on ``receive_time`` (CLAUDE.md rule 4).
* **The answer key never goes here.** Agents read this store through tools;
  ground truth lives elsewhere and only the evals read it.
"""

from __future__ import annotations

import hashlib
import re
import shutil
from datetime import date
from enum import StrEnum
from pathlib import Path

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from pandas.api import types as ptypes
from pydantic import BaseModel, ConfigDict

from crossfeed.core.tape import SCHEMAS, SchemaError, Table

SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
INFO_FILE = "_dataset.json"
_MAX_NS = 2**63 - 1


class StoreTable(StrEnum):
    QUOTES = "quotes"
    TRADES = "trades"
    ORDERS = "orders"
    FILLS = "fills"
    EVENTS = "events"


_INT, _FLOAT, _STR, _BOOL = "int", "float", "str", "bool"

#: Required columns per table. Extra columns (for example an order's ``profile``) are kept as they are.
STORE_SCHEMAS: dict[StoreTable, dict[str, str]] = {
    StoreTable.QUOTES: SCHEMAS[Table.QUOTES],
    StoreTable.TRADES: SCHEMAS[Table.TRADES],
    StoreTable.ORDERS: {
        "order_id": _STR, "symbol": _STR, "side": _INT, "quantity": _INT, "arrival_time": _INT,
        "end_time": _INT, "limit_price": _FLOAT, "broker": _STR, "venue": _STR, "algo": _STR, "simulated": _BOOL,
    },
    StoreTable.FILLS: {
        "order_id": _STR, "time": _INT, "price": _FLOAT, "quantity": _INT, "liquidity": _STR, "venue": _STR,
        "simulated": _BOOL,
    },
    StoreTable.EVENTS: {
        "event_id": _STR, "symbol": _STR, "kind": _STR, "text": _STR, "event_time": _INT,
        "publish_time": _INT, "receive_time": _INT, "synthetic": _BOOL,
    },
}

#: Canonical row order, used when writing and reading, so a round trip returns identical frames.
_ORDER_BY: dict[StoreTable, list[str]] = {
    StoreTable.QUOTES: ["symbol", "seq"],
    StoreTable.TRADES: ["symbol", "seq"],
    StoreTable.ORDERS: ["order_id"],
    StoreTable.FILLS: ["order_id", "time"],
    StoreTable.EVENTS: ["event_time", "event_id"],
}

_KIND_CHECKS = {
    _INT: ptypes.is_integer_dtype,
    _FLOAT: ptypes.is_float_dtype,
    _STR: lambda d: ptypes.is_string_dtype(d) or ptypes.is_object_dtype(d),
    _BOOL: ptypes.is_bool_dtype,
}


class DatasetInfo(BaseModel):
    """What was stored, and the hash that proves it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_id: str
    session_date: date
    parquet_sha256: str
    content_hash: str | None = None
    row_counts: dict[str, int]
    n_files: int
    quality_issues: int | None = None
    pyarrow_version: str
    provenance_notes: list[str]


def check_name(name: str, what: str = "name") -> str:
    """Return ``name`` if it is safe to use as a folder name, else raise ``ValueError``."""
    if not isinstance(name, str) or not SAFE_NAME.fullmatch(name) or ".." in name:
        raise ValueError(f"unsafe {what}: {name!r}")
    return name


def _validate(df: pd.DataFrame, table: StoreTable) -> None:
    schema = STORE_SCHEMAS[table]
    missing = [c for c in schema if c not in df.columns]
    if missing:
        raise SchemaError(f"{table}: missing columns {missing}")
    wrong = [f"{c} ({df[c].dtype}, expected {k})" for c, k in schema.items() if not _KIND_CHECKS[k](df[c].dtype)]
    if wrong:
        raise SchemaError(f"{table}: wrong dtypes {wrong}")


def _hash_files(base: Path) -> tuple[str, int]:
    files = sorted(p for p in base.rglob("*.parquet"))
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.relative_to(base).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).hexdigest().encode() + b"\n")
    return digest.hexdigest(), len(files)


class EvidenceStore:
    """A folder of datasets. Use :meth:`write_day` once per dataset, then :meth:`open` to read."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def datasets(self) -> list[str]:
        if not self.root.exists():
            return []
        return sorted(p.name for p in self.root.iterdir() if (p / INFO_FILE).exists())

    def write_day(
        self,
        dataset_id: str,
        session_date: date,
        *,
        quotes: pd.DataFrame,
        trades: pd.DataFrame,
        orders: pd.DataFrame,
        fills: pd.DataFrame,
        events: pd.DataFrame,
        provenance_notes: list[str],
        content_hash: str | None = None,
        quality_issues: int | None = None,
        overwrite: bool = False,
    ) -> DatasetInfo:
        check_name(dataset_id, "dataset id")
        frames = {StoreTable.QUOTES: quotes, StoreTable.TRADES: trades, StoreTable.ORDERS: orders,
                  StoreTable.FILLS: fills, StoreTable.EVENTS: events}
        for table, df in frames.items():
            _validate(df, table)

        order_symbol = dict(zip(orders["order_id"], orders["symbol"]))
        ghosts = sorted(set(fills["order_id"]) - set(order_symbol))
        if ghosts:
            raise ValueError(f"fills reference unknown orders: {ghosts}")
        symbols_of = {t: frames[t]["symbol"] for t in frames if t is not StoreTable.FILLS}
        symbols_of[StoreTable.FILLS] = fills["order_id"].map(order_symbol)
        for t, sym in symbols_of.items():
            for s in sym.unique():
                check_name(str(s), f"symbol in {t}")

        final = self.root / dataset_id
        if final.exists() and not overwrite:
            raise FileExistsError(f"dataset {dataset_id} already exists in {self.root}; pass overwrite=True")
        staging = self.root / f".staging-{dataset_id}"
        if staging.exists():
            shutil.rmtree(staging)

        day = session_date.isoformat()
        for table, df in frames.items():
            tagged = df.assign(_partition=symbols_of[table].to_numpy())
            tagged = tagged.sort_values(_ORDER_BY[table], kind="stable", ignore_index=True)
            for sym, part in tagged.groupby("_partition", sort=True):
                folder = staging / table.value / f"date={day}" / f"symbol={sym}"
                folder.mkdir(parents=True, exist_ok=True)
                part = part.drop(columns="_partition").reset_index(drop=True)
                pq.write_table(pa.Table.from_pandas(part, preserve_index=False), folder / "part-0.parquet",
                               compression="zstd")

        sha, n_files = _hash_files(staging)
        info = DatasetInfo(
            dataset_id=dataset_id, session_date=session_date, parquet_sha256=sha, content_hash=content_hash,
            row_counts={t.value: len(frames[t]) for t in frames}, n_files=n_files, quality_issues=quality_issues,
            pyarrow_version=pa.__version__, provenance_notes=list(provenance_notes),
        )
        (staging / INFO_FILE).write_text(info.model_dump_json(indent=2) + "\n")
        if final.exists():
            shutil.rmtree(final)
        staging.rename(final)
        return info

    def open(self, dataset_id: str) -> StoreReader:
        base = self.root / check_name(dataset_id, "dataset id")
        if not (base / INFO_FILE).exists():
            raise FileNotFoundError(f"no dataset {dataset_id} in {self.root}")
        return StoreReader(base)


class StoreReader:
    """Read-only, parameterized access to one dataset. Use as a context manager."""

    def __init__(self, base: Path) -> None:
        self._base = base
        self.info = DatasetInfo.model_validate_json((base / INFO_FILE).read_text())
        self._con = duckdb.connect()

    def __enter__(self) -> StoreReader:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._con.close()

    # ------------------------------------------------------------------ lookups

    def symbols(self) -> list[str]:
        folder = self._base / StoreTable.QUOTES.value / f"date={self.info.session_date.isoformat()}"
        return sorted(p.name.removeprefix("symbol=") for p in folder.glob("symbol=*"))

    def quotes(self, symbol: str, start_ns: int | None = None, end_ns: int | None = None) -> pd.DataFrame:
        """Quotes of one symbol received in ``[start_ns, end_ns]`` (inclusive, by receive time)."""
        return self._window(StoreTable.QUOTES, symbol, start_ns, end_ns)

    def trades(self, symbol: str, start_ns: int | None = None, end_ns: int | None = None) -> pd.DataFrame:
        """Trades of one symbol received in ``[start_ns, end_ns]`` (inclusive, by receive time)."""
        return self._window(StoreTable.TRADES, symbol, start_ns, end_ns)

    def orders(self, order_id: str | None = None) -> pd.DataFrame:
        if order_id is None:
            return self._select(StoreTable.ORDERS)
        return self._select(StoreTable.ORDERS, "WHERE order_id = ?", [order_id])

    def fills(self, order_id: str) -> pd.DataFrame:
        return self._select(StoreTable.FILLS, "WHERE order_id = ?", [order_id])

    def events(self, as_of_ns: int, symbol: str | None = None) -> pd.DataFrame:
        """Events received at or before ``as_of_ns``: only what was known then."""
        return self._select(StoreTable.EVENTS, "WHERE receive_time <= ?", [int(as_of_ns)],
                            symbol=check_name(symbol, "symbol") if symbol is not None else "*")

    def read_table(self, table: StoreTable) -> pd.DataFrame:
        """A whole table in canonical order (for round-trip checks and bulk scoring)."""
        return self._select(StoreTable(table))

    def verify(self) -> bool:
        """True if the stored files still hash to the recorded ``parquet_sha256``."""
        return _hash_files(self._base)[0] == self.info.parquet_sha256

    # ------------------------------------------------------------------ internals

    def _window(self, table: StoreTable, symbol: str, start_ns: int | None, end_ns: int | None) -> pd.DataFrame:
        lo = 0 if start_ns is None else int(start_ns)
        hi = _MAX_NS if end_ns is None else int(end_ns)
        return self._select(table, "WHERE receive_time BETWEEN ? AND ?", [lo, hi], symbol=check_name(symbol, "symbol"))

    def _select(self, table: StoreTable, where: str = "", params: list | None = None, symbol: str = "*") -> pd.DataFrame:
        folder = self._base / table.value / f"date={self.info.session_date.isoformat()}"
        pattern = folder / f"symbol={symbol}" / "*.parquet"
        if not list(folder.glob(f"symbol={symbol}/*.parquet")):
            return pd.DataFrame(columns=list(STORE_SCHEMAS[table]))
        order = ", ".join(_ORDER_BY[table])
        sql = f"SELECT * FROM read_parquet(?, hive_partitioning = false) {where} ORDER BY {order}"
        return self._con.execute(sql, [str(pattern), *(params or [])]).df()


__all__ = ["DatasetInfo", "EvidenceStore", "STORE_SCHEMAS", "StoreReader", "StoreTable", "check_name"]

