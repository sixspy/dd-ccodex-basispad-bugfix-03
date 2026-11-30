# -*- coding: utf-8 -*-
"""duel_liq_margin_pack：强平回写互斥并发双请求点（basispad-bugfix-03）。

对同一策略簿的两笔强平单并发发起执行，校验「强平回写互斥」：
  - 恰一路 200 成功（成交 + 保证金回写同事务落库）；
  - 另一路 409 争用拒写，正式区零增，仅审计留痕；
  - 不允许两路双成（无锁双成即埋雷复现）。

仅用标准库，可 `python -I scripts/duel_liq_margin_pack.py` 运行。
用法：
  python -I scripts/duel_liq_margin_pack.py [--base http://127.0.0.1:8040] \
      [--user trader --password trader123] [--sleeve 2 --instrument 3 --qty 20]
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import urllib.error
import urllib.request


def _request(base: str, method: str, path: str, token: str | None = None, body=None):
    url = base.rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            payload = {"detail": exc.reason}
        return exc.code, payload


def _enqueue(base, token, sleeve_id, instrument_id, qty):
    status, data = _request(
        base, "POST", "/api/margin/liquidations/enqueue", token,
        {"sleeve_id": sleeve_id, "instrument_id": instrument_id, "qty": qty},
    )
    if status != 200:
        raise SystemExit(f"入队失败 {status}: {data}")
    return data


def main() -> int:
    ap = argparse.ArgumentParser(description="强平回写互斥并发双请求点")
    ap.add_argument("--base", default="http://127.0.0.1:8040")
    ap.add_argument("--user", default="trader")
    ap.add_argument("--password", default="trader123")
    ap.add_argument("--sleeve", type=int, default=2)
    ap.add_argument("--instrument", type=int, default=3)
    ap.add_argument("--qty", type=float, default=20)
    args = ap.parse_args()

    status, data = _request(
        args.base, "POST", "/api/auth/login", None,
        {"username": args.user, "password": args.password},
    )
    if status != 200:
        print(f"登录失败 {status}: {data}")
        return 2
    token = data["token"]

    liq_a = _enqueue(args.base, token, args.sleeve, args.instrument, args.qty)
    liq_b = _enqueue(args.base, token, args.sleeve, args.instrument, args.qty)
    print(f"入队两单: {liq_a['code']}(id={liq_a['id']}), {liq_b['code']}(id={liq_b['id']})")

    sink: dict[str, tuple[int, dict]] = {}
    barrier = threading.Barrier(2)

    def fire(name: str, lid: int) -> None:
        barrier.wait()
        sink[name] = _request(
            args.base, "POST", f"/api/margin/liquidations/{lid}/execute", token
        )

    t1 = threading.Thread(target=fire, args=("a", liq_a["id"]))
    t2 = threading.Thread(target=fire, args=("b", liq_b["id"]))
    t1.start()
    t2.start()
    t1.join(30)
    t2.join(30)

    codes = sorted(code for code, _ in sink.values())
    print("双路响应:", {k: v[0] for k, v in sink.items()})

    ok = codes == [200, 409]
    if not ok:
        print(f"[FAIL] 期望 [200, 409] 互斥，实际 {codes}（无锁双成或异常即埋雷）")
        return 1

    # 正式区核验：仅一笔强平成交、败路单仍 queued、无回写积压
    _, fills = _request(args.base, "GET", "/api/matcher/fills", token)
    liq_fills = [f for f in fills if f.get("source") == "liquidation"]
    _, queue = _request(args.base, "GET", "/api/margin/liquidations", token)
    qmap = {q["id"]: q["status"] for q in queue}
    _, summary = _request(args.base, "GET", "/api/dashboard/summary", token)
    _, audits = _request(args.base, "GET", "/api/audit?action=contend&entity=liquidation", token)

    print("强平成交笔数:", len(liq_fills))
    print("队列终态:", qmap.get(liq_a["id"]), qmap.get(liq_b["id"]))
    print("回写积压:", summary.get("liq_writeback_stale", {}).get("count"))
    print("争用留痕笔数:", len(audits))

    winner = next(k for k, v in sink.items() if v[0] == 200)
    winner_lid = liq_a["id"] if winner == "a" else liq_b["id"]
    loser_lid = liq_b["id"] if winner == "a" else liq_a["id"]
    checks = [
        ("仅一笔强平成交", len(liq_fills) == 1),
        ("胜路 executed", qmap.get(winner_lid) == "executed"),
        ("败路留队零增", qmap.get(loser_lid) == "queued"),
        ("无回写积压", summary.get("liq_writeback_stale", {}).get("count") == 0),
        ("败路只留争用痕", len(audits) >= 1),
    ]
    for label, passed in checks:
        print(f"[{'PASS' if passed else 'FAIL'}] {label}")
    return 0 if all(p for _, p in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
