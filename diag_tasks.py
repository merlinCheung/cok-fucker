#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读诊断: 为什么自动任务不跑 + 商城账本到底记了什么。

读 platform.db(account_settings / task_ledger), 不碰游戏服, 不改任何东西。
用法: python3 diag_tasks.py [account_key]
"""
import json
import os
import sqlite3
import sys
import time

acct = sys.argv[1] if len(sys.argv) > 1 else "361541086002219"
db = os.environ.get("COK_PLATFORM_DB") or "/root/cok-deploy/cok/data/platform.db"
print("=" * 70)
print("db=%s" % db)
print("account_key=%s  now=%s" % (acct, time.strftime("%Y-%m-%d %H:%M:%S")))
print("=" * 70)
c = sqlite3.connect(db, timeout=15)
c.row_factory = sqlite3.Row

# 1) 这个号的 settings: 决定自动任务跑不跑的几个开关
print("\n[account_settings] 关键开关")
row = c.execute("SELECT value FROM account_settings WHERE key=?",
                (acct,)).fetchone()
if not row:
    print("  (没有该账号的 settings 行 —— 用的是默认值)")
else:
    try:
        s = json.loads(row["value"])
    except Exception as e:  # noqa: BLE001
        s = {}
        print("  settings JSON 解析失败: %s" % e)
    for k in ("autoPoll", "automationPaused", "automationMode", "offlineHold",
              "kickReconnectPolicy", "scoreAutoBuy", "autoSign", "autoShield"):
        print("    %-20s = %r" % (k, s.get(k)))
    td = s.get("taskDisabled")
    print("    %-20s = %r" % ("taskDisabled", td))
    mab = s.get("mallAutoBuy") or {}
    print("    mallAutoBuy 商城数 = %d" % len(mab))
    for mid, items in mab.items():
        en = [str(it.get("targetId")) for it in items if it.get("enabled")]
        print("      商城 %s: 启用商品 %d 个 %s" % (mid, len(en), en[:8]))

# 2) 账本: mall_auto_buy 记了哪些 satisfied/done/failed
print("\n[task_ledger] 本账号全部任务账本(近 50 条)")
rows = c.execute(
    "SELECT task, item, period_key, status, at, detail FROM task_ledger"
    " WHERE account_key=? ORDER BY at DESC LIMIT 50", (acct,)).fetchall()
if not rows:
    print("  (空)")
for r in rows:
    ago = int(time.time()) - int(r["at"] or 0)
    print("  %-16s item=%-14s period=%-11s %-9s  %dm前  %s"
          % (r["task"], r["item"], r["period_key"], r["status"],
             ago // 60, (r["detail"] or "")[:40]))
c.close()
