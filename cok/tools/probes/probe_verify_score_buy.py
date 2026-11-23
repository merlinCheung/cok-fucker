#!/usr/bin/env python3
"""验证 cok_scoremall 的新方法：list_buyable + buy_item。

用法: python3 cok/tools/probes/probe_verify_score_buy.py <gameUid> [--buy]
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
    tempfile.gettempdir(), 'cok-probe-verify-%d.lock' % os.getpid())

from cok_client import CokClient, account_lock, apply_account_types  # noqa: E402
import cok_accounts as cas  # noqa: E402
import cok_scoremall  # noqa: E402

uid = sys.argv[1] if len(sys.argv) > 1 else "136063574002223"
DO_BUY = "--buy" in sys.argv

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
    print("[+] 已登录", flush=True)

    # 1. 测试 list_buyable
    print("\n=== 测试 list_buyable ===", flush=True)
    st = cok_scoremall.list_buyable(cl)
    if st.get("ok"):
        print("  OK! 商品数: %d" % len(st.get("goods") or []), flush=True)
        print("  monthIntegral: %s" % st.get("monthIntegral"), flush=True)
        for g in (st.get("goods") or [])[:5]:
            print("   %s | targetId=%s | price=%s | 已买%s/%s" % (
                g.get("name"), g.get("targetId"), g.get("price"),
                g.get("alreadyBuyTimes"), g.get("buyTimes")), flush=True)
    else:
        print("  失败: %s" % (st.get("error") or st.get("errorCode")), flush=True)

    # 2. 测试 buy_item（如果 --buy）
    if DO_BUY:
        goods = st.get("goods") or []
        # 找一个便宜的且未买过的
        target = None
        for g in goods:
            if int(g.get("alreadyBuyTimes") or 0) < int(g.get("buyTimes") or 999):
                target = g
                break
        if target:
            print("\n=== 测试 buy_item ===", flush=True)
            print("  准备购买: %s (targetId=%s, price=%s)" % (
                target.get("name"), target.get("targetId"), target.get("price")), flush=True)
            r = cok_scoremall.buy_item(cl, target.get("targetId"), num=1, force_buy=0)
            if r.get("ok"):
                print("  成功! goodsObj=%s currObj=%s" % (
                    json.dumps(r.get("goodsObj"), ensure_ascii=False)[:200],
                    json.dumps(r.get("currObj"), ensure_ascii=False)[:200]), flush=True)
            else:
                print("  失败: errorCode=%s error=%s" % (r.get("errorCode"), r.get("error")), flush=True)
        else:
            print("\n=== 跳过 buy_item: 没有可购买商品（全部已达上限） ===", flush=True)

    cl.close()
