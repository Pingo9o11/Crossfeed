# Crossfeed build plan

Progress tracker. Tick a box when its work is merged and `pytest` passes.
Do not start a milestone until the previous milestone's "Done when" boxes are ticked.

Sources: `CLAUDE.md` (rules and milestones), `docs/design/pivot.md` (why the plan changed on 2026-12-07), `docs/deferred-ideas.md` (removed ideas kept for later).

---

## 0. Open definitions

Settle each one before the milestone that needs it.

- [x] Scenario catalogue details: how each planted cause is generated, its size, and what counts as "visible in tool output" (needed by M2/M3). Settled 2026-12-20: `docs/design/milestone-2.md` sections 1-3 (50-100 bps per cause; spread blowout 25-50 bps)
- [x] Outlier rule for post-trade forensics (needed by M3). **Decided 2026-12-20: rule A, flag an order when total shortfall <= -50 bps.** Revisit against rule F once the M3 tools exist. Options considered:
  - **Draft options (2026-12-20), measured on SIMULATED scenario seeds 1-30** (1,200 orders: 750 controls, 90 per cause). Each cell is the share of that cause's orders the rule flags. These figures describe the synthetic data and the rule, not the agent.

    | Rule | Adverse sel. | Spread blowout | Thinning | Limit tight | Broker | Controls flagged | Flags per day | Flags that are controls |
    | --- | --- | --- | --- | --- | --- | --- | --- | --- |
    | A. total shortfall <= -50 bps | 80% | 51% | 76% | 74% | 79% | 8.8% | 13.0 | 17% |
    | B. total shortfall <= -30 bps | 86% | 63% | 93% | 89% | 93% | 22.1% | 18.3 | 30% |
    | C. z <= -2 (shortfall / expected drift noise) | 59% | 18% | 50% | 48% | 57% | 2.3% | 7.5 | 8% |
    | D. z <= -1.5 | 74% | 33% | 74% | 74% | 72% | 6.9% | 11.6 | 15% |
    | E. worst 10 orders by z per day | 69% | 28% | 69% | 66% | 67% | 4.3% | 10.0 | 11% |
    | F. cost plus one cause clue (spread, schedule, limit, venue markouts) | not measured: needs the M3 tools | | | | | | | |

    z uses only what is known before trading: `z = shortfall / (daily_vol_bps * sqrt(T / (3 * 390)))`, for an order of `T` minutes.
  - **What the numbers say:**
    - No simple rule catches every planted order. Favourable drift can hide a 50-100 bps cause, so the evals should report "missed by the rule" separately from "missed by the agent".
    - The z rules (C, D, E) hurt spread blowout most. It sits on high-volatility small caps and has the smaller 25-50 bps band.
    - Rule A flags about 2 control orders a day (25 x 8.8%). That gives a steady test of "no invented cause".
    - Rule F would flag the fewest controls, but it moves part of the diagnosis into code before the agent starts.
  - **Why A:** chosen for M3-M5. It is one line to explain, has the best recall among the simple rules, and keeps a few control orders in the agent's queue on purpose. Revisit with F once the M3 tools exist.
- [x] Gold-answer format: cause label, time window, venue/broker, expected evidence ids, expected tool trajectory (needed by M2, used by M6). Settled 2026-12-20: `docs/design/milestone-2.md` section 4 (tool names instead of evidence ids)
- [ ] Models for the agent and the judge, and the cost budget per eval run (needed by M4)
- [ ] Policy rules for `ExecutionPlan`: participation cap, limit handling, restricted list, no-trade times (needed by M7)
- [ ] Stop-condition thresholds: stale data, thin evidence, conflicting signals (needed by M4)

## 1. Synthetic tape, ingestion checks, one scored order (done)

- [x] Project skeleton (`crossfeed/` packages, `tests/`, pytest config, `.gitignore` excluding vendor data)
- [x] Synthetic tape generator, reproducible from a seed
- [x] Ingestion checks (crossed or locked quotes, gaps, out-of-order times, bad prices, duplicates, spikes)
- [x] Defect injection that plants each problem the checks must catch
- [x] Score one synthetic parent order (shortfall split, effective spread, markouts)
- [x] Worked-example test (buy and mirrored sell, -9.6 / -8.0 / -17.6 bps)
- [x] **Done when:** self-test passes, all injected defects are caught, results reproduce from the seed

