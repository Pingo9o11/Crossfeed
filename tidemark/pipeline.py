"""End-to-end milestone-1 pipeline: synthetic tape -> quality checks -> simulated order -> score.

This is the only module that wires ``simulation`` into ``data`` and ``wake``.
Keeping the wiring here, not inside the components, means that from milestone
2 a real-data pipeline can swap the tape source without touching checks or
metrics.
"""

from __future__ import annotations

from dataclasses import dataclass

from tidemark.core.orders import Fill, ParentOrder
from tidemark.core.point_in_time import PointInTimeQuotes
from tidemark.core.tape import Tape
from tidemark.data.quality_checks import CheckConfig, CheckSuite, QualityReport
from tidemark.simulation.fill_simulator import TwapConfig, TwapFillSimulator
from tidemark.simulation.synthetic_orders import demo_order
from tidemark.simulation.synthetic_tape import SyntheticTapeGenerator, TapeConfig
from tidemark.wake.scorecard import OrderScore, OrderScorer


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
