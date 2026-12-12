# AI-native Projects 개편

상태: 2026-12-12 통합 검증. 최신 근거는 아래 통합 기록 참조.

## 목적과 비목표

AI는 사용자 목표를 달성하기 위해 자유롭게 기획·실행·재계획하고, 사람은 결과와 남은 문제를 한눈에 파악한다. PMS는 실행 스케줄러가 아니라 가변 계획 및 인수인계 맥락이다. 새로운 필수 승인, 추가 모델 심사, 매 도구 호출 후 상태 갱신, 전체 WBS 사전 생성은 금지한다. 작은 일에는 PMS를 새로 만들지 않는다. 실제 사용자 요구·안전 경계·증거의 진실성은 유지한다.

## 현재 구조에서 확인한 문제

ADR 0012는 인간 협업용 작업 트리와 기간 가중 rollup을 채택했다. 기획 계약의 manage_work에는 이미 목표, 요구 ID, 증거, 전략, 다음 행동, 재계획 이유가 있지만 PMS 말단 완료도 최종 완료의 필수 조건이다. 따라서 폐기된 계획을 완료 처리하는 유인이 있다. 현재 대시보드는 계획 등록 상태와 실시간 실행 상태를 구분하기 어렵다. 프로젝트/작업 수정 시각은 코드와의 정합성 증거가 아니다.

## 구현된 1차 범위

- [x] 기존 공통 기획 지침에 큰 결과 단위, 필요한 시점의 계획 갱신, 자율 재계획, 실제 증거 확인 및 목표 우선 원칙 명시.
- [x] 기존 manage_pms delete_task의 선택적 data.retirement_reason. 사용자 DELETE에도 선택적 query를 지원. 완료되지 않은 말단이며 다른 작업이 참조하지 않을 때 계획에서 제외하고 원본 작업 JSON과 이유를 같은 트랜잭션의 resolved note로 남긴다. 성공 응답에 retirement_note_id 포함. 완료 또는 자손 있는 작업은 보존하며 선행관계는 먼저 정리한다. 이전 data={} 삭제 계약은 유지한다. 이 기능은 논리적 archive/완전한 변경 원장이 아니라 호환 단계이다.
- [x] 프론트 PMS 기본 화면을 관제 개요로 전환. 목적(현재 등록 설명), 상위 계획, 진행·검토 기록, 직접 선행관계 충족 후보, 열린 문제와 기록 갱신 시각. 기존 칸반·WBS·간트·상세 통계·편집 보존. 조회 데이터는 30초 간격으로 갱신한다.
- [x] reasoned retirement 회귀 테스트 작성. 실행 결과는 아직 없음.

## 다음 구현 단위

