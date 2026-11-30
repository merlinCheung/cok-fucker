#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2026-11-22 线上回归测试(打怪启动被打断 / 轮询被暂停 / 退路帧误当结果)。

**这一轮查到的三个新根因**(全部有服务器日志实证):

**RC-19 「点开始打怪」报 `[Errno 9] Bad file descriptor`**
    打怪启动流程是: 建连 → `self.hunter_client = cl` → **读兵种库存** → 起猎人线程。
    这中间猎人**还没 running**, 于是:
      * 轮询线程的 `_close_stale_hunter_client()` 看到"没在跑"就**把这条连接关掉**;
      * 用户点「停止打怪」/「断开连接」也会把正在启动的连接一把掀掉。
    启动线程随后读库存 ⇒ socket 已关 ⇒ `[Errno 9] Bad file descriptor`。
    线上实录: 2026-11-21 20:36:14 / 2026-11-22 08:26:33。

**RC-20 超时兜底把 `init` 帧当成 `world.user.march` 的结果**
    `_call_once` 超时时**不管 p.c 是什么**都把最后那帧当结果返回。
    `world.user.march` 等不到自己的响应时, 拿到的是服务端登录后主动下发的
    **init 帧**(里面根本没有 army 字段) ⇒ 读库存"成功"但结果为空
    ⇒ 报「没有有空闲兵的兵种(全在治疗中?), 或库存不足」—— 报错完全指错方向。

**RC-22 一个号静默停摆 11 个半小时**
    「后台轮询」(`autoPoll`)被关掉后, 引擎的循环**永远不连游戏服**,
    而页面从头到尾只显示「读取失败」—— 用户看不出是自己关了开关还是坏了。
    ⇒ 必须把"为什么不动"算出来(`_poll_paused_reason()`)并显示到页面/诊断。

跑法:
    python3 -m pytest cok/tests/test_hunter_start_race.py -v
