# Usage & Account Management V2 — 실행 계획
2026-12-13 · 상태: 진행 중 · Front: winterholic/winterholic-ttakkari-front

## 목표 및 범위
Codex, Claude Code, Antigravity의 다중 계정 사용량·인증·비정기 초기화를 안정적으로 관리한다. 화면 조회와 외부 측정을 분리하고, 계정이 많아도 정보 과부하와 실제 렌더링 부하를 줄인다. 다른 엔진의 기존 계약은 보존한다. 새 Redis/Celery 인프라는 도입하지 않는다.

## 현행 코드 확인
- runs/usage.py: 기존 계정/engine/config_dir single-flight 및 bounded timeout 재사용. 인증 갱신·실패·관측 시각과 캐시 세대를 감사.
- runs/usage_collector.py: 순차 수집, Codex는 subscription timer에 위임. Antigravity는 중복 경로. 일반 수집과 구독 활성화는 별도 책임.
- runs/subscription_monitor.py 및 subscription_policy.py: 12시간 기본 확인, 예정 초기화 10초 후 확인, durable dispatch fence. 자동 활성화/유료 크레딧 사용은 관측과 분리하고 기존 중복 방지 보존.
- runs/usage_store.py: reset timestamp가 동일한 비정기 감소도 추세 계산 경계로 처리.
- api/accounts.py: 기존 cached endpoint 재사용; live GET/POST 호환성 유지하면서 UI 경로를 읽기 전용 snapshot으로 이전.
- Front UsageDialog/SubscriptionRow: 계정별 live polling과 숨은 설정 polling, 개인/업무 계정 중복 렌더, 자동 관리 섹션 과밀.

## 작업 패키지 (완결 수직 단위)
- [x] U01: 비정기 사용량 감소 시 과거 추세 오염 차단 코드 및 회귀 테스트 작성.
- [ ] U02: 수집 스케줄러를 단일 read-only coordinator로 통합. Codex 공식 read RPC/Claude/Antigravity adapter, 계정별 single-flight 재사용 및 공급자/전체 동시성 제한, 재시작 복원, 오래된 계정 우선. 기존 auth/usage API 계약 및 AGENTS 준수.
- [ ] U03: 정상 유휴 30분 이내, 작업 중 5분, 고사용량 5분, 한도 도달 10분, reset +30초 확인. 지터는 SLA 상한을 넘기지 않도록; 429 Retry-After 우선. 실패 백오프 1/5/15/30분, auth_required 별도. 설정 마이그레이션과 기존 운영값 확인.
- [ ] U04: 관측/실패 시각·계정 세대·source authority 분리, 오래된 응답/재시작 DB 샘플이 최신 상태 덮어쓰기 금지. 실패 시 마지막 관측 유지, reset 지나도 0% 합성 금지. provider window 단위 reconciliation, reset/한도 조정/정정 구분, quota wait 재평가.
- [ ] U05: Codex read-only RPC 정기 조회, CLI-owned token refresh, 구독 활성화·reset credits 별도 명시적 동작; 불필요한 inference 금지. Claude CLI 인증 복구 비용과 정책 검증, 만료/429/네트워크 구분. Antigravity profile/keychain principal 격리 및 모델 그룹별 quota/credit 단위, 타임아웃 child cleanup.
- [ ] U06: 비동기 refresh enqueue 계약 및 snapshot 버전/관측 시각. cached GET만 목록 렌더에 사용; 필요 시 기존 SSE에 변경 이벤트 병합 또는 단일 폴링. 수동 갱신은 bounded queue로 합류.
- [ ] U07: Front compact overview, provider/search/pool/status filter, 비활성 접기, 우선순위 보존, 선택 계정 detail panel, 설정/진단 lazy mount, 좁은 화면 대응. 기존 활성화·크레딧·모델별 한도·Qwen·개인/업무 모드 보존.
- [ ] U08: 운영 지표 last_success/last_attempt/next_due, queue depth, duration, error kind, provider success rate; 정상 계정 2h 지연 경고/24h 알림, 민감 정보 제외.
- [ ] U09: 테스트 및 실기기 운영 검증. 네트워크/인증/429, 계정 변경 중 조회, 공급자 비정기 reset, disabled account, 동시 갱신, slow account, 재시작, quota wait, 오래된 응답, CLI 종료, 다중 계정 isolation; 72h soak. 공급자가 제공하지 않는 관측은 unknown 표시.

