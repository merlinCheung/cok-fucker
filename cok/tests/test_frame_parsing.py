#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""帧解析回归测试(2026-11-21 线上「拉背包失败 / 保护罩读不到」的根因)。

**线上原始字节(抓包, 210386 字节)**::

    a8 00 03 | 35 cd 78 | 9c 00 14 40 eb bf 12 ... <deflate ...> | adler32(4)

即服务端发大包时, **zlib 头 `78 9c` 跨在心跳帧和压缩数据之间**,
压缩数据**前面没有自己的 flags+length 帧头**。

**两个被钉死的 bug**:

1. **zlib 头被跳两次** —— `_read_zlib_payload()` 的"无 length"分支已经
   `data = data[2:]` 跳过一次, 后面 `payload = data[2:]` 又跳一次
   ⇒ 丢掉 deflate 流的**头 2 个字节** ⇒ 解压失败
   ⇒ 滑窗 1 字节重对齐 ⇒ 十万字节的载荷整个丢掉
   (线上 rbuf=111416 / 77156 连环 "unknown type 0x.. at 0")。

2. **adler32 尾巴没吃掉** —— raw deflate(wbits=-15) **不消费** adler32,
   而 zlib 流的格式保证它一定紧跟在 deflate 数据后面。
   帧头声明的长度如果只覆盖到 deflate 末尾, 那 4 个字节就还在 socket 里
   ⇒ 下一帧的"帧头"变成 adler32 的前 3 字节 ⇒ 永久错位。

跑法:
    python3 -m pytest cok/tests/test_frame_parsing.py -v
