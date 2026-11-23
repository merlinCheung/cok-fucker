#!/usr/bin/env python3
"""登录后先 sleep 等待，不读任何 push，再发 mall.data。测试时序问题。

用法: python3 cok/tools/probes/probe_mall_wait.py <gameUid> [mallId] [wait_sec]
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
    tempfile.gettempdir(), 'cok-probe-mw-%d.lock' % os.getpid())

from cok_client import CokClient, account_lock, apply_account_types  # noqa: E402
import cok_accounts as cas  # noqa: E402

uid = sys.argv[1] if len(sys.argv) > 1 else "136063574002223"
mall_id = sys.argv[2] if len(sys.argv) > 2 else "125"
wait_sec = float(sys.argv[3]) if len(sys.argv) > 3 else 5.0

acc = apply_account_types(dict(cas.get_account(uid)))
cl = CokClient(timeout=20, account=acc)


def call(cmd, params=None, retries=2):
    try:
        r = cl.call(cmd, params, retries=retries)
        p = r.get("__params__") or {}
        return p
    except Exception as e:  # noqa: BLE001
        print("  ERR %s %s: %s" % (cmd, params, str(e)[:80]), flush=True)
        return None


with account_lock(timeout=10, purpose="probe", key=uid):
    cl.connect(force=True)
    cl.bin_handshake()
    cl.login()
    print("[+] 已登录，等待 %.1fs 不读任何数据..." % wait_sec, flush=True)
    time.sleep(wait_sec)

    p = call("mall.data", {"mallId": mall_id})
    if p is None:
        print("  mall %s 连接中断" % mall_id, flush=True)
    elif p.get("errorCode"):
        print("  mall %s 异常: %s" % (mall_id, p.get("errorCode")), flush=True)
    else:
        ga = p.get("goodsArray")
        n = len(ga) if isinstance(ga, list) else 0
        print("  mall %s 存在 goods=%d keys=%s" % (mall_id, n, list(p.keys())[:8]), flush=True)
        if ga:
            print("  前5个商品:", json.dumps(ga[:5], ensure_ascii=False)[:1000], flush=True)

    cl.close()