"""
import os
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for p in (os.path.join(ROOT, "core"), ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ["COK_ACCOUNT_LOCK_FILE"] = os.path.join(
    tempfile.gettempdir(), "cok-test-startrace-%d.lock" % os.getpid())

import cok_client  # noqa: E402
import cok_engine  # noqa: E402


class _FakeClient(object):
    """假猎人连接: 只记录自己有没有被关掉。"""

    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class _Engine(object):
    """只用到下面这些字段的假引擎。"""

    def __init__(self):
        self.lock = threading.RLock()
        self.op_lock = threading.RLock()
        self.hunter = None
        self.hunter_client = None
        self.hunter_thread = None
        self._hunter_lock = None
        self._gate_lock_ctx = None
        self._hunter_thread_started = False
        self._hunter_starting_active = False
        self._hunter_cancel_note = ""
        self.account_key = "test-startrace"
        self.owner = "u-test"
        self.settings = {}
        self.hunt = {}
        self.daemon = None
        self.disconnected = False
        self._suspend_poll = False
        self._kick_backoff_until = 0.0
        self.claimed = set()

    # ---- 用真引擎的实现(只覆盖必要的副作用) ----
    def _lock_key(self):
        return "%s/%s" % (self.owner, self.account_key)

    def _release_hunter_lock(self):
        self._hunter_lock = None
        self._gate_lock_ctx = None

    def _set_hunter_starting(self, v):
        self._hunter_starting = bool(v)

    def _drop_daemon_client(self):
        pass

    def _close_hunter_client(self):
        with self.lock:
            hc = self.hunter_client
            self.hunter_client = None
        if hc is not None:
            try:
                hc.close()
            except Exception:  # noqa: BLE001
                pass

    def _close_stale_hunter_client(self):
        cok_engine.Engine._close_stale_hunter_client(self)

    def _hunter_stop(self, refresh=True):
        return cok_engine.Engine._hunter_stop(self, refresh=refresh)

    def _poll_paused_reason(self):
        return cok_engine.Engine._poll_paused_reason(self)


# ---------------------------------------------------------------- RC-19
class TestStartingHunterConnectionIsProtected(unittest.TestCase):
    """启动中的猎人连接谁都不许动。"""

    def test_stale_closer_does_not_close_starting_connection(self):
        eng = _Engine()
        cl = _FakeClient()
        eng.hunter_client = cl
        eng.hunter = None                 # 还没起线程 ⇒ running=False
        eng._hunter_starting_active = True  # 但启动流程进行中

        eng._close_stale_hunter_client()

        self.assertFalse(cl.closed,
                         "启动中的猎人连接被关掉了 ⇒ 启动线程读库存必然 EBADF")
        self.assertIs(eng.hunter_client, cl,
                      "启动中的猎人连接被清空了 ⇒ 启动线程拿到 None")

    def test_stale_closer_still_closes_idle_connection(self):
        """不是启动中(真的没在跑)时, 残留连接**照旧**要关 —— 别把老行为改坏。"""
        eng = _Engine()
        cl = _FakeClient()
        eng.hunter_client = cl
        eng.hunter = None
        eng._hunter_starting_active = False

        eng._close_stale_hunter_client()

        self.assertTrue(cl.closed, "残留连接没被关(旧行为被改坏了)")
        self.assertIsNone(eng.hunter_client)

    def test_stop_during_startup_cancels_and_closes(self):
        """启动中点「停止打怪」: 要取消启动 + 关连接 + 给可读原因。"""
        eng = _Engine()
        cl = _FakeClient()
        eng.hunter_client = cl
        eng.hunter = None
        eng._hunter_starting_active = True

        res = eng._hunter_stop(refresh=False)

        self.assertTrue(res.get("ok"))
        self.assertTrue(cl.closed, "启动中的连接没被关 ⇒ 启动线程会一直挂着")
        self.assertTrue(eng._hunter_cancel_note,
                        "没记取消原因 ⇒ 启动线程会报看不懂的 EBADF")
        # ★ 启动流程还没退出 ⇒ 这个标志必须还是 True(别人不许动这条连接)
        self.assertTrue(eng._hunter_starting_active)

    def test_stop_without_hunter_still_ok(self):
        """老行为: 本来就没在跑 ⇒ 照旧返回「本来就没在跑」。"""
        eng = _Engine()
        eng.hunter = None
        eng._hunter_starting_active = False
        res = eng._hunter_stop(refresh=False)
        self.assertTrue(res.get("ok"))
        self.assertIn("本来就没在跑", res.get("note") or "")


# ---------------------------------------------------------------- RC-22
class TestPollPausedReason(unittest.TestCase):
    """"这个号为什么不动"必须说得出来。"""

    def test_normal_engine_has_no_reason(self):
        eng = _Engine()
        self.assertEqual(eng._poll_paused_reason(), "")

    def test_auto_poll_off_is_reported(self):
        """★ 线上真有一个号就是这样静默停摆 11 个半小时的。"""
        eng = _Engine()
        eng.settings = {"autoPoll": False}
        why = eng._poll_paused_reason()
        self.assertIn("后台轮询", why)
        self.assertIn("关闭", why)

    def test_manual_disconnect_is_reported(self):
        eng = _Engine()
        eng.disconnected = True
        self.assertIn("断开", eng._poll_paused_reason())

    def test_offline_hold_is_reported(self):
        eng = _Engine()
        eng.settings = {"offlineHold": True}
        self.assertIn("离线", eng._poll_paused_reason())

    def test_kick_backoff_is_reported(self):
        eng = _Engine()
        eng._kick_backoff_until = time.time() + 300
        self.assertIn("退避", eng._poll_paused_reason())

    def test_expired_backoff_is_not_reported(self):
        eng = _Engine()
        eng._kick_backoff_until = time.time() - 10
        self.assertEqual(eng._poll_paused_reason(), "")


# ---------------------------------------------------------------- RC-20
class _FakeSock(object):
    """假 socket: 永远返回同样的数据(模拟服务端只推了一个 init 帧)。"""

    def __init__(self, data):
        self.data = data
        self.pos = 0

    def recv(self, n):
        out = self.data[self.pos:self.pos + n]
        self.pos += len(out)
        if not out:
            # 一直给同样的字节, 模拟服务端不再回别的帧
            self.pos = 0
            out = self.data
        return out

    def settimeout(self, _t):
        pass

    def gettimeout(self):
        return 30.0

    def close(self):
        pass


class TestFallbackFrameNotReturnedAsResult(unittest.TestCase):
    """超时兜底不能把"别的命令的帧"当成本命令的结果。"""

    def _client(self, stream, timeout=0.2):
        c = cok_client.CokClient.__new__(cok_client.CokClient)
        c.sock = _FakeSock(stream)
        c.rbuf = b""
        c.cok_prefix = 123456
        c.seq = 0
        c.pushes = []
        c.on_response = None
        c.key = b"k"
        c.timeout = timeout
        c.req_count = 0
        c._pending_cok = None
        c.catalog = {}
        c.RESP_ALIASES = getattr(cok_client.CokClient, "RESP_ALIASES", {})
        return c

    def test_init_frame_not_returned_for_other_command(self):
        """服务端只推了 init 帧时, `world.user.march` 必须报超时, 不能拿 init 充数。

        旧行为: 超时后返回 init 帧 ⇒ 上层读到空的 army ⇒ 误报
        「没有有空闲兵的兵种(全在治疗中?)」—— 报错完全指错方向。
        """
        c = self._client(b"", timeout=0.2)

        def fake_recv_frame(deadline=None):
            # 造一个"init"推送帧: p.c=init, 参数里没有 army
            return (0xa0, {"p": {"p": {"c": "init", "params": {}}}}, "init")

        c._recv_frame = fake_recv_frame
        c._decode_response = lambda obj, cmd: {
            "__qqq__": 1, "__cmd__": "init", "__params__": {"x": 1}}
        c._resp_cmd = lambda obj: "init"
        c._resp_params = lambda obj: {}
        c._send_frame = lambda env: None

        raised = {}
        try:
            c._call_once("world.user.march")
        except Exception as e:  # noqa: BLE001
            raised["err"] = str(e)
        self.assertTrue(raised, "超时时应该报错, 而不是把 init 帧当结果返回")
        self.assertIn("world.user.march", raised["err"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
