"""结算戊册 basispad-05 争用：两路并发「标记冻结改价互斥」无锁双成。

占锁名固定为「标记冻结改价互斥」（resource 形如 mark_freeze_write:{instrument_id}）。
两路（冻结 / 改价）临界区时间重叠时：
- 同一时刻只允许一路持锁成功；
- 败方不得落正式成功行，只记争用（HTTPException 409 + audit action=lock_contend）；
- 正式标记册的任一行至多被一路原子改写，禁止交叉写、无锁双成。

SQLite/WAL 下写者在 BEGIN IMMEDIATE 处天然串行：若一路在另一路启动前已完整
提交释锁，两路表现为串行（可皆成功，但写互不交叉）；真重叠时必有一败。
本测在真实线程直调服务函数（独立连接、真 BEGIN IMMEDIATE），并以确定性持锁段
强制制造重叠，验证败方零正式、只记 lock_contend。并发入口名保留 race_mark_frozen。
"""
from __future__ import annotations

import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("BASISPAD_TEST", "1")

import db as dbmod  # noqa: E402

dbmod.DB_PATH = ROOT / "data" / "test_app.db"
if dbmod.DB_PATH.exists():
    dbmod.DB_PATH.unlink()

from app import app  # noqa: E402
import marks_svc  # noqa: E402

INSTRUMENT_ID = 2
LOCK_RESOURCE = f"mark_freeze_write:{INSTRUMENT_ID}"
ROUNDS = 12

TRADER = {"username": "trader", "role": "trader"}
ADMIN = {"username": "admin", "role": "admin"}


@pytest.fixture(scope="module")
def client():
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _token(client, username, password):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _mark_row():
    with dbmod.connect() as conn:
        return dict(
            conn.execute(
                "SELECT * FROM mark_prices WHERE instrument_id=?", (INSTRUMENT_ID,)
            ).fetchone()
        )


def _contend_count():
    with dbmod.connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action='lock_contend' AND entity='mark'"
            " AND entity_id=? AND detail LIKE ?",
            (str(INSTRUMENT_ID), f"%{LOCK_RESOURCE}%"),
        ).fetchone()["c"]


def _call(fn):
    """线程内直调服务函数，统一捕获 409。"""
    try:
        out = fn()
        return 200, out
    except HTTPException as exc:
        return exc.status_code, str(exc.detail)


