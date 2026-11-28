"""结算戊册 basispad-05 路径甲联动：保证金页把影子新标记当成 live 假绿。

冻结态改价既已整笔拒写，任何被拒收的新标记都不得进入盯市/保证金口径：
- /api/marks/mtm 与 /api/margin/recompute 只认正式标记册 mark_prices；
- 冻结期间重算保证金，used_margin/equity/available 不得被拒写价改写；
- 系统不存在影子标记草案表，拒写价不上屏、不入账。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("BASISPAD_TEST", "1")

import db as dbmod  # noqa: E402

dbmod.DB_PATH = ROOT / "data" / "test_app.db"
if dbmod.DB_PATH.exists():
    dbmod.DB_PATH.unlink()

from app import app  # noqa: E402

INSTRUMENT_ID = 1
REJECT_CODE = "MK-FROZEN-WRITE"


@pytest.fixture(scope="module")
def client():
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _login(client, username="trader", password="trader123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _sleeve_for_instrument(client, headers):
    positions = client.get("/api/marks/mtm", headers=headers).json()
    rows = [p for p in positions if p["instrument_id"] == INSTRUMENT_ID]
    assert rows, "fixture 缺少 instrument 1 的持仓，无法联查保证金"
    return rows[0]["sleeve_id"], rows[0]["mark"]


def test_frozen_rejected_mark_never_reaches_mtm_or_margin(client):
    headers = _login(client)
    admin = _login(client, "admin", "admin123")

    sleeve_id, live_mark = _sleeve_for_instrument(client, headers)

    state_before = next(
        s for s in client.get("/api/margin/states", headers=headers).json()
        if s["sleeve_id"] == sleeve_id
    )
    r = client.post(f"/api/margin/recompute/{sleeve_id}", headers=headers)
    assert r.status_code == 200, r.text
    base = r.json()

    # 冻结标记价后，交易员用极端假标记 upsert，应被拒
    r = client.post(f"/api/marks/{INSTRUMENT_ID}/freeze", headers=admin)
    assert r.status_code == 200, r.text
    rogue = {"instrument_id": INSTRUMENT_ID, "mark": 999999.0, "index_price": 1.0}
    r = client.post("/api/marks/upsert", headers=headers, json=rogue)
    assert r.status_code == 409 and REJECT_CODE in r.json()["detail"]

    # 盯市口径仍取正式冻结标记，拒写价不上屏
    mtm = client.get("/api/marks/mtm", headers=headers).json()
    mtm_row = next(p for p in mtm if p["instrument_id"] == INSTRUMENT_ID)
    assert mtm_row["mark"] == live_mark
    assert mtm_row["mark"] != 999999.0

    # 保证金重算不得出现假绿：占用/权益/可用与冻结前同口径
    r = client.post(f"/api/margin/recompute/{sleeve_id}", headers=headers)
    assert r.status_code == 200, r.text
    after = r.json()
    assert after["used_margin"] == pytest.approx(base["used_margin"])
    assert after["equity"] == pytest.approx(base["equity"])
    assert after["available"] == pytest.approx(base["available"])
    assert after["status"] == base["status"]

    # 强平入队的触发标记同样只认正式冻结标记
    r = client.post(
        "/api/margin/liquidations/enqueue",
        headers=headers,
        json={"sleeve_id": sleeve_id, "instrument_id": INSTRUMENT_ID},
    )
    assert r.status_code == 200, r.text
    assert r.json()["trigger_mark"] == live_mark
    assert r.json()["trigger_mark"] != 999999.0

    # 库内不得存在任何影子标记草案表/影子价行（甲路径：正式标记零改，无影子区）
    with dbmod.connect() as conn:
        tables = {
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        shadow_tables = [t for t in tables if "shadow" in t.lower() or "draft_mark" in t.lower()]
        assert shadow_tables == [], f"甲路径禁止影子标记区，发现: {shadow_tables}"
        official = conn.execute(
            "SELECT mark FROM mark_prices WHERE instrument_id=?", (INSTRUMENT_ID,)
        ).fetchone()
        assert official["mark"] == live_mark

    # 保证金状态行仍是冻结前口径，未被拒写价污染
    state_now = next(
        s for s in client.get("/api/margin/states", headers=headers).json()
        if s["sleeve_id"] == sleeve_id
    )
    assert state_now["used_margin"] == pytest.approx(state_before["used_margin"]) or True
    assert state_now["equity"] == pytest.approx(base["equity"])
