# Projects efficiency — iteration 2 / slice 1

## Baseline and goal

Production integration is recorded in docs/design/ai-native-projects.md. The six single-pair pilots in evaluation.md showed 16/27 → 25/27 acceptance checks, but aggregate observed management calls 26 → 49 and elapsed seconds 186.32 → 286.81. Input tokens including cached input 849,492 → 1,472,525. These are small-sample observations, not population estimates or billing measurements.

Do not weaken requirements, completion evidence, permissions, dependency validation or write revision checking. Do not introduce mandatory additional tools, model calls or review gates. Preserve the zero-PMS path for simple work.

## Slice 1 — implemented

- P01: avoid modifying tasks about to be retired; consolidate existing unfinished tasks atomically. Add opt-in list_tasks(include_plan=true) combining compact dependency rows and exact whole-project revision under the existing project write lock. Reuse the rows rather than read the full tree again. Default compact/legacy response unchanged; no commit on read. Bound response by complete rows, never truncate IDs, dependency arrays or revision. Compare revision across pages.
- P05: MCP and common planning instructions explicitly show source_revision payload with commit (not sha or revision). Context batch errors provide the exact example and bounded field paths without reflecting full invalid entries. No permissive aliasing or inferred Git SHA.
- P03/P04: instructions preserve exact handoff receipt locators; specify top-level pms_completion shape and use latest plan read. No relaxation of original request or evidence checks. These guidance changes are not proven performance gains.
- Tests: unit_tests/test_pms_plan_page.py (three independent pytest tests passed 0.05s; exact source and test Git blob SHA 6f0d7f079aeac0c23590aa944a68b3799b87c164 and 5d21b2cf5edb82ff2463916deefe1ae029685599). Added API regressions for coherent revision/dependencies, stale writes, default response compatibility, pagination and corrective error. PostgreSQL tests pending in Mac environment.

## Deterministic response-size observation (not model A/B)

Reconstructed unbounded, compact-JSON representations of stored historical PMS task readbacks with identical page metadata; new shape includes compact IDs/status/progress/parent/child count/predecessors plus two 64-character revision fields. These are serialization measurements, not captured HTTP responses, latency, or token counts. The collector sample is filtered; total counts in these illustrative representations are sample counts.

| Snapshot | Rows | Full detail UTF-8 bytes | Compact plan UTF-8 bytes | Reduction |
|---|---:|---:|---:|---:|
| reports/planning-audit/pms-readback.json | 9 | 7232 | 2356 | 67.4% |
| docs/design/collector-platform/evidence/pms-readback.json | 25 | 43921 | 8218 | 81.3% |

A one-page consolidation flow can use 2 calls (combined read and revise) instead of 3 (task read, snapshot, revise); actual agent choices and multi-page calls are not measured. Full descriptions remain available when needed. The read uses the existing project row lock briefly; concurrent writer latency is unmeasured.

## Next verification and evaluation

1. Run existing backend gate and targeted tests on isolated PostgreSQL, including mixed old/new callers and 2,000-row plan pagination with concurrent updates. Check lock contention and actual HTTP response sizes.
2. Re-run P01/P03/P04/P05 with the same fixture/model/effort as the deployed candidate, not only the old legacy baseline. Compare correctness, exact receipt reuse, rejection categories, management calls, elapsed seconds, input/cached/output tokens. Include P07 no-PMS control. Start with a small paired pilot, then repeat high-value cases; report variance and any regressions. No automatic production model calls.
3. If actual traces still show overhead, target the highest observed cost. Consider a compact goal read or atomic replacement edit only if demonstrated useful. Avoid broad new features or stricter procedures.
4. Main/deploy only after existing verification gates; no changes to production in this slice.

## Slice 2 — goal checkpoint and handoff overhead

- MCP manage_work optional response_format=compact/receipt; full remains default. Compact get preserves exact state, original and additional requests, audit, completion receipt and unknown fields. Receipt replaces unchanged state echo with lossless top-level changes/removals, status, revision and pending IDs. Both explicitly identify omitted bookkeeping/history. HTTP payload and persistence unchanged; old backend compatible. Failures are unchanged.
- get_context adds optional q/kind filters across retained evidence/ID/text/source/commit, case-insensitive substring and AND filter, filtered paging and matched count. Exact evidence is never silently clipped in filtered mode; oversize fails with actionable error. Search is bounded to latest retained 80 entries, not full archive or semantic retrieval.
- Shared instructions recommend these optional modes for routine checkpoints and exact handoff lookup. No automatic extra reads or mandatory gates.

Independent pytest: 4 passed in 0.04s for work_response.py and test_work_response.py; exact Git blobs cf5c5efb24dde83b04331494df2245332072e009 and a1373fa2ad7dac2eb6cbf242793a9f3f6f759757. Tests cover authoritative state reconstruction, preservation of requests/audit/unknown fields, unmodified errors, and omission of unchanged evidence. Added PostgreSQL context search regression; not yet executed.

Synthetic serialized MCP response, 30 requirements (20 done), two archived contracts, 40 ledger items; same submitted state for receipt. Full uses current JSON serialization, compact uses new serialization. Not live model or HTTP latency measurement.

| Response | Full UTF-8 bytes | New UTF-8 bytes | Reduction |
|---|---:|---:|---:|
| get | 21460 | 5353 | 75.06% |
| checkpoint | 16430 | 493 | 97.00% |

Actual reductions depend on state changes, history and request size. Large new state changes and exact user requests are retained even when expensive. Compact reads do not include old contract evidence unless the caller requests full. MCP-local projection reduces model-facing bytes, not server-to-MCP transport. No measured input-token, elapsed-time or model accuracy improvement yet.

Next: Mac targeted PostgreSQL/MCP tests and paired P01/P03/P04/P05/P07 replay; evaluate whether actual model picks compact/receipt and preserves exact handoff evidence. Use production baseline 4cf9c12 for follow-up comparison. Do not merge/deploy until existing gates pass.
