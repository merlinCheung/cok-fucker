#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""临时插桩: 在 disconnect() 的每一步前后写 /tmp/rc_dstep_trace.log。

用途: HTTP 层的 disconnect 每次都超时, 但日志说函数体跑完了 ——
需要知道到底是哪一行卡住/慢。插桩用完就撤。

用法(服务器上): python3 rc_patch_trace.py add|remove
"""
from __future__ import annotations

import sys

P = "/root/cok-deploy/cok/core/cok_engine.py"
LOG = "/tmp/rc_dstep_trace.log"

ADD = '''
    def _trace(self, tag):
        try:
            with open("/tmp/rc_dstep_trace.log", "a", encoding="utf-8") as f:
                f.write("%s %s\\n" % (time.time(), tag))
        except Exception:
            pass

'''

MARK = [
    ("        notes = []\n", "        self._trace(\"disconnect:enter\")\n"),
    ("        # 1) 打怪常驻连接\n", "        self._trace(\"before-hunter-stop\")\n"),
    ("        # 2) 关后台连接\n", "        self._trace(\"before-daemon-close\")\n"),
    ("        # 2b) 清掉**这个账号**遗留的连接登记",
     "        self._trace(\"before-drop-identity\")\n"),
    ("        # 2c) 上面按\"身份\"收的是登记在册的",
     "        self._trace(\"before-leftover-sockets\")\n"),
    ("        # 3) 落盘持久离线意图", "        self._trace(\"before-offline-hold\")\n"),
    ("        self.daemon.emit(\"disconnected\"",
     "        self._trace(\"before-emit\")\n"),
]


def main():
    act = sys.argv[1] if len(sys.argv) > 1 else "add"
    s = open(P, encoding="utf-8").read()
    if act == "remove":
        s2 = s.replace(ADD, "")
        for _, m in MARK:
            s2 = s2.replace("        self._trace(%r)\n" % m.split('"')[1], "")
        # 上面 %r 不可靠, 逐行过滤更稳
        s2 = "\n".join(l for l in s2.split("\n") if "self._trace(" not in l)
        open(P, "w", encoding="utf-8").write(s2)
        print("removed; _trace left:", s2.count("self._trace("))
        return 0
    if "_trace(self, tag)" in s:
        print("already patched")
        return 0
    # 1) 插入 _trace 方法(放在 disconnect 之前)
    anchor = "    def disconnect(self):"
    assert anchor in s
    s = s.replace(anchor, ADD + anchor, 1)
    # 2) 在各步骤前插桩
    i = s.index("    def disconnect(self):")
    j = s.index("    def _set_offline_hold(", i)
    body = s[i:j]
    for old, mark in MARK:
        if old in body:
            body = body.replace(old, mark + old, 1)
        else:
            print("  [WARN] 找不到锚点:", old.strip()[:50])
    s = s[:i] + body + s[j:]
    open(P, "w", encoding="utf-8").write(s)
    print("patched; _trace count:", s.count("self._trace("))
    return 0


if __name__ == "__main__":
    sys.exit(main())