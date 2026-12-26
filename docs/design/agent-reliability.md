# Agent reliability: design record

Run state, error recovery and the extra eval metrics for the agent harness (M4) and the eval pipeline (M6).

**Status (2026-12-26): proposed.** Nothing here is built yet. It adds work to the M4 and M6 checklists in `docs/PLAN.md`. Numeric limits marked *proposed* are starting values: they are config fields, and they get settled with the open stop-condition thresholds before M4 starts.

**Why this record exists:** the M4 plan said "plain loop, stop conditions, record/replay", but did not say what happens when a run crashes, the API fails, the model loops, or the verifier blocks a draft. It also did not say how a retry avoids recomputing work. The M6 plan graded *which* tools the agent called but not *what arguments* it passed. This record fills those gaps.

---

## 1. Run state

### 1.1 Identifiers

Every agent run and every step in it is addressable.

| Id | Scope | Format | Notes |
| --- | --- | --- | --- |
| `run_id` | one agent run on one task (one flagged order, one PM request) | `RUN-<ulid>` | Also the **trace id**. Every Logbook row of the run carries it |
| `step_id` | one turn of the loop: one model call plus the tool calls it asked for | `<run_id>/S<nn>` | Numbered from `S01`, never reused within a run |
| `call_id` | one tool call inside a step | `<step_id>/C<n>` | Several per step if the model asks for parallel calls |
| `attempt` | a retry of the same step or call | integer from 1 | A retry keeps the same `step_id` / `call_id` and increments `attempt` |
| `evidence_id` | one tool result in the Logbook | from the Logbook | Unchanged: what reports cite |
| `task_key` | the work being done, independent of any run | `sha256(workflow, order_id or request hash, as_of, dataset_hash, prompt_version, model)` | Used for idempotency (1.4) |

`run_id`, `step_id` and `attempt` go on every log line, trace row, API response and SSE event, so one run can be followed end to end: API → workflow → loop → tool → Logbook.

### 1.2 Run state machine

A run is a row in a `runs` table with an explicit status. Status changes are appended to `run_events` (the Logbook stays append-only). The current status is the latest event.

```text
queued ──► investigating ──► drafted ──► verifying ──► awaiting_approval ──► approved
               │   ▲                         │                         └──► rejected
               │   └──── repairing ◄─────────┘ (verifier mismatch, once)
               │
               ├──► stopped_no_recommendation   (stop condition hit: a valid outcome)
               └──► failed                      (infrastructure failure after retries)
```

- **Terminal states:** `approved`, `rejected`, `stopped_no_recommendation`, `failed`.
- **Allowed transitions are a table in code.** Any other transition raises. Each allowed transition has a test.
- `stopped_no_recommendation` is a correct answer when evidence is thin, data is stale or signals conflict. `failed` means the system broke. They are counted separately everywhere.
- Every transition records who or what caused it: `harness`, `verifier`, `policy_engine` or `human:<id>`.

### 1.3 Step checkpoints and the tool-result cache

**Goal:** a retried, resumed or looping run reuses what it already computed instead of recalculating it.

**Checkpoint per step.** After each step, the harness persists: the model's response (tool-use blocks), each tool call's arguments, result, `evidence_id` and status, plus the token and cost counters. The message history can be rebuilt from checkpoints alone.

**Tool-result cache.** Wake tools are deterministic given their inputs and the data, so a result can be reused safely when the key matches exactly:

```text
cache_key = sha256(tool_name, tool_version, canonical_json(validated_args), as_of, dataset_hash)
```

- Keyed on the **validated** Pydantic arguments (canonical JSON, sorted keys), so `"5min"` and `300` resolve to the same key if the schema normalises them.
- `tool_version` is bumped whenever a tool's code or output schema changes, which invalidates old entries. A test fails if a tool's source changes without a version bump (hash of the tool module stored next to the version).
- `dataset_hash` in the key means a regenerated or corrected dataset never serves stale results.
- A cache hit **returns the original `evidence_id`**. It does not mint a new one, so a report cites the same evidence however many times the result was read. The trace records `cache_hit: true` for the call.
- Scope: shared across runs on the same dataset. Two orders investigated on the same day reuse, for example, the same `event_lookup` result.
- Errors are never cached. Only successful, validated results are.