- [x] [실제 PMS readback 2건 감사](../../reports/ai-native-projects/historical-pms-review.md): 플랫폼 V2의 독립 Gate A/B 재계획과 collector의 진행/선행 상태 불일치를 P02/P04/P05 평가 변형으로 연결. 34개 노드(33개 말단), 진행/완료 말단의 직접 선행 상태 불일치 5건. 시점이 다른 과거 기록이며 실제 누락·중복 구현·stale 기간의 확증은 아님.
- [ ] 원본 요청과 실제 코드/Run receipts가 모두 있는 paired fixture로 누락 요구 및 중복 구현의 인과 검증.
- [x] manage_work의 명시적 pms_project_id를 활용해 소유자 대시보드에 세션별 현재 목표·전략·요구/증거·다음 행동·결정·검증·재계획 사유와 실제 DB Run 상태/시각을 연결했다. 원본 요청은 Run ID만 제공한다. 연결되지 않은 세션과 과거 목표 이력은 자동 추정하지 않는다. 최대 최근 기획 12개, 기획당 Run 12개(대기·실행 우선), 잘림 여부 명시. 프론트 개요에 연결했으며 구 서버 응답도 지원한다.
- [ ] 원본 요청 내용의 별도 조회, 확인된 사실/가설의 구분, 과거 목표 이력 및 대규모 프로젝트 페이지 탐색은 후속 구현.
- [x] 프로젝트 단위 구조 revision과 쓰기 revision 분리, 선택적 검토 기록 및 변경 신호. 단순 진척 변경으로 구조 검토를 무효화하지 않는다. 기존 manage_pms의 plan_snapshot/revise_plan으로 최대 30개 미완료 말단을 기존 대체 말단에 원자적으로 통합하며 원본과 선행관계 변경을 메모로 보존한다. 기존 사용자/에이전트 작업 쓰기는 프로젝트 행 잠금으로 직렬화한다. 프론트 개요에 검토 상태·시각·근거를 표시한다.
- [x] 재계획 및 사유가 있는 단일 제외의 원본·사유·선행관계 변경을 기존 audit_logs에 함께 보존. 활동 화면에 최근 20건 표시. 일반 메모 삭제와 분리. 기존 감사 로그 보존 정책 적용.
- [ ] 자동 복원·논리적 archive, 모든 작업 수정의 불변 원장, 신규 작업 생성/수정까지 포함한 일괄 편집은 후속 범위.
- [x] 기존 manage_pms에 get_context/record_context 추가. 발견·가설·결정·검증·소스 revision을 선택적으로 한 번에 최대 12건 기록. 세션 ID, 시각, 당시 plan revision을 보존. 최신 80건의 경계와 누적 수를 표시하고 조회는 페이지 단위로 제공. 프론트 공유 맥락에 연결. 별도 모델 호출/필수 절차 없음.
- [x] 보고된 소스별 전체 SHA와 마지막 검토 SHA 및 계획 fingerprint 비교. source는 repo/ref/scope의 명시적 식별자이며 다른 소스를 섞지 않는다. 검토 기준이 없으면 unreviewed. 변경은 검토 후보이며 자동 무효화/실행 차단 없음.
- [x] 소유자가 명시적으로 계정을 선택한 경우에만 기존 GitHub 조회 계층에서 등록된 최대 8개 브랜치의 정확한 원격 ref를 조회하고 검토 SHA와 비교. 에이전트 보고와 원격 관측, 조회 실패와 stale 캐시를 구분. 자동 감시 및 신규 계정 권한 없음.
- [ ] 변경 파일 관련성·로컬 미커밋 코드의 자동 판단은 후속.
- [x] 목표 완료와 프로젝트 전체 완료 분리. 기존 전체 PMS 말단 완료 경로 유지. 선택적 pms_completion은 최신 plan_snapshot 쓰기 revision 기준으로 미완료 말단 전부를 covered(완료 요구 ID 필요)/outside_goal(사유 필요) 그룹으로 설명한다. 기존 요구·증거·원본 요청·실행 중 worker 검사 유지. 작업 및 프로젝트 상태는 수정하지 않는다. 목표에 한정한 판단 기록을 보존한다.
- [x] 프론트 Projects 단일 메뉴와 개요/계획/활동/맥락 탭. WBS·간트·칸반·내보내기·이슈·상세 통계는 기존 URL을 유지하며 상세 도구로 접근. 계획 트리 읽기 및 최근 Run/갱신 기록 표시. 목표 완료 판단 기록은 해당 기획에서 표시한다.
- [x] Plan에서 선택 작업의 직접 선행·후속·누락 참조를 탐색하는 경량 뷰. 전체 그래프 렌더링 없이 연관 노드를 눌러 이동.
- [ ] 전체 활동 원장, 대규모 프로젝트 성능 및 모바일 실제 사용 검증은 후속.
- [x] [평가 프로토콜](../../reports/ai-native-projects/evaluation.md)과 8개 통제 재현 시나리오 작성, SDK 공통 원인 legacy/adaptive API replay 테스트 추가. L0 그래프 검사 알고리즘 비교 실행(512개 그래프 동치, 2,000개 체인 검사 305.462→0.736ms, 독립 알고리즘 실행). L1 DB API replay는 테스트 작성만 완료.
- [ ] 실제 동일 모델/동일 fixture의 쌍별 실행(L2), 운영 측정(L3), 통합 검증. 모델 성능 및 전체 작업 완료시간/토큰 개선은 아직 측정되지 않음.

## 2차 검증 상태

