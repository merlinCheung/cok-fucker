#!/usr/bin/env python3
"""测试 mall.buy 命令是否可用，购买1个商品。

⚠️ 真实写操作，会花费游戏内货币！

用法: python3 cok/tools/probes/probe_mall_buy.py <gameUid> <mallId> <targetId> [num]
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
    tempfile.gettempdir(), 'cok-probe-buy-%d.lock' % os.getpid())

from cok_client import CokClient, account_lock, apply_account_types  # noqa: E402
import cok_accounts as cas  # noqa: E402

uid = sys.argv[1] if len(sys.argv) > 1 else "136063574002223"
mall_id = sys.argv[2] if len(sys.argv) > 2 else "128"
target_id = sys.argv[3] if len(sys.argv) > 3 else "52325126"
num = int(sys.argv[4]) if len(sys.argv) > 4 else 1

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
    print("[+] 已登录，尝试 mall.buy mallId=%s targetId=%s num=%d" % (mall_id, target_id, num), flush=True)

    # 先读一下当前商品状态
    p = call("mall.data", {"mallId": mall_id})
    if p:
        ga = p.get("goodsArray") or []
        for g in ga:
            if str(g.get("targetId")) == str(target_id):
                print("  购买前: alreadyBuyTimes=%s buyTimes=%s price=%s currType=%s currId=%s itemId=%s" % (
                    g.get("alreadyBuyTimes"), g.get("buyTimes"), g.get("price"), g.get("currType"),
                    g.get("currId"), g.get("itemId")), flush=True)
                break

    # 购买（mallId/targetId 为 STRING，num 为 INT，forceBuy 为 INT）
    r = call("mall.buy", {"mallId": mall_id, "targetId": target_id, "num": num, "forceBuy": 0})
    if r is None:
        print("  mall.buy 无响应", flush=True)
    elif r.get("errorCode"):
        print("  mall.buy 失败: errorCode=%s" % r.get("errorCode"), flush=True)
    else:
        print("  mall.buy 成功! response keys=%s" % sorted(r.keys()), flush=True)
        print("  response:", json.dumps(r, ensure_ascii=False)[:800], flush=True)
        # 检查是否带 uuid
        import re
        uu = re.findall(r'[0-9a-f]{32}', json.dumps(r, ensure_ascii=False))
        if uu:
            print("  ★★★ 响应中包含 uuid: %s" % uu[:5], flush=True)

    cl.close()
