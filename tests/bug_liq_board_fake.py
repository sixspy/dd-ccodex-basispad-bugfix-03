# -*- coding: utf-8 -*-
"""basispad-bugfix-03 复现夹具（乙侧看板假绿）：总览/纸面簿把旧 liquidating 当已清算齐套。

回写修锚：强 —— 回写失败不得显示强平已清；交班写清强平单与占用旧值。
口径（乙）：强平成交可进影子区，正式保证金状态零改待原子回写；看板必须诚实暴露未回写。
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
    monkeypatch.setattr(dbmod, "DB_PATH", tmp_path / "bug_liq_board_fake.db")
    dbmod.init_db()
    with TestClient(appmod.app) as c:
        yield c


def _headers(client, username="trader", password="trader123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _enqueue_and_execute(client, h):
    r = client.post(
        "/api/margin/liquidations/enqueue",
        headers=h,
        json={"sleeve_id": 2, "instrument_id": 3},
    )
    assert r.status_code == 200, r.text
    liq = r.json()
    r2 = client.post(f"/api/margin/liquidations/{liq['id']}/execute", headers=h)
    assert r2.status_code == 200, r2.text
    return liq


def _inject_stale(client, liq):
    """构造埋雷脏态：强平单已 executed，但保证金被拨回 liquidating（旧值未回写）。"""
    with dbmod.connect() as conn:
        conn.execute(
            "UPDATE liquidation_queue SET status='executed', executed_at=? WHERE id=?",
            (1795745353.0, liq["id"]),
        )
        conn.execute(
            "UPDATE margin_states SET status='liquidating' WHERE sleeve_id=?",
            (liq["sleeve_id"],),
        )
        conn.commit()


def test_anchor_marker():
    assert ANCHOR == "回写修锚：强"


def test_summary_exposes_stale_liquidating_not_fake_green(client):
    """失败测乙：总览把旧 liquidating 当成已清算齐套假绿（见红点）。"""
    h = _headers(client)
    liq = _enqueue_and_execute(client, h)
    _inject_stale(client, liq)  # 模拟回写漏埋雷：executed 但保证金仍 liquidating

    s = client.get("/api/dashboard/summary", headers=h).json()
    # 总览必须有明确口径暴露“已执行但保证金未回写”的积压，禁止只报 executed 当齐套
    assert "liq_writeback_stale" in s
    stale = s["liq_writeback_stale"]
    assert isinstance(stale, dict)
    assert stale["count"] >= 1
    assert any(x["liq_id"] == liq["id"] and x["sleeve_id"] == 2 for x in stale["items"])

    # 已执行强平不得继续算“排队齐套”，但也不得被当作已回写；
    # 种子自带 LIQ-0001 排队单，故排队数只含该遗留单，不含本次 executed 单
    queued_codes = {x["code"] for x in client.get("/api/margin/liquidations?status=queued", headers=h).json()}
    assert liq["code"] not in queued_codes
    assert s["executed_liquidations"] >= 1


def test_sleeve_detail_carries_stale_writeback_and_occupied_old_value(client):
    """策略纸面簿页：交班写清强平单号与占用旧值，禁止假绿。"""
    h = _headers(client)
    liq = _enqueue_and_execute(client, h)

    # 正常回写后无积压
    clean = client.get("/api/sleeves/2", headers=h).json()
    assert clean["margin"]["status"] == "liquidated"
    assert clean["liq_writeback_stale"]["count"] == 0
    rows = client.get("/api/sleeves", headers=h).json()
    assert next(x for x in rows if x["id"] == 2)["liq_writeback_stale_count"] == 0

    # 注入脏态后，明细必须带出强平单号与占用旧值
    _inject_stale(client, liq)
    detail = client.get("/api/sleeves/2", headers=h).json()
    assert detail["margin"]["status"] == "liquidating"
    stale = detail["liq_writeback_stale"]
    assert stale["count"] >= 1
    assert any(x["liq_code"] == liq["code"] for x in stale["items"])
    assert "occupied_old" in stale["items"][0]


def test_failed_writeback_never_shows_liquidation_cleared(client):
    """回写失败的系统态：强平单不得显示已清，保证金必须仍是 liquidating 旧值。"""
    h = _headers(client)
    liq = client.post(
        "/api/margin/liquidations/enqueue",
        headers=h,
        json={"sleeve_id": 2, "instrument_id": 3},
    ).json()

    with dbmod.connect() as conn:
        conn.execute("DELETE FROM margin_states WHERE sleeve_id=2")
        conn.commit()

    r = client.post(f"/api/margin/liquidations/{liq['id']}/execute", headers=h)
    assert r.status_code >= 400

    queue = client.get("/api/margin/liquidations", headers=h).json()
    row = next(x for x in queue if x["id"] == liq["id"])
    assert row["status"] == "queued"  # 回写失败不得显示强平已清
    s = client.get("/api/dashboard/summary", headers=h).json()
    assert s["queued_liquidations"] >= 1
    assert s["liq_writeback_stale"]["count"] == 0  # 未执行成功的单不算回写积压
