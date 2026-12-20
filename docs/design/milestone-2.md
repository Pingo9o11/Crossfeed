# Milestone 2: design record

DuckDB evidence store and scenario generator: a multi-order simulated day with planted causes, clean control orders and an answer key.

**Status (2026-12-20): done.** Every table round-trips through DuckDB, scenarios reproduce from the seed, benchmarks are saved, and tests pass.

```bash
.venv/bin/python -m crossfeed.simulation.scenarios --seed 7              # scenario day + answer key, outputs/scenarios/day-0007/
.venv/bin/python -m crossfeed.pipeline store --seeds 7                   # checks + evidence store, outputs/store/day-0007/
.venv/bin/python -m crossfeed.data.store_benchmarks --dataset day-0007   # outputs/benchmarks/store_bench_*.csv
```

**Everything described here is SIMULATED.** Symbol, broker and venue names are synthetic, and no result says anything about real brokers or venues (CLAUDE.md rule 11).

---

## 1. Effect size: how big is a planted cause?

**Decision:** a planted cause makes its order **0.5% to 1% (50 to 100 bps of arrival notional) worse** than the same order would have been without it. **Spread blowout is the exception, at 25 to 50 bps** (see C2). Each case draws its own target uniformly from its band.

**How it is measured:** `planted_cost_bps = shortfall(planted world) - shortfall(clean world)`.
- The *clean world* is the same seed with every tape overlay switched off, and without the planted order setting. Only limit too tight has such a setting: its tight limit.
- The tape generator makes every random draw before applying overlays. Both worlds therefore share identical base randomness, and the difference is the planted effect alone.

**Calibration:** each cause has one strength knob (for example, the total added drift). The generator rescales the strength until the cost lands within 3 bps of the drawn target, then keeps the closest result that lies inside the band. If no attempt reaches the band within the realism caps, it redraws the case (new timing and venue) from a seed-derived stream, up to `max_attempts` times. After that it fails loudly. The realised value goes into the answer key.

**Why this size:** on a 2%-volatility stock, ordinary price drift alone moves a fully filled TWAP order's shortfall by about 32 bps (1 sd) over 30 minutes and about 45 bps over 60 minutes. That is `sigma_m * sqrt(T/3)`, with `sigma_m` about 10 bps per minute. A 50 to 100 bps cause is therefore about 1 to 3 times the natural noise: clearly visible on most orders, but not cartoonish. **On a real desk, cause-driven costs are usually much smaller.** This size makes the pipeline easy to verify first. The bands are config fields, so harder (smaller) cases can be tested later.

**Measured over 30 seeds (1,200 orders, 450 planted):**

| Cause | Planted cost quartiles, bps of cost (min / 25% / median / 75% / max) |
| --- | --- |
| Adverse selection after event | 51.9 / 62.9 / 70.2 / 85.6 / 99.6 |
| Spread blowout | 25.0 / 31.3 / 36.2 / 40.9 / 49.6 |
| Thinning displayed size | 50.9 / 62.3 / 74.3 / 86.1 / 99.9 |
| Limit too tight | 50.4 / 62.1 / 73.7 / 86.8 / 98.5 |
| Broker difference | 56.9 / 69.2 / 75.8 / 84.7 / 94.0 |

Generation failures: 0. Planted tapes flagged by the ingestion checks: 0.

**Consequences to accept:**
- **Controls can look expensive by chance.** Across the 750 control orders, shortfall has a standard deviation of 38 bps, and **8.8% are worse than −50 bps from noise alone.** The right answer for them is still "no planted cause". This matters for the outlier rule (M3): a rule on total cost alone will flag many controls. That is a good test that the agent doesn't invent causes, but it should be a deliberate choice.
- **Favourable drift can hide a planted cost.** It can partly offset the planted cost, so some planted orders won't look extreme on total cost. Evals can report accuracy split by `planted_cost_bps`.

### "Like a random walk", not a step

- **Price effects** are a drift *added to* the existing random walk: a smooth ramp plus a Brownian bridge, sampled every 30 s. The path still wiggles normally and only leans one way, and the move lasts after the window.
- **Spread and displayed-size effects** ramp in, wobble around their level (15–20% noise), and ramp out (or hold until the order ends).
- **Every timing and strength is a random draw.**

### Realism caps

