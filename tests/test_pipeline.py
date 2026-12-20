"""Tests for crossfeed.pipeline: a scenario day through the quality checks into the evidence store."""

from __future__ import annotations

import pandas as pd
import pytest

from crossfeed.data.evidence_store import EvidenceStore, StoreTable
from crossfeed.data.store_benchmarks import BENCHMARK_QUERIES, run_benchmarks, save_benchmarks
from crossfeed.pipeline import store_scenario_day


@pytest.fixture(scope="module")
def stored(tmp_path_factory):
    root = tmp_path_factory.mktemp("store")
    return root, store_scenario_day(seed=7, store_root=root, answer_key_root=root / "keys")


def test_scenario_day_round_trips_through_duckdb(stored):
    root, run = stored
    day = run.day
    with EvidenceStore(root).open(run.info.dataset_id) as reader:
        quotes = pd.concat([day.tapes[s].quotes for s in sorted(day.tapes)], ignore_index=True)
        pd.testing.assert_frame_equal(reader.read_table(StoreTable.QUOTES), quotes, check_dtype=False)
        trades = pd.concat([day.tapes[s].trades for s in sorted(day.tapes)], ignore_index=True)
        pd.testing.assert_frame_equal(reader.read_table(StoreTable.TRADES), trades, check_dtype=False)
        orders = day.orders_frame().sort_values("order_id", ignore_index=True)
        pd.testing.assert_frame_equal(reader.read_table(StoreTable.ORDERS), orders, check_dtype=False)
        fills = day.fills_frame().sort_values(["order_id", "time"], ignore_index=True)
        pd.testing.assert_frame_equal(reader.read_table(StoreTable.FILLS), fills, check_dtype=False)
        pd.testing.assert_frame_equal(reader.read_table(StoreTable.EVENTS), day.events_frame(), check_dtype=False)
        assert reader.verify()


def test_answer_key_is_kept_out_of_the_evidence_store(stored):
    root, run = stored
    assert not list((root / run.info.dataset_id).rglob("manifest.json"))
    assert (run.answer_key_dir / "manifest.json").exists()


def test_store_reproduces_from_seed(stored, tmp_path):
    _, run = stored
    again = store_scenario_day(seed=7, store_root=tmp_path, answer_key_root=tmp_path / "keys")
    assert again.info.parquet_sha256 == run.info.parquet_sha256
    assert again.info.content_hash == run.day.manifest.dataset_hash


def test_benchmarks_run_and_save(stored, tmp_path):
    root, run = stored
    with EvidenceStore(root).open(run.info.dataset_id) as reader:
        results = run_benchmarks(reader, repeats=2)
    assert list(results["query"]) == list(BENCHMARK_QUERIES)
    assert (results["rows"] > 0).all() and (results["median_ms"] > 0).all()
    path = save_benchmarks(results, reader.info, tmp_path)
    saved = pd.read_csv(path)
    assert {"query", "rows", "median_ms", "duckdb_version", "parquet_sha256"} <= set(saved.columns)
