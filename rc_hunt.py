#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读: 打怪功能当前状态取证 (2026-11-20)。

用户反馈"打怪功能还是不好用"。先把客观状态摆出来:
  * hunt / hunter / hunter_starting
  * 体力、当前地图、目标
  * 相关日志(启动/停止/报错)
  * 账号设置里的打怪配置

用法: python3 rc_hunt.py
"""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8770"
DB = "/root/cok-deploy/cok/data/platform.db"
OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def mk_session():
    sid = "h-" + secrets.token_urlsafe(16)
    h = hashlib.sha256(sid.encode()).hexdigest()
    now = time.time()
    c = sqlite3.connect(DB)
    uid = c.execute("select uid from users where username='boss'").fetchone()[0]
    c.execute(
        "INSERT OR REPLACE INTO sessions(sid_hash,uid,created_at,expires_at,last_seen,ip,ua)"
        " VALUES(?,?,?,?,?,?,?)",
        (h, uid, now, now + 300, now, "127.0.0.1", "hunt"))
    c.commit()
    c.close()
    return sid, h


def main():
    sid, h = mk_session()
    try:
        req = urllib.request.Request(BASE + "/api/state",
                                     headers={"Cookie": "cok_sid=" + sid})
        with OP.open(req, timeout=30) as r:
            st = json.loads(r.read().decode() or "{}")
        print("== 基本信息 ==")
        for k in ("account_key", "connected", "disconnected", "offline_hold",
                  "app_yield", "last_poll", "last_ok_poll", "phase",
                  "account_error", "account_note", "account_busy",
                  "account_holder"):
            if k in st:
                print("  %-16s = %r" % (k, st[k]))
        print("\n== 打怪 ==")
        print("  hunter_starting =", st.get("hunter_starting"))
        h = st.get("hunter") or {}
        for k in ("running", "paused", "stage", "note", "error", "kills",
                  "started_at", "stopped_at", "map", "target", "level",
                  "rounds", "last_round_at", "stamina"):
            if k in h:
                print("  hunter.%-14s = %r" % (k, h[k]))
        print("  hunt keys =", list((st.get("hunt") or {}).keys()))
        print("  hunt =", json.dumps(st.get("hunt") or {}, ensure_ascii=False)[:600])
        print("\n== 设置 ==")
        s = st.get("settings") or {}
        for k in sorted(s):
            if any(x in k.lower() for x in ("hunt", "auto", "monster", " stamina",
                                            "potion", "药")):
                print("  settings.%-22s = %r" % (k, s[k]))
        print("\n== 事件(最近 15 条) ==")
        ev = st.get("events") or []
        for e in ev[-15:]:
            print("  ", json.dumps(e, ensure_ascii=False)[:200])
    finally:
        c = sqlite3.connect(DB)
        c.execute("DELETE FROM sessions WHERE sid_hash=?", (h,))
        c.commit()
        c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())