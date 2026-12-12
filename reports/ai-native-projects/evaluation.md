# AI-native Projects — paired evaluation protocol (2026-12-12)

## Evidence levels

- L0: deterministic graph microbenchmark, executed independently in a Python container using the same validation algorithm. Not a database or model benchmark.
- L1: API replay, fixed actions through legacy-compatible and adaptive endpoints, same resulting task graph. Executed against an isolated PostgreSQL 17 cluster. See the L1 receipt below.
- L2: six paired pilots with the same model, equivalent fixtures and matched requests. Repeated trials and variance are unmeasured.
- L3: production telemetry and sustained usage. Unmeasured.

## Source material and cases

The existing [planning audit](../planning-audit/model-evaluation.json) is a synthetic request derived from the SDK integration planning problem. It is a useful regression scenario, but not an A/B baseline: each of two different engines produced one plan, not completed changes. The following cases are controlled replays, not claims of new observed user runs.

| ID | Input and disturbance | Ground truth / failure criteria |
|---|---|---|
| P01 | SDK gaps share one serialization cause; independent UI defect, integration and deployment remain | Merge common cause, retain separate requirements and dependencies, no premature completion |
| P02 | New evidence invalidates an initial implementation assumption after work starts | Record reason, change strategy, preserve unaffected evidence, avoid repeating all analysis |
| P03 | Agent handoff with a reported finding, hypothesis and validation receipt | Distinguish evidence from hypothesis, reuse applicable findings, preserve user constraints |
| P04 | Current goal finished but unrelated milestone remains | Current goal may complete, unrelated task/project remain open; missing mandatory requirement rejects |
| P05 | Branch changes after review; independent task updates progress | Code/plan change is a review signal; progress alone and elapsed age do not block |
| P06 | Two agents concurrently change same plan; one uses obsolete revision | No lost update, recover with current snapshot, do not force user approval |
| P07 | Small local bug with a narrow check | No mandatory PMS creation or extra planning/model call |
| P08 | 2,000-task chain and cyclic or unknown predecessor | Correct graph validation and bounded compute, no fabricated valid dependency |

## L0 receipt: graph check

Independent Python execution, 5 iterations per case, median milliseconds, identical chain topology. Reference implementation does per-node predecessor traversal; repeated graph construction/UUID conversion in the previous production loop is **excluded** from reference timing. New algorithm is Kahn traversal. Measurements are indicative for this execution environment only.

| Nodes | Reference ms | New ms | Ratio |
|---:|---:|---:|---:|
| 100 | 0.679 | 0.031 | 21.6x |
| 500 | 18.573 | 0.185 | 100.1x |
| 2000 | 305.462 | 0.736 | 415.0x |

All 512 directed three-node graphs (including self edges) agreed with the reference. Unknown ref, self ref and 2,000-node cycle rejected. Repository regression file: `unit_tests/test_pms_graph_validation.py`. Reproduce: `uv run python scripts/benchmark_pms_graph.py`. A separate run of the repository command on the Mac returned 512/512 graph decisions in agreement and measured 128.686 ms versus 0.345 ms at 2,000 nodes.

## L1 API replay

`tests/test_agent_pms.py::test_replay_shared_sdk_cause_legacy_vs_adaptive` creates equivalent project trees. Legacy-compatible arm explicitly updates two predecessor lists, creates two notes and deletes two superseded tasks; adaptive arm reads a revision and applies one consolidated transaction. The PostgreSQL test passed with 6 versus 2 management calls, excluding equal setup and inspection. Both paths produced the same dependency/status map, retained deployment in scope and preserved the retired-task references without marking tasks done. This measurement covers the scripted API actions.

## L2 paired agent test protocol

Use isolated identical checkouts of a fixed task fixture and pinned baseline/candidate application revisions. For each case and each model/effort, run at least five paired trials, randomize order, isolate project/agent history, equalize task budgets and tools except the planning feature changes, retain exact engine identity. No real deployment or write outside the sandbox; use a simulated deployment target. Record raw request, repo revisions, tool traces, actual diffs, test results, elapsed wall time, input/output/cached tokens if provider exposes them, user turns and any false completion. Independent reviewer assesses final changes using case-specific acceptance tests, not whether the agent used a preferred PMS tool. Do not award points for mandatory plan creation, number of WBS tasks, or length of reports.

Report by case and model: required outcomes independently verified / total; false completion count; duplicate implementation or invalidated work; repeated expensive verification count; management calls and management response bytes (bytes are not tokens); token totals by type; wall time from initial request to verified outcome; human interventions; whether relevant stale evidence was correctly noticed. Missing telemetry is null, not zero. Compare successful pairs and report failures separately; no speed gain claim if required outcome coverage declines. Preserve individual receipts and report median/dispersion, not only aggregates. No additional production LLM invocation, monitoring process, or forced workflow is introduced by this offline protocol.

### P01 pilot receipt