def test_race_mark_frozen_no_double_success(client):
    trader_h = _token(client, "trader", "trader123")
    admin_h = _token(client, "admin", "admin123")
    assert _mark_row()["status"] == "live"

    # 第一段：真实线程并发直调服务，冻结与改价抢同一把「标记冻结改价互斥」。
    # SQLite/WAL 下写者在 BEGIN IMMEDIATE 处串行：若两路临界区时间重叠则必有一败
    # （MK-LOCK-CONTEND 或随后的 MK-FROZEN-WRITE）；若一路在另一路启动前已完整
    # 提交释锁，则两路串行皆可成功——但每个正式行只可能被一路原子改写，绝无交叉。
    # 锁在重叠期的硬互斥由第二段确定性争用覆盖。
    for seq in range(ROUNDS):
        round_start = _mark_row()
        barrier = threading.Barrier(2)

        def freeze_call():
            barrier.wait()
            return _call(lambda: marks_svc.freeze_mark(INSTRUMENT_ID, ADMIN))

        def upsert_call():
            barrier.wait()
            body = marks_svc.MarkBody(
                instrument_id=INSTRUMENT_ID,
                mark=round_start["mark"] + 100.0 + seq,
                index_price=round_start["index_price"],
            )
            return _call(lambda: marks_svc.upsert_mark(body, TRADER))

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(freeze_call)
            f2 = pool.submit(upsert_call)
            code1, body1 = f1.result()
            code2, body2 = f2.result()

        official = _mark_row()

        if code1 == 200 and code2 == 200:
            # 串行双成：两路未时间重叠。最终态必为冻结，且正式标记只被改价一路写过，
            # 冻结一路未碰价；不存在同列被两路交叉改写。
            assert official["status"] == "frozen"
            assert official["mark"] == round_start["mark"] + 100.0 + seq
            assert official["index_price"] == round_start["index_price"]
            # 复位到 live 进入下一轮
            r = client.post(f"/api/marks/{INSTRUMENT_ID}/unfreeze", headers=admin_h)
            assert r.status_code == 200
            continue

        # 重叠互斥：恰好一路成功
        if code1 == 200:
            # 冻结得锁：改价一路必 409（锁争用或冻结拒写），本轮正式标记零改
            assert code2 == 409
            assert official["status"] == "frozen"
            assert official["mark"] == round_start["mark"]
            assert official["index_price"] == round_start["index_price"]
            assert "MK-LOCK-CONTEND" in str(body2) or "MK-FROZEN-WRITE" in str(body2)
            r = client.post(f"/api/marks/{INSTRUMENT_ID}/unfreeze", headers=admin_h)
            assert r.status_code == 200
        else:
            # 改价得锁：冻结一路为败方，正式标记仍 live，且只被改价一路写过
            assert code2 == 200
            assert code1 == 409 and "MK-LOCK-CONTEND" in str(body1)
            assert official["status"] == "live"
            assert official["mark"] == round_start["mark"] + 100.0 + seq

    # 第二段：确定性争用（race_mark_frozen 的硬互斥证据）。独立连接占住互斥锁并
    # 提交（锁行在 TTL 内持久，仅归还连接不释放锁），两路并发在毫秒级读到锁行，
    # 必败且只记 lock_contend——这是真重叠下互斥锁必然串行化写者的确定性验证。
    holder_conn = dbmod.connect()
    import time as _time
    holder_conn.execute(
        "INSERT INTO write_locks(resource,holder,reason,expires_at) VALUES(?,?,?,?)"
        " ON CONFLICT(resource) DO UPDATE SET holder=excluded.holder,"
        " reason=excluded.reason, expires_at=excluded.expires_at",
        (LOCK_RESOURCE, "deterministic_holder", "race_mark_frozen", _time.time() + 120),
    )
    holder_conn.commit()
    holder_conn.close()
    try:
        held = _mark_row()
        before_contend = _contend_count()
        barrier = threading.Barrier(2)

        def contend_freeze():
            barrier.wait()
            return _call(lambda: marks_svc.freeze_mark(INSTRUMENT_ID, ADMIN))

        def contend_upsert():
            barrier.wait()
            body = marks_svc.MarkBody(instrument_id=INSTRUMENT_ID, mark=424242.0, index_price=1.0)
            return _call(lambda: marks_svc.upsert_mark(body, TRADER))

        with ThreadPoolExecutor(max_workers=2) as pool:
            cf = pool.submit(contend_freeze)
            cu = pool.submit(contend_upsert)
            rc_f, body_f = cf.result()
            rc_u, body_u = cu.result()

        assert rc_f == 409 and "MK-LOCK-CONTEND" in str(body_f)
        assert rc_u == 409 and "MK-LOCK-CONTEND" in str(body_u)
        after = _mark_row()
        # 双败方均不得落正式成功行
        assert after["mark"] == held["mark"]
        assert after["index_price"] == held["index_price"]
        assert after["status"] == held["status"]
        assert _contend_count() >= before_contend + 2
    finally:
        with dbmod.connect() as cleanup:
            cleanup.execute(
                "DELETE FROM write_locks WHERE resource=?", (LOCK_RESOURCE,)
            )
            cleanup.commit()

    # 收束：正式冻结后再改价必败，正式标记零改
    r = client.post(f"/api/marks/{INSTRUMENT_ID}/freeze", headers=admin_h)
    assert r.status_code == 200
    frozen_row = _mark_row()
    r = client.post(
        "/api/marks/upsert",
        headers=trader_h,
        json={"instrument_id": INSTRUMENT_ID, "mark": 424242.0, "index_price": 1.0},
    )
    assert r.status_code == 409 and "MK-FROZEN-WRITE" in r.json()["detail"]
    assert _mark_row()["mark"] == frozen_row["mark"]
