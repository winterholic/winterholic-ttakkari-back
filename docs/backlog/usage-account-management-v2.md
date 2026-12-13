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

## Mac 실환경 검증: 갱신·reset (2026-12-13)
범위는 U03·U04·U06·U08 중 갱신 주기, 수동 갱신, 실패 재시도, reset 처리, 비정기 감소다. 실계정·실제 공급자·운영 백엔드는 쓰지 않았다.

### 환경과 한계
- 격리 PostgreSQL 17(`tests/pg_sandbox`, 임시 포트)과 V2 백엔드 실제 프로세스(포트 18941, 운영 8787/8791/8792 아님)를 띄웠다. 공급자는 `scripts/usage_v2_mac/fake_provider.py`(로컬 HTTP, 성공/429(Retry-After 유무)/401/500)이고, 런처가 `USAGE_URL` 만 가짜 서버로 돌린다. 나머지는 제품 코드 그대로다. 재현 방법은 `scripts/usage_v2_mac/README.md`.
- 설정은 기본값(poll 300, busy 90, 잔여 20% 미만이면 busy, jitter 0.15, backoff 상한 1800). 운영값은 확인하지 못했다(보호된 설정을 읽지 않음). U03의 "기존 운영값 확인"은 미실행.
- Python 3.13.15. 초기 측정은 `runtime_generation=false` 단일 프로세스(`Collector().run()`, tick 15초)에서 수행했다. 후속 실시간 관측은 `runtime_generation=true`와 로컬 executor로 active 세대의 주기 작업을 사용했다.
- 엔진은 Claude(가짜 HTTP)만 실측했다. Codex RPC, Antigravity, Muse, Copilot 어댑터는 미실행.
- 사고 기록: 격리 DB에 자동 시드된 기본 계정(`claude`, config_dir 없음)이 첫 기동 때 실제 키체인의 기본 Claude 토큰을 읽어 로컬 가짜 서버(127.0.0.1)로 보냈다. 외부 네트워크로 나가지 않았고 저장하지 않았다. 즉시 백엔드를 멈추고 기본 계정을 격리 DB에서 지웠으며, 가짜 서버는 `tok-` 접두사가 아닌 토큰을 거부·미기록하도록 고쳤고 `start.sh` 는 기본 계정이 남아 있으면 기동을 거부한다. 제품 동작 문제가 아니라 하네스 문제다. 이 토큰은 한 번 세션 출력에 노출되었으니 필요하면 회전한다.

### 결과 요약
| 기준 | 결과 | 근거 |
|---|---|---|
| 1 가짜 공급자 | 통과 | 성공, 500, 429(Retry-After 있음/없음), 401 모두 재현 |
| 2 자동 갱신 next_due | 통과(상한 기준) | 아래 표 |
| 3 수동 갱신 | 통과 | 202 3~4ms, snapshot 반영 3.9~13.5초, 중복 병합 확인 |
| 4 실패 재시도·재시작 복원 | 결함 수정 후 통과 | 아래 표, 재시작 후 일치 |
| 5 reset·비정기 감소 | 통과 | 아래 |
| 장시간 관측 | 분리 | 맨 아래 |

### 2. 자동 갱신 next_due (실측, `next_due_at - last_attempt_at`)
| 상태 | 실측 | U03 기준 | 판정 |
|---|---|---|---|
| 정상 유휴(5시간 10%, 주간 30%) | 283~337초(수정 전 대칭 지터), 수정 후 280초 | 30분 이내 | 충족 |
| 고사용량(5시간 85%, 잔여 15% < 20%) | 81초 | 5분 | 충족(기준보다 촘촘) |
| 작업 중(가짜 CLI Run 170초 실행) | 78초, 84초(실행 중 90초 간격으로 재조회) | 5분 | 충족(기준보다 촘촘) |
| 한도 도달(100%) | 101초 | 10분 | 충족하나 10분 구분 없이 busy 주기로 계속 조회 |
| reset 경과 | reset 후 +1.3초, +12~13초에 재조회 | reset +30초 | 충족 |
기준 숫자를 상한으로 해석했다. 한도 도달 계정을 10분으로 늦추는 별도 구분은 구현돼 있지 않다. 바꾸지 않았고 필요하면 별도 결정이 필요하다.

