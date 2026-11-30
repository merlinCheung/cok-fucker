#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针: `login.init` 的大响应到底怎么分帧?

**为什么查这个**(2026-11-21 线上): 拉背包靠的就是 `login.init`, 而服务器
日志里刷屏的是:

    [!] 帧解析失败(unknown type 0x?? at 0), 滑窗跳过 1 字节重对齐 (rbuf=103618)
    [!] 帧解析失败(unpack_from requires a buffer of at least 41125 bytes ...)

rbuf 动辄十万字节 ⇒ 这是**大流**, 不是普通业务帧。解析器找不到帧边界,
就开始**一个字节一个字节地滑窗重扫**, 于是几十万字节全被当成垃圾丢掉。

这个探针把 `login.init` 的**原始字节**全存下来, 然后回答:
  1. 帧头声明的 length 是多少?
  2. zlib 流实际有多长? (和声明一致吗?)
  3. 流后面紧跟着的是什么? (下一个帧? adler32? 还是有别的?)
  4. 解出来的明文是什么结构?

用法:
    python3 -m cok.tools.probes.probe_login_init --account <key> [--save /tmp/raw.bin]
"""
import argparse
import binascii
import os
import struct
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
    ap.add_argument("--save", default="", help="把原始字节存到这个文件")
    ap.add_argument("--timeout", type=float, default=180.0)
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

    cl = CokClient(acct.get("host"), int(acct.get("port") or 32231), args.timeout,
                    acct)
    cl.connect()
    cl.bin_handshake()
    cl.login()
    try:
        cl.receive_pushes(wait=4.0)
    except Exception:
        pass

    raw = []
    sock = cl.sock

    class RecordingSock(object):
        def __init__(self, s):
            self._s = s

        def recv(self, n):
            c = self._s.recv(n)
            raw.append(c)
            return c

        def __getattr__(self, name):
            return getattr(self._s, name)

    cl.sock = RecordingSock(sock)

    print("=" * 74)
    print("账号 %s @ %s:%s" % (acct.get("gameUid"), cl.host, cl.port))
    print("=" * 74)
    t0 = time.time()
    ok = True
    try:
        r = cl.call("login.init", {}, retries=0, timeout=args.timeout)
        print("call 成功 %.1fs; params 字段: %s"
              % (time.time() - t0, sorted((r.get("__params__") or {}).keys())[:12]))
    except Exception as e:  # noqa: BLE001
        ok = False
        print("call 失败 %.1fs: %s: %s" % (time.time() - t0, type(e).__name__, e))

    data = b"".join(raw)
    print("\n收到原始字节: %d 字节 (%.1f KB), %d 个 recv 块"
          % (len(data), len(data) / 1024.0, len(raw)))
    if args.save:
        with open(args.save, "wb") as f:
            f.write(data)
        print("已保存到 %s" % args.save)

    print("\n" + "=" * 74)
    print("逐帧头扫描(按 flags+length 走):")
    print("=" * 74)
    off = 0
    idx = 0
    while off + 3 <= len(data) and idx < 30:
        flags = data[off]
        length = (data[off + 1] << 8) | data[off + 2]
        comp = bool(flags & 0x20)
        print("@%-8d flags=0x%02x length=%-8d compressed=%-5s head=%s"
              % (off, flags, length, comp,
                 binascii.hexlify(data[off:off + 12]).decode()))
        if comp and off + 5 <= len(data):
            h2 = data[off + 3:off + 5]
            is_z = h2[:1] == b"\x78" and ((h2[0] << 8) | h2[1]) % 31 == 0
            print("           zlib头=%s %s" % (binascii.hexlify(h2).decode(),
                                             "✔" if is_z else "✘"))
            if is_z:
                d = zlib.decompressobj(-15)
                try:
                    out = d.decompress(data[off + 5:])
                except Exception as e:
                    print("           解压失败: %s" % e)
                    break
                print("           解压出 %d 字节, eof=%s, 未消费=%d"
                      % (len(out), d.eof, len(d.unused_data)))
                consumed = len(data) - off - 5 - len(d.unused_data)
                print("           ⇒ deflate 流实际占 %d 字节; "
                      "帧头声明的载荷是 %d 字节(去掉2字节zlib头=%d)"
                      % (consumed, length, max(0, length - 2)))
                tail = d.unused_data[:16]
                print("           流之后紧跟: %s (%d 字节未消费)"
                      % (binascii.hexlify(tail).decode(), len(d.unused_data)))
                if len(d.unused_data) >= 4:
                    print("           前 4 字节(疑似 adler32): %s"
                          % binascii.hexlify(d.unused_data[:4]).decode())
                off += 5 + consumed
                idx += 1
                continue
        off += 3 + length
        idx += 1
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
