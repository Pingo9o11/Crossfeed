# Design record: pivot to an agentic workflow platform (2026-12-07)

## Decision

Crossfeed changes from a research-heavy execution-intelligence platform (forecasting, paired-replay statistics, alternative data) to an **agentic layer over trade-execution back-office work**. It has two workflows, post-trade TCA forensics and pre-trade plan drafting, built on a typed TCA tool library over DuckDB and measured by an eval pipeline.

## Why

- The goal is to show PMs, analysts and hiring managers an agentic workflow that automates real execution tasks, with AI engineering done properly: tool calling, validated report generation, evals and tracing.
- The old plan put the agent at milestone 7, behind forecasting and statistics work that needed 23+ days of real data and a credible impact model. Data access was the biggest risk to the whole plan.
- Synthetic data with **planted root causes** gives ground truth, which is exactly what agent evals need. The simulation layer becomes a generator of eval scenarios.

## What stays

- Milestone 1 code: synthetic tape, nine quality checks, as-of quote lookup, fill simulator, shortfall, spread and markout kernels, self-test.
- Core rules: the LLM never produces a number; a verifier blocks unverified numbers; detection happens in code; no look-ahead; sign convention; honest "simulated" labels; read-only; retrieved text is data.
- Logbook, which now also stores agent traces. Slack as the delivery and approval channel.

## What changes

| Before | After |
| --- | --- |
| Agent at milestone 7 | Agent harness at milestone 4, first workflow at 5 |
| Real data for 23+ days as milestone 2 | DuckDB store + synthetic scenario generator as milestone 2. Real data is optional |
| Barometer forecasts, alternative-data pipeline | Removed. A static event-calendar tool remains |
| Drydock paired replay, impact model | Optional / deferred |
| Order Watch four checks as the core loop | Post-trade forensics and pre-trade planning as the core. In-flight monitor is optional |
| Faithfulness test on 20 questions | Full eval pipeline: number fidelity, tool trajectory, root-cause accuracy, policy compliance, refusals, red team, calibrated LLM-as-judge |

Removed material is summarised in `../deferred-ideas.md`.

## Alternatives considered

- **Keep the old plan and move the agent earlier.** Rejected: the agent would sit on forecasts and statistics that don't exist yet.
- **Use an agent framework.** Rejected for now: a plain tool-calling loop is easier to test, trace and explain. Revisit only by explicit decision.
- **Let the LLM write SQL against DuckDB.** Rejected for now: typed tools make number fidelity checkable and limit what the model can reach. A sandboxed read-only SQL tool may be added later as a deliberate, evaluated extra.
- **In-flight agent that adjusts parameters autonomously.** Rejected: conflicts with read-only and human approval.

## Trade-offs and risks

- **Synthetic scenarios may be easier than reality.** Eval scores measure the agent on planted causes. They say nothing about real-desk performance, and outputs must say so.
- **Root-cause wording.** Tools show what coincided with a cost, not proof of cause. The agent says "coincided with" unless a tool output establishes the attribution.
- **LLM-as-judge bias.** The judge is used only for narrative quality, never for numbers. It is calibrated against a hand-labelled set, and its agreement rate is reported.
- **Less quantitative depth.** It is partly offset by keeping exact TCA definitions, hand-checked tests, and the option to restore deferred work.
