"""策略纸面簿。"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user, require_roles
from db import audit, connect, row_to_dict
from models import SLEEVE_STATUSES
from policies import assert_writable_role

router = APIRouter(prefix="/api/sleeves", tags=["sleeves"])


def _writeback_stale(conn, sleeve_id: int | None = None) -> list[dict]:
    """已 executed 但保证金仍停在 liquidating 的强平单（回写漏埋雷暴露口径）。"""
    sql = (
        "SELECT q.id AS liq_id, q.code AS liq_code, q.sleeve_id, q.instrument_id,"
        " q.executed_at, m.status AS margin_status, m.used_margin AS occupied_old"
        " FROM liquidation_queue q JOIN margin_states m ON m.sleeve_id=q.sleeve_id"
        " WHERE q.status='executed' AND m.status='liquidating'"
    )
    args: list = []
    if sleeve_id is not None:
        sql += " AND q.sleeve_id=?"
        args.append(sleeve_id)
    sql += " ORDER BY q.id DESC"
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


class SleeveBody(BaseModel):
    code: str
    title: str
    owner: str
    base_equity: float = 100000
    max_gross_exposure: float = 500000
    status: str = "active"
    note: str = ""


class SleevePatch(BaseModel):
    title: str | None = None
    status: str | None = None
    max_gross_exposure: float | None = None
    note: str | None = None


@router.get("")
def list_sleeves(status: str | None = None, user=Depends(current_user)):
    sql = "SELECT * FROM sleeves"
    args: list = []
    if status:
        sql += " WHERE status=?"
        args.append(status)
    sql += " ORDER BY id"
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        stale = _writeback_stale(conn)
        counts: dict[int, int] = {}
        for item in stale:
            counts[item["sleeve_id"]] = counts.get(item["sleeve_id"], 0) + 1
        for row in rows:
            row["liq_writeback_stale_count"] = counts.get(row["id"], 0)
        return rows


@router.get("/{sid}")
def get_sleeve(sid: int, user=Depends(current_user)):
    with connect() as conn:
        row = conn.execute("SELECT * FROM sleeves WHERE id=?", (sid,)).fetchone()
        if not row:
            raise HTTPException(404, "策略簿不存在")
        positions = [
            dict(r)
            for r in conn.execute("SELECT * FROM positions WHERE sleeve_id=?", (sid,)).fetchall()
        ]
        margin = row_to_dict(
            conn.execute("SELECT * FROM margin_states WHERE sleeve_id=?", (sid,)).fetchone()
        )
        stale = _writeback_stale(conn, sid)
        return {
            **dict(row),
            "positions": positions,
            "margin": margin,
            "liq_writeback_stale": {"count": len(stale), "items": stale},
        }


@router.post("")
def create_sleeve(body: SleeveBody, user=Depends(require_roles("admin", "trader"))):
    assert_writable_role(user["role"])
    if body.status not in SLEEVE_STATUSES:
        raise HTTPException(400, "非法状态")
    with connect() as conn:
        if conn.execute("SELECT 1 FROM sleeves WHERE code=?", (body.code,)).fetchone():
            raise HTTPException(409, "code 已存在")
        now = time.time()
        cur = conn.execute(
            "INSERT INTO sleeves(code,title,owner,status,base_equity,max_gross_exposure,created_at,note)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (
                body.code,
                body.title,
                body.owner,
                body.status,
                body.base_equity,
                body.max_gross_exposure,
                now,
                body.note,
            ),
        )
        sid = cur.lastrowid
        conn.execute(
            "INSERT INTO margin_states(sleeve_id,equity,used_margin,available,status,liq_price_hint,updated_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (sid, body.base_equity, 0, body.base_equity, "ok", None, now),
        )
        audit(conn, user["username"], "create", "sleeve", sid, body.code)
        conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM sleeves WHERE id=?", (sid,)).fetchone())


@router.patch("/{sid}")
def patch_sleeve(sid: int, body: SleevePatch, user=Depends(require_roles("admin", "trader"))):
    assert_writable_role(user["role"])
    with connect() as conn:
        row = conn.execute("SELECT * FROM sleeves WHERE id=?", (sid,)).fetchone()
        if not row:
            raise HTTPException(404, "策略簿不存在")
        data = dict(row)
        for k, v in body.model_dump(exclude_none=True).items():
            data[k] = v
        if data["status"] not in SLEEVE_STATUSES:
            raise HTTPException(400, "非法状态")
        conn.execute(
            "UPDATE sleeves SET title=?,status=?,max_gross_exposure=?,note=? WHERE id=?",
            (data["title"], data["status"], data["max_gross_exposure"], data["note"], sid),
        )
        audit(conn, user["username"], "patch", "sleeve", sid, data["status"])
        conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM sleeves WHERE id=?", (sid,)).fetchone())


@router.post("/{sid}/freeze")
def freeze_sleeve(sid: int, user=Depends(require_roles("admin"))):
    with connect() as conn:
        row = conn.execute("SELECT * FROM sleeves WHERE id=?", (sid,)).fetchone()
        if not row:
            raise HTTPException(404, "策略簿不存在")
        conn.execute("UPDATE sleeves SET status='frozen' WHERE id=?", (sid,))
        audit(conn, user["username"], "freeze", "sleeve", sid, row["code"])
        conn.commit()
        return {"ok": True, "status": "frozen"}
