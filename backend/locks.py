"""写路径资源锁。"""
from __future__ import annotations

import sqlite3
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user
from db import connect

router = APIRouter(prefix="/api/locks", tags=["locks"])


class LockBody(BaseModel):
    resource: str
    reason: str = ""
    ttl_sec: int = 120


def acquire_lock(conn, resource: str, holder: str, reason: str = "", ttl_sec: int = 120) -> None:
    """阻塞式取锁（同事务资源互斥）。原子抢占，争用抛 409，持锁人可重入。"""
    now = time.time()
    conn.execute("DELETE FROM write_locks WHERE expires_at < ?", (now,))
    row = conn.execute(
        "SELECT holder, expires_at FROM write_locks WHERE resource=?", (resource,)
    ).fetchone()
    if row is not None and row["holder"] != holder and row["expires_at"] > now:
        raise HTTPException(409, f"资源锁定中: {resource} by {row['holder']}")
    conn.execute("DELETE FROM write_locks WHERE resource=?", (resource,))
    try:
        conn.execute(
            "INSERT INTO write_locks(resource,holder,reason,expires_at) VALUES(?,?,?,?)",
            (resource, holder, reason, now + ttl_sec),
        )
    except sqlite3.IntegrityError:
        # 并发下对手先插：只认争用，不留残片
        holder_row = conn.execute(
            "SELECT holder FROM write_locks WHERE resource=?", (resource,)
        ).fetchone()
        who = holder_row["holder"] if holder_row else "other"
        raise HTTPException(409, f"资源锁定中: {resource} by {who}")


def try_acquire_lock(
    conn, resource: str, holder: str, reason: str = "", ttl_sec: int = 120
) -> bool:
    """原子争用锁（强平回写互斥落点）。

    借 write_locks.resource UNIQUE 做一次原子抢占：
    持锁人可重入；他人持锁且未过期时返回 False，由调用方只记争用、拒写零增。
    """
    now = time.time()
    conn.execute("DELETE FROM write_locks WHERE expires_at < ?", (now,))
    row = conn.execute(
        "SELECT holder FROM write_locks WHERE resource=?", (resource,)
    ).fetchone()
    if row is not None:
        if row["holder"] == holder:
            conn.execute(
                "UPDATE write_locks SET reason=?, expires_at=? WHERE resource=? AND holder=?",
                (reason, now + ttl_sec, resource, holder),
            )
            return True
        return False
    try:
        conn.execute(
            "INSERT INTO write_locks(resource,holder,reason,expires_at) VALUES(?,?,?,?)",
            (resource, holder, reason, now + ttl_sec),
        )
    except sqlite3.IntegrityError:
        return False
    return True


def release_lock(conn, resource: str, holder: str) -> None:
    conn.execute("DELETE FROM write_locks WHERE resource=? AND holder=?", (resource, holder))


@router.get("")
def list_locks(user=Depends(current_user)):
    with connect() as conn:
        rows = conn.execute("SELECT * FROM write_locks ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]


@router.post("/acquire")
def api_acquire(body: LockBody, user=Depends(current_user)):
    with connect() as conn:
        acquire_lock(conn, body.resource, user["username"], body.reason, body.ttl_sec)
        conn.commit()
    return {"ok": True, "resource": body.resource, "holder": user["username"]}


@router.post("/release")
def api_release(body: LockBody, user=Depends(current_user)):
    with connect() as conn:
        release_lock(conn, body.resource, user["username"])
        conn.commit()
    return {"ok": True}
