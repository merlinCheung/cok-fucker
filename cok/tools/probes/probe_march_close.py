#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针: 为什么服务端在回了 `world.user.march` 之后就把连接掐了?

做法:
1. 连游戏服 → 登录;
2. 给 socket.recv 套一层记录器, 把**收到的原始字节**全存下来;
3. 连发几条命令(先只读的 `world.user.march`), 每条之后立刻再发一条
   探针命令(`cmd.ping`), 看连接还活着没;
4. 打印每次的原始字节、帧头解析、解压结果 —— 定位是"服务端主动关"还是
   "我们自己把缓冲读歪了"。

用法:
    python3 -m cok.tools.probes.probe_march_close [--account <key>]
"""
import argparse
import binascii
import os
import sys
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from cok.core import cok_accounts as accounts  # noqa: E402
from cok.core.cok_client import CokClient  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--account", default="")
    ap.add_argument("--rounds", type=int, default=3)
    args = ap.parse_args()

    acct = None
    if args.account:
        acct = accounts.get_account(args.account)
    if not acct:
        key = accounts.get_active_key()
        acct = accounts.get_account(key) if key else None
    if not acct:
        print("没有可用账号")
        return 2

    cl = CokClient(acct.get("host"), int(acct.get("port") or 32231), 30.0, acct)
    cl.connect()
    cl.bin_handshake()
    cl.login()
    try:
        cl.receive_pushes(wait=4.0)
    except Exception:
        pass

    raw_log = []
    orig_sock = cl.sock

    class RecordingSock(object):
        """socket.recv 不可赋值 —— 用代理把原始字节记下来。"""

        def __init__(self, s):
            self._s = s

        def recv(self, n):
            chunk = self._s.recv(n)
            raw_log.append((time.time(), chunk))
            return chunk

        def __getattr__(self, name):
            return getattr(self._s, name)

    cl.sock = RecordingSock(orig_sock)

    print("=" * 74)
    print("账号 %s @ %s:%s" % (acct.get("gameUid"), cl.host, cl.port))
    print("=" * 74)

    # 猎人一轮的真实命令序列(只读的那几条; 不发写命令, 免得真的出征)
    SEQ = [
        ("autoQueue.data", None),
        ("autoQueue.status", None),
        ("autoQueue.levelMaxMonster", None),
        ("world.user.march", None),
        ("res.tile.find", {"type": 6, "level": 1, "NoRecord": 1}),
    ]

    for i in range(args.rounds):
        raw_log.clear()
        before = len(raw_log)
        print("\n########## 第 %d 轮: 猎人命令序列 ##########" % (i + 1))
        for cmd, params in SEQ:
            t0 = time.time()
            try:
                r = cl.call(cmd, params)
                print("  %-26s OK   %.2fs  params=%s" % (
                    cmd, time.time() - t0,
                    sorted((r.get("__params__") or {}).keys())[:8]))
            except Exception as e:
                print("  %-26s FAIL %.2fs  %s: %s" % (
                    cmd, time.time() - t0, type(e).__name__, str(e)[:110]))
                break
        print("  收到 %d 个 recv 块, 共 %d 字节" % (
            len(raw_log) - before, sum(len(c) for _, c in raw_log[before:])))
        for ts, chunk in raw_log[before:][:8]:
            print("    +%.3fs %5d bytes: %s" % (
                ts - t0, len(chunk), binascii.hexlify(chunk[:48]).decode()))
        # 连接还活着吗?
        try:
            p = cl.call("cmd.ping", timeout=10)
            print("  >>> cmd.ping 成功 ⇒ 连接还活着")
        except Exception as e:
            print("  >>> cmd.ping 失败 ⇒ 连接已死: %s" % str(e)[:120])
            break
        time.sleep(1.0)

    print("\n" + "=" * 74)
    print("全部原始字节(合并):")
    merged = b"".join(c for _, c in raw_log)
    print("  总长 %d 字节" % len(merged))
    # 逐帧头扫描
    off = 0
    n = 0
    while off + 3 <= len(merged) and n < 40:
        flags = merged[off]
        length = (merged[off + 1] << 8) | merged[off + 2]
        comp = bool(flags & 0x20)
        print("  @%-6d flags=0x%02x length=%-6d compressed=%s  head=%s" % (
            off, flags, length, comp,
            binascii.hexlify(merged[off:off + 16]).decode()))
        if comp:
            # 载荷前 2 字节是不是 zlib 头
            if off + 5 <= len(merged):
                h2 = merged[off + 3:off + 5]
                is_z = h2[:1] == b"\x78" and ((h2[0] << 8) | h2[1]) % 31 == 0
                print("            zlib头=%s %s" % (binascii.hexlify(h2).decode(),
                                               "✔" if is_z else "✘"))
                if is_z:
                    try:
                        d = zlib.decompressobj(-15)
                        out = d.decompress(merged[off + 5:])
                        print("            解压成功 %d 字节, eof=%s, 未消费=%d" % (
                            len(out), d.eof, len(d.unused_data)))
                        consumed = len(merged) - off - 5 - len(d.unused_data)
                        off += 5 + consumed
                        n += 1
                        continue
                    except Exception as e:
                        print("            解压失败: %s" % e)
            off += 3
        else:
            off += 3 + length
        n += 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
