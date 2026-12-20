"""Tests for crossfeed.data: ingestion quality checks.

The checks are tested in both directions:
* recall: every planted defect is caught at the exact record that carries it;
* precision: a clean tape produces no issues, and a corrupted tape produces no
  issues beyond the planted ones.
"""

from __future__ import annotations

import pytest

from crossfeed.core.data_defects import DEFECT_TABLES, Defect
from crossfeed.core.tape import Table, Tape
from crossfeed.data.quality_checks import CheckSuite
from crossfeed.simulation.defect_injection import DefectInjector, DefectSpec

ALL_SPECS = [DefectSpec(defect, table) for defect, tables in DEFECT_TABLES.items() for table in sorted(tables)]


def test_clean_synthetic_tape_has_no_issues(tape: Tape):
    report = CheckSuite().run(tape)
    assert report.issues.empty, report.issues.head()


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: f"{s.table}-{s.defect}")
def test_each_defect_is_caught_at_its_record(tape: Tape, spec: DefectSpec):
    injected = DefectInjector(seed=5).inject(tape, plan=[spec])
    report = CheckSuite().run(injected.tape)
    expected = {(d.table, d.defect, d.seq) for d in injected.injected}
    assert report.issue_keys() == expected


def test_full_plan_caught_with_no_false_alarms(tape: Tape):
    injected = DefectInjector(seed=9).inject(tape)
    report = CheckSuite().run(injected.tape)
    expected = {(d.table, d.defect, d.seq) for d in injected.injected}
    assert report.issue_keys() == expected


def test_rechecking_clean_tape_finds_only_kept_issues(tape: Tape):
    # Bad records are gone, so a second pass must not find any of them again.
    # Gaps are kept issues: the data really is missing, so they are reported again.
    injected = DefectInjector(seed=9).inject(tape)
    first = CheckSuite().run(injected.tape)
    second = CheckSuite().run(first.clean_tape)
    kept_first = first.issues[~first.issues["dropped"]]
    assert not second.issues["dropped"].any()
    assert second.issue_keys() == {(t, d, s) for t, d, s in kept_first[["table", "defect", "seq"]].itertuples(index=False)}


def test_data_gap_is_reported_but_record_kept(tape: Tape):
    injected = DefectInjector(seed=5).inject(tape, plan=[DefectSpec(Defect.DATA_GAP, Table.QUOTES)])
    report = CheckSuite().run(injected.tape)
    (gap_seq,) = [d.seq for d in injected.injected]
    assert gap_seq in set(report.clean_tape.quotes["seq"])
    assert not report.issues["dropped"].any()


def test_clean_tape_drops_exactly_the_dropped_issues(tape: Tape):
    injected = DefectInjector(seed=9).inject(tape)
    report = CheckSuite().run(injected.tape)
    dropped = report.issues[report.issues["dropped"]]
    for table in Table:
        n_before = len(injected.tape.table(table))
        n_after = len(report.clean_tape.table(table))
        assert n_before - n_after == int((dropped["table"] == table.value).sum())


def test_summary_counts_by_table_and_defect(tape: Tape):
    injected = DefectInjector(seed=9).inject(tape)
    summary = CheckSuite().run(injected.tape).summary()
    assert set(summary.columns) == {"table", "defect", "count"}
    assert summary["count"].sum() == len(injected.injected)


# ----------------------------------------------------------------- evidence store

from datetime import date  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from crossfeed.core.tape import SchemaError  # noqa: E402
from crossfeed.data.evidence_store import EvidenceStore, StoreTable  # noqa: E402

DAY = date(2025, 3, 3)


def _store_frames() -> dict[str, pd.DataFrame]:
    def quotes(sym, base):
        n = 5
        return pd.DataFrame({
            "seq": np.arange(1, n + 1, dtype=np.int64), "symbol": [sym] * n,
            "event_time": base + np.arange(n, dtype=np.int64) * 10, "publish_time": base + np.arange(n, dtype=np.int64) * 10 + 1,
            "receive_time": base + np.arange(n, dtype=np.int64) * 10 + 2,
            "bid_px": 100.0 + np.arange(n), "ask_px": 100.01 + np.arange(n),
            "bid_sz": np.full(n, 100, dtype=np.int64), "ask_sz": np.full(n, 200, dtype=np.int64),
        })

    def trades(sym, base):
        return pd.DataFrame({
            "seq": np.array([1, 2], dtype=np.int64), "symbol": [sym] * 2,
            "event_time": np.array([base + 5, base + 15]), "publish_time": np.array([base + 6, base + 16]),
            "receive_time": np.array([base + 7, base + 17]), "price": [100.01, 101.0],
            "size": np.array([100, 300], dtype=np.int64),
        })

    orders = pd.DataFrame({
        "order_id": ["ORD-A", "ORD-B"], "symbol": ["SYN1", "SYN2"], "side": np.array([1, -1]),
        "quantity": np.array([1000, 500]), "arrival_time": np.array([1000, 2000]), "end_time": np.array([1040, 2040]),
        "limit_price": [np.nan, 99.0], "broker": ["BRK-A", "BRK-B"], "venue": ["VEN-1", "VEN-1"],
        "algo": ["TWAP", "TWAP"], "simulated": [True, True],
    })
    fills = pd.DataFrame({
        "order_id": ["ORD-A", "ORD-A", "ORD-B"], "time": np.array([1010, 1030, 2010]),
        "price": [100.01, 102.01, 100.0], "quantity": np.array([400, 600, 500]),
        "liquidity": ["aggressive"] * 3, "venue": ["VEN-2", "VEN-3", "VEN-1"], "simulated": [True] * 3,
    })
    events = pd.DataFrame({
        "event_id": ["EVT-001", "EVT-002"], "symbol": ["SYN1", "SYN2"], "kind": ["news", "news"],
        "text": ["SYNTHETIC EVENT: a", "SYNTHETIC EVENT: b"], "event_time": np.array([1005, 2005]),
        "publish_time": np.array([1006, 2006]), "receive_time": np.array([1008, 2008]), "synthetic": [True, True],
    })
    return {
        "quotes": pd.concat([quotes("SYN1", 1000), quotes("SYN2", 2000)], ignore_index=True),
        "trades": pd.concat([trades("SYN1", 1000), trades("SYN2", 2000)], ignore_index=True),
        "orders": orders, "fills": fills, "events": events,
    }