명시적 목표 연결·요구 증거·실제 Run 상태·소유자 전용 경계의 회귀 테스트를 추가했다. 테스트 실행 결과는 아직 없다. 실제 Run의 DB 상태는 프로세스 생존 증명이 아니며, 목표의 완료 증거는 에이전트 기록이다. 기존 manage_work 완료 규칙 및 MCP 권한은 변경하지 않았다.

## 3차 검증 상태

계획 revision 충돌, 진척과 구조 변경 분리, 선행관계 재연결/순환 거절, 완료 작업 보존, 원자적 실패 및 UI DTO 회귀 테스트 중 백엔드 테스트를 작성했다. 실행 결과는 아직 없다. 검토 일치 여부는 등록된 계획 기준이며 저장소 HEAD나 실제 코드 변화에 대한 자동 감지는 아직 구현하지 않았다. 검토는 선택 사항이다.

## 4차 검증 상태

공유 맥락의 페이지 경계, 세션 간 조회, 사실/가설 분리, SHA 및 계획 변경 신호, 잘못된 batch의 원자적 거절에 대한 회귀 테스트를 작성했다. 실행 결과 미확인. AppSetting을 재사용하고 프로젝트 삭제 시 함께 정리한다. 전체 과거 이력 보존이나 자동 원격 감시를 제공하지 않는다.

## 5차 검증 상태

목표 단위 완료의 선택적 PMS 대조 기록을 구현하고, revision 충돌·누락·알 수 없는 요구 ID·필수 미완료·프로젝트 상태 불변을 검증하는 회귀 테스트를 작성했다. covered/outside_goal은 에이전트의 판단이며 독립적 검증/사용자 범위 제외 승인이 아니다. 전체 프로젝트 완료는 미완료 말단이 남으면 기존과 같이 거절한다. 화면 탭과 메뉴를 통합했으나 실제 테스트 실행 및 main 통합은 별도 확인 필요.

## 6차 검증 상태

5차 frontend quality: 2018 passed, 5 failed, 10 skipped. 실패는 단일 Projects 메뉴·진행률 라벨·WBS 제목에 관한 옛 테스트 계약이었으며 assertion을 새 계약에 맞추고 WBS 별칭 검사를 보강했다. 그 후 실행은 새 커밋으로 취소되어 최종 통과는 아직 확인되지 않았다. 원격 ref 정확성/계정/오류/캐시, 감사 기록 보존, 직접 의존성 탐색 테스트 작성. 백엔드 GitHub Actions 결과 없음. 실제 Mac/PostgreSQL 환경에서 pre-push gate 및 변경 테스트가 여전히 필수. 자동 복원은 후속 변경/완료 증거 덮어쓰기 위험 때문에 검증 전 구현하지 않는다.

## 7차 검증 상태

재계획의 전체 그래프 반복 검사를 O(V+E) Kahn 검사로 변경하고 단위 테스트, 독립 알고리즘 비교 및 재현 스크립트를 추가했다. API 호출 6→2는 고정된 replay 경로의 예상 호출 수이며 PostgreSQL에서 아직 미실행이다. 기존 합성 모델 평가를 개편 전후의 실측으로 오인하지 않는다. 저장소 전체 계약/통합 시험과 최신 frontend CI가 통과할 때까지 draft 유지.

## 8차 안정화 상태

