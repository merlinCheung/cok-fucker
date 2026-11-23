# -*- coding: utf-8 -*-
"""离线验证: 打怪启动态秒回 + 启动态阶段推进 (不连游戏服)。"""
import sys, threading, time
sys.path.insert(0, "/Users/a1234/workspace/me/cok")

from cok.core import cok_client
from cok.core.cok_engine import Engine


class DummyDriver:
    def poll_once(self): return []
    def pause_watching(self): pass
    def resume_watching(self): pass
    def has_work(self): return False


def make_engine(gate_ok=True, gate_note=""):
    eng = Engine.__new__(Engine)
    import threading as _t
    eng.lock = _t.RLock()
    eng.op_lock = _t.Lock()
    eng.sessions = {}
    eng.callbacks = set()
    eng.session_gen = 0
    eng.account = type("A", (), {"uid": "1", "config": {}})()
    eng.mode = None
    eng.daemon_clients = {}
    eng.resource_info = None
    eng.hunt = {}
    eng.last_error = None
    eng.hunter = {}
    eng.hunter_client = None
    eng.hunter_task = None
    eng.hunter_poll_task = None
    eng.hunter_state = None
    eng._hunter_lock = None
    eng._hunter_lock_note = None
    eng._hunter_retry_pending = False
    eng._hunter_fail_streak = 0
    eng._hunter_dropped_final = False
    eng._hunter_starting = False
    eng._hunter_stage = None
    eng._hunter_recent_events = []
    eng._hunt_tips = None
    eng._hunt_stamina_training = False
    eng._hunt_bless_gold_limit = None
    eng._stage = None
    eng.stage_sessions = {}
    eng.disconnected = False
    eng.offlineHold = False
    eng.settings = {}
    eng.account_settings = {}
    eng.next_stage_at = None
    eng.recover_task = None
    eng.sync_task = None
    eng.resource_sync_stamp = 0
    eng.seen_all = None
    eng._watched_switches = {}
    eng._last_meditate_reminder = None
    eng.force_poll = False
    eng.startedAt = None
    eng.pid = None
    eng._queue = None
    eng._hunt_kills_seen = 0
    eng.drivers = {"default": DummyDriver()}
    eng._autoHealState = {}
    eng._autoEquip = None
    return eng


def fail(msg):
    print("FAIL: " + msg)
    sys.exit(1)


def main():
    # gate 失败: 启动态必须收掉, 不能卡"启动中"
    eng = make_engine()
    eng._hunter_start_impl_gate = lambda: (False, "账号正忙")
    t0 = time.time()
    r = eng._hunter_start({})
    print("gate 失败 -> 返回 %r, 启动态=%s" % (r, eng._hunter_starting))
    if eng._hunter_starting:
        fail("gate 失败时启动态没收")

    # gate 成功: _hunter_start 必须秒回(启动态已亮)
    eng2 = make_engine()
    eng2._hunter_start_impl_gate = lambda: (True, "k")
    eng2._pause_reconnect = lambda: None
    eng2._set_hunter_starting = lambda v: setattr(eng2, "_hunter_starting", v)
    eng2._hunter_start_impl = lambda body: (time.sleep(0.8), {"ok": False, "error": "占位"})[1]
    t0 = time.time()
    r = eng2._hunter_start({})
    dt = time.time() - t0
    print("_hunter_start 返回耗时 %.3fs, 启动态=%s" % (dt, eng2._hunter_starting))
    if dt > 0.5:
        fail("启动态没先亮 / 没走后台")
    if not eng2._hunter_starting:
        fail("启动态应为 True")
    time.sleep(1.2)
    print("后台结束后启动态=%s" % eng2._hunter_starting)

    # 同步: action 里 hunt 是否在 op_lock 之前处理
    import inspect
    from cok.core import cok_engine
    src = inspect.getsource(cok_engine.Engine.action)
    i_hunt = src.find('act == "hunt"')
    i_lock = src.find("with self.op_lock")
    if i_hunt < 0:
        fail("action 里没有 hunt 提前处理")
    if i_lock >= 0 and i_hunt > i_lock:
        fail("hunt 仍在 op_lock 之后")
    print("OK: hunt/auto-start 在 op_lock 之前处理 (hunt@%d, lock@%d)" % (i_hunt, i_lock))
    print("全部通过")


main()