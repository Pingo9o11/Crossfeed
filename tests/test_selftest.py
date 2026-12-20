"""Milestone-1 completion criteria, run end to end.

Done when: self-test passes, all injected defects are caught, results reproduce
from the seed.
"""

from __future__ import annotations

from datetime import time

from crossfeed.pipeline import run_synthetic_order_pipeline
from crossfeed.selftest import run_selftest
from crossfeed.simulation.synthetic_tape import TapeConfig

FAST = TapeConfig(seed=21, session_open=time(9, 30), session_close=time(11, 0))


def test_selftest_passes():
    report = run_selftest(FAST)
    failed = [o for o in report.outcomes if not o.passed]
    assert report.passed, failed


def test_pipeline_reproduces_from_seed():
    a = run_synthetic_order_pipeline(FAST)
    b = run_synthetic_order_pipeline(FAST)
    assert a.score == b.score
    assert a.score.dataset_hash == b.score.dataset_hash
