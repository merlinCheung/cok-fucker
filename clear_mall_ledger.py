#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只清 351 号在"不稳定商店 132 / 异常商店 134"的今日购买账本, 让修好时钟后的
下一轮重新按实时数据评估购买。只删 task_ledger 里这两档的记录, 不碰游戏、不碰
其它号、不碰 124/125。

安全性: 删的只是"我们自己记的已买台账"。清掉后引擎下一跳会重读 mall.data,
真·已达上限的项会被 `already>=limit` 预检查挡住(132/134 的 buyCount 可信),
不会重复扣货币; 只有确实没买满的项才会被买。
"""
import os
import sqlite3
import sys

db = os.environ.get("COK_PLATFORM_DB") or "/root/cok-deploy/cok/data/platform.db"
acct = "351542128002216"
MALLS = ("132", "134")

c = sqlite3.connect(db, timeout=15)
c.row_factory = sqlite3.Row

where = "account_key=? AND task='mall_auto_buy' AND (%s)" % (
    " OR ".join("item LIKE ?" for _ in MALLS))
args = [acct] + ["%s\\_%%" % m for m in MALLS]
# LIKE 带转义: item 形如 "132_53169295", 下划线是字面量
where = where.replace("item LIKE ?", "item LIKE ? ESCAPE '\\'")

rows = c.execute("SELECT item, period_key, status FROM task_ledger WHERE " + where,
                 args).fetchall()
print("将删除 %d 条(acct=%s, 商城 %s):" % (len(rows), acct, "/".join(MALLS)))
for r in rows:
    print("  %s  %s  %s" % (r["item"], r["period_key"], r["status"]))

if "--yes" in sys.argv:
    c.execute("DELETE FROM task_ledger WHERE " + where, args)
    c.commit()
    left = c.execute("SELECT COUNT(*) n FROM task_ledger WHERE " + where,
                     args).fetchone()["n"]
    print("\n已删除。剩余匹配记录 = %d (应为 0)" % left)
else:
    print("\n(预览模式, 未删除。加 --yes 才真正删)")
c.close()