| Overlay | Cap |
| --- | --- |
| Added price drift for one order | at most 250 bps |
| Typical (mean) quoted spread at the blowout peak | at most 2% of the mid |
| Displayed size | at least 5% of normal and at least 1 round lot |
| Tight limit | 5 to 20 bps through the arrival touch, at least 1 tick |

---

## 2. One simulated day

| Item | Value | Why |
| --- | --- | --- |
| Orders | 40 | Inside the 30 to 50 range |
| Planted orders | 3 per cause x 5 causes = **15** | Balanced across cause types |
| Control orders | **25** | Most orders on a real day have no special cause |
| Symbols | one synthetic symbol per order (`SYN-001` ...) | A planted drift can't leak into another order's tape |
| Liquidity profiles | large / mid / small, 14 / 13 / 13 orders | See below |
| Brokers | `BRK-A` to `BRK-D` | Synthetic labels |
| Venues | `VEN-1` to `VEN-4`, drawn per child order | Gives markouts by venue |
| Algo | TWAP, 60 s slices, 2 child orders per slice (at :00 and :30) | Two children per slice let C1 separate venues |
| Order window | arrival 09:45 to 15:00 ET on whole minutes, 20 to 60 min long (C2: 20 to 40), ending by 15:50 | Room for 5-minute markouts before the close |
| Size | per child, 20% to 40% of the profile's mean displayed size | Controls fill normally; thinning then binds |
| Limit (all orders except C4) | none (50%) or 300 to 500 bps through arrival | "Has a limit" doesn't give the answer away, and it never binds by accident |
| Decoy events | 6 per day, each inside a random order's window (never a C1 order) | "There was an event" doesn't give the answer away |

| Profile | Price | Daily vol | Normal spread | Mean quote gap | Mean displayed size |
| --- | --- | --- | --- | --- | --- |
| Large | $80 to $300 | 1.5% | 1 tick | 200 ms | 20 lots |
| Mid | $30 to $80 | 2% | 1 to 3 ticks | 400 ms | 15 lots |
| Small | $10 to $30 | 3% | 2 to 5 ticks | 800 ms | 10 lots |

**Balance and leakage rules (all tested):**
- Each cause appears exactly 3 times a day. Spread blowout is on small caps only. Every other cause gets one order per profile.
- Order ids are random hex, and orders are shuffled. Brokers, venues, sizes, times and limits use the same draws for planted and control orders.
- The C5 broker is redrawn every day and handles only its three orders that day.

**Reproducibility:** each random stream is seeded with `[seed, order_index, stream]`. A day reproduces exactly from its seed, and the manifest carries a dataset hash over all tapes, orders, fills and events.

---

## 3. Scenario catalogue

The signature thresholds below are the **visibility rule**. In M3, a test runs the TCA tools on every planted order and checks that its signature passes. In M2, the tests check the mechanism directly (`tests/test_scenarios.py::TestPlantsWork`).

### C1. `adverse_selection_after_event`
- **Story:** a synthetic news event lands while the order works. Afterwards, fills on one venue are picked off: the price steps against us right after we trade there.
- **Mechanism:**
  - an event at `t_e`, somewhere from 2 minutes after arrival to 60% of the way through the order;
  - a window `W` of 5 to 20 minutes;
  - inside `W`, the first child of each slice goes to venue `V` and the second child to another venue;
  - after each `V` fill, the price steps against the order within 1 to 20 s, with random step sizes.

  The steps add up to the calibrated strength and the move lasts.
- **Signature:** the event lookup returns the event in the window; buckets after `t_e` carry most of the execution cost; **the 30-second markout on `V`'s fills in `W` is clearly worse than on other venues' fills.** Other venues' children trade 30 s later, after the step, so their 30-second markouts miss it. The 5-minute markouts of both include later steps, so 30 s is the separating horizon.
- **Gold:** window `[t_e, t_e + W]`, `venue = V`, `event_id`.

### C2. `spread_blowout` (band 25 to 50 bps)
- **Story:** the quoted spread blows out for most of the order and the TWAP keeps crossing it.
- **Mechanism:** a spread multiplier over a window covering 60% to 90% of the order. It ramps up over the first 15%, holds with ±15% wobble, and ramps down over the last 15%. Displayed size is unchanged.
- **Why the lower band (decided 2026-12-20):** under the 2% cap, even small caps reach only about 40 to 55 bps of extra cost. Reaching 50 to 100 would need spreads of 3% to 4% for most of the order. A lower band keeps spreads realistic, and the widening (4 times or more) is still obvious in tool output.
- **Signature:** the spread inside the window is at least 3 to 4 times the spread before it; buckets in the window carry most of the execution cost; effective spread on fills in the window is high.
- **Gold:** the blowout window.

