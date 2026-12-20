# Milestone 1: design record

Synthetic tape, ingestion checks with planted defects, and one scored parent order.

**Done when:** the self-test passes, all injected defects are caught, and results reproduce from the seed.

```bash
.venv/bin/python -m pytest                          # 76 tests
.venv/bin/python -m crossfeed.selftest               # milestone-1 criteria, exits non-zero on failure
.venv/bin/python -m crossfeed.wake --order ORD-1     # score the demo order, writes outputs/*.csv
```

Each section below records a decision, the alternatives I considered, and what it costs. The point is that a later reader can disagree with a choice for a stated reason, not guess at why it was made.

---

## 1. Package layout and dependency direction

```text
crossfeed/
  core/         domain types, tape schema, time, hashing, point-in-time access
  simulation/   everything synthetic: tape, orders, fills, defect injection
  data/         quality checks (ingestion and storage from milestone 2)
  wake/         cost metrics and the scorecard, plus its CLI
  pipeline.py   wires simulation -> data -> wake
  selftest.py   milestone-1 criteria
```

```mermaid
flowchart TD
    pipeline[pipeline / selftest] --> simulation
    pipeline --> data
    pipeline --> wake
    simulation --> core
    data --> core
    wake --> core
```

**Rule:** dependencies only point down. `core` imports nothing from Crossfeed, and `data` and `wake` never import `simulation`.

| Why | Alternative considered | Why not |
|---|---|---|
| A new `simulation/` package (not in the CLAUDE.md layout) holds every generator, so "is this result simulated?" can be answered by looking at imports | Put the synthetic tape under `data/` and synthetic orders under `orderwatch/` | Synthetic code would be mixed with production code paths, and the honesty labels (rule 6) would depend on discipline, not structure |
| `core/` holds types shared by all packages, which prevents import cycles | Each package defines its own types | `wake` and `orderwatch` would duplicate `ParentOrder`, and the copies would drift |
| One `pipeline.py` does the wiring | Components call each other directly | Swapping the synthetic tape for real data in milestone 2 would touch every component |

I chose the file names for what they do (`quality_checks.py`, `fill_simulator.py`, `shortfall.py`), not after the product name.

## 2. Functional core, thin object shell

* **Pure functions** do the math: `implementation_shortfall`, `effective_spread_bps`, `signed_markout_bps`. Numbers go in and numbers come out, with no state and no I/O.
* **Classes** handle state or configuration: `PointInTimeQuotes` (holds the book), `TwapFillSimulator` (a policy behind a common interface), `DataCheck` subclasses (a plug-in family), and `OrderScorer` (wires the kernels together and adds provenance).

| Why | Alternative | Why not |
|---|---|---|
| Kernels can be tested against hand calculations with no setup. The CLAUDE.md worked example is a three-line test | A rich `Order` object with `.shortfall()` and `.markouts()` methods | Business rules would be spread across a large class, and testing one formula would mean building a whole order and book |
| A class is used only where there is something to encapsulate or swap | Everything as functions | Checks and fill policies are genuinely polymorphic, and a class hierarchy says so explicitly |

**OOP patterns used, and where**

* *Template method / strategy*: `DataCheck` is an abstract base class with `defect`, `stage`, `drops_record` and `flag()`. `CheckSuite` runs any list of checks. Adding a check means writing one subclass, without editing the suite (open/closed principle).
* *Common interface for policies*: `simulate(order) -> list[Fill]`. TWAP is first. POV, passive-first and the Drydock "speed up" variant will plug in the same way.
* *Immutable value objects*: `ParentOrder`, `Fill`, `OrderScore` and `Tape` are frozen. Transforms return new objects (`Tape.replace`).

## 3. DataFrames for tables, Pydantic for records

| Data | Representation | Why |
|---|---|---|
| Quotes and trades (100k+ rows a day) | pandas DataFrame plus a column contract (`core/tape.py: SCHEMAS`) | Vectorised checks and metrics. Validating a contract once at the boundary is cheap |
| Orders, fills, configs, results | Frozen Pydantic models | Validated on construction (no negative quantities or orders that end before they start), immutable, and serialise to JSON for the Logbook |

**Alternative:** Pydantic rows for everything. That is about 100× slower and gives no benefit for bulk numeric work. **Alternative:** plain dicts for orders. A typo like `quanity` would pass silently. Pydantic's `extra="forbid"` rejects it.

**Cost:** `Tape` is frozen, but the DataFrames inside it are still mutable objects. They are treated as read-only by convention, and pandas 3's copy-on-write reduces the risk.

## 4. Timestamps are int64 nanoseconds (UTC)

| Why | Alternative | Why not |
|---|---|---|
| Exact equality, which "at or before" as-of logic needs | float seconds | Rounding error breaks the boundary case where a quote is received exactly at decision time |
| Native format of ITCH and Databento | `datetime64[ns, tz]` | Timezone and resolution behaviour has changed across pandas versions (pandas 3 infers resolution). Integers behave the same everywhere |

**Cost:** raw values are unreadable, so `to_eastern()` converts them for display. Conversion happens only at the edges.

## 5. Point-in-time access through one class

`PointInTimeQuotes` is the only way simulation and metric code read quotes. `quote_at(t)` returns the last quote with `receive_time <= t`.

* **Receive time, not event time.** That is what the desk knew. For ex-post measurements such as markouts it is very slightly conservative (by microseconds), and one rule everywhere is safer than two.
* **Binary search** (`np.searchsorted`): O(log n), vectorised over many query times.
* **Rejects unsorted input** instead of sorting it. Unsorted receive times mean the quality checks were skipped, and silent sorting would hide that.
* A dedicated test places a far better quote 1 ns after the decision time and asserts the simulator does not use it.

