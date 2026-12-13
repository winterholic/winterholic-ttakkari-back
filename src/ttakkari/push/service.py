"""알림함 저장과 Web Push. 유형별 수신 설정이 켜진 알림만 저장·발송한다.
메인·하위 에이전트 알림을 구분하며 하위 알림은 기본 꺼짐이다.
성공 완료·취소·서버 재시작 중단은 알리지 않는다. 실패해도 Run 기록에는 영향을 주지 않는다(호출한 manager 가 예외를 잡는다)."""

from __future__ import annotations

import asyncio
import enum
import json
import logging
import uuid
from typing import Any

from pywebpush import WebPushException, webpush
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from ttakkari import audit
from ttakkari.db import sessionmaker
from ttakkari.models import (
    ChatSession,
    Notification,
    PushSubscription,
    Run,
    RunStatus,
    SessionKind,
    utcnow,
)
from ttakkari.push import vapid

log = logging.getLogger(__name__)

class PushKind(enum.StrEnum):
    """알림 종류. 값은 감사 로그 action 이다. 새 기능이 알림을 붙이려면 여기에 항목을 더하고 `notify()` 를 부른다."""

    run_waiting = "push.run_waiting"  # 모든 계정이 사용량 한도라 Run 이 초기화를 기다림
    run_failed = "push.run_finished"  # Run 오류 실패(자동). 이름은 기존 감사 로그와 이어지게 유지
    agent = "push.agent"  # 에이전트가 MCP notify_user 로 직접 보냄
    worker_agent = "push.worker_agent"  # 하위 에이전트의 직접 알림
    worker_failed = "push.worker_failed"  # 하위 작업 실패
    worker_waiting = "push.worker_waiting"  # 하위 작업 한도·용량 대기
    stall = "push.stall"  # 정지·대기 정체가 기획 알림 뒤에도 풀리지 않아 사용자에게 올리는 경고(runs/watchdog.py)
    test = "push.test_sent"  # 설정 화면의 테스트 알림
    calendar_reminder = "push.calendar_reminder"  # 일정 알림(planner/reminders.py)
    checklist_reminder = "push.checklist_reminder"
    meeting = "push.meeting"  # 회의록 분석 완료·실패(meetings/pipeline.py)
    deployment = "push.deployment"  # 사용자가 기다리는 최초 무중단 배포 전환 결과
    server_hang = "push.server_hang"  # 서버 프로세스가 살아 있지만 응답이 없어 감독이 알리거나 재시작함
    weather = "push.weather"  # 매일 날씨 브리핑
    notebooklm = "push.notebooklm"  # NotebookLM 단독 시절의 로그인 만료 알림(이미 쌓인 알림함 기록용으로 유지)
    google_account = "push.google_account"  # Google 계정 세션 만료(재로그인 필요) 계정당 1회 알림
    subscription = "push.subscription"  # Codex 주간 자동 활성화 결과
    usage_health = "push.usage_health"  # 장기 미갱신 계정 요약


INBOX_CATEGORY = {
    PushKind.run_waiting: "tasks", PushKind.run_failed: "tasks", PushKind.agent: "assistant",
    PushKind.calendar_reminder: "planner", PushKind.checklist_reminder: "planner",
    PushKind.meeting: "meetings", PushKind.deployment: "system", PushKind.test: "system",
    PushKind.worker_agent: "tasks", PushKind.worker_failed: "tasks", PushKind.worker_waiting: "tasks",
    PushKind.stall: "tasks",
    PushKind.weather: "weather", PushKind.notebooklm: "system", PushKind.google_account: "system",
    PushKind.subscription: "system", PushKind.server_hang: "system", PushKind.usage_health: "system",
}


def internal_url(url: str) -> str:
    return url if url.startswith("/") and not url.startswith("//") and "\\" not in url and not any(
        ord(c) < 32 or ord(c) == 127 for c in url) else "/notifications"


# 사용자가 직접 멈춘 cancelled, 배포·재시작으로 끊긴 interrupted, 정상 완료 succeeded 는 알리지 않는다.
NOTIFY_TITLES = {RunStatus.failed: "작업 실패"}
BODY_LIMIT = 80
GONE = {404, 410}


def build_payload(run: Run, session_title: str | None) -> dict[str, str]:
    """푸시 서버를 거치므로 경로·에러 원문은 넣지 않는다."""
    body = session_title or "새 세션"
    if len(body) > BODY_LIMIT:
        body = body[: BODY_LIMIT - 1] + "…"
    sid = str(run.session_id)
    return {"title": NOTIFY_TITLES.get(run.status, "작업 실패"), "body": body, "url": f"/chat/{sid}", "tag": sid}