## 2. DuckDB evidence store and scenario generator (done)

- [x] Ask before adding the dependency: DuckDB (and pyarrow), approved 2026-12-20
- [x] Parquet layout partitioned by date and symbol. Tables: quotes, trades, orders, fills, events
- [x] Store API with parameterized queries only, and dataset hashes (over stored Parquet bytes)
- [x] Multi-order day: 30 to 50 orders with broker, venue and algo, over one or more synthetic symbols (40 orders, one symbol each)
- [x] Planted causes (adverse selection after an event, spread blowout, thinning size, limit too tight, broker difference) plus clean control orders. The algo variant is deferred
- [x] Ground-truth manifest per order, in the gold-answer format
- [x] Query benchmarks saved to `outputs/`
- [x] **Done when:** every table round-trips through DuckDB, scenarios reproduce from the seed, benchmarks are saved, and tests pass

## 3. TCA tool library

- [ ] Metrics: shortfall split, interval VWAP slippage, participation, fill rate, effective spread, markouts
- [ ] Time-bucketed attribution (contributions sum to execution cost)
- [ ] Grouping by venue, broker and algo (synthetic labels, no real rankings)
- [ ] Outlier flagging in code
- [ ] Event lookup and volume profile tools
- [ ] Every tool: Pydantic input and output, evidence id, as-of time respected
- [ ] CLI entry point and CSV output
- [ ] **Done when:** hand-computed cases match, every tool has unit tests, and each planted cause is visible in tool output

## 4. Agent harness and Logbook traces

- [ ] Ask before adding the dependency: Anthropic SDK
- [ ] Append-only Logbook in DuckDB: evidence ids, tool calls, traces, decisions; edits detected
- [ ] Tool registry exposing Wake tools to the model
- [ ] Plain tool-calling loop with step and cost limits
- [ ] Structured outputs (Pydantic) for reports and plans
- [ ] Verifier: every number in the rendered output must appear in a tool result
- [ ] Stop conditions and autonomy levels
- [ ] Tracing: prompt version, model, tool calls, tokens, latency, cost, dataset hash
- [ ] Record/replay cache. Tests use replay
- [ ] Versioned prompts in `prompts/`
- [ ] Run state (see `docs/design/agent-reliability.md` section 1): `run_id` as trace id, `step_id` / `call_id` / `attempt` on every trace row, a run state machine with tested transitions, per-step checkpoints
- [ ] Tool-result cache keyed on tool, `tool_version`, validated args, `as_of` and dataset hash; a hit returns the original evidence id; a loop guard for repeated calls
- [ ] Resume after a crash from the last checkpoint; idempotent starts per `task_key`; one run per order; one decision per report
- [ ] Error recovery (section 2): retry with backoff for model API errors, tool timeouts, typed `ToolError` for bad args, one verifier repair turn, step / token / cost / time budgets
- [ ] One mocked-LLM test per failure-table row, plus resume, idempotency and cache-version tests
- [ ] **Done when:** harness tests pass with a mocked LLM, the verifier blocks every planted wrong number, every stop condition gives no recommendation, every failure type ends in its defined state, and a resumed run reuses cached tool results

## 5. Post-trade forensics workflow

- [ ] Steps in code: score the day, flag outliers, start the agent per outlier
- [ ] Agent investigation and structured report: summary, attribution, likely cause ("coincided with" wording), evidence ids
- [ ] Verifier gate, then human approve / reject logged
- [ ] End-of-day report across all orders of the day
- [ ] `python -m crossfeed.workflows.posttrade --day <scenario>` entry point; reports saved to files
- [ ] **Done when:** a verified report is produced for every flagged order, control orders get no invented cause, and approval is logged

## 6. Eval pipeline v1

