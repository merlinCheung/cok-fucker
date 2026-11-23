#!/usr/bin/env python3
"""基于 cok_daemon 的连接流程扫 mallId，找存在的商城。

严格复用 Daemon.connect() 的建连/登录/init/finishinit 流程。
用法: python3 cok/tools/probes/probe_mall_daemon.py <gameUid> [start] [end] [delay]
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
_C = os.path.join(HERE, "..", "..", "core")
sys.path.insert(0, _C)
import tempfile
os.environ['COK_ACCOUNT_LOCK_FILE'] = os.path.join(
    tempfile.gettempdir(), 'cok-probe-md-%d.lock' % os.getpid())

from cok_client import CokClient, account_lock, apply_account_types  # noqa: E402
import cok_accounts as cas  # noqa: E402

uid = sys.argv[1] if len(sys.argv) > 1 else "136063574002223"
start = int(sys.argv[2]) if len(sys.argv) > 2 else 1
end = int(sys.argv[3]) if len(sys.argv) > 3 else 80
DELAY = float(sys.argv[4]) if len(sys.argv) > 4 else 1.0

acc = apply_account_types(dict(cas.get_account(uid)))
cl = CokClient(timeout=20, account=acc)

found = []


def call(cmd, params=None, retries=2):
    try:
        r = cl.call(cmd, params, retries=retries)
        p = r.get("__params__") or {}
        return p
    except Exception as e:  # noqa: BLE001
        print("  ERR %s %s: %s" % (cmd, params, str(e)[:60]), flush=True)
        return None


with account_lock(timeout=10, purpose="probe", key=uid):
    # 严格复用 Daemon.connect() 的建连流程
    cl.connect()
    cl.bin_handshake()
    cl.login()
    print("[+] 已登录", flush=True)

    # 读 init push (grab_init)
    try:
        pushes = cl.receive_pushes(wait=3.0)
        print("  收到 %d 条推送(init)" % len(pushes), flush=True)
    except Exception as e:
        print("  接收推送异常: %s (继续)" % str(e)[:60], flush=True)

    # cmd.finishinit (daemon 里是 try/except)
    try:
        p = cl.call("cmd.finishinit", retries=1, timeout=min(12.0, cl.timeout))
        print("  cmd.finishinit OK keys=%s" % list(p.get("__params__") or {}).keys()[:8], flush=True)
    except Exception as e:
        print("  cmd.finishinit 失败(忽略): %s" % str(e)[:60], flush=True)

    time.sleep(DELAY)

    # 先试 mallId 125
    p = call("mall.data", {"mallId": "125"})
    if p is None:
        print("  mall 125 连接中断，停止", flush=True)
        cl.close()
        sys.exit(1)
    if p.get("errorCode"):
        print("  mall 125 异常: %s" % p.get("errorCode"), flush=True)
    else:
        ga = p.get("goodsArray")
        n = len(ga) if isinstance(ga, list) else 0
        found.append((125, n, list(p.keys())[:6]))
        print("  mall 125 存在 goods=%d keys=%s" % (n, list(p.keys())[:6]), flush=True)

    time.sleep(DELAY)

    for mid in range(start, end + 1):
        if mid == 125:
            continue
        p = call("mall.data", {"mallId": str(mid)})
        if p is None:
            print("  mall %-3d 连接中断，停止扫描" % mid, flush=True)
            break
        if p.get("errorCode"):
            print("  mall %-3d 不存在 (%s)" % (mid, p.get("errorCode")), flush=True)
        else:
            ga = p.get("goodsArray")
            n = len(ga) if isinstance(ga, list) else 0
            found.append((mid, n, list(p.keys())[:6]))
            print("  mall %-3d 存在 goods=%d keys=%s" % (mid, n, list(p.keys())[:6]), flush=True)
        time.sleep(DELAY)

    print("\n=== 汇总: 共 %d 个存在的商城 ===" % len(found), flush=True)
    for mid, n, keys in found:
        print("  mallId=%-3d goods=%d keys=%s" % (mid, n, keys), flush=True)

    cl.close()
