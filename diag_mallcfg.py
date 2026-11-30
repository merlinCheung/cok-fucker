#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读: 把每个账号 settings 里的 mallAutoBuy 完整结构打出来, 看自动购买配置
到底存没存、启没启用、存在哪个 key(bare <uid> vs acct:<uid>)。
不碰游戏服, 不改任何东西。
"""
import json
import os
import sqlite3
import time

db = os.environ.get("COK_PLATFORM_DB") or "/root/cok-deploy/cok/data/platform.db"
print("db=%s  now=%s" % (db, time.strftime("%Y-%m-%d %H:%M:%S")))
c = sqlite3.connect(db, timeout=15)
c.row_factory = sqlite3.Row

print("\n===== account_settings 里每行的 mallAutoBuy =====")
for row in c.execute("SELECT key, value, updated_at FROM account_settings ORDER BY key"):
    try:
        s = json.loads(row["value"])
    except Exception as e:  # noqa: BLE001
        print("[%s] JSON 解析失败: %s" % (row["key"], e))
        continue
    mab = s.get("mallAutoBuy")
    upd = row["updated_at"]
    try:
        upd_s = time.strftime("%m-%d %H:%M", time.localtime(int(upd)))
    except Exception:  # noqa: BLE001
        upd_s = str(upd)
    print("\n[%s]  (updated=%s)" % (row["key"], upd_s))
    if not mab:
        print("   mallAutoBuy = 空/无 (%r)" % (mab,))
        continue
    for mid, items in mab.items():
        if not isinstance(items, list):
            print("   商城 %s: 结构异常 %r" % (mid, items))
            continue
        for it in items:
            print("   商城 %s  targetId=%s  enabled=%s  num=%s  period=%s  maxPrice=%s"
                  % (mid, it.get("targetId"), it.get("enabled"),
                     it.get("num"), it.get("period"), it.get("maxPrice")))

print("\n===== user_settings(owner 级, 兜底读可能命中这里) =====")
try:
    for row in c.execute("SELECT key, value FROM account_settings WHERE key LIKE 'owner:%' OR key LIKE 'u-%'"):
        pass
except Exception:  # noqa: BLE001
    pass
# 直接看 kv / settings 表里是否另存了 owner 级配置
try:
    for row in c.execute("SELECT key FROM account_settings"):
        pass
except Exception:  # noqa: BLE001
    pass
c.close()
