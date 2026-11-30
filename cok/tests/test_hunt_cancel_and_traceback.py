#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2026-11-22 线上回归测试(用户主动取消 / 陈旧 traceback 不清)。

**RC-25 「用户自己点的停止」被记成「启动打怪失败」**
    打怪启动流程进行中点「停止打怪」⇒ 启动线程返回
    `{"ok": False, "error": "打怪已被停止(启动还没完成)"}`。
    旧代码把**任何** `ok=False` 都当成失败 ⇒
    `last_error = "启动打怪失败: ..."` + `hunt["error"]` 写进页面 ⇒
    用户明明是自己点的停止, 页面却永久挂一条红色报错。
    线上终验 `switch/切后体力可读` 直接判 FAIL(2026-11-22 09:20)。

**RC-26 一条断线异常被重复吐 150 次, 日志膨胀 3 倍**
    `AutoHunter.state` 里存了上一次异常的 `traceback`, 而 `state` 每秒都被
    `self._emit("tick", dict(self.state))` **整份**打进日志 ⇒ 断线异常被
    重复吐 N 次。线上实测(2026-11-22 09:16~09:23):
    真实异常 **1** 次, journal 里 traceback 出现 **149** 次,
    占日志体积 **68%**(2.05MB / 3.0MB) ⇒ 健康度指标彻底失真。

跑法:
    python3 -m pytest cok/tests/test_hunt_cancel_and_traceback.py -v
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
    tempfile.gettempdir(), "cok-test-cancel-%d.lock" % os.getpid())

import cok_client  # noqa: E402,F401
import cok_engine  # noqa: E402
import cok_hunt  # noqa: E402


class _FakeClient(object):
    """假猎人连接: 只记录自己有没有被关掉。"""

    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class _Engine(object):
    """只用到下面这些字段的假引擎(用真引擎的实现)。"""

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
        self.account_key = "test-cancel"
        self.owner = "u-test"
        self.settings = {}
        self.hunt = {}
        self.daemon = None
        self.disconnected = False
        self.last_error = ""
        self._hunter_stage = ""

    # ---- 用真引擎的实现(只覆盖必要的副作用) ----
    def _release_hunter_lock(self):
        self._hunter_lock = None
        self._gate_lock_ctx = None

    def _set_hunter_starting(self, v):
        self._hunter_starting = bool(v)

    def _set_hunter_stage(self, s):
        self._hunter_stage = s or ""

    def _close_hunter_client(self):
        with self.lock:
            hc = self.hunter_client
            self.hunter_client = None
        if hc is not None:
            try:
                hc.close()
            except Exception:  # noqa: BLE001
                pass

    def _hunter_stop(self, refresh=True):
        return cok_engine.Engine._hunter_stop(self, refresh=refresh)

    def _hunter_start_bg(self, body):
        return cok_engine.Engine._hunter_start_bg(self, body)