### 3. 수동 갱신 (`POST /api/accounts/usage/requests`)
- 202 응답 3~4ms. 가짜 공급자 호출까지 +3.6~13.5초, snapshot에 새 값이 보이기까지 +3.9~13.5초(5회: 13.5, 9.8, 7.2, 3.9, 4.2초). 상한은 15초 tick이다.
- 1초 안에 같은 계정에 6번 POST해도 공급자 호출은 1번. 같은 id를 두 번 넣은 요청과 `ids=null` 전체 요청이 겹쳐도 계정당 1번. 처리 전까지 snapshot `refreshing=true`.
- 일반 실패(500, 401) 백오프는 수동 요청이 건너뛴다. 429는 `retry_not_before` 안에서 건너뛰지 못하고 요청이 남아 있다가 해당 시각에 1번 실행된다(Retry-After 90초: +91.5초, 수정 전 Retry-After 없음 1732초: +1732.6초).

### 4. 실패 후 재시도 (결함 수정)
수정 전 실측(542037f0): 연속 실패마다 기본 주기를 2배(바쁜 계정 165, 394, 822, 1640초, 이후 지터로 1888초라는 30분 초과값). 유휴 기본 주기라면 첫 실패가 10분. 401은 639, 1279, 1857초. 공급자가 Retry-After 90초를 줘도 실패 4회 상태에서 next_due는 1954초(Retry-After는 하한일 뿐).
수정 후 실측(48174d6d): 실패 1~5회 55, 278, 832, 1612, 1697초(= 60/300/900/1800/1800에 줄이는 쪽 지터만). 401은 847, 825초(15분부터). Retry-After 240초는 실패 3회 상태에서도 238.7초로 적용.
자연 재시도 실관측(수동 요청 없이): 500 첫 실패 후 62.1초에 재시도. 429 Retry-After 30초는 30.1, 60.1, 91.3, 121.3초에 재시도.
재시작 복원(프로세스 종료 후 재기동): 계정 4개의 실패 횟수, `next_due`, `retry_not_before`, outcome, 대기 중 수동 요청 모두 재시작 전과 일치. 대기 중 계정에는 공급자 호출이 없었고 Retry-After가 끝난 뒤 보류된 요청이 실행됐다. 새 계정 첫 수집 엇갈림 로직은 복원된 일정을 덮어쓰지 않았다.
- 결함: 백오프가 1/5/15/30분이 아니었음, 지터가 상한 초과, Retry-After 우선순위 아님. `usage_collector.py` 에서 `failure_delay`/`jittered` 도입, 로그인 실패는 15분부터, Retry-After는 백오프 대체, 지터는 줄이는 쪽만. 회귀 테스트 4개 추가 및 기존 3개를 새 기준으로 정정. 수정 전 코드에서 7개 실패, 수정 후 통과 확인.
- 의도적 결정: 로그인 실패를 15분부터 시작하는 것은 U03의 "auth_required 별도"를 해석한 값이다(사용자가 재로그인하면 수동 갱신이나 로그인 확인이 즉시 복구). 다른 값을 원하면 `AUTH_MIN_BACKOFF_SECONDS` 만 바꾸면 된다.

### 후속 실시간 관측: active 세대의 재시도와 수동 갱신

2026-12-13 KST, 백엔드 `7c8c0461`. Mac 격리 PostgreSQL과 루프백 가짜 Claude 공급자에서 합성 계정 4개를 사용했다. 기본 계정 시드는 `TTAKKARI_ENGINE_PROFILES=[]`로 껐다. 재시도 계정에는 수동 요청을 보내지 않았으며 시계와 예정 시각도 조작하지 않았다. snapshot의 `last_attempt_at`, `consecutive_failures`, `next_due_at`을 공급자 GET `/_log`에 남은 실제 호출과 대조했다.

| 재시도 단계 | acct-a 호출 시각 (KST) | 직전 호출 후 | 직전 실패 시 계산한 대기 |
|---|---|---:|---:|
| 최초 500 | 19:44:59.578 | — | — |
| 1분 | 19:46:04.762 | 65.2초 | 58.6초 |
| 5분 | 19:50:52.384 | 287.6초 | 274.5초 |
| 15분 | 20:05:39.568 | 887.2초 | 874.4초 |
| 30분 | 20:33:26.043 | 1,666.5초 | 1,652.6초 |