def _send_sync(sub: dict[str, Any], payload: str) -> int | None:
    """성공하면 None, 서버가 거절하면 HTTP 상태, 그 밖의 예외는 그대로 올린다."""
    key, claims = vapid.signer()
    try:
        webpush(
            {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
            data=payload, vapid_private_key=key, vapid_claims=dict(claims), ttl=3600, timeout=10,
        )
    except WebPushException as e:
        status = getattr(e.response, "status_code", None)
        if status is None:
            raise
        return status
    return None


async def _deliver(payload: dict[str, str], *, action: str, target_id: Any = None) -> dict[str, int]:
    """모든 구독에 보낸다. 404/410 이면 구독을 지운다. 결과 집계를 돌려준다."""
    async with sessionmaker()() as db:
        subs = [
            {"id": s.id, "endpoint": s.endpoint, "p256dh": s.p256dh, "auth": s.auth}
            for s in await db.scalars(select(PushSubscription))
        ]
    if not subs:
        return {"sent": 0, "removed": 0, "failed": 0}
    data = json.dumps(payload, ensure_ascii=False)

    async def one(sub: dict[str, Any]) -> tuple[uuid.UUID, str]:
        try:
            status = await asyncio.to_thread(_send_sync, sub, data)
        except Exception as e:  # noqa: BLE001 - 한 기기 실패가 다른 기기 발송을 막지 않게 한다.
            log.warning("web push failed: %s", type(e).__name__)
            return sub["id"], "failed"
        if status is None:
            return sub["id"], "sent"
        if status in GONE:
            return sub["id"], "gone"
        log.warning("web push rejected: status=%s", status)
        return sub["id"], "failed"

    results = await asyncio.gather(*(one(s) for s in subs))
    gone = [i for i, r in results if r == "gone"]
    ok = [i for i, r in results if r == "sent"]
    counts = {"sent": len(ok), "removed": len(gone), "failed": len(results) - len(ok) - len(gone)}
    async with sessionmaker()() as db:
        if gone:
            await db.execute(delete(PushSubscription).where(PushSubscription.id.in_(gone)))
        if ok:
            for s in await db.scalars(select(PushSubscription).where(PushSubscription.id.in_(ok))):
                s.last_success_at = utcnow()
        audit.record(db, actor="system", action=action, outcome="ok" if not counts["failed"] else "error",
                     target_id=target_id, detail=counts)
        await db.commit()
    return counts


async def notify(kind: PushKind, title: str, body: str = "", *, url: str = "/chat", tag: str | None = None,
                 target_id: Any = None, dedupe_key: str | None = None,
                 source_session_id: uuid.UUID | None = None) -> dict[str, int]:
    """푸시 발송의 유일한 진입점. 기능 쪽에서는 `await notify(PushKind.x, "제목", "본문", url=...)` 한 줄이면 된다.
    수신 설정이 꺼진 유형은 새 알림함 저장과 푸시를 모두 생략한다. 켜진 유형만 구독 유무·전송 결과와 무관하게
    알림함에 먼저 저장한다. 같은 `tag` 는 기기에서만 합쳐지고 알림함은 개별 기록을 남긴다.
    결과 집계는 감사 로그 `kind` 값으로 남는다."""
    from ttakkari.push.preferences import enabled

    url = internal_url(url)
    async with sessionmaker()() as db:
        # 부모가 접수인 기획 세션은 사용자에게 결과를 보내는 메인이다.
        # 작업 세션과 기획/작업 세션 아래의 중첩 기획은 하위 알림으로 구분한다.
        if source_session_id is not None:
            source = await db.get(ChatSession, source_session_id)
            child = source is not None and source.kind == SessionKind.worker
            if source is not None and source.parent_id is not None:
                parent_kind = await db.scalar(select(ChatSession.kind).where(ChatSession.id == source.parent_id))
                child = child or parent_kind != SessionKind.desk
            if child:
                kind = {PushKind.agent: PushKind.worker_agent, PushKind.run_failed: PushKind.worker_failed,
                        PushKind.run_waiting: PushKind.worker_waiting}.get(kind, kind)
        if not await enabled(db, kind):
            log.info("notification suppressed by preference: kind=%s", kind.value)
            return {"sent": 0, "removed": 0, "failed": 0, "suppressed": 1}
        row = Notification(kind=kind.value, category=INBOX_CATEGORY[kind], title=title, body=body, url=url,
                           dedupe_key=dedupe_key)
        if dedupe_key:
            inserted = await db.scalar(insert(Notification).values(
                kind=kind.value, category=INBOX_CATEGORY[kind], title=title, body=body, url=url,
                dedupe_key=dedupe_key,
            ).on_conflict_do_nothing(index_elements=[Notification.dedupe_key],
                                     index_where=Notification.dedupe_key.is_not(None)).returning(Notification.id))
            if inserted is None:
                await db.commit()
                return {"sent": 0, "removed": 0, "failed": 0, "deduplicated": 1}
        else:
            db.add(row)
        await db.commit()
    payload = {"title": title, "body": body, "url": url, "tag": tag or kind.value}
    return await _deliver(payload, action=kind.value, target_id=target_id)


async def notify_run_finished(run: Run, session_title: str | None) -> None:
    if run.status not in NOTIFY_TITLES:
        return
    p = build_payload(run, session_title)
    await notify(PushKind.run_failed, p["title"], p["body"], url=p["url"], tag=p["tag"], target_id=run.id, source_session_id=run.session_id)