## 성능/완료 기준 (목표, 미측정)
캐시 API p95 <=200ms, 초기 표시 <=500ms, 중복 수집/계정 인증 충돌/잔존 CLI 0, 정상 조회 가능 시 비정기 reset 30분 내 반영. 기존 작업 실행 지연과 CPU/메모리 비교. 공급자 상태 불량/재로그인 필요 시 freshness 보장 대신 명확한 상태 및 재시도. 
CI/실기기 결과 없이 완료 표시하지 않는다. U01은 코드/테스트 작성 완료이며 실행 검증은 아직 수행하지 않았다. 자동 활성화 정책과 외부 서비스 호출 변경은 fixture 및 Mac 검증 후 통합한다.

## 2026-12-13 — U02 first slice
- [x] Collector uses provider-serialized lanes with a global limit of three simultaneous reads; independent provider failures do not stop other reads. Tick overlap serialized, production scheduling uses completion time, quota-wait reconsideration coalesced once per batch.
- [x] Enabled Codex accounts have independent read-only RPC observations (30m idle/5m busy, negative jitter); same account RPC is shared with existing durable subscription check. Existing activation timer and dispatch fence unchanged. Legacy live HTTP read path remains separate until U06; global limit applies to collector only.
- [ ] Full coordinator lifecycle, persisted read schedule, identity-change fence, per-provider Retry-After and UI enqueue still pending. Other providers retain configured periods. Test execution and runtime validation pending.

## 2026-12-13 — U04/U05 partial: freshness and auth recovery
- [x] Account-local observation generations fence in-flight legacy reads and Codex RPC publication after forget; account profile change/delete invalidates local cache and blocks reseeding pre-invalidation timestamps in the same process.
- [x] Failed Claude/Codex reads and timeouts preserve last observed windows/time, show error and disable current headroom. Late older observation cannot replace a newer value. Exhaustion uses selected current observation instead of unioning obsolete stream limits.
- [x] Claude 401/missing token marked separately; 429 Retry-After is carried as typed duration and collector respects it even when reset is due. Codex read-only auth recovery is coalesced and cooldown-limited. Explicit login-check clears auth failure only on successful provider observation.
- [ ] Persistent cross-process identity fence, in-flight DB history write fence, provider-specific Retry-After beyond Claude, per-window provenance and same-profile external identity change remain. Legacy caller fanout still separate. Test execution and Mac validation pending.

## 2026-12-13 — U06 first slice
- [x] Durable PostgreSQL AppSetting per-account refresh request with coalescing token and conditional acknowledgement. Existing active-generation usage maintenance consumes it; 429 retains the request and honors in-process Retry-After. Account deletion removes pending work. No new broker/migration.
- [x] GET /api/accounts/usage/snapshot returns cached rows and pending flags; POST /api/accounts/usage/requests returns 202 with accepted ids, no provider I/O. Explicit disabled account refresh does not enable it; bulk defaults to enabled accounts. Old API contracts retained.
- [ ] Snapshot versions, persistent retry deadlines, cross-process failure observation, legacy API/global rate gate, explicit quota-cooldown reconciliation and real Mac/CI tests remain. Existing local identity checks are still performed by serialization, not provider network requests.

## 2026-12-13 — U08 first slice
- [x] Durable per-account collector health (last attempt/success, next due, retry deadline, consecutive failures, duration, categorized outcome). Restore schedule and Retry-After on collector recreation; fingerprint profile before restoring or saving. Deleted/reassigned account health cleared. No raw errors or credentials in diagnostics.
- [x] Snapshot includes health and 2h delayed / 24h critical freshness classification; failure category survives API restart even with only successful usage samples in history. Codex normal 30m idle interval no longer conflicts with 15m general stale threshold.
- [ ] Active-provider read tracking/heartbeat, persistent full account identity/history fence, notification delivery, aggregate metrics, operational soak and CI remain. Diagnostic freshness uses actual cached observation time, not assumed success. Existing queue and subscription behavior retained.

## 2026-12-13 — U03/U04/U05 recovery hardening
- [x] A reset boundary triggers at most one expedited observation per account until a new measurement; failed reads respect backoff. Busy transition can shorten idle scheduling; AGY group windows affect polling pressure. 429 without Retry-After honors ordinary backoff, with Retry-After retains durable pending request; legacy Claude usage_for respects explicit in-memory Retry-After too.
- [x] Common Codex freshness policy for UI and routing; failed/unauthenticated observations excluded from headroom; quota cooldown recovery rejects auth-failed account and session-log/unknown sources. Existing queued-run reconciliation remains lease-safe.
- [x] AGY child cleanup on cancellation, fail-closed managed profile cache, auth failure category survives retained window. History persists a quota decrease even inside dedup interval and fences queued local history writes. Separate eviction from identity invalidation; only successful explicit reset invalidates quota cache. Tests authored.
- [ ] Durable cross-process account identity and history commit fence, same-path identity replacement, provider-wide throttling and complete auth recovery remain. No actual provider/model calls during development; no test execution yet.

