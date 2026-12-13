from ttakkari.runs.usage_alerts import overdue


def test_long_stale_alert_grace_for_unobserved_accounts():
    now = 100000.0
    assert not overdue(observed_at=None, created_at=now - 60, now=now)
    assert overdue(observed_at=None, created_at=now - 86400, now=now)
    assert overdue(observed_at=now - 86400, created_at=0, now=now)
    assert not overdue(observed_at=now - 60, created_at=0, now=now)
