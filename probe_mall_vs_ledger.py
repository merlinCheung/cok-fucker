#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对比: 132/134/125 商城的**实时** alreadyBuyTimes/buyCount  vs  账本里的 satisfied。
用来证实"页面已达上限"到底来自服务端真值, 还是我的账本兜底补丁涂的。
只读, 不买东西。用法: python3 probe_mall_vs_ledger.py <gameUid>
"""
import json
import os
import sqlite3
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
                                   "cok-mvl-%d" % os.getpid()))
from cok_client import CokClient, account_lock, apply_account_types  # noqa: E402
import cok_accounts as cas  # noqa: E402

uid = sys.argv[1] if len(sys.argv) > 1 else "351542128002216"
db = os.environ.get("COK_PLATFORM_DB") or "/root/cok-deploy/cok/data/platform.db"
MALLS = ["125", "132", "134"]

# 账本里这个号 satisfied/done 的 item 集合(按 mall_targetId)
c = sqlite3.connect(db, timeout=15)
c.row_factory = sqlite3.Row
led = {}
for r in c.execute("SELECT item, status, period_key FROM task_ledger"
                   " WHERE account_key=? AND task='mall_auto_buy'", (uid,)):
    led.setdefault(r["item"], []).append("%s@%s" % (r["status"], r["period_key"]))
c.close()

acc = apply_account_types(dict(cas.get_account(uid)))
cl = CokClient(timeout=20, account=acc)
with account_lock(timeout=10, purpose="mvl", key=uid):
    cl.connect(); cl.bin_handshake(); cl.login()
    for _ in range(3):
        try:
            cl.call("mall.data", {"mallId": "125"}, retries=1)
        except Exception:  # noqa: BLE001
            pass
    for mid in MALLS:
        try:
            r = cl.call("mall.data", {"mallId": mid}, retries=1)
        except Exception as e:  # noqa: BLE001
            print("mall %s 读取失败: %s" % (mid, str(e)[:60]), flush=True)
            continue
        ga = (r.get("__params__") or {}).get("goodsArray") or []
        print("\n=== 商城 %s  商品数=%d ===" % (mid, len(ga)), flush=True)
        for g in ga:
            if not isinstance(g, dict):
                continue
            tid = str(g.get("targetId") or "")
            bt = g.get("buyTimes")
            ab = g.get("alreadyBuyTimes")
            bc = g.get("buyCount")
            item_key = "%s_%s" % (mid, tid)
            lrec = led.get(item_key) or []
            print("  tid=%-10s 实时 already=%-6s buyCount=%-6s buyTimes=%-6s | 账本=%s"
                  % (tid, ab, bc, bt, (",".join(lrec) if lrec else "无")),
                  flush=True)
    cl.close()