## 2026-12-13 — durable profile boundary and opt-in alerts
- [x] DB invalidation epoch on profile edit, synced on snapshot/active generation history reload/production collector tick. History inserts serialize with account row lock, reject pre-epoch measurement/read-start and mismatching live-read origin. Queue/health discarded on profile edit. No schema migration.
- [x] Hourly independent maintenance scan emits at most one aggregated daily 24h stale notification (UTC day), including never-observed enabled accounts older than 24h. Existing preferences expose a separate opt-in (default off); no raw errors or account identifiers in push text. Notification dedupe now suppresses repeated delivery as well as inbox insert.
- [ ] Stream events from old running sessions without origin metadata and same-directory external identity changes are not fully fenced; old process memory is synchronized at existing boundaries, not instantly. Backend tests require Python 3.13+/isolated PostgreSQL and Mac CLI checks. No live alert delivery tested.

## Verification gate (2026-12-13)
- [x] Added isolated regression command `bash scripts/check_usage_v2.sh` (unit and PostgreSQL integration suites in separate pytest processes); deliberately unsets external DB and provider auth env. On Mac use repository's slot wrapper: `uv run python scripts/pytest_slots.py -- bash scripts/check_usage_v2.sh`. PG17+pgvector from existing host setup, or explicitly set TTAKKARI_TEST_PG_BIN. No deploy or real subscription activation.
- [x] Added tests for late epoch sync, preserving proven post-boundary observation, deduplicated opt-in alert delivery; identity boundary checked before history dedup.
- [ ] GitHub Linux hosted validation (if workflow permission available), Mac targeted run, UI device smoke/real provider and 72h soak remain required. No measured latency or pass results at this point.

### First hosted verification result
Commit 3776ae5: both push and PR CI installed Python/locked dependencies and PostgreSQL successfully. Unit suite: 115 passed, 2 failed. Integration suite did not run because the original shell command stopped on unit failure. Failures: Copilot RPC failure fixture attempted the production Mac TMPDIR before reaching mocked RPC; inventory test could not import scripts when pytest was invoked via console entrypoint. Corrected fixture boundary (no host orphan reaper or production TMPDIR) and use python -m pytest. Both suites now execute independently while retaining a nonzero gate if either fails. Awaiting new CI evidence.

### Second hosted verification result
85e04ab: 117/117 unit tests passed; 138/139 isolated PostgreSQL integration tests passed. Remaining failing sink test supplied None as the config root for claude-2, although its DB profile has an explicit directory. The new durable identity fence correctly rejected the observation. Updated fixture to explicitly assert rejection for the wrong root and then persist the correct-root observation. No production identity fence weakened. Frontend quality passed; Chromium browser passed; WebKit mobile chat S3 reported 39px anchor jitter. Chat-scroll code is unchanged on the usage branch; retry WebKit before assigning causality or changing unrelated scroll logic. Reverification pending.

## Mac 실환경 검증: 실계정·CLI (2026-12-13, 부분 완료)
환경: Mac Studio, HEAD 542037f0 기준 worktree, 격리 백엔드. 운영 백엔드·운영 DB·launchd·실행 중 에이전트는 건드리지 않았다. 제품 코드 변경 없음(실측으로 확정한 제품 결함 없음).

### 1. 격리 기동 방법(실행·확인함)
- 격리 PostgreSQL 17 + pgvector 0.8.7을 `/tmp/ttk-usage-live/data`에 initdb, 포트 55432(127.0.0.1)로 기동. macOS에서는 `LC_ALL=en_US.UTF-8` 없이 `pg_ctl start`가 "postmaster became multithreaded during startup"으로 실패한다.
  `LC_ALL=en_US.UTF-8 pg_ctl -D /tmp/ttk-usage-live/data -o "-p 55432 -c listen_addresses=127.0.0.1 -c unix_socket_directories=/tmp/ttk-usage-live/sock -c fsync=off" start`
- DB `ttk_usage_live` 생성 후 `uv run --locked python -m ttakkari.cli migrate`(0080까지 적용 확인).
- 환경은 `tests/conftest.py`와 같은 격리 값(`TTAKKARI_NO_ENV_FILE=1`, 별도 `TTAKKARI_HOME`, 보조 루프 0, `TTAKKARI_USAGE_POLL_SECONDS` 기본 300으로 수집기 켬). 운영 포트 8791과 다른 18791로 기동:
  `uv run --locked python scripts/usage_live/launch.py 18791`
