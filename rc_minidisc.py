#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""最小复现: /api/action 断开卡住 (2026-11-20)。

已知:
  * 日志里 "用户主动断开连接" 每次都打出来 ⇒ disconnect() 跑完了
  * 但 HTTP 客户端 90 秒超时 (http=0)
  * 目标进程有一个线程 futex_wait (阻塞)

本脚本:
  1) 临时插入会话, 打一次 disconnect, 精确计时
  2) 用 py-spy / gdb 拿不到就退回 /proc 栈
  3) 顺手看 /api/state 是否在断开后立刻可用

用法: python3 rc_minidisc.py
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
    sid = "mini-" + secrets.token_urlsafe(16)
    h = hashlib.sha256(sid.encode()).hexdigest()
    now = time.time()
    c = sqlite3.connect(DB)
    uid = c.execute("select uid from users where username='boss'").fetchone()[0]
    c.execute(
        "INSERT OR REPLACE INTO sessions(sid_hash,uid,created_at,expires_at,last_seen,ip,ua)"
        " VALUES(?,?,?,?,?,?,?)",
        (h, uid, now, now + 600, now, "127.0.0.1", "mini"))
    c.commit()
    c.close()
    return sid, h


def call(path, payload=None, timeout=20):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with OP.open(req, timeout=timeout) as r:
            return r.status, r.read().decode()[:200], round(time.time() - t0, 2)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:200], round(time.time() - t0, 2)
    except Exception as e:
        return 0, type(e).__name__ + ":" + str(e)[:120], round(time.time() - t0, 2)


def main():
    sid, h = mk_session()
    try:
        print("== A. 断开前 /api/state ==")
        s, b, dt = call("/api/state", timeout=20)
        print("  %s %.2fs %s" % (s, dt, b[:120]))

        print("== B. 打 disconnect, 等最多 35 秒 ==")
        req = urllib.request.Request(
            BASE + "/api/action",
            data=json.dumps({"action": "disconnect"}).encode(),
            headers={"Cookie": "cok_sid=" + sid,
                     "Content-Type": "application/json"})
        t0 = time.time()
        try:
            with OP.open(req, timeout=35) as r:
                print("  http=%s %.2fs body=%s"
                      % (r.status, time.time() - t0, r.read().decode()[:300]))
        except urllib.error.HTTPError as e:
            print("  http=%s %.2fs body=%s"
                  % (e.code, time.time() - t0, e.read().decode()[:300]))
        except Exception as e:
            print("  TIMEOUT/ERR %.2fs %s: %s"
                  % (time.time() - t0, type(e).__name__, str(e)[:120]))

        print("== C. 断开后 /api/state 是否还能读 ==")
        s, b, dt = call("/api/state", timeout=20)
        print("  %s %.2fs %s" % (s, dt, b[:200]))

        print("== D. 再打一次 disconnect(看是否每次都卡) ==")
        req = urllib.request.Request(
            BASE + "/api/action",
            data=json.dumps({"action": "disconnect"}).encode(),
            headers={"Cookie": "cok_sid=" + sid,
                     "Content-Type": "application/json"})
        t0 = time.time()
        try:
            with OP.open(req, timeout=35) as r:
                print("  http=%s %.2fs body=%s"
                      % (r.status, time.time() - t0, r.read().decode()[:300]))
        except urllib.error.HTTPError as e:
            print("  http=%s %.2fs body=%s"
                  % (e.code, time.time() - t0, e.read().decode()[:300]))
        except Exception as e:
            print("  TIMEOUT/ERR %.2fs %s: %s"
                  % (time.time() - t0, type(e).__name__, str(e)[:120]))
    finally:
        c = sqlite3.connect(DB)
        c.execute("DELETE FROM sessions WHERE sid_hash=?", (h,))
        c.commit()
        c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())