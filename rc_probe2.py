#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""断开连接卡住的精确探针 (2026-11-20)。

已确认:
  * disconnect 接口在 HTTP 层 35~90 秒超时, 从不返回
  * 日志里每次都打出 "用户主动断开连接" ⇒ disconnect() 函数体跑完了
  * ⇒ 卡在 **disconnect() 返回之后 / 响应写回之前**, 或在 emit 里的某个订阅者

本脚本三路取证:
  1) 在服务器上开一个后台线程, 每 0.5s 抓一次目标进程的线程 wchan,
     同时打一次 disconnect, 看卡在哪个线程
  2) 断开后立刻看 /api/state 还能不能读
  3) 打印目标进程当时所有线程

用法: python3 rc_probe2.py <pid>
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8770"
DB = "/root/cok-deploy/cok/data/platform.db"
OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
TARGET = int(sys.argv[1]) if len(sys.argv) > 1 else 0

SNAPS = []
STOP = threading.Event()


def snap_threads():
    out = []
    try:
        for tid in os.listdir("/proc/%d/task" % TARGET):
            try:
                name = open("/proc/%d/task/%s/comm" % (TARGET, tid)).read().strip()
                wchan = open("/proc/%d/task/%s/wchan" % (TARGET, tid)).read().strip()
                out.append((tid, name, wchan or "-"))
            except Exception:
                continue
    except Exception:
        pass
    return out


def watcher():
    while not STOP.is_set():
        SNAPS.append((round(time.time() % 1000, 1), snap_threads()))
        time.sleep(0.5)


def mk_session():
    sid = "pr2-" + secrets.token_urlsafe(16)
    h = hashlib.sha256(sid.encode()).hexdigest()
    now = time.time()
    c = sqlite3.connect(DB)
    uid = c.execute("select uid from users where username='boss'").fetchone()[0]
    c.execute(
        "INSERT OR REPLACE INTO sessions(sid_hash,uid,created_at,expires_at,last_seen,ip,ua)"
        " VALUES(?,?,?,?,?,?,?)",
        (h, uid, now, now + 600, now, "127.0.0.1", "pr2"))
    c.commit()
    c.close()
    return sid, h


def main():
    sid, h = mk_session()
    th = threading.Thread(target=watcher, daemon=True)
    if TARGET:
        th.start()
    try:
        print("== 打 disconnect (最多等 20 秒) ==")
        req = urllib.request.Request(
            BASE + "/api/action",
            data=json.dumps({"action": "disconnect"}).encode(),
            headers={"Cookie": "cok_sid=" + sid,
                     "Content-Type": "application/json"})
        t0 = time.time()
        try:
            with OP.open(req, timeout=20) as r:
                print("  http=%s %.2fs %s" % (r.status, time.time() - t0,
                                              r.read().decode()[:300]))
        except urllib.error.HTTPError as e:
            print("  http=%s %.2fs %s" % (e.code, time.time() - t0,
                                          e.read().decode()[:300]))
        except Exception as e:
            print("  TIMEOUT %.2fs %s" % (time.time() - t0, type(e).__name__))
        STOP.set()
        time.sleep(0.7)

        print("\n== 断开过程中抓到的线程状态(去重) ==")
        seen = []
        for t, ths in SNAPS:
            key = json.dumps(ths)
            if not seen or seen[-1][1] != key:
                seen.append((t, key, ths))
        for t, _, ths in seen[-6:]:
            print("  t=%ss" % t)
            for tid, name, wc in ths:
                mark = "  <== 阻塞" if wc not in ("-", "0") else ""
                print("    %-8s %-20s %s%s" % (tid, name, wc, mark))

        print("\n== 断开后立刻读 /api/state ==")
        t1 = time.time()
        try:
            req = urllib.request.Request(BASE + "/api/state",
                                         headers={"Cookie": "cok_sid=" + sid})
            with OP.open(req, timeout=15) as r:
                d = json.loads(r.read().decode() or "{}")
                print("  200 %.2fs connected=%r disconnected=%r offline_hold=%r"
                      % (time.time() - t1, d.get("connected"),
                         d.get("disconnected"), d.get("offline_hold")))
        except Exception as e:
            print("  ERR %.2fs %s" % (time.time() - t1, type(e).__name__))
    finally:
        c = sqlite3.connect(DB)
        c.execute("DELETE FROM sessions WHERE sid_hash=?", (h,))
        c.commit()
        c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())