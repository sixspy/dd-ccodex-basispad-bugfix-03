# -*- coding: utf-8 -*-
"""basispad-bugfix-03 复现夹具（争用）：两路「强平回写互斥」无锁双成。

回写修锚：强 —— 强平抢「强平回写互斥」，抢败者只记争用（审计留痕），不得写入取舍。
同簿两笔强平并发：正式区只许一单成交一回写，败路 409 且零增、仅留痕。
标签：强平漏回写埋雷案。
"""
from __future__ import annotations

import sys
import threading
import time as time_mod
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
    monkeypatch.setattr(dbmod, "DB_PATH", tmp_path / "bug_liq_race.db")
    dbmod.init_db()
    with TestClient(appmod.app) as c:
        yield c


def _headers(client, username="trader", password="trader123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _enqueue(client, h, qty):
    r = client.post(
        "/api/margin/liquidations/enqueue",
        headers=h,
        json={"sleeve_id": 2, "instrument_id": 3, "qty": qty},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _gated_execute(monkeypatch):
    """两路在 execute_liq 入口、抢簿级回写锁之前对齐：确定性一胜一败。

    注入 margin_svc._liq_execute_barrier（生产默认 no-op），先到先等，
    两路到齐后一起进入抢锁，不产生真实 SQLite 写锁撞车。
    """
    import margin_svc

    barrier = threading.Barrier(2)
    seen: set[int] = set()
    lock = threading.Lock()

    def hook():
        tid = threading.get_ident()
        with lock:
            first = tid not in seen
            if first:
                seen.add(tid)
        if first:
            barrier.wait(timeout=15)

    monkeypatch.setattr(margin_svc, "_liq_execute_barrier", hook)
    return barrier


def _start_duel(client, h, lid_a, lid_b, monkeypatch):
    """点 duel_liq_margin_pack：两路并发强平，在 execute 入口确定性对齐。"""
    sink: dict = {}
    _gated_execute(monkeypatch)
    t1 = threading.Thread(target=_fire, args=(client, h, lid_a, sink, "a"))
    t2 = threading.Thread(target=_fire, args=(client, h, lid_b, sink, "b"))
    t1.start()
    t2.start()
    t1.join(30)
    t2.join(30)
    assert not t1.is_alive() and not t2.is_alive()
    return sink


def _fire(client, h, lid, sink, name):
    try:
        r = client.post(f"/api/margin/liquidations/{lid}/execute", headers=h)
        sink[name] = (r.status_code, r.text)
    except Exception as exc:  # noqa: BLE001 - 红码可能抛 database is locked
        sink[name] = (-1, repr(exc))


def test_anchor_marker():
    assert ANCHOR == "回写修锚：强"


def test_same_sleeve_two_liq_orders_no_lock_double_success(client, monkeypatch):
    """争用失败测：同簿两单并发，断言两路互斥，禁止无锁双成；败路只留痕。"""
    h = _headers(client)
    liq_a = _enqueue(client, h, 20)
    liq_b = _enqueue(client, h, 20)

    sink = _start_duel(client, h, liq_a["id"], liq_b["id"], monkeypatch)
    codes = sorted(c for c, _ in sink.values())
    # 强平回写互斥：恰一路成功，另一路必须 409 争用拒写
    assert codes == [200, 409], sink

    queue = client.get("/api/margin/liquidations", headers=h).json()
    qa = next(x for x in queue if x["id"] == liq_a["id"])
    qb = next(x for x in queue if x["id"] == liq_b["id"])
    statuses = sorted([qa["status"], qb["status"]])
    assert statuses == ["executed", "queued"]  # 败路单原样留队，零改

    # 正式成交零增校验：只许一笔强平成交，仓位只减一次 20
    fills = [f for f in client.get("/api/matcher/fills", headers=h).json()
             if f["source"] == "liquidation"]
    assert len(fills) == 1
    with dbmod.connect() as conn:
        pos = conn.execute(
            "SELECT qty FROM positions WHERE sleeve_id=2 AND instrument_id=3"
        ).fetchone()
        assert abs(pos["qty"] - 30) < 1e-9  # 50 - 20，禁止双成变 10

    # 保证金回写必须落终态：liquidated 或 call（残仓 → call）
    states = {r["sleeve_id"]: r for r in client.get("/api/margin/states", headers=h).json()}
    assert states[2]["status"] in ("liquidated", "call")

    # 抢败只留痕：审计有争用记录（强平回写互斥），且锁全部释放
    audit_rows = client.get("/api/audit", headers=h).json()
    assert any(
        r["entity"] == "liquidation"
        and r["action"] == "contend"
        and "liq-margin-writeback" in r["detail"]
        for r in audit_rows
    )
    with dbmod.connect() as conn:
        left = conn.execute("SELECT COUNT(*) c FROM write_locks").fetchone()["c"]
        assert left == 0

    # 败路无成交、无假绿积压
    s = client.get("/api/dashboard/summary", headers=h).json()
    assert s["liq_writeback_stale"]["count"] == 0


def test_same_liq_id_duel_single_execution(client, monkeypatch):
    """同一强平单双发：互斥后仅一笔成交，败路 409。"""
    h = _headers(client)
    liq = _enqueue(client, h, 20)

    sink = _start_duel(client, h, liq["id"], liq["id"], monkeypatch)
    codes = sorted(c for c, _ in sink.values())
    assert codes == [200, 409], sink
    fills = [f for f in client.get("/api/matcher/fills", headers=h).json()
             if f["source"] == "liquidation" and f["note"] == liq["code"]]
    assert len(fills) == 1


def test_different_sleeves_run_concurrently_without_false_contention(client, monkeypatch):
    """不同簿并发不误伤：两路各拿各的回写互斥锁，均成功。"""
    h = _headers(client)
    # 簿1/标的1 持仓 0.5；簿2/标的3 持仓 50
    r1 = client.post(
        "/api/margin/liquidations/enqueue",
        headers=h,
        json={"sleeve_id": 1, "instrument_id": 1, "qty": 0.5},
    )
    assert r1.status_code == 200, r1.text
    liq1 = r1.json()
    liq2 = _enqueue(client, h, 20)

    sink: dict = {}
    t1 = threading.Thread(target=_fire, args=(client, h, liq1["id"], sink, "a"))
    t2 = threading.Thread(target=_fire, args=(client, h, liq2["id"], sink, "b"))
    t1.start()
    t2.start()
    t1.join(30)
    t2.join(30)
    assert sorted(c for c, _ in sink.values()) == [200, 200], sink
