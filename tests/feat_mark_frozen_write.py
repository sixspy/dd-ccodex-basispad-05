"""结算戊册 basispad-05 路径甲：frozen 标记价仍 upsert —— 冻结态改价整笔拒写。

口径（当班锁死，禁止与影子草案路径混用）：
- 标记价 status='frozen' 时，upsert 必须整笔拒写（409，拒写码 MK-FROZEN-WRITE）；
- 正式标记册 mark_prices 的 mark/index_price/basis_bps/status/as_of 零改；
- 拒写须留审计（action=reject_frozen, entity=mark）。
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


def _get_mark(client, headers):
    rows = client.get("/api/marks", headers=headers).json()
    return next(r for r in rows if r["instrument_id"] == INSTRUMENT_ID)


def test_frozen_upsert_is_rejected_and_official_mark_untouched(client):
    headers = _login(client)
    admin = _login(client, "admin", "admin123")

    before = _get_mark(client, headers)
    # 风控台冻结该标的标记价
    r = client.post(f"/api/marks/{INSTRUMENT_ID}/freeze", headers=admin)
    assert r.status_code == 200, r.text

    frozen = _get_mark(client, headers)
    assert frozen["status"] == "frozen"

    # 交易员仍尝试 upsert 新标记/指数：必须整笔拒写
    rogue = {"instrument_id": INSTRUMENT_ID, "mark": 99999.0, "index_price": 88888.0}
    r = client.post("/api/marks/upsert", headers=headers, json=rogue)
    assert r.status_code == 409, r.text
    assert REJECT_CODE in r.json()["detail"]

    after = _get_mark(client, headers)
    # 正式标记册零改：价、指数、基差、状态、时间戳全部保持冻结时口径
    assert after["mark"] == before["mark"]
    assert after["index_price"] == before["index_price"]
    assert after["basis_bps"] == before["basis_bps"]
    assert after["status"] == "frozen"
    assert after["as_of"] == frozen["as_of"]

    # 拒写须留审计
    logs = client.get("/api/audit?limit=500", headers=headers).json()
    rejects = [
        x for x in logs
        if x["entity"] == "mark" and x["action"] == "reject_frozen"
        and str(x["entity_id"]) == str(INSTRUMENT_ID) and REJECT_CODE in x["detail"]
    ]
    assert rejects, "冻结态改价拒写未留审计"

    # 解冻后才可改
    r = client.post(f"/api/marks/{INSTRUMENT_ID}/unfreeze", headers=admin)
    assert r.status_code == 200, r.text
    r = client.post("/api/marks/upsert", headers=headers, json=rogue)
    assert r.status_code == 200, r.text
    revived = _get_mark(client, headers)
    assert revived["mark"] == 99999.0
    assert revived["index_price"] == 88888.0
    assert revived["status"] == "live"