- `scripts/usage_live/launch.py`는 운영 포트·`ttakkari` DB를 거부하고, 모든 하위 프로세스와 httpx 요청을 JSONL로 남긴다(토큰·경로 원문 없이 해시 8자리). 허용 밖 호출은 실행하지 않는다: claude 등 추론 가능 CLI, `codex app-server` 이외의 codex 호출, `agy --print /usage|/credits` 이외의 agy, 공급자 사용량 GET 이외의 HTTP(reset credit consume 같은 POST 포함).
  - 주의: uvicorn[standard]는 uvloop를 써서 asyncio 하위 프로세스가 `subprocess.Popen`을 거치지 않는다. 처음 기동에서는 Popen만 감싸 `codex app-server` 한 번이 기록·차단 없이 지나갔다(합성 디렉터리, 추론 아님). `asyncio.create_subprocess_exec`도 감싸도록 고치고 재기동했다. 이후 수치는 재기동 뒤 값이다.
- 호출: 격리 JWT(`issue_access_token`)로 `GET /api/accounts/usage/snapshot`(200, 계정 4개), `POST /api/accounts/usage/requests`(202). ps 비교는 `scripts/usage_live/psdiff.py`, config_dir 변경 감지는 `scripts/usage_live/snap.py`(실계정에는 사용하지 못함, 아래 참고).

### 2. 계정별 snapshot·수동 갱신 결과
실계정(Codex, Claude, Antigravity)은 **격리 백엔드로 조회하지 못했다(미확인)**. 계정 config_dir 접근을 실행 환경 가드(`ttakkari 보호 영역 접근 차단`)가 막았고, 같은 대상을 다른 방법으로 우회하지 않았다. 아래 합성 계정은 `/tmp/ttk-usage-live/synth/*`의 빈 디렉터리(로그인 없음)로, 코드 경로와 프로세스 동작만 실측한 통제군이다. 실계정 값이 아니다.

| 계정(마스킹) | 공급자 | 갱신 경로 | 결과 | 관측 |
|---|---|---|---|---|
| synth-codex-1 | codex | POST requests, 수집기 | auth_required 계열(`login=missing`, outcome=auth) | 2026-12-13 18:3x KST |
| synth-codex-2 | codex | 동일 | 동일 | 동일 |
| synth-claude-1·2 | claude | 동일 | auth_required 계열(`로그인 토큰을 찾지 못했어요`, 네트워크 호출 없음) | 동일 |

성공·429·unknown(공급자 응답)은 실계정 조회를 못 해 **미확인**.

운영(구버전, V2 아님) 백엔드의 읽기 전용 API 값만 참고로 적는다. 이 빌드에는 `/usage/snapshot`이 없어(HTTP 404) V2 snapshot 비교는 불가능하다.
- 계정 인증 상태(`GET /api/accounts`): Claude 2개 ok, Codex 3개 ok, Antigravity a=`auth_expired`/`login=missing`, b=`identity_mismatch`/`login=missing`, c=`login=unknown`.
- 캐시(`GET /api/accounts/usage/cached`) 관측 연령: Claude 운영 계정 0분(stream), Codex 약 241분(api), Antigravity 12589·17042·14694분(마지막 측정 8일 이상 전, 조회 실패 유지).
- Antigravity 두 계정은 프로필이 ready가 아니라 V2 코드(`usage._ready_value`)에서는 CLI를 띄우지 않고 "profile is not ready"로 닫힌다(코드 읽기, 미실측).

### 3. 같은 공급자 다중 계정 교차 오염
- 합성 Codex 2개 계정의 spawn 기록에서 `CODEX_HOME` 해시가 계정마다 달랐고(56b2bced, d702fabd), 한 계정 요청이 다른 계정의 CODEX_HOME으로 spawn한 사례는 0건(실측, 총 7회).
- 합성 Claude 2개는 계정마다 키체인 항목 조회가 한 번씩만 발생했다(`security` 호출 2회).
- 실계정 교차 오염은 **미확인**이지만, 운영 구버전 캐시의 Claude `890cf835`·`ed2caf7f` 동일 값 의심은 **캐시 키 공유 결함이 아니라 같은 로그인**으로 판정했다. 근거: 두 계정의 로그인 라벨이 같고(운영 읽기 전용 API, 해시 비교만), 측정 시각이 10.8초 다르며 창 초기화 시각도 1초 다르다(별도 조회 2회, 캐시 공유였다면 시각이 같다). 캐시 키는 구버전·V2 모두 계정 id(`_cache`·`_stream`, `usage.py`)라 config_dir이 달라도 섞이지 않고, `unit_tests/test_usage_claude_cache_isolation.py` 5개로 고정했다(앞 보고의 "초 단위까지 같다"는 분 단위 반올림 값을 잘못 읽은 것으로 정정).

