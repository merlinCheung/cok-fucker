#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把"自动购买为什么没买"拼到一张表: 对指定账号的指定商城, 逐个**启用项**打出:
  实时: buyCount / buyTimes / price / currId
  配置: enabled / num / maxPrice / forceBuy
  账本: status@period (done/satisfied/无)
只读 mall.data, 不买东西。用法: python3 probe_mall_why.py <gameUid> [mallId...]
"""
import json
import os
import sqlite3
import sys
import time
import tempfile

for cand in ("/root/cok-deploy/cok/core",
             os.path.join(os.path.dirname(os.path.abspath(__file__)), "cok", "core")):
    if os.path.isdir(cand):
        sys.path.insert(0, cand)
        break
os.environ.setdefault("COK_ACCOUNT_LOCK_FILE",
                      os.path.join(tempfile.gettempdir(), "cok-why-%d" % os.getpid()))

from cok_client import CokClient, account_lock, apply_account_types  # noqa: E402
import cok_accounts as cas  # noqa: E402

uid = sys.argv[1] if len(sys.argv) > 1 else "351542128002216"
malls = sys.argv[2:] or ["132", "134", "124", "125"]
db = os.environ.get("COK_PLATFORM_DB") or "/root/cok-deploy/cok/data/platform.db"

# 读配置(kv 表) + 账本
conn = sqlite3.connect(db, timeout=15); conn.row_factory = sqlite3.Row
row = conn.execute("SELECT v FROM kv WHERE uid=? AND k='settings'",
                   ("acct:%s" % uid,)).fetchone()
cfg_all = (json.loads(row["v"]) if row else {}).get("mallAutoBuy") or {}
led = {}
for r in conn.execute("SELECT item, period_key, status, at FROM task_ledger"
                      " WHERE account_key=? AND task='mall_auto_buy'", (uid,)):
    led["%s|%s" % (r["item"], r["period_key"])] = "%s@%s" % (r["status"], r["period_key"])
conn.close()

today = time.strftime("%Y-%m-%d", time.localtime(time.time() + 8 * 3600))

acc = apply_account_types(dict(cas.get_account(uid)))
cl = CokClient(timeout=20, account=acc)
with account_lock(timeout=10, purpose="why", key=uid):
    cl.connect(); cl.bin_handshake(); cl.login()
    for _ in range(3):
        try: cl.call("mall.data", {"mallId": "125"}, retries=1)
        except Exception: pass

    def read_mall(mid, tries=6):
        """和现场控制台互踢时多试几次, 被踢就重连再读。"""
        last = ""
        for _ in range(tries):
            try:
                r = cl.call("mall.data", {"mallId": mid}, retries=1)
                ga = (r.get("__params__") or {}).get("goodsArray") or []
                if ga:
                    return ga
            except Exception as e:  # noqa: BLE001
                last = str(e)[:60]
                if "连接被服务端关闭" in last or "Broken" in last or "0/3" in last:
                    try:
                        cl.close(); cl.connect(); cl.bin_handshake(); cl.login()
                        try: cl.call("mall.data", {"mallId": "125"}, retries=1)
                        except Exception: pass
                    except Exception as e2:  # noqa: BLE001
                        last = str(e2)[:60]
            time.sleep(0.5)
        print("  (mall %s 多次重试仍失败: %s)" % (mid, last))
        return []
    for mid in malls:
        cfg = {str(it.get("targetId")): it for it in (cfg_all.get(mid) or [])}
        en_cfg = {k: v for k, v in cfg.items() if v.get("enabled")}
        ga = read_mall(mid)
        if not ga:
            continue
        gmap = {str(g.get("targetId")): g for g in ga if isinstance(g, dict)}
        print("\n===== 商城 %s  启用项 %d 个 =====" % (mid, len(en_cfg)))
        for tid, it in en_cfg.items():
            g = gmap.get(tid, {})
            lk = led.get("%s_%s|%s" % (mid, tid, today), "无")
            print("  tid=%-10s 实时[buyCount=%s/buyTimes=%s price=%s cur=%s] "
                  "配置[num=%s maxPrice=%s force=%s] 账本[%s]"
                  % (tid, g.get("buyCount"), g.get("buyTimes"), g.get("price"),
                     g.get("currId"), it.get("num"), it.get("maxPrice"),
                     it.get("forceBuy"), lk))
    cl.close()