백오프는 지터로 예정 시각을 앞당기고, 수집기는 15초 단위로 실행할 계정을 확인한다. 위 재시도의 실제 호출은 각각 예정 시각보다 약 6.6초, 13.2초, 12.7초, 13.9초 늦었다.

- 복구용 acct-b는 두 번째 500 직후 공급자를 200으로 바꿨다. 다음 재시도(19:51:08.797)에 실패 횟수가 0이 됐고, 270.2초 뒤 자동 조회가 다시 성공했다. acct-c도 세 번째 실패 뒤 825.7초에 복구했고, 270.3초 뒤 정상 조회했다. acct-a는 다섯 번째 실패 뒤 1,681.5초에 성공해 실패 횟수가 0이 됐고, 285.3초 뒤 자동 조회가 성공했다.
- 수동 갱신은 정상 계정 acct-m에서 8회 측정했다. `POST /api/accounts/usage/requests`는 매회 202(3~7ms), PostgreSQL `NOTIFY` 수신은 요청 후 7~15ms, 가짜 공급자 호출은 4.3~11.0초, 새 값의 snapshot 반영은 4.3~11.2초(평균 8.1초)였다. 알림은 런타임 신호를 깨우고, 사용량 큐는 `generation_service.maintenance_jobs`에 등록된 15초 주기 작업에서 처리한다. 측정에서 수집 실행이 알림 시점으로 당겨지지 않았다.

### 5. reset·비정기 감소
- 낡은 창 유지(공급자가 reset 이후에도 과거 resets_at을 돌려줌): reset +13.2초에 재조회 1번, 이후 150초 동안 추가 호출 없음. 창 상태 `unavailable`, 값 40% 유지, 0% 합성 없음.
- 새 창으로 갱신: reset +1.3초에 재조회 1번, 새 창 0%(`resets_at` +5시간)가 반영.
- reset 직전 공급자 500: reset +12.0초에 시도 1번(실패 1회), 이후 150초 동안 추가 호출 없음, 창 `unavailable`, 값 유지(수정 전 코드로 측정. 수정 후에는 1분 백오프가 이어지며 재시도는 일반 백오프로 취급).
- 같은 resets_at의 비정기 감소(30→55→20→35→50%, 감소는 직전 샘플 15초 뒤): DB 샘플에 감소(20%)가 MIN_GAP 안인데도 기록. 추세는 감소 이후 점만 사용해 255.5%p/h(감소를 무시하면 140.4). 직접 계산 (50-20)/((519-96)/3600) = 255.3과 일치.

### 검증 명령
- `bash scripts/check_usage_v2.sh` 를 슬롯 래퍼로 실행: `117 passed`, `143 passed`(종료 코드 0). 추가로 `tests/test_muse_observation_ping.py unit_tests/test_copilot_parity.py`: `29 passed`.
- RED 확인: 수정 코드를 되돌린 상태에서 새·정정 테스트 7개 실패, 수정 적용 후 통과.

### 장시간 관측 필요 / 미실행
- 72시간 soak, 2h 지연/24h 위험 freshness 전이와 알림 전달(U08), 실제 운영 설정값 대조.
- Codex RPC, Antigravity, Muse, Copilot 어댑터의 실제 주기와 백오프.
- 한도 도달 계정을 10분 간격으로 늦추는 별도 정책(현재 busy 90초 주기).

### Retry-After 상한 (독립 검증 반례 수정)
- 반례: 400자리 숫자 `Retry-After` 는 `float()` 에서 OverflowError 없이 `inf` 가 되어 `retry_not_before`/`next_due` 에 그대로 들어갔다. 수정 전 코드로 재현하면 건강 정보 저장도 `DBAPIError` 로 실패한다. 아주 먼 HTTP-date 와 `1e300` 도 같은 경로다.
- 상한: `usage.MAX_RETRY_AFTER_SECONDS = 6시간`. 근거: 2시간 지연·24시간 위험 freshness 기준(`usage_health`) 사이에 두어, 수 시간짜리 실제 지시는 따르되 어떤 헤더로도 24시간 위험 구간까지 조회를 막지 못하게 한다. 일반 백오프 상한(30분)보다는 길게 둬 공급자 지시 우선 원칙을 유지한다.
- 적용 지점 2곳: 파싱(`usage._retry_after_seconds`, 오류 문구의 "N초 뒤" 포함)과 일정 반영(`usage_collector` 가 `bounded_retry_after` 로 inf/큰 값은 상한, nan 은 Retry-After 없음으로 보고 일반 백오프). 음수는 0.
- 미결 정책(바꾸지 않음): 로그인 실패와 일반 실패가 같은 연속 실패 카운터를 공유한다. 로그인 실패 뒤 일반 실패가 오면 백오프 단계가 이어지는 것이 맞는지는 별도 결정이 필요하다.

