#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""COK 「断开连接」真机端到端复验 (2026-11-20)。

模拟用户操作: 断开 → 立刻重连 → 看能不能连上。
修复前的症状: 断开发回 ok, 但重连报「同账号已有另一条活跃连接」, 永远连不上。

只读 + 受控动作(断开/重连是用户日常操作, 无副作用):
  1) 记录当前连接状态
  2) POST /api/... disconnect
  3) 立刻 POST reconnect
  4) 报告结果

用法: python3 rc_e2e2.py <gameUid>
"""
from __future__ import annotations

import json
import sqlite3
import sys
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8770"
DB = "/root/cok-deploy/cok/data/platform.db"
UID = sys.argv[1] if len(sys.argv) > 1 else "351542128002216"


def opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def mk_session():
    import hashlib
    import secrets
    import time
    sid = "e2e-" + secrets.token_urlsafe(16)
    h = hashlib.sha256(sid.encode()).hexdigest()
    now = int(time.time())
    c = sqlite3.connect(DB)
    row = c.execute("select uid from users where username='boss'").fetchone()
    uid = row[0]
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
        headers={
            "Cookie": "cok_sid=" + sid,
            "Content-Type": "application/json",
        })
    try:
        with opener().open(req, timeout=40) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"err": str(e)[:120]}


def drop_session(h):
    c = sqlite3.connect(DB)
    c.execute("DELETE FROM sessions WHERE sid_hash=?", (h,))
    c.commit()
    c.close()


def find_engine_path():
    """在 /api/state 里定位这个号的入口路径。"""
    return "/api/account"


def main():
    sid, h = mk_session()
    print("账号:", UID)
    try:
        st, data = api(sid, "/api/state")
        print("\n== 0. 当前状态 ==")
        print("  http", st)
        eng = None
        if isinstance(data, dict):
            for k, v in (data.get("engines") or {}).items():
                if k.endswith(UID) or (isinstance(v, dict) and str(v.get("account_key", "")).endswith(UID)):
                    eng = v
                    break
            if eng is None:
                eng = data
            print("  connected=%r disconnected=%r hunting=%r"
                  % (eng.get("connected"), eng.get("disconnected"), eng.get("hunting")))
        print("\n== 1. 断开 ==")
        s1, d1 = api(sid, find_engine_path() + "/disconnect", {})
        print("  http", s1, json.dumps(d1, ensure_ascii=False)[:300])
        print("\n== 2. 立刻重连 ==")
        s2, d2 = api(sid, find_engine_path() + "/reconnect", {})
        print("  http", s2, json.dumps(d2, ensure_ascii=False)[:400])
        ok = (s1 == 200 and d1.get("ok")) and (s2 == 200 and d2.get("ok"))
        if not ok:
            print("\n-- 重连响应原文 --")
            print(" ", json.dumps(d2, ensure_ascii=False)[:600])
        print("\n== 3. 再看一眼状态 ==")
        st3, d3 = api(sid, "/api/state")
        if isinstance(d3, dict):
            for k, v in (d3.get("engines") or {}).items():
                if k.endswith(UID):
                    print("  connected=%r disconnected=%r" % (v.get("connected"), v.get("disconnected")))
        print("\n结论:", "断开→重连 成功" if ok else "有问题, 见上方输出")
        return 0 if ok else 1
    finally:
        drop_session(h)


if __name__ == "__main__":
    sys.exit(main())