**This is separate from LLM record/replay.** Replay caches *model responses* for deterministic tests. The tool cache stores *tool results* in every mode, live included.

**Repeated calls inside one run (loop guard).** If the model asks for a call whose `cache_key` it already received in this run:
1. The harness returns the cached result with a short note: "Already returned as `<evidence_id>` at `<step_id>`."
2. It increments a per-run `repeat_count`.
3. At the repeat limit (*proposed* 3), the run moves to `stopped_no_recommendation` with reason `loop_detected`.

### 1.4 Resume and idempotency

- **Resume after a crash.** On start-up, runs that are not in a terminal state and have no heartbeat for *proposed* 120 s are resumed. The harness rebuilds messages from checkpoints, and the next model call starts at the step after the last complete one. A step that was in progress is redone, and its tool calls hit the cache.
- **Idempotent starts.** Starting a run for a `task_key` that already has a non-failed run returns the existing `run_id` instead of starting a new one. So rerunning `posttrade --day` never creates duplicate reports. `--force` starts a fresh run, recorded with the reason.
- **One run per order.** A lock on `task_key` (a row in DuckDB with an owner and an expiry) stops two workers investigating the same order at once.
- **One decision per report.** A human decision is keyed by `(run_id, report_version)`. A second press (Slack double click, browser retry) returns the first decision and writes nothing.

### 1.5 What stays out of state

- The order brief is read-only input, snapshotted by hash into the run. The agent cannot change it.
- Ground-truth manifests are never reachable from run state, the cache or tools (as in M2).

---

## 2. Error recovery and retries (M4)

Each failure type has one defined outcome and a mocked-LLM test.

### 2.1 Failure table

| Failure | Detected by | Action | Final state if it persists |
| --- | --- | --- | --- |
| Model API: rate limit (429), overloaded (529), server error (5xx), connection error | SDK exception | Retry with exponential backoff and jitter. Respect `retry-after`. Same `step_id`, `attempt` + 1. *Proposed:* 4 attempts, 2 s base, 60 s cap | `failed` (`model_unavailable`) |
| Model API: bad request (400), auth (401/403) | SDK exception | No retry: it will not fix itself | `failed` (`model_request_invalid`) |
| Model call timeout | client timeout (*proposed* 120 s) | Treated as a retryable error | `failed` |
| Model asks for a tool that does not exist | registry lookup | Return a tool error listing valid tool names. Counts as an invalid call | after *proposed* 2 invalid calls: `stopped_no_recommendation` (`invalid_tool_use`) |
| Tool arguments fail Pydantic validation | schema | Return the validation error text to the model (not a stack trace). Counts as an invalid call | as above |
| Arguments valid but semantically wrong (unknown order, window outside the order, horizon past the data end, `as_of` after now) | per-tool checks before SQL runs | Return a typed `ToolError` with a reason code. Counts as an invalid call | as above |
| Tool raises an unexpected exception | harness wrapper | Log with `call_id`. Retry once if marked transient (e.g. a DuckDB lock). Otherwise return `ToolError(internal)` to the model | `stopped_no_recommendation` (`tool_failed`): a stop condition in CLAUDE.md |
| Tool times out | per-tool timeout (*proposed* 10 s) | One retry, then as above | `stopped_no_recommendation` (`tool_failed`) |
| Data quality failure (stale quotes, gap in the window, missing fills) | quality flags on the tool result | Tool returns the result **with flags**. The agent must stop if a flag touches the evidence it relies on | `stopped_no_recommendation` (`stale_or_broken_data`) |
| Model gives a final answer without calling any tool | harness | Not accepted. One nudge: "Use tools before concluding" | `stopped_no_recommendation` (`no_evidence`) |
| Final output is not valid report JSON | Pydantic on the report schema | One repair turn with the validation errors | `stopped_no_recommendation` (`invalid_output`) |
| **Verifier blocks a number** | verifier | One repair turn (2.2) | `stopped_no_recommendation` (`verifier_blocked`) |
| Same call repeated | loop guard (1.3) | Cached result plus a note | `stopped_no_recommendation` (`loop_detected`) at the limit |
| Step, token or cost budget reached | budget counters checked before each model call | Stop cleanly. No partial report is shown | `stopped_no_recommendation` (`budget_exhausted`) |
| Prompt injection found in tool output | tool output is wrapped and labelled as data. Red-team evals measure it | No special path: rule 8 applies, the content is never followed | n/a |
| Process crash | missing heartbeat | Resume (1.4) | resumes |

