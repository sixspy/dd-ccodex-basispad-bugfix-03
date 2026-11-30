"""保证金与强平队列。"""
from __future__ import annotations

import threading
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user, require_roles
from db import audit, connect, row_to_dict
from locks import acquire_lock, release_lock, try_acquire_lock
from policies import (
    apply_fill_to_position,
    assert_writable_role,
    available_equity,
    liq_code,
    should_liquidate,
    used_margin,
)

router = APIRouter(prefix="/api/margin", tags=["margin"])

# basispad-bugfix-03 强平回写互斥资源（簿级），败路只记争用
LIQ_MARGIN_LOCK = "liq-margin-writeback:sleeve:{sleeve_id}"
LIQ_MARGIN_REASON = "强平回写互斥"

# 进程内簿级回写互斥：同簿强平串行，跨簿并行；DB 写锁之外的应用层互斥
_SLEEVE_MUTEX: dict[int, threading.Lock] = {}
_SLEEVE_MUTEX_GUARD = threading.Lock()

# 并发联检埋点：默认空操作；测试可注入屏障，在抢簿级回写锁前对齐两路
_liq_execute_barrier = lambda: None  # noqa: E731


def _sleeve_mutex(sleeve_id: int) -> threading.Lock:
    with _SLEEVE_MUTEX_GUARD:
        mtx = _SLEEVE_MUTEX.get(sleeve_id)
        if mtx is None:
            mtx = threading.Lock()
            _SLEEVE_MUTEX[sleeve_id] = mtx
        return mtx


class EnqueueLiqBody(BaseModel):
    sleeve_id: int
    instrument_id: int
    qty: float | None = None
    note: str = ""


def _recompute_margin_values(conn, sleeve_id: int) -> tuple[float, float, float]:
    """按当前仓位/标记价重算权益、占用、可用（占用口径与 recompute 同为 5 倍杠杆）。"""
    sleeve = conn.execute("SELECT * FROM sleeves WHERE id=?", (sleeve_id,)).fetchone()
    positions = conn.execute(
        "SELECT * FROM positions WHERE sleeve_id=?", (sleeve_id,)
    ).fetchall()
    used = 0.0
    upnl = 0.0
    realized = 0.0
    for p in positions:
        mark_row = conn.execute(
            "SELECT mark FROM mark_prices WHERE instrument_id=?", (p["instrument_id"],)
        ).fetchone()
        mark = mark_row["mark"] if mark_row else p["avg_entry"]
        used += used_margin(p["qty"], mark, 5.0)
        upnl += p["qty"] * (mark - p["avg_entry"])
        realized += p["realized_pnl"]
    equity = sleeve["base_equity"] + realized + upnl
    return equity, used, available_equity(equity, used)


@router.get("/states")
def list_states(user=Depends(current_user)):
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM margin_states ORDER BY sleeve_id").fetchall()]


@router.post("/recompute/{sleeve_id}")
def recompute(sleeve_id: int, user=Depends(require_roles("admin", "trader"))):
    with connect() as conn:
        sleeve = conn.execute("SELECT * FROM sleeves WHERE id=?", (sleeve_id,)).fetchone()
        if not sleeve:
            raise HTTPException(404, "策略簿不存在")
        positions = conn.execute("SELECT * FROM positions WHERE sleeve_id=?", (sleeve_id,)).fetchall()
        used = 0.0
        upnl = 0.0
        realized = 0.0
        for p in positions:
            mark_row = conn.execute(
                "SELECT mark FROM mark_prices WHERE instrument_id=?", (p["instrument_id"],)
            ).fetchone()
            mark = mark_row["mark"] if mark_row else p["avg_entry"]
            used += used_margin(p["qty"], mark, 5.0)
            upnl += p["qty"] * (mark - p["avg_entry"])
            realized += p["realized_pnl"]
        equity = sleeve["base_equity"] + realized + upnl
        avail = available_equity(equity, used)
        status = "ok"
        if should_liquidate(equity, used):
            status = "liquidating"
        elif avail < 0:
            status = "call"
        elif avail < equity * 0.2:
            status = "warn"
        conn.execute(
            "INSERT INTO margin_states(sleeve_id,equity,used_margin,available,status,liq_price_hint,updated_at)"
            " VALUES(?,?,?,?,?,?,?) ON CONFLICT(sleeve_id) DO UPDATE SET"
            " equity=excluded.equity, used_margin=excluded.used_margin, available=excluded.available,"
            " status=excluded.status, updated_at=excluded.updated_at",
            (sleeve_id, equity, used, avail, status, None, time.time()),
        )
        conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM margin_states WHERE sleeve_id=?", (sleeve_id,)).fetchone())


