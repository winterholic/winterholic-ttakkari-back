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

## 2026-12-13 통합 확인

- 배포된 1차 코드 `4cf9c12`를 기준판으로 고정했다. 2차 인계 SHA는 `42914ae`다. 각각 새 PostgreSQL과 API 프로세스를 사용했다. 2차 최종 코드 `152ebf68`에서 PostgreSQL 및 단위 회귀 93건, 사전 배포 게이트의 계약 92건과 변경 테스트 31건을 확인했다.
- 실제 HTTP에서 2,000개 작업과 작업당 최대 30개 선행관계의 UUID를 181페이지에 걸쳐 모두 일치시켰다. 이 스트레스 입력에서 페이지 최대 응답은 15,402바이트, 중앙값은 43.9ms였다. 쓰기가 행 잠금을 쥔 동안 계획 조회가 대기했고, 잠금 해제부터 응답까지 43.4ms 뒤 커밋된 제목과 새 revision을 관측했다. 이 수치는 Mac 한 대의 단일 실행이다.
- 실제 MCP stdio에서 계획 조회의 revision과 데이터베이스를 대조했다. 체크포인트 변경분을 제출 상태에 적용해 compact 조회의 상태와 정확히 일치시켰다. 기존 기본 응답에는 신규 계획 필드가 붙지 않았다.
- 혼합 회귀에서 receipt 테스트가 백그라운드 세션의 커밋도 수집했다. 같은 요청 코루틴의 tree → summary → commit 순서를 검사하도록 한정했다. 실제 코드의 커밋 순서 검증은 그대로 적용한다.

## 실제 호출에서 발견한 병목과 변경

1. Codex P01에서 계획의 구조 해시 `plan_revision`을 쓰기 인자인 `revision`으로 두 번 보냈다. 응답과 요청의 SHA를 대조하니 실제 동시 수정은 없었다. `580a0c8c`에서 이를 구분하는 409 메시지를 추가했다. 해당 해시로 쓰는 요청은 계속 거절한다.
2. 같은 P01을 다시 실행하니 서로 다른 작업의 UUID가 하나로 섞였다. 422 뒤에 같은 잘못된 UUID를 다시 보내거나, 대체 작업을 먼저 고쳐 자신이 읽은 revision을 무효화했다. `152ebf68`은 같은 계획의 `wbs:2.1` 같은 번호를 기존 통합 API가 받도록 했다. 프로젝트 잠금과 revision 검사를 먼저 수행하고 UUID로 해석한다. 기존 UUID 입력, 작업·선행관계 검증, 감사 기록을 보존한다.
3. P05에서 모델이 실제 Git SHA 확인 전에 빈 commit을 제출했다. 공통 HTTP 오류 처리에서 상세 필드 경로가 빠지는 문제를 확인했다. 기존 `code/message`의 message에 길이를 제한한 필드 경로와 예시를 담고, 먼저 Git commit을 확인하도록 안내했다.
4. P04에서 `state.validation[0]`에 문자열 대신 객체를 넣은 422, P03에서 인수인계 답변이 가설의 정확한 표식을 생략한 사례를 확인했다. 입력 배열의 타입과 인수인계 답변에서 유지할 식별자를 명시했다. API 요구와 완료 검증 조건은 유지했다.
