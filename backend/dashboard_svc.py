"""总览看板。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from auth import current_user
from db import connect
from policies import unrealized_pnl

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("/summary")
def summary(user=Depends(current_user)):
    with connect() as conn:
        instruments = conn.execute("SELECT COUNT(*) c FROM instruments WHERE status='active'").fetchone()["c"]
        sleeves = conn.execute("SELECT COUNT(*) c FROM sleeves WHERE status='active'").fetchone()["c"]
        open_tickets = conn.execute(
            "SELECT COUNT(*) c FROM tickets WHERE status IN ('open','partial')"
        ).fetchone()["c"]
        fills = conn.execute("SELECT COUNT(*) c FROM fills").fetchone()["c"]
        queued_liq = conn.execute(
            "SELECT COUNT(*) c FROM liquidation_queue WHERE status='queued'"
        ).fetchone()["c"]
        # basispad-bugfix-03：已 executed 但保证金仍 liquidating 即回写积压，禁止当齐套假绿
        executed_liq = conn.execute(
            "SELECT COUNT(*) c FROM liquidation_queue WHERE status='executed'"
        ).fetchone()["c"]
        stale_rows = conn.execute(
            "SELECT q.id AS liq_id, q.code AS liq_code, q.sleeve_id, q.instrument_id,"
            " q.executed_at, m.used_margin AS occupied_old"
            " FROM liquidation_queue q JOIN margin_states m ON m.sleeve_id=q.sleeve_id"
            " WHERE q.status='executed' AND m.status='liquidating' ORDER BY q.id DESC"
        ).fetchall()
        liq_writeback_stale = {
            "count": len(stale_rows),
            "items": [dict(r) for r in stale_rows],
        }
        draft_funding = conn.execute(
            "SELECT COUNT(*) c FROM funding_snapshots WHERE status='draft'"
        ).fetchone()["c"]
        locked_settle = conn.execute(
            "SELECT COUNT(*) c FROM settle_batches WHERE status='locked'"
        ).fetchone()["c"]
        official_settle = conn.execute(
            "SELECT COUNT(*) c FROM settle_batches WHERE official=1"
        ).fetchone()["c"]
        wallet_bal = conn.execute("SELECT COALESCE(SUM(balance),0) s FROM wallets").fetchone()["s"]
        upnl = 0.0
        for p in conn.execute("SELECT * FROM positions WHERE qty != 0").fetchall():
            mark = conn.execute(
                "SELECT mark FROM mark_prices WHERE instrument_id=?", (p["instrument_id"],)
            ).fetchone()
            m = mark["mark"] if mark else p["avg_entry"]
            upnl += unrealized_pnl(p["qty"], p["avg_entry"], m)
        return {
            "instruments": instruments,
            "active_sleeves": sleeves,
            "open_tickets": open_tickets,
            "fills": fills,
            "queued_liquidations": queued_liq,
            "executed_liquidations": executed_liq,
            "liq_writeback_stale": liq_writeback_stale,
            "draft_funding": draft_funding,
            "locked_settle_batches": locked_settle,
            "official_settle_batches": official_settle,
            "wallet_balance_sum": wallet_bal,
            "aggregate_upnl": upnl,
        }