## Mac 실환경 검증: 20계정 성능
2026-12-13 · 개발 환경 실측(운영 수치 아님). 원본: `docs/perf/usage-v2-mac-20261213.json`. 프론트 쪽 수치는 front 백로그 F06.

**환경.** Mac Studio(18코어, Python 3.13.15), 격리 PostgreSQL 17(임시 클러스터, fsync 끔), `TTAKKARI_ENV=dev` API를 127.0.0.1에서 실행. 계정 20개(Claude 7, Codex 7, Antigravity 6 / 개인 16, 업무 4 / 비활성 2, 지연 stale 1·delayed 1, auth 실패 1, rate limit 1, timeout 1), 계정당 14일 이력, 사용량 샘플 26,885행. 공급자 읽기 3곳(`usage._fetch_claude`, `usage._fetch_antigravity`, `subscription_monitor.read_usage`)만 지연 중앙값 약 0.2초의 가짜로 바꿨고 캐시, 이력 sink, 건강 상태 저장, 수집기, snapshot, 갱신 큐는 운영 코드 그대로다. 실계정, 키체인, 네트워크, 공급자 CLI 호출은 없다. 운영 포트(8787-8789)는 거부하도록 막아 두었다.

**재현.** `uv run python scripts/perf/run_usage_v2_perf.py --out result.json [--accelerate] [--due-soon]`. 시드는 `scripts/perf/usage_v2_seed.py`(고정 시드, 같은 입력이면 같은 계정과 이력, `unit_tests/test_usage_v2_perf_seed.py`가 계정 구성을 고정). 가짜 공급자 서버는 `scripts/perf/usage_v2_perf_server.py`. 브라우저 측정은 `--external-cmd`로 front의 `scripts/perf/usage-v2-perf.mjs`를 같은 서버에 붙여 돌린다.

**API 응답 시간(ms, 연속 600회, 동시성 1 / 8).** 기준 p95 200ms 이하.

| 엔드포인트 | 조건 | p50 | p95 | p99 | max |
| --- | --- | --- | --- | --- | --- |
| GET /api/accounts/usage/snapshot | 수집기 끔, c1 | 4.42 | 4.95 | 5.63 | 67.5 |
| 같음 | 수집기 끔, c8 | 26.88 | 36.18 | 43.05 | 50.8 |
| 같음 | 수집기 켬, c1 | 5.03 | 5.66 | 5.95 | 21.4 |
| 같음 | 수집기 켬, c8 | 29.74 | 39.42 | 44.85 | 57.4 |
| 같음 | 기동 직후 60초 간 10 rps(600회) | 8.80 | 13.65 | 16.43 | 24.9 |
| 같음 | 수집기 켬, 5 rps 120초(600회) | 10.09 | 14.95 | 17.17 | 71.0 |
| 같음 | 운영 주기, 5 rps 300초(1,500회) | 9.47 | 14.54 | 26.35 | 117.8 |
| GET /api/accounts/usage/cached | 수집기 끔, c1 | 3.76 | 4.68 | 5.88 | 20.5 |
| 같음 | 수집기 끔, c8 | 24.10 | 31.65 | 35.10 | 37.4 |
| 같음 | 수집기 켬, c1 | 4.44 | 10.73 | 11.89 | 25.9 |
| 같음 | 수집기 켬, c8 | 34.25 | 73.64 | 88.41 | 114.4 |
| GET /api/accounts/usage (구 live 경로, 갱신 없음) | 수집기 끔, c1, 200회 | 5.33 | 7.11 | 15.70 | 22.6 |

