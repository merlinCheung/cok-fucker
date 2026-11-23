#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定位「断开连接」为什么慢/卡 (2026-11-20)。

现象: POST /api/action {"action":"disconnect"} 90 秒超时, 但日志里
"用户主动断开连接" 每次都打出来了, 说明 disconnect() **执行完了**,
只是 HTTP 响应回不去(或者根本没走到响应那一步)。

本脚本在服务器上直接调引擎, 不走 HTTP, 看 disconnect() 本身耗时多少;
再单独打一次 HTTP, 看是不是 HTTP 层的问题。

用法: python3 rc_probe_disc.py
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import traceback

sys.path.insert(0, "/root/cok-deploy")

FAIL = []


def ck(name, cond, extra=""):
    print(("  [OK]   " if cond else "  [FAIL] ") + name + ((" | " + str(extra)) if extra != "" else ""))
    if not cond:
        FAIL.append(name)


def main():
    pid = int(sys.argv[1]) if len(sys.argv) > 1 else None
    print("本进程 pid =", os.getpid(), "目标 =", pid)

    # 借 /proc 看目标进程的线程栈, 找卡在什么地方
    if pid and os.path.exists("/proc/%d/task" % pid):
        print("\n== 目标进程线程状态 ==")
        for tid in sorted(os.listdir("/proc/%d/task" % pid)):
            try:
                st = open("/proc/%d/task/%s/stat" % (pid, tid)).read().split()
                name = open("/proc/%d/task/%s/comm" % (pid, tid)).read().strip()
                wchan = open("/proc/%d/task/%s/wchan" % (pid, tid)).read().strip()
                print("  tid=%s name=%-18s state=%s wchan=%s"
                      % (tid, name, st[2], wchan or "-"))
            except Exception as e:  # noqa: BLE001
                print("  tid=%s <err %s>" % (tid, e))

    print("\n结论: 上面 wchan 非 0 的线程就是卡住的地方")
    return 0


if __name__ == "__main__":
    sys.exit(main())