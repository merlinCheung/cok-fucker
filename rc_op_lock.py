#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""找 disconnect 卡在哪一把锁 (2026-11-20)。

已确认(插桩): disconnect() 走到 `with self.op_lock:` 就不动了 ⇒
有别的线程拿着 op_lock 不放。本脚本在**引擎进程内**装一个"锁看门狗":
用 sys._current_frames() 定时抓所有线程的 Python 栈, 找出持锁者。

做法: 因为没法插进目标进程, 这里改成"读 /proc 的线程 + 猜" ——
更直接的办法: 在引擎里给 op_lock 加"持锁时间超过 N 秒就打栈"的钩子,
但那需要改代码。

折中: 先确认 op_lock 是谁在用 —— 代码里搜 op_lock 的所有持有点。

用法: python3 rc_op_lock.py
"""
from __future__ import annotations

import re
import sys

P = "/root/cok-deploy/cok/core/cok_engine.py"

src = open(P, encoding="utf-8").read().split("\n")

print("== op_lock 的使用点 ==")
for i, line in enumerate(src, 1):
    if "op_lock" in line:
        print("%5d: %s" % (i, line.rstrip()[:120]))

print("\n== 各持有点的上下文(看持锁期间调了什么) ==")
for i, line in enumerate(src):
    if re.search(r"with (self\.)?op_lock", line):
        indent = len(line) - len(line.lstrip())
        j = i + 1
        body = []
        while j < len(src) and j < i + 40:
            l = src[j]
            if l.strip() and (len(l) - len(l.lstrip())) <= indent and \
                    not l.strip().startswith("#"):
                break
            body.append("%5d: %s" % (j + 1, l.rstrip()[:110]))
            j += 1
        print("\n--- 第 %d 行 ---" % (i + 1))
        print("\n".join(body[:22]))
return_stub = None
sys.exit(0)