**Alternative:** `pd.merge_asof` at each call site. That works, but every caller would have to remember the receive-time rule. One class enforces it in one place.

## 6. Quality checks: two stages, flag-never-fix

1. **Record checks** on every row: non-positive price or size, timestamp inversion, duplicate sequence number, crossed or locked quote.
2. **Sequence checks** on rows that passed stage 1, in feed order: out-of-order event time, data gap, isolated price spike.

| Decision | Why | Cost |
|---|---|---|
| Two stages | One bad row must give exactly one issue. Otherwise a zero bid would also show up as a "50% spike" | A sequence check cannot see a row that already failed a record check (intended) |
| Drop bad records, never repair | Interpolating would invent market data (rule 9) | A few rows are lost, and the report lists every one |
| A gap is reported but its record is **kept** (`drops_record = False`) | A gap belongs to the interval, not the record. Dropping the next quote only moves the gap one record later, which a test caught during development | Downstream metrics must check gap issues for their window (milestone 3 onward) |
| Issues keyed by feed `seq`, not row position | Keys stay valid after filtering, and they match the injector's manifest | Requires unique sequence numbers, which is itself a check |
| Locked quote is a defect | Impossible inside one venue's book (Nasdaq-only tape) | Must be relaxed if a consolidated NBBO feed is added, because locks happen across venues |
| Spike threshold = max(50 bps, 10 × robust sigma), and it must revert | The MAD adapts to each name's noise, the floor handles names whose mid rarely moves, and reversion separates bad ticks from genuine jumps | A bad tick that does not revert looks like a real move and is not flagged |
| Out-of-order compares with the immediate predecessor | One bad timestamp can't wipe out the rest of the day (a running-max rule would) | A row stamped in the *future* flags its successor instead of itself |

## 7. Testing the checks: planted defects with a ground-truth manifest

`DefectInjector` corrupts a clean tape and returns `(table, defect, seq)` for every defect it plants. The tests require the issues found to **equal** the manifest:

* **Recall:** every planted defect is caught at the exact record.
* **Precision:** a clean tape gives zero issues, and a corrupted tape gives nothing beyond the planted defects.

Defects are spread into separate segments so each has one unambiguous expected issue. **Known gap:** interacting defects (two adjacent bad rows, a spike inside a gap) are not tested yet. Add them when real data shows they occur.

Checks and injector share one enum (`core/data_defects.py`) and one applicability table. A new defect without a matching check or injector fails the suite.

## 8. The synthetic tape: what it is and is not

A Poisson arrival process for quotes, a driftless log random walk (2% daily vol), an integer tick grid with 1–3 tick spreads, geometric round-lot sizes, Poisson trades at the bid or ask, and µs-scale publish and receive latency.

**Not modelled:** market impact, volatility clustering, intraday seasonality, queue dynamics, or joint modelling of trades and quotes. **Do not draw microstructure conclusions from milestone-1 numbers.** Real data is now optional (see `docs/deferred-ideas.md`); milestone 2 instead plants known causes on synthetic data, so the agents can be scored.

**Reproducibility:** one `numpy.random.Generator` seeded from the config, consumed in a fixed order. The seed is a config field, so config = dataset. The self-test checks that the same seed gives an identical dataset hash and score, and that a different seed changes the hash.

## 9. The fill simulator (TWAP)

Slices of 60 s, each with a cumulative target `round(Q·(k+1)/n)` so missed slices are caught up. It reads the touch point-in-time, skips a slice if the touch is through the limit, and takes at most the displayed size.

**Optimistic by construction:** no latency, no impact, the full displayed size is ours, and only aggressive fills. Results show the method works, not what execution would really cost. Passive fills need the queue-position rule (open item in `docs/PLAN.md` section 0).

The demo order has a limit 10 bps through the arrival price on purpose. When the price runs away, part of the order goes unfilled, so the scorecard exercises both execution and opportunity cost. That happens with the default seed (47% filled).

## 10. Metric conventions

* Sign: positive = good for the desk. `Side` is an `IntEnum` whose value *is* `s` (+1 or −1), so formulas read like CLAUDE.md.
* Implementation shortfall: execution and opportunity cost share the denominator `Q·Pa`, so they add up exactly to the total. The unfilled part is never dropped.
* Fill-level metrics are averaged weighted by quantity, which means per share traded.
* A markout horizon past the last received quote is NaN. The **aggregate** for a horizon is `None` if *any* fill lacks it. A partial average would quietly drop the latest fills.
* Every `OrderScore` carries the clean tape's `dataset_hash` and provenance notes ("SIMULATED orders", "SYNTHETIC tape"). The Logbook (milestone 4) will key on the hash.

## 11. Tooling

* Python ≥ 3.11 (uses `StrEnum` and `match`). The project venv uses 3.14, because the Anaconda install has a broken NumPy.
* Dependencies: numpy, pandas, pydantic, plus pytest for development. These are all from the CLAUDE.md stack. DuckDB and pyarrow come in milestone 2, when there is something to store.
* `.gitignore` excludes `outputs/` (re-create it from a seed) and common vendor-data formats, so licensed data can't be committed by accident.

## Open items carried forward

* Queue-position rule for passive fills (needed before Order Watch's "picked off" check).
* Interacting-defect tests.
* Hashing should move to stored Parquet bytes once data is persisted (milestone 2 or 4).
