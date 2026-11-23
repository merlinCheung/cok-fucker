#!/usr/bin/env python3
"""扫描 mallId 1..end，找出所有存在的商城。

核心经验（实测）：
  1. 登录后**不要读 init push**，不要先发 cmd.finishinit
  2. 直接发 mall.data，首条业务请求会被服务端丢弃 → 需要 retries=3
  3. 每个 mallId 之间延迟，避免被断连

用法: python3 cok/tools/probes/probe_mall_scan_all.py <gameUid> [start] [end] [delay]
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
    tempfile.gettempdir(), 'cok-probe-sa-%d.lock' % os.getpid())

from cok_client import CokClient, account_lock, apply_account_types  # noqa: E402
import cok_accounts as cas  # noqa: E402

uid = sys.argv[1] if len(sys.argv) > 1 else "136063574002223"
start = int(sys.argv[2]) if len(sys.argv) > 2 else 1
end = int(sys.argv[3]) if len(sys.argv) > 3 else 150
DELAY = float(sys.argv[4]) if len(sys.argv) > 4 else 0.8

acc = apply_account_types(dict(cas.get_account(uid)))
cl = CokClient(timeout=20, account=acc)

found = []


def call(cmd, params, retries=3):
    last = None
    for attempt in range(retries):
        try:
            r = cl.call(cmd, params, retries=1)
            p = r.get("__params__") or {}
            return p
        except Exception as e:  # noqa: BLE001
            last = e
            msg = str(e)[:80]
            if "连接被服务端关闭" in msg:
                print("  连接断开，尝试重连...", flush=True)
                try:
                    cl.close()
                except Exception:
                    pass
                try:
                    cl.connect(force=True)
                    cl.bin_handshake()
                    cl.login()
                    print("  已重新登录", flush=True)
                except Exception as e2:
                    print("  重连失败: %s" % str(e2)[:80], flush=True)
                    return None
            else:
                print("  尝试 %d/%d 失败: %s" % (attempt + 1, retries, msg), flush=True)
                time.sleep(1)
    print("  最终失败: %s" % str(last)[:80], flush=True)
    return None


with account_lock(timeout=10, purpose="probe", key=uid):
    cl.connect(force=True)
    cl.bin_handshake()
    cl.login()
    print("[+] 已登录，扫描 mallId %d..%d (延迟 %.1fs)" % (start, end, DELAY), flush=True)

    for mid in range(start, end + 1):
        p = call("mall.data", {"mallId": str(mid)})
        if p is None:
            print("  mall %-3d 连接中断，停止扫描" % mid, flush=True)
            break
        if p.get("errorCode"):
            print("  mall %-3d 不存在 (%s)" % (mid, p.get("errorCode")), flush=True)
        else:
            ga = p.get("goodsArray")
            n = len(ga) if isinstance(ga, list) else 0
            keys = list(p.keys())[:6]
            found.append((mid, n, keys))
            print("  mall %-3d 存在 goods=%-4d keys=%s" % (mid, n, keys), flush=True)
        time.sleep(DELAY)

    print("\n=== 汇总: 共 %d 个存在的商城 ===" % len(found), flush=True)
    for mid, n, keys in found:
        print("  mallId=%-3d goods=%-4d keys=%s" % (mid, n, keys), flush=True)

    cl.close()
