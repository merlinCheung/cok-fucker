#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自动打怪端到端取证 (2026-11-20)。用户反馈"打怪功能还是不好用"。

在**线上真账号**上跑, 只读 + 一次启动尝试:
  1) 启动前的状态(体力/编组/账号/锁)
  2) POST /api/action {action:'hunt', op:'auto-start', ...} —— 立即返回
  3) 每 3 秒轮询 hunter_starting / hunter, 最多 120 秒
  4) 如果起来了: 观察 2 分钟, 记录 kills / stamina / last / squads
  5) 无论成功失败, 都停止打怪, 收干净

用法: python3 rc_hunt_e2e.py [level] [num]
"""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8770"
DB = "/root/cok-deploy/cok/data/platform.db"
OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))

LEVEL = int(sys.argv[1]) if len(sys.argv) > 1 else 1
NUM = int(sys.argv[2]) if len(sys.argv) > 2 else 5000
SQUADS = 4


def mk_session():
    sid = "he-" + secrets.token_urlsafe(16)
    h = hashlib.sha256(sid.encode()).hexdigest()
    now = time.time()
    c = sqlite3.connect(DB)
    uid = c.execute("select uid from users where username='boss'").fetchone()[0]
    c.execute(
        "INSERT OR REPLACE INTO sessions(sid_hash,uid,created_at,expires_at,last_seen,ip,ua)"
        " VALUES(?,?,?,?,?,?,?)",
        (h, uid, now, now + 1200, now, "127.0.0.1", "he"))
    c.commit()
    c.close()
    return sid, h


def call(sid, path, payload=None, timeout=40):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Cookie": "cok_sid=" + sid,
                 "Content-Type": "application/json"})
    t0 = time.time()
    try:
        with OP.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}"), round(time.time() - t0, 2)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}"), round(time.time() - t0, 2)
        except Exception:
            return e.code, {}, round(time.time() - t0, 2)
    except Exception as e:
        return 0, {"err": type(e).__name__ + ":" + str(e)[:100]}, round(time.time() - t0, 2)


def drop(sid_hash):
    c = sqlite3.connect(DB)
    c.execute("DELETE FROM sessions WHERE sid_hash=?", (sid_hash,))
    c.commit()
    c.close()


def show(st, tag):
    h = st.get("hunter") or {}
    hs = st.get("hunter_starting") or {}
    hunt = st.get("hunt") or {}
    print("  [%s] starting=%r stage=%r running=%r kills=%r stamina=%r/%r note=%r"
          % (tag, hs.get("starting"), hs.get("stage"), h.get("running"),
             h.get("kills"), h.get("stamina"), h.get("stamina_max"),
             (h.get("note") or "")[:70]))
    if hunt.get("error"):
        print("        hunt.error =", hunt["error"])
    if h.get("last"):
        print("        last =", json.dumps(h["last"], ensure_ascii=False)[:180])
    sq = h.get("squads") or []
    if sq:
        print("        squads =", json.dumps(sq, ensure_ascii=False)[:300])


def main():
    sid, h = mk_session()
    try:
        print("== 1. 启动前 ==")
        s, st, dt = call(sid, "/api/state")
        print("  http=%s %.2fs" % (s, dt))
        show(st, "before")
        acc = st.get("account_key")
        print("  account_key =", acc, " connected =", st.get("connected"),
              " offline_hold =", st.get("offline_hold"),
              " holder =", st.get("account_holder"))

        print("\n== 2. 发 auto-start (level=%d num=%d squads=%d) ==" % (LEVEL, NUM, SQUADS))
        s, d, dt = call(sid, "/api/action", {
            "action": "hunt", "op": "auto-start", "level": LEVEL,
            "num": NUM, "squads": SQUADS, "maxKills": 0, "mix": 1,
            "autoStamina": True}, timeout=30)
        print("  http=%s %.2fs %s" % (s, dt, json.dumps(d, ensure_ascii=False)[:300]))

        print("\n== 3. 观察启动(最多 150 秒) ==")
        started_at = None
        for i in range(50):
            time.sleep(3)
            s, st, _ = call(sid, "/api/state", timeout=20)
            h = st.get("hunter") or {}
            hs = st.get("hunter_starting") or {}
            if hs.get("starting"):
                print("  t=%3ds 启动中: %s" % ((i + 1) * 3, hs.get("stage")))
                continue
            print("  t=%3ds 启动结束 running=%r" % ((i + 1) * 3, h.get("running")))
            show(st, "after-start")
            if h.get("running"):
                started_at = (i + 1) * 3
            break

        if not started_at:
            print("\n结论: 打怪**没起来** —— 见上面的 error/note")
            s, st, _ = call(sid, "/api/state", timeout=20)
            print("  完整 hunt 字段:", json.dumps(st.get("hunt") or {}, ensure_ascii=False)[:800])
            return 1

        print("\n== 4. 观察打怪 2 分钟 ==")
        t0 = time.time()
        last = None
        while time.time() - t0 < 120:
            time.sleep(10)
            s, st, _ = call(sid, "/api/state", timeout=20)
            h = st.get("hunter") or {}
            cur = (h.get("running"), h.get("kills"), h.get("stamina"),
                   json.dumps(h.get("squads") or [], ensure_ascii=False)[:160],
                   json.dumps(h.get("last") or {}, ensure_ascii=False)[:160])
            if cur == last:
                continue
            last = cur
            print("  t=%3ds running=%r kills=%r stamina=%r"
                  % (int(time.time() - t0), cur[0], cur[1], cur[2]))
            print("         squads:", cur[3])
            print("         last:  ", cur[4])

        s, st, _ = call(sid, "/api/state", timeout=20)
        h = st.get("hunter") or {}
        print("\n  2 分钟后: running=%r kills=%r stamina=%r"
              % (h.get("running"), h.get("kills"), h.get("stamina")))
        return 0
    finally:
        # 收尾: 停止打怪
        try:
            s, d, dt = call(sid, "/api/action", {"action": "hunt", "op": "auto-stop"},
                            timeout=30)
            print("\n== 5. 收尾停止: http=%s %s" % (s, json.dumps(d, ensure_ascii=False)[:200]))
        except Exception as e:  # noqa: BLE001
            print("\n收尾停止异常:", e)
        drop(h)


if __name__ == "__main__":
    sys.exit(main())