- 프론트 최신 main `7cd950e` (기존 분기점 이후 17커밋)을 main 기반 tree와 11개 개편 파일의 검증된 합성으로 feature branch에 merge commit `b1abe59`로 반영했다. 겹친 AppShell 테스트는 main 변경을 유지한 상태에서 Projects assertion 두 곳만 적용했다. main 자체는 변경하지 않았다.
- 이전 `4a8833d` 품질 CI 통과, 브라우저 CI 실패 원인은 기존 /tasks 320px light/dark 필터의 가로 넘침이었다. 최신 main에도 남아 있는 필터에 wrap을 추가했다. Projects 개요·계획·활동·맥락 4개 route 및 채워진 목표/Run/소스/이력/의존성 fixture를 strict browser smoke에 추가했다. 프론트 `c18269c` 기준 quality/browser 실행 결과 미확정.
- 구 기획 API `POST /api/orchestrator/pms/projects/{pid}/tasks`에도 공통 프로젝트 행 잠금을 적용하여 재계획 및 다른 task 쓰기와 직렬화한다. 기존 응답/기획 권한 계약은 보존한다.
- Run 표시는 연결된 세션/직속 작업자의 서버 기록임을 명시한다. 같은 세션의 이전 목표 Run도 포함될 수 있으므로 현재 목표 실행의 정확한 귀속으로 해석하지 않는다.
- GitHub에서 받은 graph_validation.py 및 test_pms_graph_validation.py와 독립 Python 환경의 파일 blob SHA가 각각 c52cf425da9974886d11dea599b872b586afc9c9 / 97fffc23895754713d14fd5a98b7510ac400e44f로 일치함을 확인하고 pytest를 실행했다: 2 passed in 0.09s. 전체 앱 fixture/DB 통합 검증은 아니다.
- 현재 Python 환경에 PostgreSQL, asyncpg, 전체 private checkout이 없고 backend Actions 실행도 관측되지 않았다. Mac의 격리 worktree에서 gate 및 변경 테스트를 실행해야 한다. PR은 draft 유지. 실제 모델 A/B와 운영 측정은 여전히 미실행.

## 9차 안정화 상태

- 기존 쓰기 경로의 project lock을 유지한 채 create/update/move/delete 응답을 commit 전에 확정한다. agent는 전체 REST 트리 직렬화와 commit 이후 재조회 대신 같은 트리에서 compact receipt를 직접 생성한다. move/delete 이전 parent도 잠금 이후 캡처한다. 기존 orchestration 전용 작업 생성 응답도 commit 전에 구성한다.
- 사유가 있는 마지막 말단 제외 시 부모가 다시 말단으로 노출되면 제외된 작업의 진척을 승계하지 않고 todo/0으로 정리한다. 사유 없는 legacy delete 계약은 그대로다.
- 새 회귀 테스트: compact receipt 1회 생성 및 commit 순서, 마지막 자식 retirement 후 parent 진척, 동시 두 revision write 중 200/409 및 감사 이력 1건. 작성 완료, PostgreSQL 실행 미확인.
- frontend head c18269c quality CI success (48954139432); browser CI in_progress (48954139439). 기존 브라우저 실패는 /tasks 320px overflow이며 수정한 최종 head의 browser 결과는 아직 확정되지 않았다. main 병합/배포 없음.
- backend gate 및 실제 모델 A/B는 계속 미실행. PR head 변경으로 이전 검증 결과를 새 head 통과로 간주하지 않는다.

## 10차 안정화 상태

- 프론트 head `c18269c412fdcd3edb902db8d8abff22194841e9`: Frontend quality success (48954139432), Browser quality success (48954139439; Chromium 150569215625, WebKit 150569216003 모두 통과). 최신 main 통합 및 4개 Projects route/fixture가 포함된 정확한 head의 결과. 이번 차수 프론트 코드는 변경하지 않았다.
- 프로젝트 관제의 goal 조회는 SQL에서 canonical session key를 join, count window 및 limit 12 적용. 전체 checkpoint/history를 가져오던 경로 대신 필요한 state/receipt/revision/request_run_id만 투영한다. 실제 DB 조회/응답시간 실측은 미실행. orphan/non-lead 제외, 13개 목표 count/limit 및 보관 세션 보존 회귀 작성.
- 일반 공유 활동 최신 80건과 소스 검토 기준을 분리. 최근 관측된 최대 32개 소스의 latest/reviewed 메타데이터를 유지하며 8개를 반환. 오래된 형식은 남아 있는 활동으로만 lazy 초기화하고 누락될 수 있는 기준은 source_index_truncated로 표시. 기준 유실을 일치로 해석하지 않는다. 새 DB 마이그레이션·원격 자동 호출·실행 차단 없음.
- 독립 Python 실행: GitHub blob SHA와 일치하는 source_state.py (873dcbdee03a124fbf5d91c8c0054e0cb0fb5f20), test_pms_source_state.py (8822d42b184c13c39b73e35b4fd9a708fe37d2de), 3 passed in 0.06s. 이전 그래프 2개와 별도 실행. PostgreSQL API 회귀는 작성만 했다.
- 백엔드 main 48056e1 기준 compare에서 behind=0. PR mergeability는 확인 시점에 false 또는 REST unknown으로 표시되어 최종 병합 가능 여부를 확정하지 않는다. 기존 gate/전체 앱 테스트가 아직 실행되지 않았으며 draft 유지. 실제 모델 A/B와 운영 배포 미실시.