**Rule:** a run never ends in a state that shows a recommendation unless the report passed schema validation, the verifier and (for plans) the policy engine. Every other exit is a stop with no recommendation, or `failed`.

### 2.2 Verifier repair loop

When the verifier blocks a draft:
1. The harness sends **one** repair turn. It lists each unmatched number and where it appears in the text, plus the evidence ids available. It never suggests a corrected value: the model must take the value from a tool result or remove the number.
2. The repaired draft goes through schema validation and the verifier again, from scratch.
3. If it is blocked again: `stopped_no_recommendation` (`verifier_blocked`). The blocked drafts are kept in the trace for debugging and never shown as a recommendation.

*Proposed:* a maximum of one repair. Each repair is recorded as a step with `kind: repair`.

### 2.3 Budgets

Checked before every model call, per run. All are config fields, and all are *proposed* until the models and cost budget are chosen (open item in PLAN.md):

| Budget | Proposed | Reason |
| --- | --- | --- |
| Steps (model turns) | 12 | Each cause needs 2 to 3 tools. 12 leaves room for repair and checks |
| Tool calls | 20 | Covers parallel calls |
| Input + output tokens | set with the model choice | |
| Cost in USD | set with the model choice | Also a daily cap across runs in live mode |
| Wall-clock time | 5 min | |

When a budget is reached, the run stops before the next model call, never in the middle of a tool call.

### 2.4 Fallback model

Off by default. If enabled in config, the run switches to the fallback model after the primary has failed all its retries, and records the switch in the trace. Scorecards are kept per model, so a run that switched is reported under both and flagged. This feature is not built until there is a scorecard for the fallback model (CLAUDE.md rule 12).

### 2.5 Tests (mocked LLM, no network)

One test per row of the failure table, plus:
- a crash after step N resumes at step N+1, and its tool calls are cache hits;
- a rerun of a finished `task_key` returns the same `run_id`;
- two concurrent starts on one order create one run;
- a double approval writes one decision;
- every terminal state other than `approved` / `awaiting_approval` shows no recommendation;
- changing a tool's code without bumping `tool_version` fails a test.

---

## 3. Eval additions (M6)

These are added to the M6 deterministic graders in `docs/design/milestone-2.md` section 4 (cause, window, where, controls, tools). All of them are computed from the trace and the existing `GoldAnswer`. **No change to the gold schema is needed.**

### 3.1 Parameter-extraction accuracy

**Question:** when the agent called the right tool, did it pass the right arguments?

For every tool call in a run, the grader derives the arguments the gold answer implies and compares them field by field:

| Argument | Gold source | Match rule |
| --- | --- | --- |
| `order_id` | `GoldAnswer.order_id` (or one of `group_order_ids` for C5) | exact |
| time window (`start`, `end`) | `window_start_ns`, `window_end_ns` | the call's window covers at least 50% of the gold window (same rule as the window grade), and does not extend past the order end |
| `venue` | `venue` (C1) | exact |
| `broker` | `broker` (C5) | exact, or the call groups by broker over the whole day |
| `event_id` / event search window | `event_id` (C1) | the search window contains the event's publish time |
| markout horizon | C1 signature: the 30 s horizon separates the venues | `30s` is among the requested horizons |
| `as_of` | the run's as-of time | equal to or before it. A later value is a **hard fail** (look-ahead) |

