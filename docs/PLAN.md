# Tidemark build plan

Progress tracker for building Tidemark. Tick a box when its work is merged and `pytest` passes.
Do not start a milestone until the previous milestone's "Done when" boxes are ticked.

Sources: `CLAUDE.md` (rules and milestones) and `Tidemark Platform Overview and Design Rationale.pdf` (product design).

---

## 0. Decisions to settle first

- [ ] Product framing: post-trade Q&A (CLAUDE.md) vs live Order Watch on a replayed day (PDF), or both, and in which order
- [ ] Recorder timing: start recording live-only alternative sources now, or only when real receive times are needed
- [ ] Data plan for enough days: milestone 5 needs at least 20 test days plus training days
- [ ] Define "displayed depth halves" exactly (bid, ask, sum, or the smaller side)
- [ ] Choose a simple expected-cost model (used by Wake and the "costing too much" check)
- [ ] Choose a queue-position rule for simulated passive fills
- [ ] Update CLAUDE.md and the PDF so they agree

## 1. Synthetic tape, ingestion checks, one scored order

- [ ] Project skeleton (`tidemark/` packages, `tests/`, pytest config, `.gitignore` excluding vendor data)
- [ ] Synthetic tape generator, reproducible from a seed
- [ ] Ingestion checks (crossed or locked quotes, gaps, out-of-order times, bad prices, duplicates)
- [ ] Defect injection that plants each problem the checks must catch
- [ ] Score one synthetic parent order (shortfall split, effective spread, markouts)
- [ ] Worked-example test (buy and mirrored sell, -9.6 / -8.0 / -17.6 bps)
- [ ] **Done when:** self-test passes, all injected defects are caught, results reproduce from the seed

## 2. Real market data

- [ ] Check licence terms for each data source
- [ ] Load about six liquid Nasdaq names for a few days into Parquet with event, publish and receive times
- [ ] Build quotes and mid from order-level data (labelled as a Nasdaq-only proxy for the national best price)
- [ ] Data-quality report saved to a file
- [ ] **Done when:** the data-quality report exists and three hand-computed orders match the code

## 3. Full Wake

- [ ] Synthetic order generator with planted effects (impact, slow fills, picked-off fills), labelled "simulated"
- [ ] All metrics: shortfall, interval VWAP, fill rate, participation, effective spread, markouts, expected vs actual
- [ ] Drift adjustment and cost split (drift, own size, spread, delay)
- [ ] Day-clustered bootstrap for intervals
- [ ] Command-line entry point and scorecard CSV output
- [ ] **Done when:** a planted 6 bps impact is recovered inside its interval and null days produce no finding

## 4. Logbook

- [ ] Append-only store for dataset versions, tool calls, results, claims and forecasts
- [ ] Dataset hashing, with every result linked to an evidence id
- [ ] Analyst approval step before a claim is saved
- [ ] **Done when:** reruns reproduce every number and edits to stored records are detected

## 5. Barometer baseline

- [ ] As-of feature pipeline (receive time at or before prediction time), with a look-ahead test
- [ ] Time-of-day baseline
- [ ] Logistic model for P(displayed depth halves within 1 min)
- [ ] Purged, embargoed walk-forward splits
- [ ] Reliability curve, Brier skill and hit-rate record saved to files
- [ ] **Done when:** reliability curve and Brier skill are reported on at least 20 test days

## 6. Drydock paired replay

- [ ] Replay engine: same orders, same tape, two policies
- [ ] Mean paired difference with a 95% interval across days
- [ ] Three stress scenarios
- [ ] **Done when:** identity, planted-effect, null-day and look-ahead tests pass

## 7. Order Watch (from the PDF, pending decision 0)

- [ ] Replay clock that steps a past day forward minute by minute
- [ ] Order brief (objective, constraints, escalation rules), readable but not editable by the agent
- [ ] Four checks in plain code: falling behind, costing too much, getting picked off, heads-up
- [ ] Hand-off conditions (stale data, halt, broken quotes, abnormal jumps, very large order, thin or conflicting evidence)
- [ ] Alert scoring: planted-problem catch rate, false alarms, minutes of warning

## 8. Navigator

- [ ] Read-only tools over Wake, Barometer, Drydock and Logbook
- [ ] Plain tool-calling loop with the Anthropic SDK
- [ ] Verifier that blocks any number not found in a tool result
- [ ] Failure handling (tool error, stale data, missing evidence, prompt injection in retrieved text)
- [ ] 20 planted-answer questions
- [ ] **Done when:** 100% faithfulness on the 20 questions and every failure case passes

## 9. Streamlit screens

- [ ] Ask, Scorecard and Evidence screens (display only, read results tables)
- [ ] Order list and single-order alert card (if Order Watch is in scope)
- [ ] **Done when:** a second person answers a PM question from the screens alone

## 10. Stronger Barometer and alternative data

- [ ] Stronger model (XGBoost) compared with the logistic baseline on held-out days
- [ ] One alternative-data signal (for example, scheduled event calendar) through the add/remove test
- [ ] Monthly re-test routine
- [ ] **Done when:** each kept signal or model beats the baseline on held-out days
