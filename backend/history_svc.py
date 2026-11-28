"""变更与业务历史聚合。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from auth import current_user
from db import connect

router = APIRouter(prefix="/api/history", tags=["history"])

# basispad-05 本枪冻结事故句：仅标记价实体的冻结/解冻/拒写/争用，禁止邻题照抄
MARK_FROZEN_ACTIONS = ("freeze", "unfreeze", "reject_frozen", "lock_contend", "upsert")


@router.get("/timeline")
def timeline(user=Depends(current_user)):
    with connect() as conn:
        events = []
        for r in conn.execute(
            "SELECT id, code, status, created_at, 'ticket' AS kind FROM tickets ORDER BY id DESC LIMIT 30"
        ).fetchall():
            events.append(dict(r))
        for r in conn.execute(
            "SELECT id, code, source AS status, created_at, 'fill' AS kind FROM fills ORDER BY id DESC LIMIT 30"
        ).fetchall():
            events.append(dict(r))
        for r in conn.execute(
            "SELECT id, code, status, created_at, 'funding' AS kind FROM funding_snapshots ORDER BY id DESC LIMIT 20"
        ).fetchall():
            events.append(dict(r))
        for r in conn.execute(
            "SELECT id, code, status, created_at, 'settle' AS kind FROM settle_batches ORDER BY id DESC LIMIT 20"
        ).fetchall():
            events.append(dict(r))
        for r in conn.execute(
            "SELECT id, code, status, created_at, 'liq' AS kind FROM liquidation_queue ORDER BY id DESC LIMIT 20"
        ).fetchall():
            events.append(dict(r))
        # 标记冻结改价事件（拒写/争用/冻结/解冻），与保证金占用联查同源审计
        placeholders = ",".join("?" for _ in MARK_FROZEN_ACTIONS)
        for r in conn.execute(
            f"SELECT id, action AS code, action AS status, created_at, detail, entity_id,"
            f" 'mark_event' AS kind FROM audit_logs WHERE entity='mark' AND action IN ({placeholders})"
            " ORDER BY id DESC LIMIT 30",
            MARK_FROZEN_ACTIONS,
        ).fetchall():
            events.append(dict(r))
        events.sort(key=lambda x: x.get("created_at") or 0, reverse=True)
        return events[:80]