모든 요청이 200이었고 가장 큰 p95는 73.64ms(cached, c8, 수집기 켬)로 기준 안이다. 응답 크기는 snapshot 약 19.9KB, cached 약 16.2KB. 동시성 8은 한 클라이언트가 연달아 보내는 부하라서 대기 시간이 섞인 값이다. `/usage`는 캐시가 신선해 거의 공급자를 부르지 않았으므로 live 비용이 아니라 캐시 응답 시간이다.

**CPU / 메모리(2초 간격, psutil, CPU%는 누적 CPU 시간 차분이라 100% 초과 가능).**

| 구간 | 백엔드 CPU 평균 / p95 / 최대 | 백엔드 RSS | PostgreSQL CPU 평균 / RSS |
| --- | --- | --- | --- |
| 수집기 끔, 유휴 | 0.5 / 0.9 / 0.9 % | 279 MB(기동 직후) | 0.2 % / 약 150 MB |
| 수집기 켬, 요청 없음, 운영 주기 300초(300초 관찰, 가짜 읽기 0회) | 0.5 / 1.3 / 1.5 % | 225.9 MB 고정 | 0.2 % / 약 154 MB |
| 수집기 켬, 요청 없음, 주기 30초로 단축하고 모든 계정이 계속 기한 도달(180초, 가짜 읽기 63회) | 0.6 / 1.5 / 2.0 % | 225.7 MB 고정 | 0.1 % / 약 158 MB |
| 기동 직후 60초, 10 rps snapshot 포함 | 7.6 / 9.7 / 10.3 % | 281 → 225 MB | 0.7 % / 약 184 MB |
| 5 rps snapshot, 수집기 켬(120초) | 4.4 / 6.0 / 6.2 % | 평균 178 MB(233 → 152) | 0.4 % / 약 146 MB |
| 수집기 끔, 연속 부하 구간(snapshot·cached c1·c8 벤치 혼합, 약 170~320 rps) | 86.3 / 94.9 / 94.9 % | 225 MB | 3.5 % |
| 브라우저를 붙인 약 7분(가짜 읽기 168회: Claude 90, Codex 53, AGY 25) | 2.0 / 7.0 / 10.2 % | 최대 275 MB | 해당 없음 |

기동 직후 RSS 280MB는 import 직후 값이고 약 1분 안에 225MB, 이후 150MB대까지 내려갔다. 수집기만의 비용은 계정이 계속 기한에 도달하는 최악 조건에서도 CPU 평균 0.6%, 메모리 증가 없음이었다. 운영 주기(유휴 300초, Codex 30분)에서는 관찰 300초 동안 읽기가 한 번도 없었고, 기동 시점 구독 확인으로 Codex와 Antigravity 12회만 즉시 읽었다.

**발견과 수정.**
- 백엔드 결함은 발견하지 못했다. snapshot과 cached, 수집기는 기준 안이며 회귀 테스트가 필요한 변경은 없다.
- 측정 중 Antigravity는 관리 프로필이 준비되지 않으면 의도대로 닫힌 상태로 실패하고 마지막 관측값을 노출하지 않았다. 시드가 준비된 프로필을 만들도록 바꿨다. 결함이 아니라 시드 충실도 문제였다.
- 회귀 방지: 시드 구성(공급자, 개인·업무, 비활성, stale, auth 실패, 준비된 AGY 프로필) 단위 테스트 4개를 추가했다. 시드를 일부러 깨뜨리면 2개가 실패하고 되돌리면 4개 통과한다.
- 수집기 간격 단축(`--accelerate`, `--due-soon`)은 부하를 키우려는 설정이라 운영 값이 아니다. 운영 주기 수치는 표에서 따로 표기했다.

**한계(측정하지 않은 것).** 실계정과 실제 공급자 지연, 429, CLI 종료, 운영 launchd 프로세스와 Cloudflare 터널 지연, 운영 DB 크기, 72시간 soak, 다른 Run이 동시에 도는 부하는 측정하지 않았다. 임시 PostgreSQL은 fsync를 끄므로 쓰기 지연은 낙관적이다. 운영 환경 수치로 인용하지 않는다. 실환경 조회와 갱신·reset 검증은 다른 작업 세션 소관이다.