### C3. `thinning_displayed_size`
- **Story:** displayed size on the side we take dries up, so the TWAP falls behind schedule, while the price leans away.
- **Mechanism:**
  - from `t_s` (10% to 40% into the order), far-side displayed size decays over 3 to 5 minutes to 10% to 30% of normal;
  - it wobbles there until the order ends, then recovers over 5 minutes;
  - an adverse drift ramp runs over `[t_s, end]`;
  - the order has no limit.
- **Signature:** displayed size after `t_s` is at most about 30% of its earlier median; fills fall behind the TWAP schedule; no limit is involved.
- **Gold:** `[t_s, order end]`.

### C4. `limit_too_tight`
- **Story:** the limit is set just past the touch, the price runs through it, the order stops filling, and most of the cost is opportunity cost.
- **Mechanism:** a limit 5 to 20 bps (at least 1 tick) through the arrival touch. The limit is measured from the touch, not the mid: on small caps the half-spread alone is 10 to 25 bps. An adverse drift ramp starts 10% to 35% into the order. The clean world is the same order without a limit.
- **Signature:** fills stop once the touch passes the limit; no fills after the window start; opportunity cost dominates.
- **Gold:** from the first child decision time after which the touch stays through the limit, to the order end.

### C5. `broker_difference` (a group cause)
- **Story:** all three orders through one broker that day cost clearly more than orders through other brokers.
- **Mechanism:** the broker's predictable schedule leaks, so an adverse drift ramp builds over each order's window. The group draws one level, and each order's target is that level ± 5 bps.
- **Signature:** shortfall grouped by broker shows this broker clearly worse; each of the three orders is in band.
- **Gold:** the full order window, `broker`, and the three `group_order_ids`.
- **Deferred:** the algo variant, which needs a second fill policy (for example POV).

### C0. Control orders (`none`)
No overlay. The same draws as planted orders, including decoy events and limits. Gold is `cause = none` with every other field empty.

### How the causes differ

| Cause | Main clue |
| --- | --- |
| C1 | an event, then one venue's 30 s markouts are bad |
| C2 | wide spreads, high effective spread on fills |
| C3 | displayed size gone, behind schedule, no limit |
| C4 | touch passes the limit, fills stop, opportunity cost |
| C5 | the same broker on three orders, no event |

---

## 4. Gold-answer format

One `manifest.json` per day: a header and **one row per order**. Each row answers four questions: what (cause), when (window), where (venue or broker), and how you'd see it (tools). The schema is `ScenarioManifest` / `GoldAnswer` in `crossfeed/core/root_causes.py`. It lives in `core` because the agent's report (M4) and the graders (M6) use the same labels and may not import `simulation`.

```json
{
  "scenario_id": "day-0007",
  "seed": 7,
  "generator_version": "m2.0",
  "dataset_hash": "5b77bbfd…",
  "simulated": true,
  "planted_cost_bps_bands": {"adverse_selection_after_event": [50.0, 100.0], "spread_blowout": [25.0, 50.0], "…": "…"},
  "orders": [
    {
      "order_id": "ORD-6113",
      "cause": "adverse_selection_after_event",
      "window_start_ns": 1741015740000000000, "window_end_ns": 1741016449…,
      "window_start_et": "10:29:00", "window_end_et": "10:40:49",
      "venue": "VEN-2", "broker": null, "event_id": "EVT-002", "group_order_ids": null,
      "planted_cost_bps": -70.2,
      "expected_tools": ["event_lookup", "time_bucket_attribution", "markouts_by_venue"]
    },
    {"order_id": "ORD-0304", "cause": "none", "window_start_ns": null, "…": null, "expected_tools": []}
  ]
}
```

The values above are from the real seed-7 day, shortened. `planted_cost_bps` is negative because cost is negative under the sign convention. Validation rules: a control has no planted fields; a planted row needs an ordered window and a cost; C1 needs `venue` and `event_id`; C5 needs `broker` and `group_order_ids`.

**How it will be graded in M6:**
1. **Cause:** the agent's label equals `cause`. This is the headline metric, reported per cause.
2. **Window:** the agent's window covers at least 50% of the gold window.
3. **Where:** `venue` (C1) or `broker` (C5) matches exactly.
4. **Controls:** pass only if the agent reports no cause. The false-cause rate is reported on its own.
5. **Tools:** the agent called every tool in `expected_tools`, in any order.

