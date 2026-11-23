#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在**服务器进程内**直接调 disconnect 并逐步计时 (2026-11-20)。

HTTP 层的 disconnect 100% 超时, 但日志证明函数体跑完了 —— 所以要绕开 HTTP,
直接拿到引擎对象调用它, 看是哪一步慢, 以及 emit 是不是卡住了。

做法: 起一个子进程, import 引擎代码, 构造一个"最小可用"的引擎(连上账号),
然后:
   t0: engine.disconnect()  计时
   打印每个内部步骤耗时(用 monkeypatch 包住关键函数)

用法: python3 rc_indirect.py <gameUid>
"""
from __future__ import annotations

import json
import os
import sys
import time

sys.path.insert(0, "/root/cok-deploy")

UID = sys.argv[1] if len(sys.argv) > 1 else "351542128002216"

from cok.core import cok_client, cok_engine  # noqa: E402

TIMING = []


def wrap(obj, name, label=None):
    orig = getattr(obj, name)
    label = label or name

    def timed(*a, **kw):
        t0 = time.time()
        try:
            return orig(*a, **kw)
        finally:
            TIMING.append((label, round(time.time() - t0, 3)))

    setattr(obj, name, timed)


def main():
    import argparse
    import glob
    # 复用 daemon 的解析结果(和自检脚本一致的做法)
    src = open("/root/cok-deploy/cok/core/cok_daemon.py", encoding="utf-8").read()
    ap_start = src.index("def _build_parser")
    ap_end = src.index("def main(")
    seg = src[ap_start:ap_end]
    ns = {"argparse": argparse}
    for m in glob.glob("/root/cok-deploy/cok/core/cok_*.py"):
        pass
    exec(compile(seg, "parser", "exec"), ns)
    parser = ns.get("parser") or ns.get("_build_parser")()
    args = parser.parse_args([])
    args.account = None
    mgr = cok_engine.PlatformManager(args, owner="u-boss")
    mgr.view_key = UID
    eng = None
    try:
        eng = mgr.view_engine()
    except Exception as e:
        import traceback; traceback.print_exc()
        print("拿引擎失败:", e)
        return 1
    if eng is None:
        print("引擎为空")
        return 1
    print("引擎:", type(eng).__name__, "account_key=", getattr(eng, "account_key", None))

    # 包住关键步骤
    for name in ("_hunter_stop", "_drop_daemon_client", "_release_hunter_lock",
                 "_set_offline_hold", "_conn_identity_now",
                 "_close_leftover_clients"):
        if hasattr(eng, name):
            wrap(eng, name)
    if hasattr(eng, "daemon"):
        for name in ("close", "emit"):
            if hasattr(eng.daemon, name):
                wrap(eng.daemon, name, "daemon." + name)
    # drop_identity / claim 等模块级函数
    for mod, names in ((cok_client, ("drop_identity", "live_connection")),):
        for name in names:
            if hasattr(mod, name):
                wrap(mod, name, "cok_client." + name)

    print("\n== 调用 disconnect() ==")
    t0 = time.time()
    try:
        res = eng.disconnect()
        dt = time.time() - t0
        print("  返回:", json.dumps(res, ensure_ascii=False)[:300] if isinstance(res, dict) else res)
        print("  总耗时: %.2fs" % dt)
    except Exception as e:
        import traceback
        traceback.print_exc()
        print("  异常:", e, "耗时 %.2fs" % (time.time() - t0))

    print("\n== 各步骤耗时 ==")
    for name, dt in TIMING:
        print("  %-28s %.3fs" % (name, dt))

    print("\n== 状态 ==")
    print("  connected=%r disconnected=%r" % (eng.connected, eng.disconnected))
    return 0


if __name__ == "__main__":
    sys.exit(main())