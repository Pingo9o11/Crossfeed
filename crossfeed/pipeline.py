"""End-to-end pipelines.

* Milestone 1: synthetic tape -> quality checks -> simulated order -> score.
* Milestone 2: scenario day -> quality checks -> evidence store, plus the answer key on disk.
  ``python -m crossfeed.pipeline store --seeds 7 8 9``

This is the only module that wires ``simulation`` into ``data`` and ``wake``.
Keeping the wiring here, not inside the components, means that from milestone
2 a real-data pipeline can swap the tape source without touching checks or
metrics.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from crossfeed.core.orders import Fill, ParentOrder
from crossfeed.core.point_in_time import PointInTimeQuotes
from crossfeed.core.tape import Tape
from crossfeed.data.evidence_store import DatasetInfo, EvidenceStore
from crossfeed.data.quality_checks import CheckConfig, CheckSuite, QualityReport
from crossfeed.simulation.fill_simulator import TwapConfig, TwapFillSimulator
from crossfeed.simulation.scenarios import ScenarioConfig, ScenarioDay, ScenarioGenerator, write_scenario_day
from crossfeed.simulation.synthetic_orders import demo_order
from crossfeed.simulation.synthetic_tape import SyntheticTapeGenerator, TapeConfig
from crossfeed.wake.scorecard import SIMULATED_ORDERS_NOTE, OrderScore, OrderScorer


@dataclass(frozen=True)
class PipelineRun:
    """Every intermediate artefact of one run, kept so each step can be inspected."""

    raw_tape: Tape
    quality: QualityReport
    order: ParentOrder
    fills: tuple[Fill, ...]
    score: OrderScore


def run_synthetic_order_pipeline(
    tape_config: TapeConfig | None = None,
    check_config: CheckConfig | None = None,
    twap_config: TwapConfig | None = None,
) -> PipelineRun:
    tape_config = tape_config or TapeConfig()
    raw = SyntheticTapeGenerator(tape_config).generate()
    quality = CheckSuite(config=check_config).run(raw)
    clean = quality.clean_tape

    book = PointInTimeQuotes(clean.quotes)
    order = demo_order(book, tape_config)
    fills = TwapFillSimulator(book, twap_config).simulate(order)
    scorer = OrderScorer(book, provenance_notes=clean.provenance_notes(), dataset_hash=clean.content_hash())
    return PipelineRun(raw_tape=raw, quality=quality, order=order, fills=tuple(fills), score=scorer.score(order, fills))


# --------------------------------------------------------------------- milestone 2: scenario day -> store


@dataclass(frozen=True)
class StoredScenario:
    """A scenario day after the quality checks, written to the evidence store, with its answer key on disk."""

    day: ScenarioDay
    info: DatasetInfo
    answer_key_dir: Path


def store_scenario_day(
    seed: int = 7,
    store_root: Path | str = Path("outputs/store"),
    answer_key_root: Path | str = Path("outputs/scenarios"),
    overwrite: bool = False,
) -> StoredScenario:
    """Generate one scenario day, run the ingestion checks, store the clean data, and write the answer key.

    The answer key goes to ``answer_key_root``, never into the evidence store, so
    no tool can read it.
    """
    day = ScenarioGenerator(ScenarioConfig(seed=seed)).generate()
    reports = {sym: CheckSuite().run(day.tapes[sym]) for sym in sorted(day.tapes)}
    clean = [reports[sym].clean_tape for sym in sorted(reports)]
    info = EvidenceStore(store_root).write_day(
        day.manifest.scenario_id,
        day.config.session_date,
        quotes=pd.concat([t.quotes for t in clean], ignore_index=True),
        trades=pd.concat([t.trades for t in clean], ignore_index=True),
        orders=day.orders_frame(),
        fills=day.fills_frame(),
        events=day.events_frame(),
        provenance_notes=[SIMULATED_ORDERS_NOTE, *clean[0].provenance_notes(), "Events are SYNTHETIC."],
        content_hash=day.manifest.dataset_hash,
        quality_issues=int(sum(len(r.issues) for r in reports.values())),
        overwrite=overwrite,
    )
    return StoredScenario(day=day, info=info, answer_key_dir=write_scenario_day(day, answer_key_root))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate SIMULATED scenario days and store them.")
    parser.add_argument("command", choices=["store"])
    parser.add_argument("--seeds", type=int, nargs="+", default=[7])
    parser.add_argument("--root", type=Path, default=Path("outputs/store"))
    parser.add_argument("--keys", type=Path, default=Path("outputs/scenarios"))
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args(argv)

    for seed in args.seeds:
        run = store_scenario_day(seed, args.root, args.keys, overwrite=args.overwrite)
        i = run.info
        print(f"{i.dataset_id}: {i.n_files} files, rows {i.row_counts}, quality issues {i.quality_issues}, "
              f"parquet sha256 {i.parquet_sha256[:12]}  (answer key: {run.answer_key_dir})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