@router.get("/liquidations")
def list_liqs(status: str | None = None, user=Depends(current_user)):
    sql = "SELECT * FROM liquidation_queue"
    args: list = []
    if status:
        sql += " WHERE status=?"
        args.append(status)
    sql += " ORDER BY id DESC"
    with connect() as conn:
        rows = conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]


@router.post("/liquidations/enqueue")
def enqueue_liq(body: EnqueueLiqBody, user=Depends(require_roles("admin", "trader"))):
    assert_writable_role(user["role"])
    with connect() as conn:
        pos = conn.execute(
            "SELECT * FROM positions WHERE sleeve_id=? AND instrument_id=?",
            (body.sleeve_id, body.instrument_id),
        ).fetchone()
        if not pos or abs(pos["qty"]) < 1e-12:
            raise HTTPException(409, "无仓可强平")
        mark = conn.execute(
            "SELECT mark FROM mark_prices WHERE instrument_id=?", (body.instrument_id,)
        ).fetchone()
        if not mark:
            raise HTTPException(409, "缺标记价")
        qty = body.qty if body.qty is not None else abs(pos["qty"])
        n = conn.execute("SELECT COUNT(*) c FROM liquidation_queue").fetchone()["c"] + 1
        code = liq_code(n)
        now = time.time()
        cur = conn.execute(
            "INSERT INTO liquidation_queue(code,sleeve_id,instrument_id,qty,trigger_mark,status,created_at,executed_at,note)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (code, body.sleeve_id, body.instrument_id, qty, mark["mark"], "queued", now, None, body.note),
        )
        lid = cur.lastrowid
        conn.execute(
            "UPDATE margin_states SET status='liquidating', updated_at=? WHERE sleeve_id=?",
            (now, body.sleeve_id),
        )
        audit(conn, user["username"], "enqueue", "liquidation", lid, code)
        conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM liquidation_queue WHERE id=?", (lid,)).fetchone())


