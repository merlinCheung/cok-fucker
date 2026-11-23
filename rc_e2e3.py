#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""COK 「断开连接」真机端到端复验 (2026-11-20)。

模拟用户点击: 断开 → 立刻重连 → 看能不能连上。
修复前症状: 断开发回 ok, 但重连报「同账号已有另一条活跃连接」, 永远连不上。

用法: python3 rc_e2e3.py [gameUid]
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


def mk_session():
    sid = "e2e-" + secrets.token_urlsafe(16)
    h = hashlib.sha256(sid.encode()).hexdigest()
    now = time.time()
    c = sqlite3.connect(DB)
    uid = c.execute("select uid from users where username='boss'").fetchone()[0]
    c.execute(
        "INSERT OR REPLACE INTO sessions(sid_hash,uid,created_at,expires_at,last_seen,ip,ua)"
        " VALUES(?,?,?,?,?,?,?)",
        (h, uid, now, now + 600, now, "127.0.0.1", "e2e"))
    c.commit()
    c.close()
    return sid, h


def api(sid, path, payload=None):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Cookie": "cok_sid=" + sid,
                 "Content-Type": "application/json"})
    try:
        with OP.open(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}
    except urllib.error.URLError as e:
        return 0, {"err": "URLError " + str(e)[:150]}
    except Exception as e:
        return 0, {"err": type(e).__name__ + " " + str(e)[:150]}


def drop_session(h):
    c = sqlite3.connect(DB)
    c.execute("DELETE FROM sessions WHERE sid_hash=?", (h,))
    c.commit()
    c.close()


def brief(d, keys=("ok", "note", "error", "starting", "stage", "connected",
                   "disconnected", "offline_hold", "account_busy", "account_key")):
    if not isinstance(d, dict):
        return str(d)[:200]
    return json.dumps({k: d[k] for k in keys if k in d}, ensure_ascii=False)


def main():
    sid, h = mk_session()
    try:
        print("== 0. 断开前 ==")
        st, d0 = api(sid, "/api/state")
        print("  connected=%r disconnected=%r offline_hold=%r account_key=%r"
              % (d0.get("connected"), d0.get("disconnected"),
                 d0.get("offline_hold"), d0.get("account_key")))
        print("  hunters=%r" % (d0.get("hunter") or {}).get("running"))

        print("\n== 1. 点击「断开连接」 ==")
        s1, d1 = api(sid, "/api/action", {"action": "disconnect"})
        print("  http", s1, brief(d1))

        print("\n== 2. 立刻点击「重连」 ==")
        s2, d2 = api(sid, "/api/action", {"action": "reconnect"})
        print("  http", s2, brief(d2))
        # 重连成功与否: ok 且无 account_busy/占用提示
        note = str(d2.get("note") or "") + str(d2.get("error") or "")
        blocked = ("占用" in note) or ("活跃连接" in note)
        ok = (s2 == 200 and d2.get("ok") and not blocked)

        print("\n== 3. 等 3 秒再看状态 ==")
        time.sleep(3)
        st3, d3 = api(sid, "/api/state")
        print("  connected=%r disconnected=%r offline_hold=%r account_busy=%r"
              % (d3.get("connected"), d3.get("disconnected"),
                 d3.get("offline_hold"), d3.get("account_busy")))
        print("  account_error=%r" % (d3.get("account_error"),))

        print("\n结论:", "断开 → 重连 成功" if ok else "重连被挡(见上方 note)")
        if not ok:
            print("  重连原始响应:", json.dumps(d2, ensure_ascii=False)[:600])
        return 0 if ok else 1
    finally:
        drop_session(h)


if __name__ == "__main__":
    sys.exit(main())