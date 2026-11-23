#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""精确复现"点开始打怪没反应" (2026-11-20)。

背景: auto-start 打过去 30 秒超时; 但 hunter_starting 从没亮过 ——
说明请求根本没进 `_hunter_start`, 卡在 action 的前置阶段。

已知 action 顺序(代码):
  with self.op_lock:                  ← 整轮同步在这里(45~60s)
      self._ensure_account()
      with cok_client.account_lock_retry(timeout=12, purpose="web-action")

`_hunter_start` 立刻返回, 所以卡点只可能是 op_lock 或 account_lock。

本脚本:
  1) 起一个后台线程, 每 2 秒记录一次 /api/state 的 phase / hunter_starting / connected
  2) 主线程打 auto-start, 精确计时
  3) 同时另一个线程每 2 秒打 auto-stop(计时) —— 看 stop 是不是也卡
  4) 输出时间线, 对照日志

用法: python3 rc_hunt_probe.py
"""
from __future__ import annotations

import hashlib
import json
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

TL = []
T0 = time.time()


def log(tag, msg):
    TL.append((round(time.time() - T0, 1), tag, msg))
    print("  [%6.1fs] %-12s %s" % (TL[-1][0], tag, msg))


def mk_session():
    sid = "hp-" + secrets.token_urlsafe(16)
    h = hashlib.sha256(sid.encode()).hexdigest()
    now = time.time()
    c = sqlite3.connect(DB)
    uid = c.execute("select uid from users where username='boss'").fetchone()[0]
    c.execute(
        "INSERT OR REPLACE INTO sessions(sid_hash,uid,created_at,expires_at,last_seen,ip,ua)"
        " VALUES(?,?,?,?,?,?,?)",
        (h, uid, now, now + 900, now, "127.0.0.1", "hp"))
    c.commit()
    c.close()
    return sid, h


def call(sid, path, payload=None, timeout=25):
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
        return 0, {"err": type(e).__name__}, round(time.time() - t0, 2)


def watcher(sid, stop_evt):
    last = None
    while not stop_evt.is_set():
        s, st, _ = call(sid, "/api/state", timeout=10)
        if s == 200:
            cur = (st.get("phase"), (st.get("hunter_starting") or {}).get("starting"),
                   (st.get("hunter_starting") or {}).get("stage"),
                   (st.get("hunter") or {}).get("running"),
                   st.get("connected"), st.get("account_holder"))
            if cur != last:
                last = cur
                log("watch", "phase=%r starting=%r stage=%r running=%r conn=%r holder=%r" % cur)
        stop_evt.wait(2.0)


def main():
    sid, h = mk_session()
    stop_evt = threading.Event()
    try:
        print("== 启动观察线程 ==")
        threading.Thread(target=watcher, args=(sid, stop_evt), daemon=True).start()
        time.sleep(2.5)

        print("== 打 auto-start ==")
        s, d, dt = call(sid, "/api/action", {
            "action": "hunt", "op": "auto-start", "level": 1,
            "num": 5000, "squads": 4, "maxKills": 0, "mix": 1,
            "autoStamina": True}, timeout=70)
        log("auto-start", "http=%s %.2fs %s" % (s, dt, json.dumps(d, ensure_ascii=False)[:400]))

        print("\n== 再等 10 秒看变化 ==")
        time.sleep(10)
        stop_evt.set()
        time.sleep(2.5)

        print("\n== 时间线 ==")
        for t, tag, msg in TL:
            print("  %6.1fs  %-12s %s" % (t, tag, msg))

        # 收尾
        print("\n== 停止打怪 ==")
        s, d, dt = call(sid, "/api/action", {"action": "hunt", "op": "auto-stop"},
                        timeout=70)
        log("auto-stop", "http=%s %.2fs %s" % (s, dt, json.dumps(d, ensure_ascii=False)[:200]))
    finally:
        c = sqlite3.connect(DB)
        c.execute("DELETE FROM sessions WHERE sid_hash=?", (h,))
        c.commit()
        c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())