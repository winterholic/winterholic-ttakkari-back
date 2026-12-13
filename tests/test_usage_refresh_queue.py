"""The snapshot/queue path must not synchronously touch provider credentials or models."""
from __future__ import annotations

import uuid

from ttakkari.config import get_settings
from ttakkari.db import sessionmaker
from ttakkari.runs import usage, usage_collector, usage_queue


async def test_refresh_queue_coalesces_and_collector_acknowledges(client, auth, monkeypatch):
    monkeypatch.setattr(get_settings(), "usage_poll_seconds", 300)
    rows = (await client.get("/api/accounts", headers=auth)).json()
    aid = uuid.UUID(next(a["id"] for a in rows if a["engine"] == "claude"))
    body = {"ids": [str(aid)]}
    first = await client.post("/api/accounts/usage/requests", json=body, headers=auth)
    assert first.status_code == 202 and first.json()["accepted"] == [str(aid)]
    async with sessionmaker()() as db:
        token = (await usage_queue.pending(db))[aid]
    second = await client.post("/api/accounts/usage/requests", json=body, headers=auth)
    assert second.status_code == 202
    async with sessionmaker()() as db:
        assert (await usage_queue.pending(db))[aid] == token

    calls = []

    async def fetch(account_id, engine, config_dir):
        calls.append(account_id)
        return usage.Usage(error="fixture")

    snapshot = (await client.get("/api/accounts/usage/snapshot", headers=auth)).json()
    assert next(a for a in snapshot["accounts"] if a["id"] == str(aid))["refreshing"]
    assert not calls
    await usage_collector.Collector(fetch).tick(now=100)
    assert calls == [aid]
    async with sessionmaker()() as db:
        assert aid not in await usage_queue.pending(db)
    snapshot = (await client.get("/api/accounts/usage/snapshot", headers=auth)).json()
    assert not next(a for a in snapshot["accounts"] if a["id"] == str(aid))["refreshing"]


async def test_refresh_queue_rejects_unknown_and_disabled_collector(client, auth, monkeypatch):
    monkeypatch.setattr(get_settings(), "usage_poll_seconds", 0)
    body = {"ids": [str(uuid.uuid4())]}
    assert (await client.post("/api/accounts/usage/requests", json=body, headers=auth)).status_code == 503
    monkeypatch.setattr(get_settings(), "usage_poll_seconds", 300)
    assert (await client.post("/api/accounts/usage/requests", json=body, headers=auth)).status_code == 404
