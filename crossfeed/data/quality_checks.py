"""Ingestion quality checks for quote and trade tables.

Policy: flag, never fix
-----------------------
Checks never repair data. They report each issue by ``(table, defect, seq)``
and build a clean tape by **dropping** records that are themselves bad.
Repairing (for example interpolating a missing quote) would invent market data,
which breaks CLAUDE.md rule 9. Dropping loses a few rows, and the report says
exactly which.

Not every issue makes a record bad. A **data gap** is a property of the
interval between two records: the record after the silence is valid, and
dropping it would only move the gap one record later. Such checks set
``drops_record = False``. The issue is reported (``dropped`` is False) and the
record stays. Downstream code can use the gap issues to mark metrics whose
window spans missing data.

Two stages
----------
1. **Record checks** run on every row. Each decides from the row itself (or,
   for duplicates, from its feed sequence number).
2. **Sequence checks** run only on rows that passed stage 1, in feed (``seq``)
   order. They compare a row with its neighbours.

Why two stages: a single bad row must produce exactly one issue. A zero bid,
for instance, would also look like a 50% "price spike" and a reversal. Running
sequence logic only on records that are individually valid stops one defect
from cascading into several false issues. The trade-off is that a sequence
check cannot see a row that already failed a record check, which is the
intended behaviour.

Extending
---------
Subclass :class:`DataCheck`, set ``defect`` and ``stage``, implement
:meth:`DataCheck.flag`, and add it to :meth:`CheckSuite.default_checks`.
The defect taxonomy and its tables live in :mod:`crossfeed.core.data_defects`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum
from typing import ClassVar

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from crossfeed.core.data_defects import DEFECT_TABLES, Defect
from crossfeed.core.tape import Table, Tape
from crossfeed.core.timeutils import NS_PER_SECOND

ISSUE_COLUMNS = ["table", "defect", "seq"]


class CheckConfig(BaseModel):
    """Thresholds for the checks. Defaults suit liquid US equities in the regular session."""

    #configdict customizes how pydantic handles the data. 
    model_config = ConfigDict(frozen=True, extra="forbid")

    price_tolerance: float = Field(
        default=5e-5, gt=0,
        description="Prices closer than this are equal (half of Nasdaq's 1/10,000 price unit).",
    )

    #when too much time passes b/w consecutive quotes
    max_quote_gap_seconds: float = Field(default=30.0, gt=0)

    '''intended spike has to pass these two checks'''
    
    #the spike has to be this big for it to be called a spike
    spike_min_bps: float = Field(
        default=50.0, gt=0, description="A spike leg must move the mid at least this far."
    )

    #spike has to be unsually large relatve to median absolute deviation
    spike_mad_z: float = Field(
        default=10.0, gt=0, description="at least this many robust std devs of mid returns."
    )


class CheckStage(IntEnum):
    RECORD = 1
    SEQUENCE = 2


class DataCheck(ABC):
    """One rule that flags bad records of a single :class:`Defect` kind."""

    defect: ClassVar[Defect]
    stage: ClassVar[CheckStage]
    #: True if a flagged record is unusable and is removed from the clean tape.
    drops_record: ClassVar[bool] = True

    def __init__(self, config: CheckConfig) -> None:
        self.config = config

    def applies_to(self, table: Table) -> bool:
        return table in DEFECT_TABLES[self.defect]

    @abstractmethod
    def flag(self, df: pd.DataFrame, table: Table) -> np.ndarray:
        """Return a boolean mask, positional to ``df``, that is True for bad rows.

        For sequence checks ``df`` holds only stage-1-valid rows, sorted by ``seq``.
        """


# ----------------------------------------------------------------- record checks

#abstract class will be in concrete subclass - and its implementation is mandatory.
class NonPositivePriceCheck(DataCheck):
    """Prices must be positive. ``also catches NaN"""

    defect, stage = Defect.NON_POSITIVE_PRICE, CheckStage.RECORD

    def flag(self, df: pd.DataFrame, table: Table) -> np.ndarray:
        cols = ["bid_px", "ask_px"] if table is Table.QUOTES else ["price"]
        return (~(df[cols] > 0)).any(axis=1).to_numpy()


class NonPositiveSizeCheck(DataCheck):
    defect, stage = Defect.NON_POSITIVE_SIZE, CheckStage.RECORD

    def flag(self, df: pd.DataFrame, table: Table) -> np.ndarray:
        cols = ["bid_sz", "ask_sz"] if table is Table.QUOTES else ["size"]
        return (~(df[cols] > 0)).any(axis=1).to_numpy()


class TimestampInversionCheck(DataCheck):
    """A record cannot be published before it happened, or received before it was published.

    An inverted receive time is the most dangerous defect for point-in-time
    logic: it would let a feature "know" a record before it existed.
    """

    #here checks take a data frame and return one bolean per row.

    defect, stage = Defect.TIMESTAMP_INVERSION, CheckStage.RECORD

    def flag(self, df: pd.DataFrame, table: Table) -> np.ndarray:
        return ((df["publish_time"] < df["event_time"]) | (df["receive_time"] < df["publish_time"])).to_numpy()


class DuplicateRecordCheck(DataCheck):
    """Feed sequence numbers are unique. Later copies are flagged; the first is kept."""

    defect, stage = Defect.DUPLICATE_RECORD, CheckStage.RECORD

    def flag(self, df: pd.DataFrame, table: Table) -> np.ndarray:
        return df.duplicated(subset="seq", keep="first").to_numpy()


class CrossedQuoteCheck(DataCheck):
    defect, stage = Defect.CROSSED_QUOTE, CheckStage.RECORD

    def flag(self, df: pd.DataFrame, table: Table) -> np.ndarray:
        return (df["bid_px"] > df["ask_px"] + self.config.price_tolerance).to_numpy()


class LockedQuoteCheck(DataCheck):
    """Bid equal to ask. Possible across venues (NBBO) but not inside one venue's book."""
    
    defect, stage = Defect.LOCKED_QUOTE, CheckStage.RECORD

    def flag(self, df: pd.DataFrame, table: Table) -> np.ndarray:
        return ((df["bid_px"] - df["ask_px"]).abs() <= self.config.price_tolerance).to_numpy()


