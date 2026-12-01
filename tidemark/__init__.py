"""Tidemark: auditable execution intelligence for US equities.

Package map (dependencies point downwards only; ``core`` imports nothing else
from Tidemark):

    pipeline, selftest      orchestration and milestone checks
    wake                    cost metrics (TCA)
    data                    ingestion and quality checks for market data
    simulation              everything synthetic: tape, orders, fills, defects
    core                    shared domain types, schemas, time, hashing

``data`` and ``wake`` must never import ``simulation``. That keeps synthetic
inputs out of production code paths, and keeps "simulated" provenance explicit.

Tidemark never places, amends or cancels orders.
"""

__version__ = "0.1.0"
