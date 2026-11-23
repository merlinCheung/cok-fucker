#!/usr/bin/env python3
"""读取指定 mallId 的商品详情，打印前若干个商品。

用法: python3 cok/tools/probes/probe_mall_detail.py <gameUid> <mallId> [limit]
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
mall_id = sys.argv[2] if len(sys.argv) > 2 else "125"
limit = int(sys.argv[3]) if len(sys.argv) > 3 else 10

acc = apply_account_types(dict(cas.get_account(uid)))
cl = CokClient(timeout=20, account=acc)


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
    print("[+] 已登录，读 mallId=%s" % mall_id, flush=True)

    p = call("mall.data", {"mallId": mall_id})
    if p is None:
        print("  无响应", flush=True)
    elif p.get("errorCode"):
        print("  errorCode=%s" % p.get("errorCode"), flush=True)
    else:
        print("  顶层 keys:", sorted(p.keys()), flush=True)
        print("  monthIntegral:", p.get("monthIntegral"), " curStar:", p.get("curStar"),
              " minIntegral:", p.get("minIntegral"), " maxIntegral:", p.get("maxIntegral"), flush=True)
        ga = p.get("goodsArray") or []
        print("  商品数: %d" % len(ga), flush=True)
        for g in ga[:limit]:
            print("   ", json.dumps(g, ensure_ascii=False)[:400], flush=True)

    cl.close()