# --------------------------------------------------------------- sequence checks


class OutOfOrderCheck(DataCheck):
    """Flags a record whose event time is earlier than its predecessor in feed order.

    Trade-off: comparing with the immediate predecessor (not a running maximum)
    keeps one bad row from flagging the rest of the day. The cost is that a row
    stamped too far in the *future* flags its successor instead of itself.
    """

    defect, stage = Defect.OUT_OF_ORDER, CheckStage.SEQUENCE

    def flag(self, df: pd.DataFrame, table: Table) -> np.ndarray:
        mask = np.zeros(len(df), dtype=bool)
        mask[1:] = np.diff(df["event_time"].to_numpy()) < 0
        return mask


class DataGapCheck(DataCheck):
    """Flags the first quote after a silence longer than ``max_quote_gap_seconds``.

    The flagged quote is valid and is kept: the defect is the missing interval
    before it, not the record itself.
    """

    defect, stage = Defect.DATA_GAP, CheckStage.SEQUENCE
    drops_record = False

    def flag(self, df: pd.DataFrame, table: Table) -> np.ndarray:
        limit = self.config.max_quote_gap_seconds * NS_PER_SECOND
        mask = np.zeros(len(df), dtype=bool)
        mask[1:] = np.diff(df["event_time"].to_numpy()) > limit
        return mask


class PriceSpikeCheck(DataCheck):
    """Flags an isolated mid jump that immediately reverts: a large move in, then a large move out.

    The threshold is ``max(spike_min_bps, spike_mad_z * robust sigma)``, where
    robust sigma is ``1.4826 * MAD`` of log mid returns. The MAD adapts to each
    name's noise, and the bps floor stops false alarms on names whose mid rarely
    moves (MAD close to zero).

    A genuine level shift (a jump that stays) is *not* flagged. That is real
    market behaviour, not a data error.
    """

    defect, stage = Defect.PRICE_SPIKE, CheckStage.SEQUENCE

    def flag(self, df: pd.DataFrame, table: Table) -> np.ndarray:
        mask = np.zeros(len(df), dtype=bool)
        if len(df) < 3:
            return mask
        mid = (df["bid_px"].to_numpy() + df["ask_px"].to_numpy()) / 2.0
        r = np.diff(np.log(mid))                     #Its 1 log return per pair of consecutive rows. R[0] is the move from 0 to 1 row.
        
        
        mad = np.median(np.abs(r - np.median(r)))           #median absolute deviation
        threshold = max(self.config.spike_min_bps * 1e-4, self.config.spike_mad_z * 1.4826 * mad)           #floor and maximum threshold

        #1.4826 is the standard scaling factor to convert median absolute deviation into a consistent estimator of SD for normally distributed data.
        
        big = np.abs(r) > threshold
        reverts = np.sign(r[:-1]) == -np.sign(r[1:])
        mask[1:-1] = big[:-1] & big[1:] & reverts
        return mask