@router.post("/liquidations/{lid}/execute")
def execute_liq(lid: int, user=Depends(require_roles("admin", "trader"))):
    """正式强平路径（甲）：成交、仓位、队列与保证金回写同一事务；回写缺失整笔回滚。

    影子路径由题面另实现，两条路径不得混用。簿级 liq-margin-writeback 互斥：
    并发强平同簿仅一路成功，败路 409 且只留争用痕，正式区零增。
    """
    assert_writable_role(user["role"])
    # basispad-bugfix-03 并发联检埋点：进入强平即在取任何锁前对齐（默认 no-op）
    _liq_execute_barrier()

    # 先读簿号以抢进程内簿级互斥（不依赖 SQLite 写锁，败路确定性只留争用痕）
    with connect() as probe:
        head = probe.execute(
            "SELECT sleeve_id FROM liquidation_queue WHERE id=?", (lid,)
        ).fetchone()
    if not head:
        raise HTTPException(404, "强平单不存在")
    sleeve_id = head["sleeve_id"]
    sleeve_resource = LIQ_MARGIN_LOCK.format(sleeve_id=sleeve_id)
    mutex = _sleeve_mutex(sleeve_id)
    if not mutex.acquire(blocking=False):
        with connect() as trace:
            audit(
                trace,
                user["username"],
                "contend",
                "liquidation",
                lid,
                f"{LIQ_MARGIN_REASON} {sleeve_resource} lost sleeve={sleeve_id}",
            )
            trace.commit()
        raise HTTPException(409, "强平回写互斥争用，本路拒写")

    resource = f"liq:{lid}"
    held_resources: list[str] = [resource]
    try:
        with connect() as conn:
            acquire_lock(conn, resource, user["username"], "execute_liq")
            # 簿锁持久镜像落 write_locks，供 /api/locks 可见
            if not try_acquire_lock(
                conn, sleeve_resource, user["username"], LIQ_MARGIN_REASON
            ):
                holder = conn.execute(
                    "SELECT holder FROM write_locks WHERE resource=?",
                    (sleeve_resource,),
                ).fetchone()["holder"]
                audit(
                    conn,
                    user["username"],
                    "contend",
                    "liquidation",
                    lid,
                    f"{LIQ_MARGIN_REASON} lost holder={holder}",
                )
                conn.commit()
                raise HTTPException(409, "强平回写互斥争用，本路拒写")
            held_resources.append(sleeve_resource)
            try:
                item = conn.execute(
                    "SELECT * FROM liquidation_queue WHERE id=?", (lid,)
                ).fetchone()
                if not item:
                    raise HTTPException(404, "强平单不存在")
                if item["status"] != "queued":
                    raise HTTPException(409, "状态不可执行")
                if conn.execute("SELECT 1 FROM settle_batches WHERE status='locked'").fetchone():
                    raise HTTPException(409, "结算锁定中禁止强平")

                pos = conn.execute(
                    "SELECT * FROM positions WHERE sleeve_id=? AND instrument_id=?",
                    (item["sleeve_id"], item["instrument_id"]),
                ).fetchone()
                if not pos:
                    raise HTTPException(409, "仓位已空")

                fills_before = conn.execute("SELECT COUNT(*) c FROM fills").fetchone()["c"]
                side = "sell" if pos["qty"] > 0 else "buy"
                px = item["trigger_mark"]
                qty = min(item["qty"], abs(pos["qty"]))
                now = time.time()
                n = fills_before + 1
                fcode = f"FIL-{n:05d}"
                conn.execute(
                    "INSERT INTO fills(code,ticket_id,sleeve_id,instrument_id,side,price,qty,fee,source,created_at,note)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (fcode, None, item["sleeve_id"], item["instrument_id"], side, px, qty, 0, "liquidation", now, item["code"]),
                )
                new_qty, new_avg, realized = apply_fill_to_position(pos["qty"], pos["avg_entry"], side, qty, px)
                conn.execute(
                    "UPDATE positions SET qty=?, avg_entry=?, realized_pnl=?, updated_at=? WHERE id=?",
                    (new_qty, new_avg, pos["realized_pnl"] + realized, now, pos["id"]),
                )
                # 条件认领：仅 queued 可翻 executed，rowcount=0 视为并发重复执行，整笔回滚
                cur = conn.execute(
                    "UPDATE liquidation_queue SET status='executed', executed_at=? WHERE id=? AND status='queued'",
                    (now, lid),
                )
                if cur.rowcount != 1:
                    raise HTTPException(409, "强平单已被并发执行，本路回滚")

                # basispad-bugfix-03 回写修锚：保证金状态必须同事务回写落库
                target_status = "liquidated" if abs(new_qty) < 1e-12 else "call"
                equity, used, avail = _recompute_margin_values(conn, item["sleeve_id"])
                wb = conn.execute(
                    "UPDATE margin_states SET equity=?, used_margin=?, available=?,"
                    " status=?, updated_at=? WHERE sleeve_id=? AND status='liquidating'",
                    (equity, used, avail, target_status, now, item["sleeve_id"]),
                )
                if wb.rowcount != 1:
                    # 回写落不了库：甲路径整笔回滚，强平成交正式零增，禁止显示已清
                    raise HTTPException(409, "保证金回写失败，强平整笔回滚")

                # 跨表联检：成交与回写同源同事务，正式区只许净增一笔强平成交
                fills_after = conn.execute("SELECT COUNT(*) c FROM fills").fetchone()["c"]
                if fills_after - fills_before != 1:
                    raise HTTPException(409, "强平成交联检失败，整笔回滚")

                audit(conn, user["username"], "execute", "liquidation", lid, fcode)
                conn.commit()
                return {
                    "ok": True,
                    "fill_code": fcode,
                    "remaining_qty": new_qty,
                    "margin_status": target_status,
                }
            except Exception:
                conn.rollback()
                raise
            finally:
                for res in held_resources:
                    release_lock(conn, res, user["username"])
                conn.commit()
    finally:
        mutex.release()
