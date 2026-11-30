"""变更与业务历史聚合。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from auth import current_user
from db import connect

router = APIRouter(prefix="/api/history", tags=["history"])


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
            "SELECT q.id, q.code, q.status, q.created_at, 'liq' AS kind,"
            " m.status AS margin_status FROM liquidation_queue q"
            " LEFT JOIN margin_states m ON m.sleeve_id=q.sleeve_id"
            " ORDER BY q.id DESC LIMIT 20"
        ).fetchall():
            d = dict(r)
            if d["status"] == "executed" and d.get("margin_status") == "liquidating":
                d["writeback_state"] = "stale"  # 回写漏：已执行但保证金未回写
            elif d["status"] == "executed":
                d["writeback_state"] = "written"
            else:
                d["writeback_state"] = "pending"
            events.append(d)
        events.sort(key=lambda x: x.get("created_at") or 0, reverse=True)
        return events[:80]
