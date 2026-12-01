"""Tests for tidemark.data: ingestion quality checks.

The checks are tested in both directions:
* recall: every planted defect is caught at the exact record that carries it;
* precision: a clean tape produces no issues, and a corrupted tape produces no
  issues beyond the planted ones.
"""

from __future__ import annotations

import pytest

from tidemark.core.data_defects import DEFECT_TABLES, Defect
from tidemark.core.tape import Table, Tape
from tidemark.data.quality_checks import CheckSuite
from tidemark.simulation.defect_injection import DefectInjector, DefectSpec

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