# ------------------------------------------------------------------- the suite

#its a decorator - value types are fixed. Instance is read only and immutable

@dataclass(frozen=True)
class QualityReport:
    """Issues found in a tape, and the tape with every bad record removed"""

    issues: pd.DataFrame          # columns: table, defect, seq, dropped
    clean_tape: Tape
    records_checked: dict[str, int]

    def issue_keys(self) -> set[tuple[Table, Defect, int]]:
        return {(Table(t), Defect(d), int(s)) for t, d, s in self.issues[ISSUE_COLUMNS].itertuples(index=False)}

    def summary(self) -> pd.DataFrame:
        """Issue counts per table and defect, for the data-quality report."""
        return self.issues.groupby(["table", "defect"]).size().reset_index(name="count")


class CheckSuite:
    """Runs every applicable check on a tape, in two stages, and builds the clean tape."""

    def __init__(self, checks: Sequence[DataCheck] | None = None, config: CheckConfig | None = None) -> None:
        self.config = config or CheckConfig()
        self.checks = list(checks) if checks is not None else self.default_checks(self.config)

    @staticmethod
    def default_checks(config: CheckConfig) -> list[DataCheck]:
        classes: list[type[DataCheck]] = [
            NonPositivePriceCheck, NonPositiveSizeCheck, TimestampInversionCheck, DuplicateRecordCheck,
            CrossedQuoteCheck, LockedQuoteCheck, OutOfOrderCheck, DataGapCheck, PriceSpikeCheck,
        ]
        return [cls(config) for cls in classes]

    def run(self, tape: Tape) -> QualityReport:
        issue_frames: list[pd.DataFrame] = []
        clean: dict[str, pd.DataFrame] = {}
        counts: dict[str, int] = {}
        for table in Table:
            df = tape.table(table)
            bad, frames = self._check_table(df, table)
            issue_frames.extend(frames)
            clean[table.value] = df[~bad].reset_index(drop=True)
            counts[table.value] = len(df)

        issues = (
            pd.concat(issue_frames, ignore_index=True)
            if issue_frames
            else pd.DataFrame({c: pd.Series(dtype=t) for c, t in
                               zip([*ISSUE_COLUMNS, "dropped"], ["str", "str", "int64", "bool"], strict=True)})
        )
        issues = issues.sort_values(ISSUE_COLUMNS, kind="stable").reset_index(drop=True)
        return QualityReport(issues=issues, clean_tape=tape.replace(**clean), records_checked=counts)

    def _check_table(self, df: pd.DataFrame, table: Table) -> tuple[np.ndarray, list[pd.DataFrame]]:
        """Return the overall bad-row mask (positional to ``df``) and the issue frames."""
        applicable = [c for c in self.checks if c.applies_to(table)]
        frames: list[pd.DataFrame] = []

        record_bad = np.zeros(len(df), dtype=bool)
        for check in (c for c in applicable if c.stage is CheckStage.RECORD):
            mask = check.flag(df, table)
            if check.drops_record:
                record_bad |= mask
            frames.append(self._issues(df["seq"].to_numpy()[mask], table, check))

        # Sequence stage: only individually valid rows, in feed order.
        valid_pos = np.flatnonzero(~record_bad)
        order = np.argsort(df["seq"].to_numpy()[valid_pos], kind="stable")
        seq_pos = valid_pos[order]
        seq_df = df.iloc[seq_pos].reset_index(drop=True)
        sequence_bad = np.zeros(len(df), dtype=bool)
        for check in (c for c in applicable if c.stage is CheckStage.SEQUENCE):
            mask = check.flag(seq_df, table)
            if check.drops_record:
                sequence_bad[seq_pos[mask]] = True
            frames.append(self._issues(seq_df["seq"].to_numpy()[mask], table, check))

        return record_bad | sequence_bad, [f for f in frames if not f.empty]

    @staticmethod
    def _issues(seqs: np.ndarray, table: Table, check: DataCheck) -> pd.DataFrame:
        n = len(seqs)
        return pd.DataFrame({
            "table": [table.value] * n,
            "defect": [check.defect.value] * n,
            "seq": seqs.astype(np.int64),
            "dropped": [check.drops_record] * n,
        })