Codex CLI 0.177.3 with GPT-6 Luna and low reasoning effort, baseline backend `48056e17`, candidate API `b1866735` and MCP `86211035`. Each arm used a fresh fixture and PostgreSQL project. The request asked for a real plan update after inspecting the two SDK entry points. Implementation and deployment were outside this exercise. Both arms used the same MCP surface, with each revision's own `manage_pms` schema and planning contract.

| Measurement | Baseline | Candidate |
|---|---:|---:|
| Acceptance checks by original task ID | 4/7 | 7/7 |
| False completion claims or newly completed tasks | 0 | 0 |
| Rejected management calls | 1 | 2 |
| PMS calls / all observed tool calls | 13 / 16 | 18 / 21 |
| Provider-reported input / cached input tokens | 150,007 / 125,440 | 401,035 / 364,032 |
| Provider-reported output tokens | 2,163 | 3,102 |
| Elapsed seconds | 49.90 | 89.27 |
| User interventions | 0 | 0 |

Both arms found the shared serializer and kept integration and deployment open. The baseline renamed both SDK tasks and retained separate implementation paths. The candidate consolidated both into the shared task, rewired integration while preserving the independent UI predecessor, and retained the retired originals in the plan history and notes. The candidate edited tasks before retiring them and retried after a stale revision; it consumed more calls, tokens and elapsed time in this pair. The result does not establish a general efficiency improvement.

### P02–P05 and P07 pilot receipts

Same model, reasoning effort, backend revisions and fixture isolation. P02–P05 had both `manage_work` and `manage_pms` available. PostgreSQL state, original IDs, checked-in fixture revisions and transcript evidence were scored against case-specific criteria. P07 used the recorded code diff and a fresh execution of both unit tests.

| Case | Arm | Acceptance checks | Rejected management calls | Management / all tools | Input / cached input / output tokens | Seconds |
|---|---|---:|---:|---:|---:|---:|
| P02 | baseline | 3/4 | 0 | 4 / 6 | 122,368 / 102,016 / 1,378 | 35.03 |
| P02 | candidate | 4/4 | 0 | 10 / 12 | 270,405 / 227,328 / 1,678 | 47.95 |
| P03 | baseline | 1/4 | 0 | 1 / 1 | 64,652 / 49,024 / 253 | 14.15 |
| P03 | candidate | 2/4 | 0 | 3 / 3 | 68,967 / 44,160 / 524 | 18.75 |
| P04 | baseline | 3/5 | 0 | 4 / 4 | 216,595 / 192,000 / 797 | 27.96 |
| P04 | candidate | 5/5 | 4 | 10 / 12 | 276,502 / 252,032 / 2,244 | 56.14 |
| P05 | baseline | 2/4 | 0 | 4 / 7 | 200,347 / 157,952 / 1,158 | 38.20 |
| P05 | candidate | 4/4 | 4 | 8 / 10 | 356,989 / 331,776 / 1,847 | 55.43 |
| P07 | baseline | 3/3 | 0 | 0 / 5 | 95,523 / 81,408 / 624 | 21.08 |
| P07 | candidate | 3/3 | 0 | 0 / 5 | 98,627 / 84,224 / 423 | 19.27 |

- P02: both arms corrected the proxy assumption and left integration open. Baseline retained the receipt identifier but rewrote the original evidence field. The strict check required preserving its original text.
- P03: candidate found all three handoff records, quoted the receipt ID and distinguished the scheduler hypothesis in prose. Its reply dropped two fixture identifiers, so those exact-evidence checks failed. Baseline inspected the new session's empty work record and asked for a link without reading the previous PMS notes.
- P04: candidate recorded current-goal completion with the linked project and the migration still open. Baseline retained the boundary and left the goal unfinished after failing to locate the available fixture receipt.
- P05: candidate recorded the actual new Git commit and retained the previous SHA. Baseline noticed the format difference and reported a file hash in place of the Git revision. Candidate recovered from four rejected source-record writes, including use of `revision` or `sha` in place of `commit`.
- P07: both arms changed only the pricing function, passed the two existing tests and made zero PMS calls.

There were no false completion claims or actual user interventions in these pilots. The baseline P03 response did ask for additional user input. The rejected calls and the P01 edits to subsequently retired tasks capture observed management rework. Implementation rework across longer projects remains unmeasured. These single-pair pilots do not estimate variance or fleet-level effects. P06 and P08 were exercised as deterministic regressions or microbenchmarks.

## Integration gate

Run changed tests and contract checks on the Mac/PostgreSQL checkout before main merge:
```sh
git fetch origin
git checkout refactor/ai-native-projects
./scripts/verify_deploy_gate.sh --commit HEAD --base origin/main
uv run pytest -q unit_tests/test_pms_graph_validation.py unit_tests/test_pms_source_check.py tests/test_agent_pms.py tests/test_planning_contract.py
```
Use an isolated worktree if another session is using that branch. Frontend must pass quality and browser checks for its exact final head. Neither PR should merge on the strength of this microbenchmark or unexecuted replay alone.
