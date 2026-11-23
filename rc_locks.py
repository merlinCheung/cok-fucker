#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在目标进程里抓所有线程的 Python 栈 (2026-11-20)。

背景: HTTP 的 /api/action disconnect 每次都超时, 但插桩显示
disconnect() 走到 "before-daemon-close" 就没继续 —— 卡在
`with self.op_lock:` 上(有别的线程拿着 op_lock 不放)。

本脚本用 gdb/py-spy 思路不可行时, 退回用 faulthandler:
`kill -SIGUSR1 <pid>` 不行(没注册), 所以改用 /proc 的 Python 栈不可靠。
⇒ 直接看 op_lock 被谁持有: 用 py-spy 若有, 否则用 gdb 抓 C 栈。

用法: python3 rc_locks.py <pid>
"""
from __future__ import annotations

import os
import subprocess
import sys

PID = sys.argv[1] if len(sys.argv) > 1 else "1008145"


def run(cmd, timeout=20):
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           timeout=timeout)
        return (p.stdout or "") + (p.stderr or "")
    except Exception as e:  # noqa: BLE001
        return "ERR " + str(e)[:120]


def main():
    print("== py-spy 是否存在 ==")
    print(run("command -v py-spy || echo 'no py-spy'"))
    print("== gdb 是否存在 ==")
    print(run("command -v gdb || echo 'no gdb'"))

    print("\n== 线程 wchan ==")
    print(run("for t in /proc/%s/task/*; do printf '%%s %%s %%s\\n' "
              "$(basename $t) $(cat $t/comm 2>/dev/null) "
              "$(cat $t/wchan 2>/dev/null); done" % PID))

    print("\n== 各线程的 socket 持有情况 ==")
    print(run("ls -l /proc/%s/fd 2>/dev/null | grep -c socket" % PID))

    if run("command -v py-spy").strip().endswith("py-spy"):
        print("\n== py-spy dump ==")
        print(run("py-spy dump --pid %s" % PID, timeout=40))
    else:
        print("\n== gdb 抓所有线程 C 栈(只抓一次) ==")
        print(run("gdb -p %s -batch -ex 'thread apply all bt 8' 2>&1 | head -80"
                  % PID, timeout=60))
    return 0


if __name__ == "__main__":
    sys.exit(main())