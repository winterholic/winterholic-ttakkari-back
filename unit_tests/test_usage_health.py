from ttakkari.runs import usage, usage_health


def test_health_distinguishes_rate_limit_and_auth():
    assert usage_health.classify(usage.Usage(error="401"), False) == "auth"
    assert usage_health.classify(usage.Usage(error="429", retry_after_seconds=120), False) == "rate_limit"
    assert usage_health.classify(usage.Usage(error="timeout"), False) == "timeout"
    assert usage_health.classify(usage.Usage(), False) == "unobserved"


def test_freshness_thresholds_and_disabled():
    now = 100000.0
    assert usage_health.freshness(None, now, True) == "unknown"
    assert usage_health.freshness(now - 7200, now, True) == "delayed"
    assert usage_health.freshness(now - 86400, now, True) == "critical"
    assert usage_health.freshness(now - 86400, now, False) == "off"
    assert usage_health.freshness(now - 60, now, True) == "recent"
