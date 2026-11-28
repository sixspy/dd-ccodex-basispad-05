"""标记价与基差。

basispad-05「标记价冻结后禁止改价」甲路径（当班锁死，禁止与影子草案路径混用）：
- status='frozen' 时 upsert 整笔拒写（MK-FROZEN-WRITE），正式标记册 mark_prices 零改；
- 冻结/解冻/改价同占「标记冻结改价互斥」锁：占锁行与业务写入、释锁在同一
  BEGIN IMMEDIATE 事务内原子提交，不存在锁与业务的中间态；败方只记 lock_contend、零正式；
- 拒写留审计；系统不设影子标记区，拒写价不上屏，盯市/保证金/结算只认正式标记册。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user, require_roles
from db import audit, connect, row_to_dict
from locks import begin_mark_freeze_write, finish_mark_freeze_write
from policies import assert_writable_role, unrealized_pnl

router = APIRouter(prefix="/api/marks", tags=["marks"])

# basispad-05 冻结态改价拒写码（交班须写清冻结簿号与拒写码）
REJECT_FROZEN_WRITE = "MK-FROZEN-WRITE"
LOCK_CONTEND = "MK-LOCK-CONTEND"


class MarkBody(BaseModel):
    instrument_id: int
    mark: float
    index_price: float
    status: str = "live"


@router.get("")
def list_marks(user=Depends(current_user)):
    with connect() as conn:
        rows = conn.execute(
            "SELECT m.*, i.symbol FROM mark_prices m JOIN instruments i ON i.id=m.instrument_id ORDER BY m.instrument_id"
        ).fetchall()
        return [dict(r) for r in rows]


@router.post("/upsert")
def upsert_mark(body: MarkBody, user=Depends(require_roles("admin", "trader"))):
    assert_writable_role(user["role"])
    with connect() as conn:
        resource, acquired = begin_mark_freeze_write(
            conn, body.instrument_id, user["username"], "upsert_mark"
        )
        if not acquired:
            # 败方：begin 阶段已回滚并只记 lock_contend
            raise HTTPException(409, f"{LOCK_CONTEND} 标记冻结改价互斥争用败方，正式标记零改")
        try:
            inst = conn.execute("SELECT * FROM instruments WHERE id=?", (body.instrument_id,)).fetchone()
            if not inst:
                raise HTTPException(404, "标的不存在")
            # 结算锁定时禁止改标记价（冻结态与改价拒写同票核销）
            if conn.execute("SELECT 1 FROM settle_batches WHERE status='locked'").fetchone():
                raise HTTPException(409, "结算批次锁定中，禁止改标记价")
            current = conn.execute(
                "SELECT * FROM mark_prices WHERE instrument_id=?", (body.instrument_id,)
            ).fetchone()
            if not current:
                raise HTTPException(404, "无标记价")
            # 甲路径：冻结态改价整笔拒写，正式标记册零增零改。
            # 审计与释锁同事务提交；正式标记行不在本事务内被改写。
            if current["status"] == "frozen":
                audit(
                    conn,
                    user["username"],
                    "reject_frozen",
                    "mark",
                    body.instrument_id,
                    f"{REJECT_FROZEN_WRITE} frozen_book=mark_prices"
                    f" reject_mark={body.mark} reject_index={body.index_price}"
                    f" kept_mark={current['mark']} kept_index={current['index_price']}",
                )
                finish_mark_freeze_write(conn, resource, user["username"])
                conn.commit()
                raise HTTPException(
                    409,
                    f"{REJECT_FROZEN_WRITE} 标记价冻结中，禁止更新 mark/index，正式标记册零改",
                )
            basis = 0.0
            if body.index_price:
                basis = (body.mark - body.index_price) / body.index_price * 10000.0
            now = time.time()
            conn.execute(
                "INSERT INTO mark_prices(instrument_id,mark,index_price,basis_bps,status,as_of)"
                " VALUES(?,?,?,?,?,?) ON CONFLICT(instrument_id) DO UPDATE SET"
                " mark=excluded.mark, index_price=excluded.index_price, basis_bps=excluded.basis_bps,"
                " status=excluded.status, as_of=excluded.as_of",
                (body.instrument_id, body.mark, body.index_price, basis, body.status, now),
            )
            # 账实同源：正式标记册即盯市/保证金/结算唯一取数源，无影子区双写
            audit(conn, user["username"], "upsert", "mark", body.instrument_id, f"mark={body.mark}")
            # 释锁并入业务事务，一次 COMMIT 原子落库，无中间态窗口
            finish_mark_freeze_write(conn, resource, user["username"])
            conn.commit()
            return row_to_dict(
                conn.execute(
                    "SELECT * FROM mark_prices WHERE instrument_id=?", (body.instrument_id,)
                ).fetchone()
            )
        except HTTPException:
            if conn.in_transaction:
                conn.rollback()
            raise


@router.get("/mtm")
def mtm_report(user=Depends(current_user)):
    """盯市只认正式标记册；冻结标记保持冻结口径，拒写价永不上屏。"""
    with connect() as conn:
        out = []
        for p in conn.execute("SELECT * FROM positions WHERE qty != 0").fetchall():
            mark_row = conn.execute(
                "SELECT mark,status FROM mark_prices WHERE instrument_id=?", (p["instrument_id"],)
            ).fetchone()
            m = mark_row["mark"] if mark_row else p["avg_entry"]
            out.append(
                {
                    "sleeve_id": p["sleeve_id"],
                    "instrument_id": p["instrument_id"],
                    "qty": p["qty"],
                    "avg_entry": p["avg_entry"],
                    "mark": m,
                    "mark_status": mark_row["status"] if mark_row else "missing",
                    "mark_source": "official_mark_prices",
                    "upnl": unrealized_pnl(p["qty"], p["avg_entry"], m),
                }
            )
        return out


@router.post("/{instrument_id}/freeze")
def freeze_mark(instrument_id: int, user=Depends(require_roles("admin"))):
    with connect() as conn:
        resource, acquired = begin_mark_freeze_write(
            conn, instrument_id, user["username"], "freeze_mark"
        )
        if not acquired:
            raise HTTPException(409, f"{LOCK_CONTEND} 标记冻结改价互斥争用败方，冻结未生效")
        try:
            row = conn.execute(
                "SELECT * FROM mark_prices WHERE instrument_id=?", (instrument_id,)
            ).fetchone()
            if not row:
                raise HTTPException(404, "无标记价")
            if row["status"] != "frozen":
                conn.execute(
                    "UPDATE mark_prices SET status='frozen' WHERE instrument_id=?", (instrument_id,)
                )
                audit(
                    conn,
                    user["username"],
                    "freeze",
                    "mark",
                    instrument_id,
                    f"frozen book=mark_prices mark={row['mark']} index={row['index_price']}",
                )
            finish_mark_freeze_write(conn, resource, user["username"])
            conn.commit()
        except HTTPException:
            if conn.in_transaction:
                conn.rollback()
            raise
        return {"ok": True, "status": "frozen"}


@router.post("/{instrument_id}/unfreeze")
def unfreeze_mark(instrument_id: int, user=Depends(require_roles("admin"))):
    """双人解冻枪的对侧入口：仅解冻，不改任何价；解冻后 upsert 才可写。"""
    with connect() as conn:
        resource, acquired = begin_mark_freeze_write(
            conn, instrument_id, user["username"], "unfreeze_mark"
        )
        if not acquired:
            raise HTTPException(409, f"{LOCK_CONTEND} 标记冻结改价互斥争用败方，解冻未生效")
        try:
            row = conn.execute(
                "SELECT * FROM mark_prices WHERE instrument_id=?", (instrument_id,)
            ).fetchone()
            if not row:
                raise HTTPException(404, "无标记价")
            if row["status"] != "frozen":
                raise HTTPException(409, "仅 frozen 可解冻")
            conn.execute(
                "UPDATE mark_prices SET status='live' WHERE instrument_id=?", (instrument_id,)
            )
            audit(
                conn,
                user["username"],
                "unfreeze",
                "mark",
                instrument_id,
                f"unfrozen book=mark_prices mark={row['mark']} index={row['index_price']}",
            )
            finish_mark_freeze_write(conn, resource, user["username"])
            conn.commit()
        except HTTPException:
            if conn.in_transaction:
                conn.rollback()
            raise
        return {"ok": True, "status": "live"}
