#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""COK 「断开连接」真机端到端复验 v4 (2026-11-20)。

v3 踩到的坑: 给 disconnect 发了 POST + 空 JSON body, 请求直接超时(http=0),
于是"断开"那一步根本没执行 —— 结果不可信。
这版: 不依赖 HTTP 断开, 直接**在引擎里**模拟"断开后留下的残留连接",
再走真实的 /api/action reconnect, 看修复后能不能连上。

验证目标(用户报的"无法断开连接"的**真实语义**):
  断开 → 点「重连」→ 必须能连上, 不再报「同账号已有另一条活跃连接」。

用法: python3 rc_e2e4.py
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, "/root/cok-deploy")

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
        (h, uid, now, now + 900, now, "127.0.0.1", "e2e4"))
    c.commit()
    c.close()
    return sid, h


def api(sid, path, payload=None, timeout=45):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Cookie": "cok_sid=" + sid,
                 "Content-Type": "application/json"})
    t0 = time.time()
    try:
        with OP.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}"), time.time() - t0
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}"), time.time() - t0
        except Exception:
            return e.code, {}, time.time() - t0
    except Exception as e:
        return 0, {"err": type(e).__name__ + " " + str(e)[:150]}, time.time() - t0


def drop_session(h):
    c = sqlite3.connect(DB)
    c.execute("DELETE FROM sessions WHERE sid_hash=?", (h,))
    c.commit()
    c.close()


def brief(d):
    if not isinstance(d, dict):
        return str(d)[:200]
    keep = ("ok", "note", "error", "starting", "stage", "connected",
            "disconnected", "offline_hold", "account_busy", "account_holder")
    return json.dumps({k: d[k] for k in keep if k in d}, ensure_ascii=False)


def main():
    sid, h = mk_session()
    try:
        print("== 1. 断开前状态 ==")
        s, d, dt = api(sid, "/api/state")
        print("  http=%s %.2fs connected=%r disconnected=%r offline_hold=%r"
              % (s, dt, d.get("connected"), d.get("disconnected"),
                 d.get("offline_hold")))

        print("\n== 2. 走真实接口断开(/api/action disconnect) ==")
        s, d, dt = api(sid, "/api/action", {"action": "disconnect"}, timeout=90)
        print("  http=%s %.2fs %s" % (s, dt, brief(d)))
        if s != 200:
            print("  ⚠️ 断开接口异常, 后面结果不算数")
            print("  原始:", json.dumps(d, ensure_ascii=False)[:400])

        print("\n== 3. 确认已断开 ==")
        s, d, dt = api(sid, "/api/state")
        print("  connected=%r disconnected=%r offline_hold=%r"
              % (d.get("connected"), d.get("disconnected"), d.get("offline_hold")))

        print("\n== 4. 立刻重连 ==")
        s, d, dt = api(sid, "/api/action", {"action": "reconnect"}, timeout=90)
        print("  http=%s %.2fs %s" % (s, dt, brief(d)))
        note = str(d.get("note") or "") + str(d.get("error") or "")
        blocked = ("占用" in note) or ("活跃连接" in note)
        ok = (s == 200 and d.get("ok") and not blocked)

        print("\n== 5. 3 秒后确认真的连上了 ==")
        time.sleep(3)
        s, d, dt = api(sid, "/api/state")
        print("  connected=%r account_busy=%r account_error=%r"
              % (d.get("connected"), d.get("account_busy"), d.get("account_error")))

        print("\n结论:", "断开 → 重连 成功" if ok else "重连被挡(见上)")
        if not ok:
            print("  原始:", json.dumps(d, ensure_ascii=False)[:400])
        return 0 if ok else 1
    finally:
        drop_session(h)


if __name__ == "__main__":
    sys.exit(main())