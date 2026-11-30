#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读: 每个账号的"自动化相关开关"全量, 重点看 autoWelfare 到底存没存成 True,
以及自动化是否被暂停/notify。不碰游戏服, 不改任何东西。
"""
import json
import os
import sqlite3

db = os.environ.get("COK_PLATFORM_DB") or "/root/cok-deploy/cok/data/platform.db"
print("db=%s" % db)
c = sqlite3.connect(db, timeout=15)
c.row_factory = sqlite3.Row
KEYS = ("autoWelfare", "autoSign", "autoShield", "dockAutoReward",
        "scoreAutoBuy", "huntStaminaAuto", "shieldAutoRefresh",
        "automationPaused", "automationMode", "autoPoll",
        "offlineHold", "huntAutoStart")
for row in c.execute("SELECT key, value FROM account_settings ORDER BY key"):
    try:
        s = json.loads(row["value"])
    except Exception:  # noqa: BLE001
        s = {}
    vals = " ".join("%s=%s" % (k, s.get(k)) for k in KEYS)
    print("\n[%s]" % row["key"])
    print("   " + vals)
c.close()
