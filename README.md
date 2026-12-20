# Crossfeed

**An agentic layer over trade-execution back-office work for US equities.**

Crossfeed's agents investigate post-trade costs, draft TCA (transaction cost analysis) reports whose numbers are checked against tool output, and turn a portfolio manager's plain-language intent into an execution plan for a human to approve. Agents work only through typed, read-only tools over a DuckDB evidence store. An eval pipeline scores every agent against root causes that were planted on purpose.

> **Status: work in progress.** Milestones 1 and 2 are done. The agent, evals and web app are being built. The screenshots below are a **design mockup with illustrative numbers**, not results.
>
> Crossfeed **never trades and never routes orders**. All data is synthetic and labelled "simulated". Nothing here is investment advice.

---

## How it works

```mermaid
flowchart LR
    S["Scenario generator<br/>synthetic day + planted causes<br/>+ answer key"] --> Q["Ingestion<br/>9 data-quality checks"]
    Q --> DB[("DuckDB<br/>evidence store")]
    DB --> W["Wake<br/>TCA metrics + typed tools"]
    W --> O{"Outlier rule<br/>(in code)"}
    O -- flagged --> A["Navigator agent<br/>Claude, tool-calling loop"]
    A <-->|"tool calls,<br/>evidence ids"| W
    A --> V["Verifier<br/>every number must<br/>appear in a tool result"]
    V -- pass --> H["Human approval<br/>web app / Slack"]
    V -- mismatch --> X["Report blocked"]
    H --> L[("Logbook<br/>append-only audit")]
    S -. answer key .-> E["Evals<br/>graders + calibrated judge"]
    L --> E
```

**Post-trade forensics** (built first)

1. Wake scores every order of the day: implementation shortfall, VWAP slippage, time-bucketed attribution, markouts by venue and broker.
2. A rule in code flags the outliers. The agent never decides what is unusual.
3. For each outlier, the agent calls tools to work out *when* the cost happened, *whether* it coincided with an event, and *which* venue or broker it came through.
4. It writes a structured report. The verifier blocks it if any number is not found in a tool result.
5. A human approves or rejects the report. The decision is written to the Logbook.

**Pre-trade planning** (later)

A PM writes something like "work 50k quietly before the close, stay under 10% of volume". The agent drafts an `ExecutionPlan` (algo, window, participation cap, limit). Deterministic policy rules check it, and a human approves it. An approved plan is only a record: it is never sent anywhere.

## What the agent does, and what it doesn't

| The agent (LLM) | Deterministic code |
| --- | --- |
| Chooses which tools to call and in what order | Computes every number (shortfall, attribution, markouts) |
| Explains the cost in plain sentences | Flags outliers |
| Proposes a likely cause and follow-ups | Verifies every number in the report |
| Drafts an execution plan from PM intent | Enforces the policy rules (price limit, participation cap, restricted list) |
| Stops with no recommendation when evidence is thin | Logs every run, tool call and human decision |

**Model:** Claude, through the Anthropic Python SDK, in a plain tool-calling loop with no agent framework. Models are set in config, not in code. The planned default is `claude-opus-5-5` for the agent. The LLM judge in the evals uses a stronger model than the agent (planned: `claude-fable-5-2`). Cheaper models will be compared on the same eval scorecard before anyone swaps them in. Tests and CI replay recorded responses, so they make no API calls.

## Screens (mockup)

The product runs in two modes:

- **Demo mode:** precomputed results served as static files. It needs no backend and no API key.
- **Live mode:** a FastAPI backend runs the agent on request.

<table>
<tr>
<td width="50%"><b>Order blotter</b>: every order scored, outliers flagged by rule, control orders marked<br/><img src="docs/images/blotter.png" alt="Order blotter mockup"/></td>
<td width="50%"><b>Agent run</b>: tool-call trace, verified report, approve / reject, answer key revealed<br/><img src="docs/images/agent-run.png" alt="Agent run mockup"/></td>
</tr>
<tr>
<td><b>Pre-trade planner</b>: PM intent to execution plan, with policy checks and a blocked red-team request<br/><img src="docs/images/planner.png" alt="Pre-trade planner mockup"/></td>
<td><b>Evals</b>: scorecard with gates, prompt versions, judge calibration, failures to review<br/><img src="docs/images/evals.png" alt="Evals mockup"/></td>
</tr>
</table>

*All numbers in these screens are placeholders for layout. Nothing has been measured yet.*

## Ground rules

- **The LLM never produces a number.** Every figure comes from code and links to an evidence id.
- **No look-ahead.** Lookups are as-of only: a record can be used only if it was received at or before the time being analysed.
- **Read-only.** No tool can place, amend or cancel an order.
- **Careful causal language.** The agent says a cost "coincided with" an event unless a tool shows the attribution.
- **No capability claim without an eval.** Any claim about how well an agent works cites a scorecard tied to a prompt version, model and dataset hash.

## Roadmap

| # | Milestone | Status |
| --- | --- | --- |
| 1 | Synthetic tape, ingestion with 9 quality checks, scored parent order | ✅ Done |
| 2 | DuckDB evidence store, multi-order scenario days with planted causes and control orders | ✅ Done |
| 3 | Typed TCA tool library with evidence ids | ⏳ Next |
| 4 | Agent harness: tool loop, verifier, stop conditions, tracing, record/replay | Planned |
| 5 | Post-trade forensics workflow | Planned |
| 6 | Eval pipeline: number fidelity, tool trajectory, root-cause accuracy, red team, calibrated judge | Planned |
| 7 | Pre-trade planner and policy engine | Planned |
| 8 | Slack app with Approve / Reject | Planned |
| P1–P5 | Web app (Next.js) and API (FastAPI), static demo, CI/CD, deploy | Planned, alongside |

The detailed tracker is in [`docs/PLAN.md`](docs/PLAN.md), and the reasons for the current direction are in [`docs/design/pivot.md`](docs/design/pivot.md).

### What Milestone 1 already does

- Generates a reproducible synthetic top-of-book tape (quotes and trades) with event, publish and receive timestamps.
- Runs 9 data-quality checks (record checks, then sequence checks) that flag and drop bad rows and never repair them. Fault injection with a ground-truth list checks the checks: 14 of 14 planted faults caught, 0 false alarms.
- Looks up quotes point-in-time, by receive time.
- Simulates TWAP fills for a parent order and scores it: implementation shortfall (split into execution and opportunity cost), effective spread and signed markouts.

## Quick start

Requires Python 3.11 or later.

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest                        # run the tests
.venv/bin/python -m crossfeed.selftest             # milestone-1 self-test
.venv/bin/python -m crossfeed.wake --order ORD-1   # score the demo order, writes outputs/*.csv
```

## Stack

- **Now:** Python, numpy, pandas, Pydantic, pytest, DuckDB over Parquet (pyarrow).
- **Planned:**
  - Agents: Anthropic SDK (Claude).
  - Product: FastAPI with Server-Sent Events, and Next.js, React and Tailwind.
  - Delivery: Slack Bolt, GitHub Actions, Vercel (frontend) and Docker (backend).

## Repository layout

```text
crossfeed/
  core/        shared types: orders, fills, tape schema, point-in-time quotes
  simulation/  synthetic tape, orders, fills, planted defects (and later, scenarios)
  data/        ingestion and quality checks (later, the DuckDB store)
  wake/        TCA metrics (later, typed tools)
  pipeline.py  wires simulation -> data -> wake
tests/         one test file per package
docs/          PLAN.md, design records, deferred ideas, images
```

---

*Synthetic data only. Not investment advice. Crossfeed never trades.*
