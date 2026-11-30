#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读: 列出**所有账号**的 mall_auto_buy 账本(找出到底哪个号被标了 satisfied),
以及每个账号 settings 里和"自动任务跑不跑"相关的开关。不碰游戏服, 不改任何东西。
"""
import json
import os
import sqlite3
import time

db = os.environ.get("COK_PLATFORM_DB") or "/root/cok-deploy/cok/data/platform.db"
print("db=%s  now=%s" % (db, time.strftime("%Y-%m-%d %H:%M:%S")))
c = sqlite3.connect(db, timeout=15)
c.row_factory = sqlite3.Row

print("\n===== 所有账号的 mall_auto_buy 账本 =====")
rows = c.execute(
    "SELECT account_key, item, period_key, status, at, detail FROM task_ledger"
    " WHERE task='mall_auto_buy' ORDER BY at DESC LIMIT 100").fetchall()
if not rows:
    print("  (全库没有任何 mall_auto_buy 账本)")
for r in rows:
    ago = (int(time.time()) - int(r["at"] or 0)) // 60
    print("  acct=%-16s item=%-14s period=%-11s %-9s %dm前 %s"
          % (r["account_key"], r["item"], r["period_key"], r["status"], ago,
             (r["detail"] or "")[:36]))

print("\n===== 各账号关键开关 =====")
for row in c.execute("SELECT key, value FROM account_settings ORDER BY key"):
    try:
        s = json.loads(row["value"])
    except Exception:  # noqa: BLE001
        s = {}
    mab = s.get("mallAutoBuy") or {}
    en_total = sum(len([1 for it in items if it.get("enabled")])
                   for items in mab.values())
    print("  %-16s autoPoll=%s paused=%s mode=%s offlineHold=%s "
          "taskDisabled=%s mall启用=%d"
          % (row["key"], s.get("autoPoll"), s.get("automationPaused"),
             s.get("automationMode"), s.get("offlineHold"),
             s.get("taskDisabled"), en_total))
c.close()