# ---------------------------------------------------------------- RC-25
class TestUserCancelIsNotAFailure(unittest.TestCase):
    """用户主动取消 ⇒ 不写「启动打怪失败」。"""

    def _run_bg(self, res, last_error="启动打怪失败: 上一轮的旧报错"):
        eng = _Engine()
        eng.hunt = {"stamina": 100, "error": "上一轮的旧报错"}
        # ⚠️ 真实 Engine 的 `last_error` 初值是 **None**(不是 "")。
        #    只测字符串初值会漏掉 `None.startswith` → AttributeError。
        eng.last_error = last_error

        def _impl(body):
            return res
        eng._hunter_start_impl = _impl
        eng._hunter_start_bg({"action": "hunt", "op": "auto-start"})
        return eng

    def test_cancelled_does_not_write_last_error(self):
        eng = self._run_bg({"ok": False,
                            "error": "打怪已被停止(启动还没完成)",
                            "cancelled": True})
        self.assertNotIn("启动打怪失败", eng.last_error or "",
                         "用户主动取消被记成了「启动打怪失败」")
        self.assertEqual(eng.last_error, "",
                         "取消后残留的上一轮报错也没清掉")

    def test_cancelled_clears_hunt_error(self):
        eng = self._run_bg({"ok": False,
                            "error": "打怪已被停止(启动还没完成)",
                            "cancelled": True})
        self.assertFalse((eng.hunt or {}).get("error"),
                         "hunt.error 没清 ⇒ 页面继续挂着红色报错")

    def test_cancelled_leaves_neutral_note(self):
        eng = self._run_bg({"ok": False,
                            "error": "打怪已被停止(启动还没完成)",
                            "cancelled": True})
        h = eng.hunter or {}
        self.assertFalse(h.get("running"))
        self.assertIn("停止", str(h.get("note") or ""))

    def test_cancelled_with_none_last_error_does_not_crash(self):
        """★ 回归: `last_error` 初值是 None ⇒ `None.startswith` 会 AttributeError。

        线上实测(2026-11-22 09:35:40 / 09:42:34): 取消路径抛了两次
        AttributeError ⇒ 取消后的清理逻辑没执行 ⇒ 猎人状态没更新。
        """
        eng = self._run_bg({"ok": False,
                            "error": "打怪已被停止(启动还没完成)",
                            "cancelled": True}, last_error=None)
        self.assertIn(eng.last_error or "", "")
        self.assertFalse((eng.hunt or {}).get("error"),
                         "取消后残留的 error 没清掉")

    def test_cancelled_with_none_last_error_sets_neutral_note(self):
        eng = self._run_bg({"ok": False,
                            "error": "打怪已被停止(启动还没完成)",
                            "cancelled": True}, last_error=None)
        h = eng.hunter or {}
        self.assertFalse(h.get("running"))
        self.assertIn("停止", str(h.get("note") or ""))

    def test_real_failure_still_reports_error(self):
        """★ 老行为不许被改坏: 真的失败(没兵可出征)仍然要报错。"""
        eng = self._run_bg({"ok": False,
                            "error": "没有有空闲兵的兵种(全在治疗中?), 或库存不足"})
        self.assertIn("启动打怪失败", eng.last_error or "")
        self.assertIn("没有有空闲兵的兵种", eng.last_error or "")
        self.assertTrue((eng.hunt or {}).get("error"))

    def test_stop_during_startup_clears_stale_hunt_error(self):
        """启动中点停止 ⇒ 顺手清掉**上一轮**残留的失败原因。"""
        eng = _Engine()
        eng.hunt = {"stamina": 100, "error": "启动打怪失败: 没有有空闲兵的兵种"}
        eng.hunter = None
        eng._hunter_starting_active = True
        eng.hunter_client = None
        res = eng._hunter_stop(refresh=False)
        self.assertTrue(res.get("ok"))
        self.assertFalse((eng.hunt or {}).get("error"),
                         "停止后还挂着上一轮的失败原因 ⇒ 用户看着像坏了")


# ---------------------------------------------------------------- RC-26
class TestStaleTracebackIsCleared(unittest.TestCase):
    """断线自愈后, 陈旧的 traceback 不能继续每秒钟吐一遍。"""

    def _hunter(self):
        h = object.__new__(cok_hunt.AutoHunter)
        h.state = {"running": True, "note": "打怪中",
                   "traceback": "Traceback (most recent call last):\n  ...old...",
                   "error_kind": "CokError"}
        h.client = object()
        h._reconnects = 0
        h.max_reconnects = 3
        h._fatal_streak = 2
        h.events = []
        h.on_event = lambda kind, payload: h.events.append(kind)
        h.on_reconnect = lambda old: object()
        return h

    def test_reconnect_success_clears_traceback(self):
        h = self._hunter()
        old_sleep = time.sleep
        time.sleep = lambda s: None
        try:
            h._try_reconnect()
        finally:
            time.sleep = old_sleep
        self.assertNotIn("traceback", h.state,
                         "重连成功了还留着旧 traceback ⇒ 每秒 tick 重复吐一遍")
        self.assertNotIn("error_kind", h.state)

    def test_reconnect_failure_keeps_traceback(self):
        """★ 真的救不回来 ⇒ 错误现场必须留着(那是真故障)。"""
        h = self._hunter()
        h.on_reconnect = lambda old: None
        old_sleep = time.sleep
        time.sleep = lambda s: None
        try:
            got = h._try_reconnect()
        finally:
            time.sleep = old_sleep
        self.assertIsNone(got)
        self.assertIn("traceback", h.state,
                      "重连失败却把错误现场清了 ⇒ 真出问题时没法定位")

    def test_tick_payload_has_no_traceback_after_reconnect(self):
        """★ 复现线上现场: 重连之后 tick 的 payload 里不该再有 traceback。"""
        h = self._hunter()
        old_sleep = time.sleep
        time.sleep = lambda s: None
        try:
            h._try_reconnect()
        finally:
            time.sleep = old_sleep
        payload = dict(h.state)          # 引擎里就是 `self._emit("tick", dict(self.state))`
        self.assertNotIn("traceback", payload)
        self.assertEqual(len(h.events), 2)   # reconnect + reconnected


