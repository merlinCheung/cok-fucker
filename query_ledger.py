#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读查 task_ledger: 看某账号 mall_auto_buy 的账本记录(satisfied/done/failed)。
用法: python3 query_ledger.py [account_key]
在服务器 /root/cok-deploy 下跑。
"""
import os
import sqlite3
import sys

acct = sys.argv[1] if len(sys.argv) > 1 else "361541086002219"
db = os.environ.get("COK_PLATFORM_DB") or "/root/cok-deploy/cok/data/platform.db"
print("db=%s  account_key=%s" % (db, acct))
c = sqlite3.connect(db, timeout=15)
c.row_factory = sqlite3.Row
try:
    rows = c.execute(
        "SELECT item, period_key, status, at, detail FROM task_ledger"
        " WHERE account_key=? AND task='mall_auto_buy'"
        " ORDER BY at DESC LIMIT 50", (acct,)).fetchall()
except Exception as e:  # noqa: BLE001
    print("查询失败: %s" % e)
    rows = []
if not rows:
    print("(没有任何 mall_auto_buy 账本记录 —— 自动购买没跑过, 或还没撞上限)")
for r in rows:
    print("  item=%-14s period=%-10s status=%-10s detail=%s"
          % (r["item"], r["period_key"], r["status"], (r["detail"] or "")[:60]))
c.close()
