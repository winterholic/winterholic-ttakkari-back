# Antigravity 추가 계정이 기존 계정으로 열리던 원인과 수정 (2026-12-02)

## 근본 원인

관리형 계정 37363726(이름 "내 antigravity(winterholic83@gmail.com)")의 전용 Keychain에 처음부터 **iuholic83@gmail.com**의 Google 로그인이 저장돼 있었다. `login` 명령은 전용 HOME에서 `agy`를 띄우기만 하므로, agy는 저장된 로그인을 그대로 재사용해 브라우저 단계 없이 그 계정으로 열렸다. 격리가 새서 호스트 인증이 들어온 것이 아니다.

재현 근거(비밀값을 읽지 않은 관측):

- 37363726 홈의 agy 로그 205개(2026-10-18 01:19 첫 로그부터 2026-12-01까지) 전부 `ChainedAuth: authenticated via keyring`, `applyAuthResult: email=iuholic83@gmail.com, authMethod=consumer`.
- 같은 방식의 6dff39ab 홈은 166개 전부 `hs434707@gmail.com`. 호스트(기본 HOME) agy는 89개 전부 `winterholic83@gmail.com`. 세 홈의 `credential-user-scope` 값도 서로 다르다. 전용 HOME과 전용 Keychain 분리는 실제로 동작한다.
- 빈 임시 HOME으로 `agy --print /usage`를 실행하면 exit 1과 함께 Google OAuth URL을 출력한다. 새 프로필은 정상적으로 로그인을 요구한다.
- 전용 Keychain 메타데이터(`security dump-keychain`, 속성만): `svce=gemini`, `acct=antigravity` 항목 1개. agy 1.5.21은 `zalando/go-keyring`으로 `/usr/bin/security`를 호출하고, 검색 목록은 전용 Keychain 하나뿐이다.
- gcloud 활성 계정(Starship 표시)은 iuholic83이다. 그러나 로그의 인증 방식은 `consumer`(OAuth, keyring)이고 ADC가 아니다. Starship 표시는 같은 사람의 주 계정이라 일치했을 뿐 인과가 아니다. iuholic83은 Chrome 기본 프로필 계정이기도 하다. 2026-10-18 최초 로그인 때 브라우저가 그 계정으로 동의를 끝낸 것으로 추정한다(당시 브라우저 화면은 기록이 없어 `확인 필요`).

추가로 확인된 사실: 사용자가 이 슬롯에 넣으려던 **winterholic83은 이미 호스트 기본 Antigravity 계정**이다. 같은 Google 계정을 두 슬롯에 등록하면 한도를 나눠 쓸 뿐이다.

## 기존 구현과 이전 수정이 못 막은 이유

- 확인(confirm)은 `/usage` 성공 + 사용자가 입력한 이메일만으로 ready를 만들었다. CLI가 실제로 어떤 계정인지 대조하지 않았다.
- `login`은 저장된 로그인이 있으면 아무 안내 없이 그 계정으로 열렸다. 공식 재인증 경로(`/logout` 후 재로그인)를 안내하지 않았다.
- e8054a95(Cloud SDK 환경변수 제거, ADC 끄기)는 원인 경로가 아니었다. 그리고 운영에는 반영되지 않았다(실행 중 릴리스 e64891dd).

## 변경

- `antigravity_accounts.py`: `/usage` 확인을 agy의 공식 `--log-file` 옵션으로 임시 0700 디렉터리에 기록하게 하고, `applyAuthResult: email=…, authMethod=…` 한 줄만 읽은 뒤 지운다. 토큰·Keychain 값은 읽지 않는다.
  - confirm: 관측 이메일이 입력값과 같아야 ready. 다르면 `identity_mismatch`, 관측 못 하면 `identity_unobserved`, 다른 슬롯(호스트 포함)이 쓰는 계정이면 `identity_duplicate`. 모두 배정 제외.
  - confirm 없는 재확인: 승인된 계정이 다른 계정으로 바뀌었으면 `identity_mismatch`로 내린다. 일치하면 `identity_source=cli_auth_log`로 올린다. 로그 줄이 없으면 기존 승인을 유지한다.
  - `login`: 열기 전에 저장된 로그인의 계정을 알려주고, 다른 계정이 필요하면 agy 안에서 `/logout` 하라고 안내한다. 브라우저가 다른 계정을 자동 선택할 수 있다는 경고, 종료 후 실제 로그인 계정도 출력한다. 자동 로그아웃은 하지 않는다.
- `api/accounts.py`: confirm 때 다른 Antigravity 슬롯의 승인 계정과 호스트 agy의 관측 계정을 금지 목록으로 넘긴다. 409 메시지에 실제 로그인 계정과 복구 방법을 넣는다.
- 프론트 `AccountsSection.tsx`: 새 상태 3개의 표시 문구.

한계: agy에는 공식 identity 조회 명령이 없다(`/help`, `--help`, changelog 확인). 로그 줄 형식은 공개 계약이 아니므로 agy 업데이트로 바뀌면 새 confirm은 `identity_unobserved`로 막힌다(fail closed). 실행 중 Run마다 계정을 재대조하지는 않는다.

## 실제 환경 검증(2026-12-02, agy 1.5.21)

- 호스트 관측: `observe_host_identity()` → winterholic83@gmail.com (4.0s).
- 37363726 관측: iuholic83@gmail.com. winterholic83으로 confirm → `identity_mismatch`, ready=False.
- 6dff39ab(기존 정상 계정) 재확인: hs434707 관측, ready 유지, `identity_source`가 `cli_auth_log`로 바뀜.
- 회귀: 관련 테스트 112 passed(전용 DB `ttakkari_agy_identity_20261202`). 전체 unit은 백업 테스트 18건이 worktree에 `.venv`가 없어 실패했고, `.venv` 연결 뒤 해당 파일 25 passed. 프론트 tsc 통과, accounts 테스트 70 passed.

## 미검증·남은 제약

- 의도한 다른 Google 계정으로 실제 브라우저 OAuth를 새로 완료하는 과정, `/logout` 뒤 재로그인, 재시작 후 유지, 다른 계정 세션 독립성은 사용자 브라우저 인증이 필요해 미검증이다.
- 37363726 슬롯을 어떻게 쓸지는 사용자 결정이다. iuholic83으로 쓰려면 그 이메일로 confirm하면 된다(관측값과 일치). winterholic83은 호스트와 중복이라 거부된다.

## 사용자에게 필요한 최소 절차

1. 따까리 계정 화면의 로그인 명령을 터미널에서 실행한다. 먼저 "already holds a saved sign-in for …" 안내로 현재 계정을 확인한다.
2. 다른 계정으로 바꾸려면 Antigravity 안에서 `/logout`을 입력하고 다시 로그인한다. 브라우저가 다른 계정을 고르면 로그인 링크를 의도한 계정만 로그인된 창(또는 시크릿 창)에서 연다.
3. 종료 후 출력된 "signed in as …" 이메일을 따까리에서 그대로 입력해 확인한다.
