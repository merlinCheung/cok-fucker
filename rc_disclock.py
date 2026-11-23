#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""复刻 Engine 的 op_lock 语义, 验证"断开不再被整轮同步挡住" (2026-11-20)。

背景:
  * disconnect() 原来第一件事就是 `with self.op_lock:`, 而 op_lock 是整轮
    同步的总闸(login.init 实测 45~60 秒)。赶上同步时点"断开" → 永远排队 → HTTP 超时。
  * 新实现: 先落 offlineHold/disconnected 标志, 再 `acquire(timeout=5)`。

本脚本用**和引擎完全相同的锁语义**验证:
  A. 旧实现: 有线程持锁 60 秒时刻, disconnect 要等 60 秒
  B. 新实现: 同样的场景下, 标志立刻落、5 秒后放弃拿锁, 总耗时 ≈ 5 秒
  C. 无人持锁时: 立刻拿到锁, 立刻完成

用法: python3 rc_disclock.py
"""
from __future__ import annotations

import sys
import threading
import time

FAILS = []


def ck(name, cond, extra=""):
    print(("  [OK]   " if cond else "  [FAIL] ") + name + ((" | " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILS.append(name)


def scenario_new(hold_for):
    """新实现: 标志先落 + acquire(timeout=5)。"""
    op_lock = threading.RLock()
    flags = {"disconnected": False, "offline": False}
    closed = {"client": False}
    if hold_for > 0:
        t = threading.Thread(target=lambda: (op_lock.acquire(), time.sleep(hold_for),
                                             op_lock.release()), daemon=True)
        t.start()
        time.sleep(0.2)          # 确保它先拿到锁
    t0 = time.time()
    # 0) 标志先落
    flags["offline"] = True
    flags["disconnected"] = True
    t_flag = time.time() - t0
    # 2) 带超时拿锁
    got = op_lock.acquire(timeout=5.0)
    if got:
        try:
            closed["client"] = True
        finally:
            op_lock.release()
    dt = time.time() - t0
    return {"total": dt, "flag_at": t_flag, "got_lock": got,
            "flags": flags, "closed": closed}


def scenario_old(hold_for):
    """旧实现: 先拿锁(无超时), 再落标志。"""
    op_lock = threading.RLock()
    flags = {"disconnected": False, "offline": False}
    closed = {"client": False}
    if hold_for > 0:
        threading.Thread(target=lambda: (op_lock.acquire(), time.sleep(hold_for),
                                         op_lock.release()), daemon=True).start()
        time.sleep(0.2)
    t0 = time.time()
    with op_lock:
        closed["client"] = True
        flags["offline"] = True
        flags["disconnected"] = True
    return {"total": time.time() - t0, "flags": flags, "closed": closed}


def main():
    print("== A. 旧实现: 正赶上一轮同步(持锁 6 秒) ==")
    r = scenario_old(6.0)
    print("   disconnect 耗时 %.2fs(用户会看到一直转圈/超时)" % r["total"])
    ck("旧实现确实被挡住(>4 秒)", r["total"] > 4.0, "%.2fs" % r["total"])

    print("\n== B. 新实现: 同样场景 ==")
    r = scenario_new(6.0)
    print("   标志落位 %.3fs, 总耗时 %.2fs, 拿到锁=%r"
          % (r["flag_at"], r["total"], r["got_lock"]))
    ck("标志立刻落位(<0.5s)", r["flag_at"] < 0.5, "%.3fs" % r["flag_at"])
    ck("总耗时 ≈5s 就返回(不再无限等)", 4.5 <= r["total"] <= 7.0, "%.2fs" % r["total"])
    ck("页面状态立刻变已断开", r["flags"]["disconnected"] and r["flags"]["offline"])
    ck("拿不到锁时不再阻塞用户", r["got_lock"] is False)

    print("\n== C. 新实现: 没人持锁(正常情况) ==")
    r = scenario_new(0.0)
    print("   总耗时 %.3fs, 拿到锁=%r, 连接已关=%r"
          % (r["total"], r["got_lock"], r["closed"]["client"]))
    ck("立刻完成(<1s)", r["total"] < 1.0, "%.3fs" % r["total"])
    ck("拿到锁并关掉连接", r["got_lock"] and r["closed"]["client"])

    print()
    if FAILS:
        print("结论: 有 %d 项未通过 -> %s" % (len(FAILS), FAILS))
        return 1
    print("结论: 全部通过 —— 断开不再被整轮同步挡住")
    return 0


if __name__ == "__main__":
    sys.exit(main())