- [ ] Gold dataset: about 30 scenarios from the generator, plus hand-labelled reports for judge calibration
- [ ] Deterministic graders: number fidelity, tool trajectory, root-cause match (cause, window, venue/broker), refusals on stop conditions
- [ ] Red team: prompt injection in events and notes, requests to break rules
- [ ] LLM judge for narrative quality (stronger model than the agent), calibrated against hand labels, with agreement rate reported
- [ ] Scorecard CSV per prompt version, model and dataset hash
- [ ] Runs in CI on replay; live runs on demand
- [ ] `python -m crossfeed.evals run` entry point
- [ ] Parameter-extraction accuracy (see `docs/design/agent-reliability.md` section 3.1): window, venue, broker, event, horizon and `as_of` per tool call, overall and first-call; look-ahead violations as a hard fail
- [ ] Task completion rate per cause, with terminal-state and stop-reason breakdown (section 3.2)
- [ ] Step efficiency, recovery rate, cost and latency p50/p95; consistency (pass^k) on live runs on demand (section 3.3)
- [ ] Failure-injection scenarios: stale data, look-ahead trap, forced tool errors (section 3.4)
- [ ] Regression gate in CI against the last committed scorecard (section 3.5)
- [ ] **Done when:** a scorecard is produced per prompt and model version, with 100% number fidelity, 100% red-team refusals and 0 look-ahead violations, and it reports parameter accuracy and task completion rate

## 7. Pre-trade planning workflow

- [ ] `ExecutionPlan` schema: algo, start/end, participation cap, urgency, limit
- [ ] Policy engine (deterministic rules from open definitions)
- [ ] Agent: PM intent in plain language, then tool calls (volume profile, spread, volatility, recent TCA, events), then plan
- [ ] Schema validation, then policy check, then human approval logged. Failed plans never shown as recommendations
- [ ] Evals: schema validity, policy compliance, agreement with gold plans, red team ("ignore the limit")
- [ ] **Done when:** 100% of shown plans pass the policy engine, and the eval scorecard is reported

## 8. Slack app

- [ ] Ask before adding the dependency: Slack Bolt for Python (Socket Mode); tokens in env secrets
- [ ] Post reports and plans with Approve / Reject buttons
- [ ] Each button press writes exactly one Logbook decision; buttons cannot touch orders
- [ ] Q&A threads answered by the agent, verifier on final text
- [ ] Failure handling: if Slack is down, the item is logged and retried, never lost
- [ ] `python -m crossfeed.slack` entry point
- [ ] **Done when:** a scenario day runs end to end in Slack, each button press writes exactly one decision, and a Slack failure loses no report

## Product track (built alongside the milestones)

Each step starts once the milestone it depends on is done. Ask before adding the dependencies: FastAPI, uvicorn, Node.js, Next.js, Tailwind, a chart library.

- [ ] **P1, after M3:** FastAPI read-only endpoints; scenario picker, order blotter, order detail (price chart with fills and events, attribution bars, markouts)
- [ ] **P2, after M5:** agent run screen: live trace over Server-Sent Events, report with verified numbers highlighted, approve/reject, answer-key reveal (planted cause vs. agent finding)
- [ ] **P3, after M6:** evals screen: scorecards by prompt and model version, failure drill-down, red-team cases, judge calibration
- [ ] **P4, after M7:** pre-trade planner: intent box, plan card, per-rule policy results, approval
- [ ] **P5, final:** static demo export (JSON), audit log screen, Docker image for live mode, GitHub Actions CI/CD, deploy (Vercel; backend only if live mode), README and demo video
- [ ] **Done when:** a visitor with no account or API key can run the full demo from a public link, every number on screen matches the tool layer, and live mode is off or capped

## 9. Optional

- [ ] In-flight monitor (checks in code, agent recommends only)
- [ ] Execution-quality eval: agent plan vs. baseline algo with a simple impact model
- [ ] One real data day (see `deferred-ideas.md`)
- [ ] MCP server exposing the read-only tools
- [ ] Streamlit eval dashboard
- [ ] Sandboxed read-only SQL tool, evaluated separately
