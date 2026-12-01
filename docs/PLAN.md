# Tidemark build plan

Progress tracker for building Tidemark. Tick a box when its work is merged and `pytest` passes.
Do not start a milestone until the previous milestone's "Done when" boxes are ticked.

Sources: `CLAUDE.md` (rules and milestones) and `Tidemark Platform Overview and Design Rationale.pdf` (product design).

---

## 0. Open definitions

Settle each one before the milestone that needs it.

- [ ] Data plan: which source covers the three replay days plus 20+ held-out days for Barometer (needed by M2)
- [ ] Queue-position rule for simulated passive fills against displayed size (needed by M1/M3)
- [ ] Expected-cost model behind the "costing too much" z-score (needed by M3)
- [ ] Exact definition of "displayed depth halves" (bid, ask, sum, or the smaller side) (needed by M5)
- [ ] Thresholds for the four checks and the stop conditions (stale feed, abnormal jump, very large share of volume) (needed by M6/M7)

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
- [ ] Pick the three replay days (scheduled release, calm, volatile) and the extra days for forecast tests
- [ ] Load about six liquid Nasdaq names into Parquet with event, publish and receive times
- [ ] Build quotes and mid from order-level data (labelled as a Nasdaq-only proxy for the national best price)
- [ ] Data-quality report saved to a file
- [ ] **Done when:** the data-quality report exists and three hand-computed orders match the code

## 3. Full Wake

- [ ] Synthetic order generator with broker, venue and algo fields and planted effects, labelled "simulated"
- [ ] All metrics: shortfall, interval VWAP, fill rate, participation, effective spread, markouts, expected vs actual
- [ ] Drift adjustment and cost split (drift, own size, spread, delay)
- [ ] Metrics grouped by broker, venue and algo
- [ ] Day-clustered bootstrap for intervals
- [ ] Command-line entry point and scorecard CSV output
- [ ] **Done when:** a planted 6 bps impact is recovered inside its interval, null days produce no finding, and planted broker differences are recovered

## 4. Logbook

- [ ] Append-only store for dataset versions, tool calls, results, claims, forecasts, alerts and trader decisions
- [ ] Dataset hashing, with every result linked to an evidence id
- [ ] Analyst approval step before a claim is saved
- [ ] **Done when:** reruns reproduce every number and edits to stored records are detected

## 5. Barometer baseline and first alternative-data signal

- [ ] As-of feature pipeline (receive time at or before prediction time), with a look-ahead test
- [ ] Time-of-day baseline and logistic model for P(displayed depth halves within 1 min)
- [ ] Purged, embargoed walk-forward splits
- [ ] Scheduled-event calendar (FRED release dates) through the add/remove test
- [ ] Reliability curve, Brier skill and hit-rate record saved to files
- [ ] Start the recorder for live-only sources
- [ ] **Done when:** reliability curve and Brier skill are reported on at least 20 test days

## 6. Order Watch (no agent yet)

- [ ] Replay clock that steps a past day forward, with only data known at the clock
- [ ] Order briefs (objective, constraints, escalation rules) and planted orders with deliberate problems
- [ ] Four checks in code: falling behind plan, costing too much, getting picked off, heads-up
- [ ] Templated alert cards and trader accept / dismiss / escalate logged to the Logbook
- [ ] `python -m tidemark.orderwatch` entry point
- [ ] **Done when:** planted-problem catch rate, false-alarm rate and minutes of warning are reported

## 7. Navigator (minimal)

- [ ] Read-only tools (order status, Wake, Barometer risk, event calendar, Logbook)
- [ ] Plain tool-calling loop with the Anthropic SDK, woken only by a tripped check
- [ ] Alert drafts with likely cause and one to three options with trade-offs
- [ ] Verifier that blocks any number not found in a tool result
- [ ] Stop conditions and autonomy levels (inform, suggest, needs approval, human only)
- [ ] Failure handling (tool error, stale data, missing evidence, instructions inside retrieved text)
- [ ] **Done when:** 100% faithfulness on 20 planted-answer questions, every failure case passes, and every stop condition gives no recommendation

## 8. Drydock small slice

- [ ] Paired "what if we had sped up" replay of the remaining shares, reported as a range
- [ ] **Done when:** identity, planted-effect, null-day and look-ahead tests pass
- [ ] Then: three stress scenarios

## 9. Streamlit screens

- [ ] Alert queue, Order page, Scorecard and Evidence screens (display only, read results tables)
- [ ] **Done when:** a second person answers a PM question from the screens alone

## 10. Later

- [ ] Stronger Barometer model (XGBoost) compared with the logistic baseline on held-out days
- [ ] More alternative-data signals through the add/remove test
- [ ] Optional MCP server exposing the read-only tools
