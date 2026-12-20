"""Root-cause labels and the gold-answer format (the answer key for evals).

Design (docs/design/milestone-2.md, section 4)
-----------------------------------------------
One :class:`GoldAnswer` per order answers four questions:

* **what**: ``cause``, one of the planted causes or ``none`` for a control order;
* **when**: ``window_start`` / ``window_end``, when the cause acted;
* **where**: ``venue`` (adverse selection) or ``broker`` plus ``group_order_ids``
  (broker difference);
* **how you'd see it**: ``expected_tools``, the tools whose output shows it.

``planted_cost_bps`` is the realised extra cost versus the clean world. It is
kept for analysis (accuracy by effect size) and is not graded.

These types live in ``core`` because the agent's report (milestone 4) and the
graders (milestone 6) use the same labels, and neither may import
``simulation``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CauseLabel(StrEnum):
    NONE = "none"
    ADVERSE_SELECTION_AFTER_EVENT = "adverse_selection_after_event"
    SPREAD_BLOWOUT = "spread_blowout"
    THINNING_DISPLAYED_SIZE = "thinning_displayed_size"
    LIMIT_TOO_TIGHT = "limit_too_tight"
    BROKER_DIFFERENCE = "broker_difference"


PLANTED_CAUSES: tuple[CauseLabel, ...] = tuple(c for c in CauseLabel if c is not CauseLabel.NONE)

#: Tools whose output should show each cause. Placeholder names until milestone 3 fixes the tool list.
EXPECTED_TOOLS: dict[CauseLabel, tuple[str, ...]] = {
    CauseLabel.NONE: (),
    CauseLabel.ADVERSE_SELECTION_AFTER_EVENT: ("event_lookup", "time_bucket_attribution", "markouts_by_venue"),
    CauseLabel.SPREAD_BLOWOUT: ("spread_profile", "time_bucket_attribution", "effective_spread"),
    CauseLabel.THINNING_DISPLAYED_SIZE: ("displayed_size_profile", "schedule_progress", "shortfall"),
    CauseLabel.LIMIT_TOO_TIGHT: ("shortfall", "fill_timeline"),
    CauseLabel.BROKER_DIFFERENCE: ("shortfall_by_broker",),
}

_PLANTED_ONLY = ("window_start_ns", "window_end_ns", "window_start_et", "window_end_et", "planted_cost_bps")


class GoldAnswer(BaseModel):
    """The answer key for one order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    order_id: str = Field(min_length=1)
    cause: CauseLabel
    window_start_ns: int | None = None
    window_end_ns: int | None = None
    window_start_et: str | None = Field(default=None, description="US/Eastern HH:MM:SS, for people.")
    window_end_et: str | None = None
    venue: str | None = None
    broker: str | None = None
    event_id: str | None = None
    group_order_ids: tuple[str, ...] | None = None
    planted_cost_bps: float | None = Field(default=None, description="Realised extra cost vs. the clean world.")
    expected_tools: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _fields_match_cause(self) -> GoldAnswer:
        extras = ("venue", "broker", "event_id", "group_order_ids")
        if self.cause is CauseLabel.NONE:
            filled = [f for f in (*_PLANTED_ONLY, *extras) if getattr(self, f) is not None]
            if filled or self.expected_tools:
                raise ValueError(f"a control order has no planted fields, got {filled or ['expected_tools']}")
            return self
        missing = [f for f in _PLANTED_ONLY if getattr(self, f) is None]
        if missing:
            raise ValueError(f"planted cause {self.cause} needs {missing}")
        if self.window_end_ns <= self.window_start_ns:
            raise ValueError("window_end_ns must be after window_start_ns")
        need = {
            CauseLabel.ADVERSE_SELECTION_AFTER_EVENT: ("venue", "event_id"),
            CauseLabel.BROKER_DIFFERENCE: ("broker", "group_order_ids"),
        }.get(self.cause, ())
        absent = [f for f in need if getattr(self, f) is None]
        if absent:
            raise ValueError(f"{self.cause} needs {absent}")
        return self


class ScenarioManifest(BaseModel):
    """The answer key for one simulated day: a header and one :class:`GoldAnswer` per order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scenario_id: str
    seed: int
    generator_version: str
    dataset_hash: str
    simulated: Literal[True] = True
    planted_cost_bps_bands: dict[CauseLabel, tuple[float, float]] = Field(
        description="Per cause, the band (positive bps of cost) its planted_cost_bps was drawn from."
    )
    orders: tuple[GoldAnswer, ...]

    def by_order(self) -> dict[str, GoldAnswer]:
        return {g.order_id: g for g in self.orders}