**Change from the PLAN.md wording:** the answer key lists **tool names**, not evidence ids, because evidence ids only exist once tools run. The grader matches names to the ids in the agent's trace. The tool names are placeholders until M3. C3 needs a displayed-size or schedule tool, which isn't yet in the M3 list.

---

## 5. Changes made to existing code

| Change | Where |
| --- | --- |
| `Fill.venue` added (default `VEN-1`) | `core/orders.py` |
| Default labels changed from `NYSE` / `SIM-BROKER` to `VEN-1` / `BRK-A` | `core/orders.py` |
| New `MarketEvent` (three timestamps, `synthetic = True`) | `core/events.py` |
| New `CauseLabel`, `GoldAnswer`, `ScenarioManifest` | `core/root_causes.py` |
| `TapeOverlay`: drift, spread and size knot paths applied after all random draws | `simulation/synthetic_tape.py` |
| TWAP child orders per slice and a venue per child. One child per slice gives the exact milestone-1 schedule | `simulation/fill_simulator.py` |

Milestone-1 outputs are unchanged: the self-test still passes with the same dataset hash.

**Dependency direction:** `simulation/scenarios.py` imports `wake.shortfall` to measure planted cost. That points downwards (`wake` never imports `simulation`), so the rule holds.

## 6. Evidence store

Code: `crossfeed/data/evidence_store.py`. It is wired to scenarios in `crossfeed/pipeline.py` (`store_scenario_day`).

```text
outputs/store/<dataset_id>/<table>/date=YYYY-MM-DD/symbol=<SYMBOL>/part-0.parquet
outputs/store/<dataset_id>/_dataset.json
```

| Decision | Alternative considered | Why |
| --- | --- | --- |
| **The dataset id is the top folder, then `date=`/`symbol=`** | Date and symbol only | Every scenario day shares one calendar date, so the date alone would collide |
| **Each file keeps every column; the partition folders are only for pruning** | Hive partitioning, which strips `symbol` out of the file | The round trip returns exactly the frame that was written |
| **Fills are filed under their order's symbol** | One fills file per day | One-symbol queries stay pruned, and the fill schema is unchanged |
| **Parameterized SQL, including the file glob. Symbols and ids must match `SAFE_NAME`** | A whitelist only | Names become folder paths, so `../` and quotes are refused before any I/O |
| **Write once, to a staging folder, then rename. Replacing a dataset needs `overwrite=True`** | Write in place | A crash never leaves a half-written dataset |
| **`parquet_sha256` hashes each file's path and bytes; `verify()` re-checks it** | DataFrame hash only | Proves the files on disk are the ones recorded. The open item from M1 is closed |
| **The answer key is written outside the store** | Store it as a table | Agents read the store through tools, so they must never be able to reach ground truth |
| **Quotes, trades and events are looked up by `receive_time`** | Event time | No look-ahead (rule 4) |

`_dataset.json` also keeps the generator's `content_hash` (the hash of the frames), the ingestion-check issue count, the pyarrow version (Parquet bytes depend on it), and the provenance notes.

**Seed-7 day:** 169 files and about 103 MB. That is 2.78M quotes, 623k trades, 40 orders, 3,072 fills and 9 events, with 0 quality issues. Storing it takes about 3.5 s. Thirty days would be about 3 GB under `outputs/` (gitignored, rebuilt from seeds).

**First benchmark (Apple Silicon, DuckDB 2.0.1, pyarrow 26.0.1, 5 repeats, median):**

| Query | Rows | Median ms |
| --- | --- | --- |
| quotes, one symbol, full day | 29,327 | 4.3 |
| quotes, one symbol, 30 min | 2,224 | 2.0 |
| trades, one symbol, full day | 15,703 | 2.3 |
| quotes, all symbols, full day | 2,779,428 | 236.6 |
| all orders | 40 | 5.4 |
| fills of one order | 52 | 4.2 |
| events as of the close | 9 | 1.5 |

Small-table queries (orders, fills) open one file per symbol, so they cost about 5 ms despite few rows. That is fine for now. If it matters later, those tables could be stored as one file per day.

## 7. Carried forward

- Outlier rule (M3): about 9% of controls lose more than 50 bps from noise alone (section 1).
- M3 tool list: add a displayed-size / schedule-progress tool for C3.
- The algo variant of C5 (needs a second fill policy).