"""
import os
import sys
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for p in (os.path.join(ROOT, "core"), ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

import cok_client  # noqa: E402


class _FakeSock(object):
    """假 socket: 一次性把数据喂进去, 行为跟真 socket 一样(可分段)。"""

    def __init__(self, data, chunk=65536):
        self.data = data
        self.pos = 0
        self.chunk = chunk

    def recv(self, n):
        n = min(n, self.chunk)
        out = self.data[self.pos:self.pos + n]
        self.pos += len(out)
        return out

    def settimeout(self, _t):
        pass

    def gettimeout(self):
        return 30.0

    def close(self):
        pass


def _client(stream):
    c = cok_client.CokClient.__new__(cok_client.CokClient)
    c.sock = _FakeSock(stream)
    c.rbuf = b""
    c.cok_prefix = 123456
    c.seq = 0
    c.pushes = []
    c.on_response = None
    return c


class TestFrameParsing(unittest.TestCase):
    def setUp(self):
        self.raw = b"cok-payload-for-bag" * 64
        self.comp = zlib.compress(self.raw)
        self.got = {}
        orig = cok_client.read_value

        def fake_read_value(reader):
            self.got["payload"] = reader.b
            return {"ok": True}
        self._orig_read_value = orig
        cok_client.read_value = fake_read_value

    def tearDown(self):
        cok_client.read_value = self._orig_read_value

    # ----------------------------------------------------------------
    def test_zlib_head_split_across_heartbeat_frame(self):
        """心跳帧里夹着 zlib 头的第一个字节 ⇒ 必须能解开, 且不丢字节。

        这是线上 210386 字节 login.init 响应的真实结构。
        """
        # a8 00 03 | 35 cd 78 | 9c <deflate> | adler32
        stream = b"\xa8\x00\x03\x35\xcd" + self.comp
        c = _client(stream)
        flags, obj, _f = c._recv_frame()
        self.assertEqual(self.got.get("payload"), self.raw,
                         "解压结果不对 ⇒ deflate 流的字节被弄丢了(跳了两次 zlib 头?)")
        # adler32 必须被吃掉, 缓冲里不该剩下任何东西
        self.assertEqual(c.rbuf, b"",
                         "adler32 尾巴没吃掉 ⇒ 下一帧会错位 (rbuf=%r)" % c.rbuf[:16])

    # ----------------------------------------------------------------
    def test_adler32_after_length_limited_frame(self):
        """帧头长度只覆盖到 deflate 末尾时, adler32 也必须被吃掉。

        这是线上「下一帧 unknown type 0x.. ⇒ 滑窗重对齐」的根因。
        """
        head = b"\xa0" + len(self.comp[:-4]).to_bytes(2, "big")
        stream = head + self.comp          # 声明长度不含尾部 4 字节 adler32
        c = _client(stream)
        flags, obj, _f = c._recv_frame()
        self.assertEqual(self.got.get("payload"), self.raw)
        self.assertEqual(c.rbuf, b"",
                         "adler32 没吃掉 ⇒ 下一帧的帧头就错位 (rbuf=%r)" % c.rbuf[:16])

    # ----------------------------------------------------------------
    def test_zlib_head_fully_inside_heartbeat_frame(self):
        """心跳帧载荷末尾是**完整** zlib 头 ⇒ 必须能解开(cn1 官方渠道实测)。

        线上原始字节(cn1 微博渠道 login.init 响应, 319563 字节)::

            a8 00 04 | dc 5d 78 9c | <deflate ...318KB...> | adler32(4)

        服务端的长度字段把"下一条消息的 zlib 头"算进了心跳帧里, 而这条
        318KB 的巨型响应**自己没有帧头**(裸 deflate 直接跟在后面)。
        旧代码只认"载荷最后 1 字节是 0x78"(zlib 头只有 1 字节在载荷里),
        这 2 字节完整头的情况**直接当心跳内容丢掉** ⇒ zlib 头被吞 ⇒
        后面整条裸 deflate 永远解不出来 ⇒ "login.init 无响应"
        ⇒ cn1 微博渠道的背包一直拉不到。
        """
        stream = b"\xa8\x00\x04\xdc\x5d" + self.comp
        c = _client(stream)
        flags, obj, _f = c._recv_frame()
        self.assertEqual(self.got.get("payload"), self.raw,
                         "巨型响应没解出来 ⇒ 心跳帧把 zlib 头吞了")
        self.assertEqual(c.rbuf, b"",
                         "adler32 尾巴没吃掉 ⇒ 下一帧会错位 (rbuf=%r)" % c.rbuf[:16])

    # ----------------------------------------------------------------
    def test_buffered_next_frame_not_dropped(self):
        """一次 recv 读到的**后续帧字节不能被丢掉**(cn1 大响应根因)。

        `_read_zlib_payload(length=...)` 原来在读完载荷后执行
        `self.rbuf = b""`, 把 socket 里**已经读到、但属于后面那些帧**的
        字节全清掉了 —— 实测 0xa0 小帧(762B)读完后缓冲里还剩 64535 字节
        被清零 ⇒ 从此每帧都从错位置读 ⇒ "命令无响应"。
        """
        first = b"first-frame" * 40
        comp1 = zlib.compress(first)
        frame1 = b"\xa0" + len(comp1).to_bytes(2, "big") + comp1
        payload2 = b"\x08\x00\x00\x03abc"
        frame2 = b"\x80" + len(payload2).to_bytes(2, "big") + payload2
        c = _client(frame1 + frame2)
        flags, obj, _f = c._recv_frame()
        self.assertEqual(flags, 0xa0)
        self.assertEqual(self.got.get("payload"), first)
        flags2, obj2, _f2 = c._recv_frame()
        self.assertEqual(flags2, 0x80,
                         "第二帧丢了 ⇒ 缓冲里已经读到的后续字节被清掉了")
        self.assertEqual(c.rbuf, b"")

    # ----------------------------------------------------------------
    def test_plain_frame_still_works(self):
        """普通帧(不压缩)的路径没被改坏。"""
        payload = b"\x08\x00\x00\x03abc"     # UTF_STRING "abc"
        head = b"\x80" + len(payload).to_bytes(2, "big")
        c = _client(head + payload)
        flags, obj, _f = c._recv_frame()
        self.assertEqual(flags, 0x80)
        self.assertEqual(c.rbuf, b"")


if __name__ == "__main__":
    unittest.main(verbosity=2)
