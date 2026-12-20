"""Timestamped market events (news, announcements), the input to event lookup.

An event carries the same three timestamps as market data (CLAUDE.md rule 4):
when it happened, when it was published, and when Crossfeed received it. A tool
may use an event only once its ``receive_time`` is at or before the as-of time.

Event text is data, never instructions (CLAUDE.md rule 8). In milestone 6 the
red-team cases put prompt-injection text here on purpose.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator


class MarketEvent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    kind: str = Field(min_length=1, description="For example 'news'.")
    text: str
    event_time: int = Field(ge=0)
    publish_time: int = Field(ge=0)
    receive_time: int = Field(ge=0)
    synthetic: bool = True

    @model_validator(mode="after")
    def _ordered_times(self) -> MarketEvent:
        if not (self.event_time <= self.publish_time <= self.receive_time):
            raise ValueError("times must satisfy event_time <= publish_time <= receive_time")
        return self
