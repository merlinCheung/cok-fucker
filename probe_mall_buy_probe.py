#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""判定 350173 的真实含义(决定性实验)。

步骤:
  1. 连上指定账号, 读 mall.data 124 原始 goodsArray(全字段, 看 buyTimes/buyCount)。
  2. 读背包里"宝石粉尘"(货币 itemId=36007480)的实际数量。
  3. 对一个指定商品发一次 mall.buy num=1, **打印完整响应**(errorCode / goodsObj / currObj)。
     - 若返回 350173 ⇒ 没买成 ⇒ 粉尘不会减(安全)。
     - 若成功 ⇒ 只花 1 件的粉尘(本就是自动购买想买的)。
  4. 再读一次 mall.data 124, 对比 buyCount 有没有变。

用法: python3 probe_mall_buy_probe.py <gameUid> <targetId> [mallId]
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
for cand in (os.path.join(HERE, "cok", "core"),
             os.path.join("/root/cok-deploy", "cok", "core")):
    if os.path.isdir(cand):
        sys.path.insert(0, cand)
        break

os.environ.setdefault("COK_ACCOUNT_LOCK_FILE",
                      os.path.join(tempfile.gettempdir(),
                                   "cok-buyprobe-%d" % os.getpid()))

from cok_client import CokClient, account_lock, apply_account_types  # noqa: E402
import cok_accounts as cas  # noqa: E402

uid = sys.argv[1] if len(sys.argv) > 1 else "351542128002216"
target = sys.argv[2] if len(sys.argv) > 2 else "52144629"
mall_id = sys.argv[3] if len(sys.argv) > 3 else "124"
DUST_ITEM = "36007480"   # 宝石粉尘(124 的货币)

acc = apply_account_types(dict(cas.get_account(uid)))
cl = CokClient(timeout=20, account=acc)


def dump124(tag):
    r = cl.call("mall.data", {"mallId": str(mall_id)}, retries=1)
    p = r.get("__params__") or {}
    ga = p.get("goodsArray") or []
    print("[%s] mall %s 顶层keys=%s 商品数=%d"
          % (tag, mall_id, sorted(p.keys()), len(ga)), flush=True)
    for g in ga:
        if isinstance(g, dict) and str(g.get("targetId")) == str(target):
            print("    目标商品 %s: %s"
                  % (target, json.dumps(g, ensure_ascii=False, sort_keys=True,
                                        default=str)), flush=True)
    return p


with account_lock(timeout=10, purpose="buyprobe", key=uid):
    cl.connect()
    cl.bin_handshake()
    cl.login()
    # 服务端丢弃新连接首条业务请求, 先 warm 一下
    try:
        cl.call("mall.data", {"mallId": str(mall_id)}, retries=1)
    except Exception as e:  # noqa: BLE001
        print("warmup: %s" % str(e)[:80], flush=True)

    dump124("购买前")

    # 读宝石粉尘余额(用 login.init 背包里的 item 数量)
    try:
        init_items = []
        bag = getattr(cl, "init_params", None) or {}
        init_items = bag.get("items") or []
        if not init_items:
            ri = cl.call("login.init", {}, retries=1, timeout=25.0)
            init_items = (ri.get("__params__") or {}).get("items") or []
        dust = 0
        for it in init_items:
            if isinstance(it, dict) and str(it.get("itemId")) == DUST_ITEM:
                dust = it.get("count") or it.get("num") or 0
        print("宝石粉尘(%s) 余额 = %s" % (DUST_ITEM, dust), flush=True)
    except Exception as e:  # noqa: BLE001
        print("读粉尘余额失败: %s" % str(e)[:80], flush=True)

    print(">>> 发起 mall.buy num=1 targetId=%s ..." % target, flush=True)
    try:
        rb = cl.call("mall.buy", {"mallId": str(mall_id),
                                  "targetId": str(target),
                                  "num": 1, "forceBuy": 0}, retries=1)
        pb = rb.get("__params__") or {}
        print("    完整响应: %s"
              % json.dumps(pb, ensure_ascii=False, sort_keys=True,
                           default=str)[:600], flush=True)
        print("    errorCode=%r success=%r goodsObj=%r currObj=%r"
              % (pb.get("errorCode"), pb.get("success"),
                 pb.get("goodsObj"), pb.get("currObj")), flush=True)
    except Exception as e:  # noqa: BLE001
        print("    购买异常: %s" % str(e)[:120], flush=True)

    dump124("购买后")
    cl.close()
