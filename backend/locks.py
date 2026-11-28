"""写路径资源锁。

连接采用 autocommit（isolation_level=None），事务边界完全显式：
- acquire_lock 以 BEGIN IMMEDIATE 立即取库级写锁，占锁行与后续业务写入同事务；
- 成功路把释锁 DELETE 并入同一事务后一次 COMMIT —— 锁与业务原子可见/可消，
  不存在“业务已提交、锁未释放”或“锁已释放、业务未提交”的中间态；
- 失败路 ROLLBACK，占锁行与业务行一同撤销，正式区零改；
- 争用败方另开独立连接只记 lock_contend，不污染业务事务。
"""
from __future__ import annotations

import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user
from db import audit, connect

router = APIRouter(prefix="/api/locks", tags=["locks"])


class LockBody(BaseModel):
    resource: str
    reason: str = ""
    ttl_sec: int = 120


class LockBusy(HTTPException):
    """占锁失败：败方不得落正式成功行，只记争用。"""

    def __init__(self, resource: str, holder: str):
        super().__init__(409, f"资源锁定中: {resource} by {holder}")
        self.resource = resource
        self.holder = holder


def acquire_lock(conn, resource: str, holder: str, reason: str = "", ttl_sec: int = 120) -> None:
    """BEGIN IMMEDIATE 原子占锁：库级写锁 + 锁行 UPSERT 在同一事务起点完成。

    互斥按资源判定：锁行未过期即资源被占，任何持有者（含同人重入）都必须等待/
    走争用，杜绝同账号两路并发借 holder 相同而双双获锁。
    """
    conn.execute("BEGIN IMMEDIATE")
    now = time.time()
    conn.execute("DELETE FROM write_locks WHERE expires_at < ?", (now,))
    row = conn.execute("SELECT * FROM write_locks WHERE resource=?", (resource,)).fetchone()
    if row and row["expires_at"] > now:
        raise LockBusy(resource, row["holder"])
    conn.execute(
        "INSERT INTO write_locks(resource,holder,reason,expires_at) VALUES(?,?,?,?)"
        " ON CONFLICT(resource) DO UPDATE SET holder=excluded.holder,"
        " reason=excluded.reason, expires_at=excluded.expires_at",
        (resource, holder, reason, now + ttl_sec),
    )


def release_lock(conn, resource: str, holder: str) -> None:
    """释锁 DELETE 并入调用方当前事务，随其 COMMIT 原子生效；无事务则独立提交。"""
    conn.execute("DELETE FROM write_locks WHERE resource=? AND holder=?", (resource, holder))
    if not conn.in_transaction:
        conn.commit()


# basispad-05 占锁名：标记冻结改价互斥（冻结与改价两路同资源互斥，败方零正式）
def mark_freeze_write_resource(instrument_id: int) -> str:
    return f"mark_freeze_write:{instrument_id}"


def begin_mark_freeze_write(conn, instrument_id: int, holder: str, reason: str):
    """进入「标记冻结改价互斥」原子临界区。

    返回 (resource, acquired)；acquired=False 表示本路为败方：
    业务事务已回滚（零正式行），并经独立连接只记 lock_contend。
    """
    resource = mark_freeze_write_resource(instrument_id)
    try:
        acquire_lock(conn, resource, holder, reason, ttl_sec=60)
    except LockBusy as exc:
        if conn.in_transaction:
            conn.rollback()
        with connect() as audit_conn:
            audit(
                audit_conn,
                holder,
                "lock_contend",
                "mark",
                instrument_id,
                f"MK-LOCK-CONTEND resource={exc.resource} holder={exc.holder} reason={reason}",
            )
            audit_conn.commit()
        return resource, False
    return resource, True


def finish_mark_freeze_write(conn, resource: str, holder: str) -> None:
    """成功路收尾：释锁 DELETE 并入当前事务（调用方随后一次 COMMIT 原子落库）。"""
    conn.execute("DELETE FROM write_locks WHERE resource=? AND holder=?", (resource, holder))


@router.get("")
def list_locks(user=Depends(current_user)):
    with connect() as conn:
        rows = conn.execute("SELECT * FROM write_locks ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]


@router.post("/acquire")
def api_acquire(body: LockBody, user=Depends(current_user)):
    with connect() as conn:
        try:
            acquire_lock(conn, body.resource, user["username"], body.reason, body.ttl_sec)
        except LockBusy as exc:
            conn.rollback()
            raise HTTPException(409, str(exc.detail))
        conn.commit()
    return {"ok": True, "resource": body.resource, "holder": user["username"]}


@router.post("/release")
def api_release(body: LockBody, user=Depends(current_user)):
    with connect() as conn:
        conn.execute(
            "DELETE FROM write_locks WHERE resource=? AND holder=?",
            (body.resource, user["username"]),
        )
        conn.commit()
    return {"ok": True}