# ---------------------------------------------------------------- RC-19 收尾
class TestCancelDuringStockRead(unittest.TestCase):
    """★ RC-19 残余缺口: **读兵种库存途中**用户点停止 ⇒ EBADF 甩到页面。

    线上实录(2026-11-22 09:58:50):
      「[hunt] 启动流程结束 ok=False res={'ok': False,
        'error': '读兵种库存失败: 连接已被关闭([Errno 9] Bad file descriptor)
        —— 多半是同时点了「停止打怪」或「断开连接」'}」
    ⇒ 用户主动取消, 却看到一条 `[Errno 9]` 报错 ⇒ 必须走「取消」路径。
    """

    def _engine(self):
        eng = _Engine()
        eng.daemon = None
        eng._hunter_cancel_note = ""
        return eng

    def test_read_failure_with_cancel_note_is_cancelled(self):
        eng = self._engine()
        eng._hunter_cancel_note = "打怪已被停止(启动还没完成)"

        def _boom(cli, **kw):
            raise OSError(9, "Bad file descriptor")
        import cok_hunt as _h
        old = _h.read_march
        _h.read_march = _boom
        try:
            plan = cok_engine.Engine._auto_squad_spec(eng, 50, 4, 1,
                                                      client=object())
        finally:
            _h.read_march = old
        self.assertTrue(plan.get("cancelled"),
                        "读库存途中被取消 ⇒ 没标 cancelled ⇒ EBADF 会甩到页面")
        self.assertIn("打怪已被停止", str(plan.get("why") or ""))

    def test_read_failure_without_cancel_still_reports_socket_gone(self):
        """★ 没人在取消时, 连接被关**仍然要报错**(那是真故障)。"""
        eng = self._engine()
        eng._hunter_cancel_note = ""

        def _boom(cli, **kw):
            raise OSError(9, "Bad file descriptor")
        import cok_hunt as _h
        old = _h.read_march
        _h.read_march = _boom
        try:
            plan = cok_engine.Engine._auto_squad_spec(eng, 50, 4, 1,
                                                      client=object())
        finally:
            _h.read_march = old
        self.assertFalse(plan.get("cancelled"))
        self.assertIn("Bad file descriptor", str(plan.get("why") or ""))


class TestCancelWithStaleDictHunter(unittest.TestCase):
    """★ RC-19 收尾·第二轮: `self.hunter` 是**上一轮失败留下的 dict** 时,
    点「停止」必须**照样取消启动**。

    线上实录(2026-11-22 10:15:01/10:15:08/10:15:15 连续三次):
      「[hunt] 启动流程结束 ok=False res={'ok': False,
        'error': "读兵种库存失败: 'NoneType' object has no attribute 'sendall'"}」
    原因: `_hunter_stop` 看到 hunter 是 dict ⇒ 走 dict 分支 ⇒
      * 不设 `_hunter_cancel_note`(启动线程不知道被取消)
      * **释放了启动流程正在用的账号锁** ⇒ 别的连接抢到锁
        ⇒ 服务端踢掉猎人那条 ⇒ 读库存时 socket 已死 ⇒ sendall/EBADF
    """

    def _engine(self):
        eng = _Engine()
        eng.hunter = {"running": False, "note": "启动失败"}   # 上一轮的 dict 残留
        eng.hunter_client = None
        eng._hunter_starting_active = True
        eng._hunter_cancel_note = ""
        eng.hunt = {"stamina": 100}
        eng.last_error = None
        return eng

    def test_stop_cancels_even_with_stale_dict(self):
        eng = self._engine()
        res = eng._hunter_stop(refresh=False)
        self.assertTrue(res.get("ok"))
        self.assertIn("启动还没完成", str(res.get("note") or ""),
                      "启动中却没走取消分支 ⇒ 启动线程会继续跑, 连接被别人抢走")
        self.assertTrue(eng._hunter_cancel_note,
                        "没记取消原因 ⇒ 启动线程不会干净退出")
        self.assertIsNone(eng.hunter,
                          "上一轮的 dict 残留没清掉 ⇒ 下一轮又会误判")

    def test_stop_cancels_with_fake_client_closing_it(self):
        eng = self._engine()
        cl = _FakeClient()
        eng.hunter_client = cl
        eng._hunter_stop(refresh=False)
        self.assertTrue(cl.closed, "启动中的连接没被关 ⇒ 会跟别的连接互踢")

    def test_running_hunter_is_not_treated_as_starting(self):
        """★ 已经在跑的猎人 ⇒ 走正常停止路径, 不能被当成"启动中"取消。"""
        eng = _Engine()
        eng.hunter = None
        eng._hunter_starting_active = False
        eng.hunter_client = None
        res = eng._hunter_stop(refresh=False)
        self.assertIn("本来就没在跑", res.get("note") or "")


class TestSocketGoneRecognisesSendallOnNone(unittest.TestCase):
    """连接 close() 后 `sock=None` ⇒ `'NoneType' object has no attribute 'sendall'`。"""

    def test_sendall_on_none_is_socket_gone(self):
        e = AttributeError("'NoneType' object has no attribute 'sendall'")
        self.assertTrue(cok_hunt._is_socket_gone_error(e))

    def test_other_attribute_error_is_not_socket_gone(self):
        e = AttributeError("'int' object has no attribute 'foo'")
        self.assertFalse(cok_hunt._is_socket_gone_error(e))


if __name__ == "__main__":
    unittest.main()
