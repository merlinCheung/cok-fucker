#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定位 disconnect 卡死: 对比"空账号"与"当前账号" (2026-11-20)。

思路: 用一个不存在的账号 key 打开一个"空引擎", 对它调 disconnect。
  * 空引擎也卡 → 卡在和账号无关的通用路径(锁 / emit / 落库)
  * 空引擎不卡 → 卡在账号相关路径(打怪 / 连接 / lsof)

顺带用 faulthandler 在**目标进程内**抓一次栈(如果它开了信号)。
用法: python3 rc_dstep2.py <mode>   mode = empty | real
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
MODE = sys.argv[1] if len(sys.argv) > 1 else "real"
KEY = sys.argv[2] if len(sys.argv) > 2 else "351542128002216"


def mk_session():
    sid = "d2-" + secrets.token_urlsafe(16)
    h = hashlib.sha256(sid.encode()).hexdigest()
    now = time.time()
    c = sqlite3.connect(DB)
    uid = c.execute("select uid from users where username='boss'").fetchone()[0]
    c.execute(
        "INSERT OR REPLACE INTO sessions(sid_hash,uid,created_at,expires_at,last_seen,ip,ua)"
        " VALUES(?,?,?,?,?,?,?)",
        (h, uid, now, now + 600, now, "127.0.0.1", "d2"))
    c.commit()
    c.close()
    return sid, h


def call(sid, path, payload=None, timeout=15):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Cookie": "cok_sid=" + sid,
                 "Content-Type": "application/json"})
    t0 = time.time()
    try:
        with OP.open(req, timeout=timeout) as r:
            return r.status, r.read().decode()[:400], round(time.time() - t0, 2)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:400], round(time.time() - t0, 2)
    except Exception as e:
        return 0, type(e).__name__ + ":" + str(e)[:100], round(time.time() - t0, 2)


def main():
    sid, h = mk_session()
    try:
        print("== 0. 切到 mode=%s key=%s ==" % (MODE, KEY))
        if MODE == "empty":
            print("  ", call(sid, "/api/action",
                             {"action": "account-switch",
                              "key": "no-such-account-xyz"}))
        else:
            print("  ", call(sid, "/api/action",
                             {"action": "account-switch", "key": KEY}))
        print("\n== 1. /api/state 基线 ==")
        s, b, dt = call(sid, "/api/state")
        print("  %s %.2fs %s" % (s, dt, b[:200]))

        print("\n== 2. disconnect (最多 20 秒) ==")
        s, b, dt = call(sid, "/api/action", {"action": "disconnect"}, timeout=20)
        print("  http=%s %.2fs %s" % (s, dt, b))

        print("\n== 3. 再读 state ==")
        s, b, dt = call(sid, "/api/state")
        print("  %s %.2fs %s" % (s, dt, b[:200]))
    finally:
        c = sqlite3.connect(DB)
        c.execute("DELETE FROM sessions WHERE sid_hash=?", (h,))
        c.commit()
        c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())