"""Plant known defects in a tape and record exactly where they went.

Purpose
-------
A quality check is only trustworthy if it is shown to catch the problem it is
for, and to stay quiet otherwise. The injector corrupts a clean tape and returns
a ground-truth **manifest** of ``(table, defect, seq)``. The tests then require
the checks' issues to equal that manifest exactly: every planted defect found
(recall) and nothing else flagged (precision).

Design choices
--------------
* **Targets are spread out.** Each table's rows are split into one segment per
  planted defect, and each defect goes near the middle of its segment. Defects
  then never touch each other, so each one has a single, unambiguous expected
  issue. The trade-off is that interacting defects (for example two adjacent
  bad rows) are not tested. That is a known gap.
* **Value defects first, structural ones last.** Value edits (prices, sizes,
  timestamps) happen in place by row position. Duplicates are appended and gap
  rows deleted at the end, so row positions stay valid while editing.
* **Pure function of (tape, plan, seed).** The input tape is never modified, and
  the same seed gives the same corrupted tape and manifest.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd

from crossfeed.core.data_defects import DEFECT_TABLES, Defect
from crossfeed.core.tape import Table, Tape
from crossfeed.core.timeutils import NS_PER_MS, NS_PER_SECOND


@dataclass(frozen=True, order=True)
class DefectSpec:
    """One defect to plant in one table."""

    defect: Defect
    table: Table


@dataclass(frozen=True, order=True)
class InjectedDefect:
    """Ground truth: the record (by feed ``seq``) that now carries ``defect``."""

    table: Table
    defect: Defect
    seq: int


@dataclass(frozen=True)
class InjectionResult:
    tape: Tape
    injected: tuple[InjectedDefect, ...]


class DefectInjector:
    """Corrupts a copy of a tape according to a plan of :class:`DefectSpec`."""

    def __init__(
        self,
        seed: int,
        spike_fraction: float = 0.03,
        gap_seconds: float = 60.0,
        edge_margin_rows: int = 20,
    ) -> None:
        self._seed = seed
        self._spike_fraction = spike_fraction
        self._gap_ns = int(gap_seconds * NS_PER_SECOND)
        self._margin = edge_margin_rows

    @staticmethod
    def default_plan() -> tuple[DefectSpec, ...]:
        """One of every defect in every table it applies to."""
        return tuple(sorted(DefectSpec(d, t) for d, tables in DEFECT_TABLES.items() for t in tables))

    def inject(self, tape: Tape, plan: Sequence[DefectSpec] | None = None) -> InjectionResult:
        plan = tuple(plan) if plan is not None else self.default_plan()
        for spec in plan:
            if spec.table not in DEFECT_TABLES[spec.defect]:
                raise ValueError(f"{spec.defect} does not apply to {spec.table}")

        rng = np.random.default_rng(self._seed)
        tables: dict[str, pd.DataFrame] = {}
        manifest: list[InjectedDefect] = []
        for table in Table:
            specs = [s for s in plan if s.table is table]
            df = tape.table(table)
            if specs:
                df, found = self._inject_table(df, table, specs, rng)
                manifest.extend(found)
            tables[table.value] = df
        return InjectionResult(tape=tape.replace(**tables), injected=tuple(sorted(manifest)))

    # ------------------------------------------------------------------ helpers

    def _pick_targets(self, df: pd.DataFrame, k: int, rng: np.random.Generator) -> np.ndarray:
        """One row position per defect, each near the middle of its own segment."""
        usable = len(df) - 2 * self._margin
        seg = usable // k
        event = df["event_time"].to_numpy()
        mean_spacing = max((event[-1] - event[0]) / max(len(df) - 1, 1), 1.0)
        rows_per_gap = int(self._gap_ns / mean_spacing)
        # Consecutive targets are at least 3/4 of a segment apart, and a gap
        # window must end well before the next target, so require 2x headroom.
        if seg < 2 * rows_per_gap + 20:
            raise ValueError(
                f"table too short to plant {k} isolated defects ({len(df)} rows); use a longer session"
            )
        jitter = rng.integers(-seg // 8, seg // 8 + 1, size=k)
        return self._margin + seg * np.arange(k) + seg // 4 + jitter

    def _inject_table(
        self, df: pd.DataFrame, table: Table, specs: list[DefectSpec], rng: np.random.Generator
    ) -> tuple[pd.DataFrame, list[InjectedDefect]]:
        df = df.copy()
        targets = self._pick_targets(df, len(specs), rng)
        seq = df["seq"].to_numpy()
        event = df["event_time"].to_numpy()
        price_col, size_col = ("bid_px", "ask_sz") if table is Table.QUOTES else ("price", "size")

        manifest: list[InjectedDefect] = []
        duplicate_rows: list[int] = []
        drop = np.zeros(len(df), dtype=bool)

        for spec, i in zip(specs, targets, strict=True):
            i = int(i)
            defect, hit_seq = spec.defect, int(seq[i])
            match defect:
                case Defect.NON_POSITIVE_PRICE:
                    df.loc[i, price_col] = 0.0
                case Defect.NON_POSITIVE_SIZE:
                    df.loc[i, size_col] = 0
                case Defect.TIMESTAMP_INVERSION:
                    df.loc[i, "receive_time"] = event[i] - NS_PER_MS
                case Defect.CROSSED_QUOTE:
                    df.loc[i, "bid_px"] = round(float(df.loc[i, "ask_px"]) + 0.01, 4)
                case Defect.LOCKED_QUOTE:
                    df.loc[i, "ask_px"] = df.loc[i, "bid_px"]
                case Defect.OUT_OF_ORDER:
                    df.loc[i, "event_time"] = event[i - 1] - NS_PER_MS
                case Defect.PRICE_SPIKE:
                    for col in ("bid_px", "ask_px"):
                        df.loc[i, col] = round(float(df.loc[i, col]) * (1 + self._spike_fraction), 4)
                case Defect.DUPLICATE_RECORD:
                    duplicate_rows.append(i)
                case Defect.DATA_GAP:
                    window_end = event[i] + self._gap_ns
                    in_gap = (event > event[i]) & (event <= window_end)
                    drop |= in_gap
                    hit_seq = int(seq[np.argmax(event > window_end)])  # first record after the gap
                case _:  # pragma: no cover - guarded by DEFECT_TABLES
                    raise NotImplementedError(defect)
            manifest.append(InjectedDefect(table=table, defect=defect, seq=hit_seq))

        copies = df.iloc[duplicate_rows]
        out = pd.concat([df.assign(_copy=0), copies.assign(_copy=1)])
        out = out[np.concatenate([~drop, np.ones(len(copies), dtype=bool)])]
        out = out.sort_values(["seq", "_copy"], kind="stable").drop(columns="_copy").reset_index(drop=True)
        return out, manifest