## 통합 및 검증

진행 중인 UI 작업과 충돌하지 않도록 front/back 모두 refactor/ai-native-projects에서 작업한다. 최신 main과 통합 시 UI 공통 요소는 기존 디자인 개편을 재사용한다. 백엔드 README의 pre-push contract gate와 변경 테스트, 프론트 lint/build/test 및 대표 화면 점검을 수행하기 전 main/운영 반영하지 않는다. 1차는 DB migration, 신규 모델 호출, 신규 MCP 도구를 만들지 않는다.

## 2026-12-12 통합 검증

- 백엔드 PostgreSQL 회귀 83건. 재계획 롤백·동시 수정, 완료 증거, 소스 검토 기준, 기존 MCP 쓰기 응답을 확인했다. 오래된 백엔드와 통신하는 MCP는 일반 목표 호출에서 새 선택 필드를 생략한다.
- 최신 소유자 정책은 세션 토큰과 목표의 기획·세션 권한을 검증한다. PMS의 개인·회사 분류는 조회 필터와 신규 프로젝트 기본값에 사용한다.
- 백엔드 사전 게이트 92개 계약 및 변경 테스트 64건. 마이그레이션과 세대 배포 계약 변경은 없다.
- 프론트 `a663612`의 운영 빌드를 격리 PostgreSQL 백엔드에 연결했다. Chrome 320px에서 네 탭, 작업 통합 및 후속 작업 재연결, 활동과 소스 보고 갱신, 긴 설명, WBS 편집의 저장 후 조회, HTTP 404를 확인했다. 2,000개 작업의 데스크톱 Plan은 탐색 시작부터 마지막 행 DOM 및 두 프레임까지 423ms였다. 단일 실행의 환경별 관측값이다.
- 소유자 화면에서 목표 체크포인트와 GitHub `refs/heads/main`의 실제 SHA를 조회했다. 원격 SHA가 검토 기준과 다른 경우 원격 변경으로 표시했다.

## 운영 반영

- 백엔드 `4cf9c12`를 세대별 배포 작업 `fe54b187-d4b9-4ece-a7b6-ca0fa333f140`으로 반영했다. 보안 회귀는 1,083건을 통과했다. 전체 검사에서 Caddy 전환과 reverse 응답 대조가 각각 한 차례 실패했고, 공식 게이트가 각 실패 지점부터 재실행해 남은 검사와 전환을 마쳤다. 기존 운영 버전 `48056e17`은 롤백 대상으로 기록됐다.
- 공개·로컬 백엔드에서 릴리스 SHA와 헬스가 일치했다. 운영 프로젝트 17개를 조회했고 소유자 맥락·계획·이력 및 기존 대시보드·작업·메모 조회를 확인했다. 비인증 맥락 조회는 공개와 로컬에서 401이었다.
- 프론트 `7d31014`는 품질 및 Chromium·WebKit CI를 거쳐 Vercel 운영 배포 `8495024305`에서 성공 상태를 확인했다. 공개 URL에서 최신 Projects 번들과 로그인 화면이 표시되는 Projects·맥락 상세·기존 WBS 경로를 Chrome으로 열었다. 운영 데이터에는 통합 검증용 작업을 쓰지 않았다.
- 위 프론트 후보의 로컬 단위·컴포넌트 검사 2,028건과 두 브라우저의 화면 검사 각각 144건을 확인했다. 별도 macOS WebKit 26.6 채팅 스크롤 검사 S5는 디자인 변경이 이미 들어간 `main` `feec96f`와 후보 양쪽에서 재현됐다. GitHub 브라우저 CI의 채팅 회귀 검사는 두 브라우저에서 통과했다.
