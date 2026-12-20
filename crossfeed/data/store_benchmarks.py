"""Query benchmarks for the evidence store, saved to CSV so performance changes are visible.

Each benchmark is one realistic lookup a tool will make (milestone 3). It runs
once to warm up, then ``repeats`` times, and the median, minimum and maximum
wall times are recorded with the DuckDB and pyarrow versions, the machine, and
the dataset hash, so two CSVs can be compared fairly.

Usage::

    python -m crossfeed.data.store_benchmarks --dataset day-0007 [--root outputs/store] [--out outputs/benchmarks]
"""

from __future__ import annotations

import argparse
import platform
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pyarrow as pa

from crossfeed.core.timeutils import NS_PER_SECOND
from crossfeed.data.evidence_store import DatasetInfo, EvidenceStore, StoreReader, StoreTable

Query = Callable[[StoreReader, dict], pd.DataFrame]

#: Benchmark name -> lookup. ``ctx`` holds a symbol, an order with fills, and its window.
BENCHMARK_QUERIES: dict[str, Query] = {
    "quotes_one_symbol_day": lambda r, c: r.quotes(c["symbol"]),
    "quotes_one_symbol_30min": lambda r, c: r.quotes(c["symbol"], c["start"], c["start"] + 1800 * NS_PER_SECOND),
    "trades_one_symbol_day": lambda r, c: r.trades(c["symbol"]),
    "quotes_all_symbols_day": lambda r, c: r.read_table(StoreTable.QUOTES),
    "orders_all": lambda r, c: r.orders(),
    "fills_one_order": lambda r, c: r.fills(c["order_id"]),
    "events_as_of_close": lambda r, c: r.events(as_of_ns=c["close"]),
}


def _context(reader: StoreReader) -> dict:
    orders = reader.orders()
    fills = reader.read_table(StoreTable.FILLS)
    with_fills = orders[orders["order_id"].isin(set(fills["order_id"]))]
    if with_fills.empty:
        raise ValueError("benchmarks need at least one order with fills")
    order = with_fills.iloc[0]
    return {
        "symbol": str(order["symbol"]),
        "order_id": str(order["order_id"]),
        "start": int(order["arrival_time"]),
        "close": int(orders["end_time"].max()) + 3600 * NS_PER_SECOND,
    }


def run_benchmarks(reader: StoreReader, repeats: int = 5) -> pd.DataFrame:
    """Time every query in :data:`BENCHMARK_QUERIES`. Returns one row per query."""
    ctx = _context(reader)
    rows = []
    for name, query in BENCHMARK_QUERIES.items():
        n_rows = len(query(reader, ctx))   # warm-up, and the row count
        times = []
        for _ in range(repeats):
            t0 = time.perf_counter()
            query(reader, ctx)
            times.append((time.perf_counter() - t0) * 1e3)
        rows.append({"query": name, "rows": n_rows, "median_ms": float(np.median(times)),
                     "min_ms": min(times), "max_ms": max(times), "repeats": repeats})
    return pd.DataFrame(rows)


def save_benchmarks(results: pd.DataFrame, info: DatasetInfo, out_dir: Path | str) -> Path:
    """Write results with their environment to ``<out_dir>/store_bench_<dataset>_<UTC time>.csv``."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    table = results.assign(
        dataset_id=info.dataset_id, parquet_sha256=info.parquet_sha256, n_files=info.n_files,
        duckdb_version=duckdb.__version__, pyarrow_version=pa.__version__, python=platform.python_version(),
        machine=f"{platform.system()} {platform.machine()}", run_at_utc=stamp,
    )
    path = out / f"store_bench_{info.dataset_id}_{stamp}.csv"
    table.to_csv(path, index=False)
    return path


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark evidence-store queries on one dataset.")
    parser.add_argument("--dataset", required=True, help="Dataset id, for example day-0007")
    parser.add_argument("--root", type=Path, default=Path("outputs/store"))
    parser.add_argument("--out", type=Path, default=Path("outputs/benchmarks"))
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args(argv)

    with EvidenceStore(args.root).open(args.dataset) as reader:
        results = run_benchmarks(reader, repeats=args.repeats)
        path = save_benchmarks(results, reader.info, args.out)
    print(results.to_string(index=False, float_format=lambda v: f"{v:.2f}"))
    print(f"\nWrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