### 4. 프로세스 누수와 중복 호출(합성 계정, 실측)
| 시나리오 | 요청 | CLI spawn | 갱신 전→후 자손 프로세스 | 비고 |
|---|---|---|---|---|
| 같은 codex 계정에 동시 POST 10개 | 10 | 2(읽기 1 + 로그인 미확인 시 1회 refresh 재시도) | 0→0 | 요청 10개가 한 읽기로 합류 |
| 같은 계정 동시 POST 10개 다시(쿨다운 안) | 10 | 1 | 0→0 | refresh 재시도는 30분 쿨다운으로 생략 |
| 다른 codex 계정 동시 POST 10개 | 10 | 2 | 0→0 | 계정마다 1회씩 |
| 4개 계정 × 동시 POST 6개 | 24 | codex 각 1, claude 키체인 조회 각 1 | 0→0 | 계정당 중복 호출 0 |
- 처리 지연: POST는 0.04~0.07초에 202(공급자 I/O 없음). 읽기는 수집기 tick(15초) 안에 끝났다.
- 잔존 CLI: 격리 백엔드의 자손 프로세스는 모든 시점에서 0. `pgrep -fl "codex app-server"`에 남은 2개는 부모가 운영 실행기(`--disable hooks`)라 이 검증의 것이 아니다. 전역 CLI 수 14~16은 운영 Run 변동이다.
- 로그인 없는 계정은 최초 1회 읽기+refresh 재시도로 CLI가 2번 뜬다. 30분 쿨다운 설계대로이고, 재로그인이 필요한 계정이 많으면 30분마다 계정당 2회다.
- 실계정 동시 갱신 중복 호출과 Claude·Antigravity 프로세스 누수는 **미확인**(Claude 합성 계정은 CLI가 아니라 HTTP·키체인 경로라 spawn 없음, Antigravity 실행 경로는 합성 계정으로 만들지 못함).

### 5. 운영 Run과의 간섭(config_dir mtime·해시)
**미확인**. 운영 Claude Run 2개가 계정 `a088b7d5`의 config_dir를 쓰는 중이었으나(ps 환경 확인), 수집 전후 mtime·해시 비교는 보호 영역 가드로 막혀 수행하지 못했고 격리 백엔드는 실계정 디렉터리를 읽지 않았다. 코드 읽기에서 확인한 쓰기 경로(실측 아님):
- Claude: 토큰이 만료 직전(60초)이거나 401이면 `_refresh_claude_login`이 `claude -p ok --model haiku`를 실행한다. **모델 추론 호출이고 CLI가 키체인·config_dir에 토큰을 쓴다.** 이번 검증 규칙(추론 금지)과 충돌하므로 격리 기동기가 막는다(이번 실행에서는 도달하지 않음). U05의 "불필요한 inference 금지·인증 복구 비용 정책"에서 정책을 정해야 한다.
- Codex: `read_usage(refresh_token=True)`는 CLI가 auth.json을 갱신할 수 있고, 로그인 미확인이면 자동 1회 시도한다. app-server가 로그·sqlite도 쓴다(코드 읽기).
- Antigravity: 관리 프로필의 `execution_env`가 `settings.json`·`config.json`을 매번 재작성한다(`_write_safe_settings`). 내용이 같아도 mtime이 바뀐다.

### 6. 발견 사항
- 제품 코드 결함으로 확정한 것 없음. 수정·회귀 테스트 없음.
- 측정 도구 결함 1건 수정: 기동기 하위 프로세스 감시가 uvloop에서 빠지던 문제(위 1항).
- 정책 확인 필요: Claude 갱신의 추론 호출(5항), Codex 미로그인 계정의 30분마다 2회 spawn(4항).

### 장시간 관측 필요·미실행
- 실계정 읽기 전용 조회, 계정별 mtime·해시, 실계정 동시 갱신: 보호 영역 가드 해제 또는 사용자가 직접 실행(`scripts/usage_live/*`) 후 재측정.
- 회귀 게이트 `bash scripts/check_usage_v2.sh`는 이번 세션에서 실행하지 않았다(CI 256개 통과가 근거).
- 72h soak, 429·Retry-After 실측, Antigravity CLI 경로, Run 도중 수집은 다른 작업 세션 또는 장시간 관측 항목.
