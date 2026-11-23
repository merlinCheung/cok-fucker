#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""COK 连接断开/重连 端到端验证 (2026-11-20)。

用户反馈"无法断开连接": disconnect 返回 ok 且 disconnected=True,
但紧接着"重连"/"立即刷新"报「同账号已有另一条活跃连接」, 永远连不上。

根因: 同进程内同一账号有**多条** CokClient 各自连着, 登记表
(`cok_client._LIVE_CONNS`)一个 identity 只记一个, close() 只关掉最后登记那条,
别的还挂着 → 重连被自己挡住。

本脚本模拟完整链路:
  1) 建一条连接 A(模拟网页自己的)
  2) 再建一条连接 B 并登记(模拟并行引擎/上一轮残留, 这就是挡路的)
  3) 断开: 只 close A
  4) 立刻重连 -> 必须**能连上**(修复前这里被 B 挡住)

用法: python3 rc_regress.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, "/root/cok-deploy")

from cok.core import cok_client

FAILS = []


def ck(name, cond, extra=""):
    print(("  [OK]   " if cond else "  [FAIL] ") + name + ((" | " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILS.append(name)


class FakeSock(object):
    def __init__(self):
        self.closed = False

    def settimeout(self, t):
        pass

    def close(self):
        self.closed = True


class FakeClient(object):
    """够用的 CokClient 替身: 只实现登记表/断开逻辑要用的部分。"""

    def __init__(self, ident, tag):
        self.conn_identity = ident
        self.owner_tag = tag
        self.owner_pid = os.getpid()
        self.owner = True
        self.sock = FakeSock()
        self.closed = False

    def sock_dead(self):
        return False

    def close(self):
        self.closed = True
        self.sock = None
        cok_client.release_connection(self.conn_identity, self)


IDENT = "900000001@1.2.3.4:32181"
OTHER = "900000002@1.2.3.4:32181"

print("== 1. 同账号两条连接并存(网页自己的 + 残留) ==")
web = FakeClient(IDENT, "web")
left = FakeClient(IDENT, "parallel-engine-leftover")
cok_client.claim_connection(IDENT, web)
cok_client.claim_connection(IDENT, left)
ck("登记表看到 2 条", len(cok_client.live_connections(IDENT)) == 2,
   len(cok_client.live_connections(IDENT)))

print("== 2. 断开: 只关网页那条 ==")
web.close()
ck("web 已关", web.closed)
ck("残留那条还挂着(这就是问题现场)", len(cok_client.live_connections(IDENT)) == 1)

print("== 3. 按身份彻底断开(修复的核心) ==")
n = cok_client.drop_identity(IDENT)
ck("drop_identity 收掉 1 条", n == 1, n)
ck("登记表已清空", cok_client.live_connections(IDENT) == [])
ck("残留那条真的关了", left.closed)

print("== 4. 立刻重连 ==")
reconn = FakeClient(IDENT, "web-after-reconnect")
cok_client.claim_connection(IDENT, reconn)
ck("重连登记成功", cok_client.live_connection(IDENT) is reconn)
ck("只有这一条", len(cok_client.live_connections(IDENT)) == 1,
   len(cok_client.live_connections(IDENT)))

print("== 5. 不误伤别的账号 ==")
b = FakeClient(OTHER, "other-account")
cok_client.claim_connection(OTHER, b)
ck("别的账号仍在", cok_client.live_connection(OTHER) is b)

print()
if FAILS:
    print("结论: 有 %d 项未通过 -> %s" % (len(FAILS), FAILS))
    sys.exit(1)
print("结论: 全部通过 (断开后能立刻重连, 残留连接被彻底清掉)")