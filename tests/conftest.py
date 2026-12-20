"""Shared pytest fixtures.

A short (30-minute) synthetic session keeps the suite fast while still holding
thousands of quotes, which is enough room for every injected defect.
"""

from __future__ import annotations

from datetime import time

import pytest

from crossfeed.core.point_in_time import PointInTimeQuotes
from crossfeed.core.tape import Tape
from crossfeed.simulation.synthetic_tape import SyntheticTapeGenerator, TapeConfig


@pytest.fixture(scope="session")
def tape_config() -> TapeConfig:
    return TapeConfig(seed=11, session_open=time(9, 30), session_close=time(10, 0))


@pytest.fixture(scope="session")
def tape(tape_config: TapeConfig) -> Tape:
    return SyntheticTapeGenerator(tape_config).generate()


@pytest.fixture(scope="session")
def book(tape: Tape) -> PointInTimeQuotes:
    return PointInTimeQuotes(tape.quotes)