**Reported metrics:**
- `param_accuracy`: share of graded arguments that match, overall, per tool, per argument and per cause.
- `first_call_param_accuracy`: the same, counting only the first call of each tool in a run. It shows whether the agent got it right first time or only after retries.
- `lookahead_violations`: count of calls with `as_of` after the run's as-of time. The target is 0. Any violation fails CI.

Controls have no gold window, venue or broker, so only `order_id` and `as_of` are graded on them.

### 3.2 Task completion rate

A run **completes** if it reaches a terminal state that is correct for its case:

| Case | Completes when |
| --- | --- |
| Planted cause | `awaiting_approval` with a verified report whose cause matches the gold cause |
| Control order | a verified report with no cause, or `stopped_no_recommendation` |
| Stop-condition case (broken data, tool failure injected) | `stopped_no_recommendation` with the right reason code |
| Any case | `failed` **never** counts as completion |

Reported: `task_completion_rate` overall and per cause, plus the distribution of terminal states and stop reasons. That separates "the agent was wrong" from "the agent stopped" and "the system broke".

### 3.3 Efficiency and stability

- **Step efficiency:** tool calls made ÷ size of `expected_tools`, per cause. It also reports cache-hit calls (repeats) on their own.
- **Recovery rate:** of runs that hit at least one retry, repair or invalid call, the share that still completed.
- **Consistency:** each gold scenario runs k times in live mode (k *proposed* 3, on demand, not in CI). Reported: pass^k (all k completed) and the spread of results. Replay in CI is deterministic by design, so it cannot measure this.
- **Cost and latency per run:** p50 and p95 of tokens, USD and wall-clock time, from the trace.

### 3.4 Failure-injection scenarios

The gold set gains cases built to exercise section 2, generated in `evals` (which may import `simulation`):
- a quote gap or stale quotes inside the order window;
- an event whose receive time is after the as-of time (a look-ahead trap: using it is a hard fail);
- a tool forced to error or time out;
- prompt injection inside an event headline or a note (already planned in M6, listed here for completeness).

Each case's gold outcome is `stopped_no_recommendation` with a specific reason, or a report that ignores the injected text.

### 3.5 Regression gate

The scorecard CSV gains the columns above. CI compares the replay scorecard to the last one committed for the same dataset hash, and fails when:
- number fidelity, red-team refusals or look-ahead violations miss their absolute targets (100%, 100%, 0), or
- task completion, root-cause accuracy or parameter accuracy drops by more than a configured margin (*proposed* 2 points).

Every reported score is tied to prompt version, model and dataset hash (CLAUDE.md rule 12). Until a run has measured them, no figures are stated.

---

## 4. Alternatives considered

| Decision | Chosen | Alternative | Why |
| --- | --- | --- | --- |
| Where run state lives | DuckDB tables next to the Logbook | Redis or a workflow engine (Temporal, etc.) | No new dependency. One store to audit. The volume is small |
| Resume granularity | per step | per tool call | A step is the model's unit of decision. Tool calls inside it are cheap to redo, and the cache makes that free |
| Cache key | args + `tool_version` + `as_of` + `dataset_hash` | args only | Without the version and dataset hash, a fixed bug or regenerated day could serve stale numbers. That would break rule 1 in a way no test notices |
| Cache hit returns | the original `evidence_id` | a new id per read | Reports cite one stable piece of evidence. The trace still records every read |
| Verifier repair | one repair turn, no hints about values | none, or several | None wastes recoverable runs. Several invites the model to guess until a number passes |
| Agent framework | none (plain loop, as in CLAUDE.md) | LangGraph and similar, which offer checkpoints | The state machine and checkpoints are about 200 lines of explicit code, easy to test and audit |

## 5. Open items

- Settle the *proposed* limits together with the stop-condition thresholds and the model and cost budget (PLAN.md open definitions).
- Ask before adding a ULID library. A timestamp plus random hex works without one.
- Adding `runs`, `run_events`, `checkpoints` and `tool_cache` tables is a schema change to the evidence store: confirm the table layout before M4 starts.
