"""Milestone-1 self-test.

Milestone 1 is done when the self-test passes, all injected defects are caught,
and results reproduce from the seed. Each criterion is one named check below.
The run exits non-zero if any check fails, so it can gate CI.

Usage::

    python -m crossfeed.selftest [--seed 7]
"""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Callable
from dataclasses import dataclass

from crossfeed.core.orders import Side
from crossfeed.data.quality_checks import CheckSuite
from crossfeed.pipeline import run_synthetic_order_pipeline
from crossfeed.simulation.defect_injection import DefectInjector
from crossfeed.simulation.synthetic_tape import SyntheticTapeGenerator, TapeConfig
from crossfeed.wake.shortfall import implementation_shortfall


@dataclass(frozen=True)
class Outcome:
    name: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class SelfTestReport:
    outcomes: tuple[Outcome, ...]

    @property
    def passed(self) -> bool:
        return all(o.passed for o in self.outcomes)


def _worked_example() -> Outcome:
    buy = implementation_shortfall(side=Side.BUY, quantity=10_000, arrival_price=100.0, end_price=100.40,
                                   fill_prices=[100.12], fill_quantities=[8_000])
    sell = implementation_shortfall(side=Side.SELL, quantity=10_000, arrival_price=100.0, end_price=99.60,
                                    fill_prices=[99.88], fill_quantities=[8_000])
    want = (-9.6, -8.0, -17.6)
    ok = all(
        all(math.isclose(got, exp, abs_tol=1e-9) for got, exp in zip(
            (r.execution_bps, r.opportunity_bps, r.total_bps), want, strict=True))
        for r in (buy, sell)
    )
    return Outcome("worked_example", ok, f"buy={buy.total_bps:.4f} sell={sell.total_bps:.4f} want=-17.6")


def _clean_tape(config: TapeConfig) -> Outcome:
    report = CheckSuite().run(SyntheticTapeGenerator(config).generate())
    n = len(report.issues)
    return Outcome("clean_tape_has_no_issues", n == 0, f"{n} issues on a clean tape")


def _defects_caught(config: TapeConfig) -> Outcome:
    injected = DefectInjector(seed=config.seed).inject(SyntheticTapeGenerator(config).generate())
    found = CheckSuite().run(injected.tape).issue_keys()
    expected = {(d.table, d.defect, d.seq) for d in injected.injected}
    missed, extra = expected - found, found - expected
    detail = f"{len(expected) - len(missed)}/{len(expected)} caught, {len(extra)} false alarms"
    if missed:
        detail += f"; missed {sorted(missed)}"
    return Outcome("injected_defects_caught", not missed and not extra, detail)


def _order_scored(config: TapeConfig) -> Outcome:
    s = run_synthetic_order_pipeline(config).score
    ok = (
        math.isclose(s.total_bps, s.execution_bps + s.opportunity_bps, abs_tol=1e-9)
        and 0.0 <= s.fill_rate <= 1.0
        and any("SIMULATED" in note for note in s.provenance_notes)
    )
    return Outcome("order_scored", ok, f"{s.order_id}: total {s.total_bps:.2f} bps, fill rate {s.fill_rate:.0%}")


def _reproducible(config: TapeConfig) -> Outcome:
    a, b = run_synthetic_order_pipeline(config), run_synthetic_order_pipeline(config)
    other = run_synthetic_order_pipeline(config.model_copy(update={"seed": config.seed + 1}))
    same = a.score == b.score and a.raw_tape.content_hash() == b.raw_tape.content_hash()
    differs = other.raw_tape.content_hash() != a.raw_tape.content_hash()
    return Outcome("reproducible_from_seed", same and differs,
                   f"same seed identical={same}, other seed differs={differs}, hash {a.score.dataset_hash[:12]}")


def run_selftest(config: TapeConfig | None = None) -> SelfTestReport:
    config = config or TapeConfig()
    steps: list[Callable[[], Outcome]] = [
        _worked_example,
        lambda: _clean_tape(config),
        lambda: _defects_caught(config),
        lambda: _order_scored(config),
        lambda: _reproducible(config),
    ]
    return SelfTestReport(outcomes=tuple(step() for step in steps))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Crossfeed milestone-1 self-test")
    parser.add_argument("--seed", type=int, default=TapeConfig().seed)
    args = parser.parse_args(argv)

    report = run_selftest(TapeConfig(seed=args.seed))
    for o in report.outcomes:
        print(f"[{'PASS' if o.passed else 'FAIL'}] {o.name:<26} {o.detail}")
    print("Milestone 1 self-test:", "PASSED" if report.passed else "FAILED")
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
