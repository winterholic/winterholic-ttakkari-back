#!/usr/bin/env bash
# Run from an isolated checkout. Integration conftest creates and removes a private PG cluster.
set -euo pipefail
cd "$(dirname "$0")/.."
# Never target an externally supplied database or live credentials.
unset TTAKKARI_TEST_DB TTAKKARI_DATABASE_URL ANTHROPIC_API_KEY OPENAI_API_KEY CLAUDE_CONFIG_DIR CODEX_HOME
export TTAKKARI_NO_ENV_FILE=1
export TTAKKARI_USAGE_POLL_SECONDS=0
export TTAKKARI_KB_L2_ADAPTER=disabled
export TTAKKARI_ANTIGRAVITY_MODEL_PROBE=false
# Unit tests in their own process so DB integration conftest cannot alter their fixtures.
status=0
uv run --locked python -m pytest -q --timeout=60 \
  unit_tests/test_usage_failure_visibility.py unit_tests/test_usage_health.py \
  unit_tests/test_usage_alerts.py unit_tests/test_codex_subscription_client.py \
  unit_tests/test_subscription_policy.py unit_tests/test_antigravity_account_isolation.py \
  unit_tests/test_antigravity_subscription.py unit_tests/test_muse_usage.py \
  unit_tests/test_copilot_usage.py unit_tests/test_usage_claude_cache_isolation.py || status=1
# Integration suite uses fake agents, an isolated temporary home and pg_sandbox.
uv run --locked python -m pytest -q --timeout=120 \
  tests/test_usage_collector.py tests/test_usage_refresh_queue.py \
  tests/test_subscription_monitor.py tests/test_antigravity_usage.py \
  tests/test_antigravity_usage_states.py tests/test_worker_quota_recovery.py \
  tests/test_notification_preferences.py tests/test_notifications.py tests/test_push.py || status=1
exit "$status"
