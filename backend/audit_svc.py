"""审计只读。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from auth import current_user
from db import connect

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("")
def list_audit(limit: int = 100, entity: str | None = None, action: str | None = None,
               user=Depends(current_user)):
    limit = max(1, min(limit, 500))
    sql = "SELECT * FROM audit_logs WHERE 1=1"
    args: list = []
    if entity:
        sql += " AND entity=?"
        args.append(entity)
    if action:
        sql += " AND action=?"
        args.append(action)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    with connect() as conn:
        rows = conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]
