# -*- coding: utf-8 -*-
"""basispad-bugfix-03 复现夹具（甲路径）：强平已执行但保证金仍 liquidating。

回写修锚：强 —— 强平后保证金状态必须回写落库，本修段落仅本枪有效。
口径（甲）：缺保证金回写则整笔回滚，强平成交正式零增；成交与回写同事务同源。
标签：强平漏回写埋雷案。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

# 测试器〈回写修锚〉见红〈回写修锚：强〉
ANCHOR = "回写修锚：强"
pytestmark = pytest.mark.bugfix03

import db as dbmod  # noqa: E402
import app as appmod  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "DB_PATH", tmp_path / "bug_liq_ms_red.db")
    dbmod.init_db()
    with TestClient(appmod.app) as c:
        yield c


def _headers(client, username="trader", password="trader123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _enqueue(client, h, sleeve_id=2, instrument_id=3, qty=None):
    body = {"sleeve_id": sleeve_id, "instrument_id": instrument_id}
    if qty is not None:
        body["qty"] = qty
    r = client.post("/api/margin/liquidations/enqueue", headers=h, json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _margin(client, h, sleeve_id):
    rows = client.get("/api/margin/states", headers=h).json()
    return next(r for r in rows if r["sleeve_id"] == sleeve_id)


def _fill_count(client, h):
    return client.get("/api/matcher/fills", headers=h).json().__len__()


def test_anchor_marker():
    assert ANCHOR == "回写修锚：强"


def test_full_liq_executed_margin_must_reach_liquidated(client):
    """失败测甲：强平正式 executed，而保证金正式仍 liquidating（见红点）。"""
    h = _headers(client)
    before = _margin(client, h, 2)
    assert before["status"] != "liquidating"
    liq = _enqueue(client, h)  # 簿2/标的3 持仓 50，全平
    assert _margin(client, h, 2)["status"] == "liquidating"

    r = client.post(f"/api/margin/liquidations/{liq['id']}/execute", headers=h)
    assert r.status_code == 200, r.text

    queue = client.get("/api/margin/liquidations", headers=h).json()
    done = next(x for x in queue if x["id"] == liq["id"])
    assert done["status"] == "executed"  # 强平成交正式已落
    fills = client.get("/api/matcher/fills", headers=h).json()
    assert any(f["source"] == "liquidation" and f["note"] == liq["code"] for f in fills)

    after = _margin(client, h, 2)
    # 回写修锚：全平后保证金正式态必须落 liquidated，不得停在 liquidating
    assert after["status"] == "liquidated"
    assert after["updated_at"] >= before["updated_at"]


def test_partial_liq_margin_must_reach_call(client):
    """部分强平后仍有残仓：保证金正式态必须回写为 call。"""
    h = _headers(client)
    liq = _enqueue(client, h, qty=20)  # 持仓 50，强平 20，残 30
    r = client.post(f"/api/margin/liquidations/{liq['id']}/execute", headers=h)
    assert r.status_code == 200, r.text
    assert abs(r.json()["remaining_qty"] - 30) < 1e-9

    after = _margin(client, h, 2)
    assert after["status"] == "call"  # 残仓未清 → call，禁止残留 liquidating


def test_missing_writeback_rolls_back_whole_liq_formal_zero_growth(client):
    """甲路径原子性：回写落不了库（保证金行缺失）则整笔回滚，正式成交零增。"""
    h = _headers(client)
    liq = _enqueue(client, h)
    fills_before = _fill_count(client, h)

    with dbmod.connect() as conn:
        conn.execute("DELETE FROM margin_states WHERE sleeve_id=2")
        conn.commit()

    r = client.post(f"/api/margin/liquidations/{liq['id']}/execute", headers=h)
    assert r.status_code >= 400, "回写缺失必须拒写并报错，不得假装成功"

    # 正式区零增：成交、队列、仓位全部回到执行前
    assert _fill_count(client, h) == fills_before
    queue = client.get("/api/margin/liquidations", headers=h).json()
    assert next(x for x in queue if x["id"] == liq["id"])["status"] == "queued"
    with dbmod.connect() as conn:
        pos = conn.execute(
            "SELECT qty FROM positions WHERE sleeve_id=2 AND instrument_id=3"
        ).fetchone()
        assert abs(pos["qty"] - 50) < 1e-9
