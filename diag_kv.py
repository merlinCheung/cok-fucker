#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读: 从**正确的** kv 表(uid, k='settings')读每个账号的 settings,
重点看 mallAutoBuy 启用情况。之前的诊断读错了表(account_settings), 这次读 kv。
"""
import json
import os
import sqlite3
import time

db = os.environ.get("COK_PLATFORM_DB") or "/root/cok-deploy/cok/data/platform.db"
print("db=%s  now=%s" % (db, time.strftime("%Y-%m-%d %H:%M:%S")))
c = sqlite3.connect(db, timeout=15)
c.row_factory = sqlite3.Row

print("\n===== kv 表里所有 k='settings' 的行 =====")
rows = c.execute("SELECT uid, v FROM kv WHERE k='settings' ORDER BY uid").fetchall()
if not rows:
    print("  (kv 表里没有 k='settings' 的行!)")
for r in rows:
    uid = r["uid"]
    try:
        s = json.loads(r["v"] or "{}")
    except Exception as e:  # noqa: BLE001
        print("\n[%s] JSON 解析失败: %s" % (uid, e))
        continue
    mab = s.get("mallAutoBuy")
    print("\n[uid=%s]" % uid)
    print("   autoPoll=%s automationPaused=%s autoWelfare=%s"
          % (s.get("autoPoll"), s.get("automationPaused"), s.get("autoWelfare")))
    if not mab:
        print("   mallAutoBuy = 空/无 (%r)" % (mab,))
        continue
    for mid, items in mab.items():
        if not isinstance(items, list):
            continue
        en = [it.get("targetId") for it in items if it.get("enabled")]
        print("   商城 %s: 共 %d 项, 启用 %d 项 %s"
              % (mid, len(items), len(en), en[:10]))

print("\n===== kv 表里 k 的种类分布 =====")
for r in c.execute("SELECT k, COUNT(*) n FROM kv GROUP BY k ORDER BY n DESC"):
    print("  k=%-20s 行数=%s" % (r["k"], r["n"]))
c.close()
