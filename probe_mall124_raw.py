#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读取 mall.data {mallId:124} 的**原始** goodsArray, 原样打印每件商品的
全部字段, 用来确认服务端到底有没有下发 buyTimes / alreadyBuyTimes。

用法: python3 probe_mall124_raw.py <gameUid> [mallId]
在服务器 /root/cok-deploy 下跑(用它的 cok 包和 data)。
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

# ⚠️ 独立临时锁: 不与正在跑的 cok-console 抢同一把账号锁的"进程内登记",
#    但 flock 仍按文件生效 —— 为避免把线上那条连接顶下线, 跑完立刻 close。
os.environ.setdefault("COK_ACCOUNT_LOCK_FILE",
                      os.path.join(tempfile.gettempdir(),
                                   "cok-probe124-%d" % os.getpid()))

from cok_client import CokClient, account_lock, apply_account_types  # noqa: E402
import cok_accounts as cas  # noqa: E402

uid = sys.argv[1] if len(sys.argv) > 1 else "361541086002219"
mall_id = sys.argv[2] if len(sys.argv) > 2 else "124"

acc = apply_account_types(dict(cas.get_account(uid)))
cl = CokClient(timeout=20, account=acc)

with account_lock(timeout=10, purpose="probe124", key=uid):
    cl.connect()
    cl.bin_handshake()
    cl.login()
    try:
        r = cl.call("mall.data", {"mallId": str(mall_id)}, retries=1)
        p = r.get("__params__") or {}
        ga = p.get("goodsArray") or []
        print("mallId=%s  顶层keys=%s  商品数=%d"
              % (mall_id, sorted(p.keys()), len(ga)), flush=True)
        print("顶层 refreshTime=%r resetTime=%r countMax=%r"
              % (p.get("refreshTime"), p.get("resetTime"), p.get("countMax")),
              flush=True)
        for g in ga[:6]:
            if not isinstance(g, dict):
                continue
            print("---- targetId=%s itemId=%s ----"
                  % (g.get("targetId"), g.get("itemId")), flush=True)
            print("     全部字段: %s"
                  % json.dumps(g, ensure_ascii=False, sort_keys=True,
                               default=str), flush=True)
            print("     buyTimes=%r  alreadyBuyTimes=%r  (两个限购字段在不在?)"
                  % (g.get("buyTimes"), g.get("alreadyBuyTimes")), flush=True)
    finally:
        cl.close()