def _write(root, dataset_id="ds-1", frames=None, **kw):
    store = EvidenceStore(root)
    info = store.write_day(dataset_id, DAY, **(frames or _store_frames()),
                           provenance_notes=["SIMULATED test data"], **kw)
    return store, info


class TestEvidenceStore:
    def test_every_table_round_trips(self, tmp_path):
        frames = _store_frames()
        store, _ = _write(tmp_path, frames=frames)
        with store.open("ds-1") as reader:
            for name, df in frames.items():
                got = reader.read_table(StoreTable(name))
                pd.testing.assert_frame_equal(got, df, check_dtype=False, check_column_type=False)
                assert list(got.dtypes.map(str).str[:3]) == list(df.dtypes.map(str).str[:3])

    def test_partitioned_by_date_and_symbol(self, tmp_path):
        _write(tmp_path)
        base = tmp_path / "ds-1"
        for table in StoreTable:
            for sym in ("SYN1", "SYN2"):
                assert (base / table.value / "date=2025-03-03" / f"symbol={sym}" / "part-0.parquet").exists()

    def test_quote_window_is_by_receive_time_inclusive(self, tmp_path):
        store, _ = _write(tmp_path)
        with store.open("ds-1") as reader:
            q = reader.quotes("SYN1", start_ns=1012, end_ns=1032)
        assert q["receive_time"].tolist() == [1012, 1022, 1032]
        assert set(q["symbol"]) == {"SYN1"}

    def test_events_respect_as_of_receive_time(self, tmp_path):
        store, _ = _write(tmp_path)
        with store.open("ds-1") as reader:
            assert reader.events(as_of_ns=1007).empty                      # received at 1008: not yet known
            assert reader.events(as_of_ns=1008)["event_id"].tolist() == ["EVT-001"]
            assert reader.events(as_of_ns=9999, symbol="SYN2")["event_id"].tolist() == ["EVT-002"]

    def test_orders_and_fills_lookup(self, tmp_path):
        store, _ = _write(tmp_path)
        with store.open("ds-1") as reader:
            assert reader.orders("ORD-B")["symbol"].tolist() == ["SYN2"]
            assert reader.fills("ORD-A")["quantity"].tolist() == [400, 600]
            assert reader.fills("ORD-NOPE").empty
            assert reader.symbols() == ["SYN1", "SYN2"]

    def test_info_records_rows_and_provenance(self, tmp_path):
        _, info = _write(tmp_path)
        assert info.row_counts == {"quotes": 10, "trades": 4, "orders": 2, "fills": 3, "events": 2}
        assert info.session_date == DAY and "SIMULATED test data" in info.provenance_notes

    def test_hash_is_reproducible_and_content_sensitive(self, tmp_path):
        _, a = _write(tmp_path / "a")
        _, b = _write(tmp_path / "b")
        assert a.parquet_sha256 == b.parquet_sha256
        frames = _store_frames()
        frames["fills"].loc[0, "price"] = 100.02
        _, c = _write(tmp_path / "c", frames=frames)
        assert c.parquet_sha256 != a.parquet_sha256

    def test_verify_detects_a_changed_file(self, tmp_path):
        store, _ = _write(tmp_path)
        with store.open("ds-1") as reader:
            assert reader.verify()
        path = tmp_path / "ds-1" / "fills" / "date=2025-03-03" / "symbol=SYN1" / "part-0.parquet"
        path.write_bytes(path.read_bytes() + b"x")
        with store.open("ds-1") as reader:
            assert not reader.verify()

    def test_refuses_to_overwrite_unless_asked(self, tmp_path):
        _write(tmp_path)
        with pytest.raises(FileExistsError):
            _write(tmp_path)
        _write(tmp_path, overwrite=True)

    def test_fill_for_unknown_order_is_rejected(self, tmp_path):
        frames = _store_frames()
        frames["fills"].loc[0, "order_id"] = "ORD-GHOST"
        with pytest.raises(ValueError, match="ORD-GHOST"):
            _write(tmp_path, frames=frames)

    def test_missing_column_is_rejected(self, tmp_path):
        frames = _store_frames()
        frames["orders"] = frames["orders"].drop(columns=["broker"])
        with pytest.raises(SchemaError):
            _write(tmp_path, frames=frames)

    @pytest.mark.parametrize("bad", ["../escape", "a b", "x'; DROP TABLE quotes; --", ""])
    def test_unsafe_names_are_rejected(self, tmp_path, bad):
        with pytest.raises(ValueError):
            _write(tmp_path, dataset_id=bad)
        store, _ = _write(tmp_path)
        with store.open("ds-1") as reader, pytest.raises(ValueError):
            reader.quotes(bad)

    def test_unknown_dataset(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            EvidenceStore(tmp_path).open("nope")
