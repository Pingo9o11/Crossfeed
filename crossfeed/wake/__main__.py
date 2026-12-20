"""Command-line entry point for Wake.

Usage::

    python -m crossfeed.wake --order ORD-1 [--seed 7] [--out outputs]

Milestone 1 has no stored data yet, so this builds the synthetic day from the
seed, scores the demo order, prints the scorecard, and writes the scorecard and
fills as CSV so runs can be compared. From milestone 2 it reads stored,
quality-checked data instead.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

from crossfeed.core.timeutils import to_eastern
from crossfeed.pipeline import run_synthetic_order_pipeline
from crossfeed.simulation.synthetic_tape import TapeConfig


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score a parent order (Wake TCA)")
    parser.add_argument("--order", default="ORD-1", help="Order id (milestone 1 has only ORD-1)")
    parser.add_argument("--seed", type=int, default=TapeConfig().seed)
    parser.add_argument("--out", type=Path, default=Path("outputs"))
    args = parser.parse_args(argv)

    run = run_synthetic_order_pipeline(TapeConfig(seed=args.seed))
    if args.order != run.order.order_id:
        print(f"unknown order {args.order!r}; milestone 1 provides {run.order.order_id!r}", file=sys.stderr)
        return 2

    score, order = run.score, run.order
    print(f"Order {score.order_id}  {score.symbol}  {'BUY' if score.side > 0 else 'SELL'} {score.quantity:,}")
    print(f"  window        {to_eastern(order.arrival_time):%H:%M:%S} - {to_eastern(order.end_time):%H:%M:%S} ET"
          f", limit {order.limit_price}")
    print(f"  filled        {score.filled_quantity:,} ({score.fill_rate:.0%}) in {score.n_fills} fills")
    print(f"  arrival mid   {score.arrival_price:.4f}   end mid {score.end_mid:.4f}")
    print(f"  execution     {score.execution_bps:+.2f} bps")
    print(f"  opportunity   {score.opportunity_bps:+.2f} bps")
    print(f"  total IS      {score.total_bps:+.2f} bps")
    eff = "n/a" if score.effective_spread_bps is None else f"{score.effective_spread_bps:+.2f} bps"
    print(f"  eff. spread   {eff}")
    for h, v in score.markout_bps.items():
        print(f"  markout {h:<5} {'not computed' if v is None else f'{v:+.2f} bps'}")
    print(f"  dataset       {score.dataset_hash[:16]}")
    issues = run.quality.issues
    print(f"  quality       {len(issues)} issues, {int(issues['dropped'].sum())} records dropped")
    for note in score.provenance_notes:
        print(f"  NOTE: {note}")

    args.out.mkdir(parents=True, exist_ok=True)
    stem = f"{score.order_id}_seed{args.seed}"
    pd.DataFrame([score.to_flat_dict()]).to_csv(args.out / f"scorecard_{stem}.csv", index=False)
    pd.DataFrame([f.model_dump() for f in run.fills]).to_csv(args.out / f"fills_{stem}.csv", index=False)
    print(f"Wrote {args.out}/scorecard_{stem}.csv and fills_{stem}.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
