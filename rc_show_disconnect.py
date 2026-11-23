#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""带超时的 op_lock —— 解决"断开连接"点了没反应 (2026-11-20)。

## 根因(插桩实证)
`disconnect()` 走到 `with self.op_lock:` 就再也走不下去:
HTTP 请求 90 秒超时, 但日志里"用户主动断开连接"却出现了 ——
说明是**别的线程**拿着 op_lock 在跑一整轮同步(`_poll_locked` 里有
login.init, 实测要 45~60 秒, 页面显示 phase="正在同步"/"背包"/"联盟")。
`disconnect()` 想拿同一把锁, 于是排在整轮同步后面, HTTP 早超时了。

## 修法
断开是**用户点一下就该立刻生效**的动作, 不应该排在"整轮同步"后面:
  1. 先置 `disconnected=True` + `offlineHold=True` —— 这两个标志一写,
     正在跑的 `_poll_locked` 后面的步骤看到就会收尾、循环也会停在离线;
  2. 再拿 op_lock 去关连接(带 5 秒超时, 拿不到就放弃这步, 不阻塞);
  3. 连接由下一轮"让路"逻辑自然关掉, 页面立刻进入"已断开"。

这样"断开"从「等一整轮同步」变成「立刻置位 + 后台收尾」。
"""
from __future__ import annotations

import sys

P = "/root/cok-deploy/cok/core/cok_engine.py"


def main():
    act = sys.argv[1] if len(sys.argv) > 1 else "show"
    s = open(P, encoding="utf-8").read()

    if act == "show":
        i = s.index("    def disconnect(self):")
        j = s.index("    def _set_offline_hold(", i)
        print(s[i:j])
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())