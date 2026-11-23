#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""打怪修复 e2e: 点开始打怪 -> 页面应秒回 -> 90 秒内看到 running 或可读失败原因。"""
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
    sid = "he-" + secrets.token_urlsafe(16)
    h = hashlib.sha256(sid.encode()).hexdigest()
    now = time.time()
    c = sqlite3.connect(DB)
    uid = c.execute("select uid from users where username='boss'").fetchone()[0]
    c.execute(
        "INSERT OR REPLACE INTO sessions(sid_hash,uid,created_at,expires_at,last_seen,ip,ua)"
        " VALUES(?,?,?,?,?,?,?)", (h, uid, now, now + 900, now, "127.0.0.1", "he"))
    c.commit()
    c.close()
    return sid, h


def drop_session(h):
    if not h:
        return
    try:
        c = sqlite3.connect(DB)
        c.execute("DELETE FROM sessions WHERE sid_hash=?", (h,))
        c.commit()
        c.close()
    except Exception:
        pass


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
        return 0, {"err": type(e).__name__, "msg": str(e)[:80]}, round(time.time() - t0, 2)


def main():
    sid, h = mk_session()
    try:
        print("== auto-start ==")
        s, d, dt = call(sid, "/api/action", {
            "account": "351542128002216",
            "action": "hunt", "op": "auto-start"}, timeout=40)
        print("  http=%s %.2fs %s" % (s, dt, json.dumps(d, ensure_ascii=False)[:300]))
        print("  " + ("✓ 秒回" if dt <= 5 else "✗ 没秒回（还在等闸）"))

        print("== 观察 90 秒 ==")
        last = None
        for i in range(30):
            time.sleep(3)
            s2, st, _ = call(sid, "/api/state", timeout=25)
            if s2 != 200:
                print("  [%2ds] state http=%s" % ((i + 1) * 3, s2))
                continue
            hu = st.get("hunter") or {}
            hs = st.get("hunter_starting") or {}
            cur = (hu.get("running"), hs.get("starting"), hs.get("stage"),
                   hu.get("stamina"), hu.get("note"), hu.get("error"))
            if cur != last:
                print("  [%2ds] running=%s starting=%s stage=%r stamina=%r note=%r err=%r"
                      % ((i + 1) * 3, cur[0], cur[1], cur[2], cur[3],
                         str(cur[4] or "")[:50], str(cur[5] or "")[:80]))
                last = cur
            if hu.get("running"):
                print("  ✓ 打怪已在跑 (kills=%s)" % hu.get("kills"))
                s3, d3, _ = call(sid, "/api/action", {
                    "account": "351542128002216",
                    "action": "hunt", "op": "auto-stop"}, timeout=40)
                print("  收尾 stop: %s" % json.dumps(d3, ensure_ascii=False)[:120])
                return 0
            if i >= 2 and not hs.get("starting"):
                print("  ✗ 启动态已收但没 running")
                return 1
        print("  ✗ 90 秒内没跑起来")
        return 1
    finally:
        drop_session(h)


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 2
    sys.exit(rc)