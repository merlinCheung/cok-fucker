#!/usr/bin/env python3
"""最小化探针：连接→登录→立即发 mall.data，不读任何 push。

用法: python3 cok/tools/probes/probe_mall_min.py <gameUid> [mallId]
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
    tempfile.gettempdir(), 'cok-probe-min-%d.lock' % os.getpid())

from cok_client import CokClient, account_lock, apply_account_types  # noqa: E402
import cok_accounts as cas  # noqa: E402

uid = sys.argv[1] if len(sys.argv) > 1 else "136063574002223"
mall_id = sys.argv[2] if len(sys.argv) > 2 else "125"

acc = apply_account_types(dict(cas.get_account(uid)))
cl = CokClient(timeout=15, account=acc)


def call(cmd, params, retries=3):
    last = None
    for attempt in range(retries):
        try:
            r = cl.call(cmd, params, retries=1)
            p = r.get("__params__") or {}
            return p
        except Exception as e:  # noqa: BLE001
            last = e
            print("  尝试 %d/%d 失败: %s" % (attempt + 1, retries, str(e)[:80]), flush=True)
            time.sleep(2)
            # 重新建连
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
                break
    print("  最终失败: %s" % str(last)[:80], flush=True)
    return None


with account_lock(timeout=10, purpose="probe", key=uid):
    cl.connect(force=True)
    cl.bin_handshake()
    cl.login()
    print("[+] 已登录，直接发 mall.data mallId=%s" % mall_id, flush=True)

    p = call("mall.data", {"mallId": mall_id})
    if p is None:
        print("  mall %s: 无响应" % mall_id, flush=True)
    elif p.get("errorCode"):
        print("  mall %s: errorCode=%s" % (mall_id, p.get("errorCode")), flush=True)
    else:
        ga = p.get("goodsArray")
        n = len(ga) if isinstance(ga, list) else 0
        print("  mall %s: 存在 goods=%d keys=%s" % (mall_id, n, list(p.keys())[:8]), flush=True)

    cl.close()
