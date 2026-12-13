# source 해서 쓴다. 운영 홈·DB·키체인 값과 완전히 분리된 격리 환경 변수.
export UV2=${UV2:-/tmp/uv2-mac}  # 다른 폴더로 격리하려면 source 전에 UV2 를 지정
export TTAKKARI_NO_ENV_FILE=1
export TTAKKARI_ENV=dev
export TTAKKARI_HOME=$UV2/home
export TTAKKARI_ALLOWED_ROOTS="[\"$UV2/allowed\"]"
export TTAKKARI_DEFAULT_WORKSPACE_ROOT=$UV2/allowed/default-root
export TTAKKARI_GAMES_ROOT=$UV2/allowed/games
export TTAKKARI_JWT_SECRET=uv2-mac-secret-uv2-mac-secret-uv2-mac-secret-0123
export TTAKKARI_CORS_ORIGINS='["http://localhost:5173"]'
export TTAKKARI_CLAUDE_BIN=$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/../../tests/fake_agents" && pwd)/fake_claude.py
export TTAKKARI_CODEX_BIN=$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/../../tests/fake_agents" && pwd)/fake_codex.py
export TTAKKARI_REMINDER_SCAN_SECONDS=0 TTAKKARI_RESOURCE_SAMPLE_SECONDS=0 TTAKKARI_LEAD_ARCHIVE_SCAN_SECONDS=0
export TTAKKARI_OPS_LOG_SYNC_SECONDS=0 TTAKKARI_CLOVANOTE_POLL_SECONDS=0 TTAKKARI_KB_REPAIR_INTERVAL_SECONDS=0
export TTAKKARI_KB_SEMANTIC_ENABLED=false TTAKKARI_KB_L2_ADAPTER=disabled TTAKKARI_COLLECTOR_CONTROL_ENABLED=false
export TTAKKARI_ANTIGRAVITY_MODEL_PROBE=false TTAKKARI_CONTEXT_EMBEDDER=hash TTAKKARI_GAME_AUTO_BUILD=false
export TTAKKARI_DESK_WARM_POOL=false TTAKKARI_DESK_QWEN_ENABLED=false TTAKKARI_PDF_OCR=off
export TTAKKARI_LOCAL_STT_MODEL_PATH=$UV2/missing-model
unset CLAUDE_CONFIG_DIR CODEX_HOME ANTHROPIC_API_KEY OPENAI_API_KEY TTAKKARI_TEST_DB
export TTAKKARI_ENGINE_PROFILES='[]'  # 기본 계정 시드를 막는다(시드된 기본 계정은 실제 키체인 토큰을 읽는다)
