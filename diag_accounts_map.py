#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读: 列出 boss 名下所有号 -> (gameUid, 区服端口, label)。
用来判断 32231 上到底是一个号还是多个号(决定是不是自踢 bug)。
不碰游戏服, 只读账号库。
"""
import os
import sys

for cand in (os.path.join(os.path.dirname(os.path.abspath(__file__)), "cok", "core"),
             "/root/cok-deploy/cok/core"):
    if os.path.isdir(cand):
        sys.path.insert(0, cand)
        break

import cok_accounts as cas  # noqa: E402

rows = []
try:
    accs = cas.list_accounts()
except Exception as e:  # noqa: BLE001
    print("list_accounts 失败: %s" % e)
    accs = []

for a in accs:
    key = a.get("key")
    try:
        full = cas.get_account(key) or {}
    except Exception:  # noqa: BLE001
        full = {}
    rows.append((
        str(key),
        str(full.get("port") or a.get("port") or ""),
        str(full.get("host") or a.get("host") or ""),
        str(full.get("zn") or a.get("zn") or ""),
        str(a.get("owner") or ""),
        str(a.get("label") or ""),
    ))

print("共 %d 个号(owner 过滤前)" % len(rows))
print("%-18s %-7s %-8s %-28s %-10s %s" % ("gameUid", "port", "zn", "host", "owner", "label"))
for r in sorted(rows, key=lambda x: x[1]):
    print("%-18s %-7s %-8s %-28s %-10s %s" % r)

# 按端口分组看每个区服几个号
from collections import Counter
c = Counter(r[1] for r in rows)
print("\n按区服端口分组(端口: 号数):")
for port, n in sorted(c.items()):
    print("  %s : %d 个号" % (port, n))
