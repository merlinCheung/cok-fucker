#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线复刻 action 的入口顺序, 验证"打怪按钮为什么点了没反应"。

结论(要验证的假设):
  `Engine.action()` 里, **所有**游戏服操作都要排队过两道闸:
      1) `with self.op_lock:`                       ← 整轮同步 45~60s
      2) `account_lock_retry(timeout=12, "web-action")` ← 本进程自己的 poll 也持有它
  打怪/auto-stop 这类"用户点一下就该有反应"的动作, 被卡在这两道闸后面:
  HTTP 早超时, 而 hunter_starting 还没被置起来 ⇒ 页面看着"点了没反应"。

本脚本用真实代码同样的锁原语复刻这个顺序并计时, 不连任何服务器。

用法: python3 rc_actionlock.py
"""
from __future__ import annotations

import threading
import time
import sys

FAILS = []


def ck(name, cond, extra=""):
    print(("  [OK]   " if cond else "  [FAIL] ") + name + ((" | " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILS.append(name)


class AccountBusy(Exception):
    pass


class RetryLock:
    """复刻 cok_client.account_lock_retry 的关键语义(同一进程内被 poll 占着时等)。"""

    def __init__(self, held_by_poll=0.0):
        self._ev = threading.Event()
        self._holder = "poll"
        if held_by_poll:
            def release_later():
                time.sleep(held_by_poll)
                self._holder = ""
                self._ev.set()
            threading.Thread(target=release_later, daemon=True).start()

    def acquire(self, timeout):
        if self._ev.wait(timeout):
            return True
        if self._holder == "poll":
            # retry 版看到是自己人(短时占用)就退避重试; 非 retry 版直接失败
            return False
        raise AccountBusy("账号正被占用")


def scenario(poll_hold, label):
    """poll 持账号锁 poll_hold 秒; 用户点打怪走两道闸。"""
    op_lock = threading.RLock()
    alock = RetryLock(poll_hold)
    # 模拟后台轮询: 先拿账号锁, 再拿 op_lock 跑整轮(这里是模拟的 50 秒同步)
    def poll():
        if not alock.acquire(timeout=5):
            return
        with op_lock:
            time.sleep(poll_hold)
    threading.Thread(target=poll, daemon=True).start()
    time.sleep(0.2)

    t0 = time.time()
    got_op = op_lock.acquire(timeout=60.0)   # action() 的第一道闸: 无超时
    if got_op:
        got_al = alock.acquire(timeout=12.0)  # 第二道闸: 12 秒
        if not got_al:
            op_lock.release()
            got_op = False
        else:
            op_lock.release()
    print("  [%s] 两道闸通过耗时 %.2fs (get_op=%r)" % (label, time.time() - t0, got_op))
    return time.time() - t0, got_op


def main():
    print("== A. 轮询正好在跑一整轮同步(50 秒) ==")
    dt, ok = scenario(50.0, "poll 50s")
    ck("用户请求被挡住(>40 秒)", dt > 40, "%.1fs" % dt)

    print("\n== B. 就算 op_lock 让路, 第二道闸只有 12 秒 ==")
    # op_lock 是 RLock 且当前线程持有的话不会阻塞; 这里模拟"轮询没占 op_lock
    # 但占着账号锁"的情况 —— 用户请求走到第二道闸
    alock = RetryLock(30.0)
    t0 = time.time()
    got = alock.acquire(timeout=12.0)
    print("  account_lock_retry(timeout=12) -> %r, 耗时 %.2fs" % (got, time.time() - t0))
    ck("12 秒就放弃(不无限等)", 11.0 <= time.time() - t0 <= 14.0, "%.1fs" % (time.time() - t0))

    print("\n== C. 结论 ==")
    print("  action() 把「打怪」这类**用户点击**的动作, 放在了整轮同步之后排队;")
    print("  而启动态(hunter_starting)是在通过两道闸**之后**才置的。")
    print("  ⇒ 页面看到的就是: 点「开始打怪」没反应 / 一直转圈 / 甚至报超时。")
    print()
    if FAILS:
        print("有 %d 项未通过: %s" % (len(FAILS), FAILS))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())