"""Order and fill domain models.

Design choice
-------------
Orders and fills are small, frequently passed records whose correctness matters
more than speed, so they are **frozen Pydantic models**:

* Validation at construction: a negative quantity or an order that ends before
  it starts cannot exist anywhere downstream.
* Immutability: no function can quietly edit an order it was handed. That is
  what an auditable system needs.
* Free, typed serialisation to JSON for the Logbook (milestone 4).

Trade-off: Pydantic is too slow for millions of rows. Tabular market data
therefore stays in DataFrames (see :mod:`crossfeed.core.tape`); only per-order
objects use Pydantic.

Every order carries ``broker``, ``venue`` and ``algo`` from day one, so Wake can
group by them later without a schema change (CLAUDE.md rule 11). Every fill
carries the ``venue`` it executed on, so markouts can be grouped by venue.

Labels are synthetic (``BRK-A``, ``VEN-1``): a real exchange or broker name on
simulated data would invite a comparison the data cannot support.
"""

from __future__ import annotations

from enum import IntEnum, StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

''' this basemodel class automatically validates, parse and serializes data using python type hints'''

class Side(IntEnum):
    """Order side used as 's'

    ``+1`` for a buy and ``-1`` for a sell, so ``s * (benchmark - price)`` is
    positive when the desk did well, whichever the side.
    """

    BUY = 1
    SELL = -1


class Liquidity(StrEnum):
    """Whether a fill took liquidity meaning it crossed the spread or provided it a.k.a resting liquidity"""

    AGGRESSIVE = "aggressive"
    PASSIVE = "passive"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ParentOrder(_Frozen):
    """A whole order as the PM sends it to the desk - after this it splits into child orders.

    Times are epoch nanoseconds (UTC). The order is worked over ``[arrival_time, end_time)``.
    
    ``end_time`` is also the point at which unfilled shares are valued for
    opportunity cost.
    """

    order_id: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    side: Side
    quantity: int = Field(gt=0, description="shares requested by the pm")
    arrival_time: int = Field(ge=0, description="When the order reached the desk.")
    end_time: int = Field(ge=0, description="When working stops; unfilled shares are valued here.")
    limit_price: float | None = Field(default=None, gt=0)
    broker: str = "BRK-A"
    venue: str = Field(default="VEN-1", description="Default venue for fills that are not routed elsewhere.")
    algo: str = "TWAP"
    simulated: bool = Field(default=True, description="Since there are no real desk orders in Stage 1.")

    '''
    Its a pydantic decorator. Runs after all individual fills are parsed and validated. Must return self.
    '''
    @model_validator(mode="after")
    def _end_after_arrival(self) -> ParentOrder:
        if self.end_time <= self.arrival_time:
            raise ValueError("end_time of the asset must be after arrival_time")
        return self


class Fill(_Frozen):
    """One execution against a parent order."""

    order_id: str = Field(min_length=1)
    time: int = Field(ge=0, description="Execution time, epochs in (UTC).")
    price: float = Field(gt=0)
    quantity: int = Field(gt=0)
    liquidity: Liquidity
    venue: str = Field(default="VEN-1", min_length=1, description="Venue the fill executed on.")
    simulated: bool = True
