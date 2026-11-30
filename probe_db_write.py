#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""决定性实验: cok_store 的 settings 落库到底持不持久。

写一个带时间戳的 marker 到 acct:__probe__, 读回, 再直接查 on-disk platform.db
确认它真的落盘了。这能区分"DB 写失败/走了内存库" vs "写成功但读取优先级错"。
只读写一个 __probe__ 键, 不碰任何真实账号配置。
"""
import os
import sqlite3
import sys
import time

for cand in ("/root/cok-deploy/cok/core",
             os.path.join(os.path.dirname(os.path.abspath(__file__)), "cok", "core")):
    if os.path.isdir(cand):
        sys.path.insert(0, cand)
        break

import cok_store as store      # noqa: E402
import cok_platform as PLAT    # noqa: E402

# ⚠️ 关键: 必须先 init(), 否则 cok_store 可能停在"未初始化/内存"状态,
#    测出来的持久化行为跟真正跑着的服务不一致(上一版探针就漏了这步)。
try:
    PLAT.init()
except Exception as e:  # noqa: BLE001
    print("PLAT.init 失败:", e)
try:
    store.init()
except Exception as e:  # noqa: BLE001
    print("store.init 失败:", e)
print("in_memory() =", getattr(store, "in_memory", lambda: "?")())

marker = "probe-%d" % int(time.time())
print("platform.db 路径 =", PLAT.db_path())

store.account_settings_db_set("__probe__", {"marker": marker})
got = store.account_settings_db_get("__probe__", None)
print("写回读取:", got)

# 直接查 on-disk DB(绕开进程内连接), 看是不是真落盘了
try:
    c = sqlite3.connect(PLAT.db_path(), timeout=5)
    row = c.execute("SELECT value FROM account_settings WHERE key=?",
                    ("acct:__probe__",)).fetchone()
    print("on-disk 查 acct:__probe__ =", row[0] if row else None)
    c.close()
except Exception as e:  # noqa: BLE001
    print("on-disk 查询失败:", e)

print("判定:", "DB 持久化正常" if (got or {}).get("marker") == marker
      else "DB 持久化异常(写了读不到)")
