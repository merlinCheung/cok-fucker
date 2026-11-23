#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""精确计时: disconnect 到底卡在哪一步 (2026-11-20)。

用法: python3 rc_dstep.py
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
    sid = "ds-" + secrets.token_urlsafe(16)
    h = hashlib.sha256(sid.encode()).hexdigest()
    now = time.time()
    c = sqlite3.connect(DB)
    uid = c.execute("select uid from users where username='boss'").fetchone()[0]
    c.execute(
        "INSERT OR REPLACE INTO sessions(sid_hash,uid,created_at,expires_at,last_seen,ip,ua)"
        " VALUES(?,?,?,?,?,?,?)",
        (h, uid, now, now + 600, now, "127.0.0.1", "ds"))
    c.commit()
    c.close()
    return sid, h


def post(sid, timeout=20):
    req = urllib.request.Request(
        BASE + "/api/action",
        data=json.dumps({"action": "disconnect"}).encode(),
        headers={"Cookie": "cok_sid=" + sid,
                 "Content-Type": "application/json"})
    t0 = time.time()
    try:
        with OP.open(req, timeout=timeout) as r:
            return r.status, r.read().decode()[:300], round(time.time() - t0, 2)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:300], round(time.time() - t0, 2)
    except Exception as e:
        return 0, type(e).__name__, round(time.time() - t0, 2)


def get_state(sid, timeout=20):
    req = urllib.request.Request(BASE + "/api/state",
                                 headers={"Cookie": "cok_sid=" + sid})
    t0 = time.time()
    try:
        with OP.open(req, timeout=timeout) as r:
            d = json.loads(r.read().decode() or "{}")
            return r.status, d, round(time.time() - t0, 2)
    except Exception as e:
        return 0, {"err": type(e).__name__}, round(time.time() - t0, 2)


def main():
    sid, h = mk_session()
    try:
        print("== 0. 基线: 读 /api/state ==")
        s, d, dt = get_state(sid)
        print("  %s %.2fs connected=%r offline_hold=%r"
              % (s, dt, d.get("connected"), d.get("offline_hold")))

        print("\n== 1. disconnect 计时 ==")
        s, b, dt = post(sid)
        print("  http=%s %.2fs %s" % (s, dt, b))

        print("\n== 2. 断开后读 /api/state ==")
        s, d, dt = get_state(sid)
        print("  %s %.2fs connected=%r disconnected=%r offline_hold=%r"
              % (s, dt, d.get("connected"), d.get("disconnected"),
                 d.get("offline_hold")))

        print("\n== 3. 再来一次 disconnect(看是否稳定复现) ==")
        s, b, dt = post(sid)
        print("  http=%s %.2fs %s" % (s, dt, b))
    finally:
        c = sqlite3.connect(DB)
        c.execute("DELETE FROM sessions WHERE sid_hash=?", (h,))
        c.commit()
        c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())