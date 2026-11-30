#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2026-11-21 线上故障回归测试(宝塔服务器「功能全部异常」)。

**背景(2026-11-21 服务器实测)**:
用户在宝塔服务器上的网页控制台反馈四个功能同时异常:
  1. 切换账号后打怪不展示体力, 页面提示「读取失败」
  2. 点「开始打怪」失败
  3. 不显示保护罩剩余时间
  4. 拉取背包失败

**根因不是四个 bug, 是一个**: `_hunter_start_impl()` 在**拿到跨进程账号锁之后**、
在把锁登记到 `self._hunter_lock` **之前**, 夹着 5 条提前 return(体力不足 /
没有空闲兵 / 账号解析失败 / 游戏 App 还在线 …)。任意一条命中 ⇒
**锁拿到了, 既没登记也没归还**。

这把锁是 flock(按 fd 生效), 持有它的线程退出后 fd 不关 ⇒ flock 不释放 ⇒
**该账号被永久锁死**, 同进程内也抢不回来(同进程另开 fd 一样冲突), 只有
重启服务才能恢复。于是:

  * 网页轮询每轮都被跳过 ⇒ `last_ok_poll` 永远是 0
  * 体力读不到(页面「读取失败」)
  * 保护罩槽位/剩余时间全空(没有连接就读不到 `show.status.item`)
  * 拉背包被拒: 「账号正被任务占用(auto-hunt)」
  * 点「开始打怪」报: 「自动打怪正在运行(账号被占用)」—— 其实根本没人��跑

**这里锁住的规则**:
  1. 打怪启动的任何提前退出, 都必须把账号锁还回去。
  2. 猎人线程意外死掉时, 账号锁也要被回收(兜底)。
  3. 已经泄漏的锁必须能**自愈**(不用重启服务)。
  4. 切号**不许**给新号自动开打怪(打怪严格按账号隔离, 2026-11-23)。
  5. `_hunt_state()` 拿到有效体力时必须清掉上一轮遗留的 error(否则页面
     一直显示「读取失败」)。
  6. 协议层: `_cok_` 在 `__params__` 里(旧代码读顶层 ⇒ 主匹配从未生效);
     同一条 socket 上并发 call 必须串行(否则互相读走对方的响应帧)。

跑法:
    python3 -m pytest cok/tests/test_hunter_lock_leak.py -v
"""
import os
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for p in (os.path.join(ROOT, "core"), ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

import tempfile  # noqa: E402

# 测试用**独立**的账号锁文件, 别跟正在跑的控制台抢同一个账号
os.environ["COK_ACCOUNT_LOCK_FILE"] = os.path.join(
    tempfile.gettempdir(), "cok-test-lockleak-%d.lock" % os.getpid())

import cok_client  # noqa: E402
import cok_engine  # noqa: E402


# ---------------------------------------------------------------- 工具
def _lock_key(tmpdir, name):
    """把锁文件指到临时目录, 免得污染真实账号锁。"""
    path = os.path.join(tmpdir, "%s.lock" % name)
    return path


def _class_source(cls, anchor):
    """取某个类的源码(绕开本项目的"模块转发层")。

    ⚠️ 为什么不能直接 `inspect.getsource(cls)`: 本项目用共享模块转发层
    (cok_web_shared 是根, cok_engine / cok_web 是转发层), 转发层的
    `__getattribute__` 把 `module.__file__` 也**转发成根模块的** ⇒
    `inspect.getfile(cls)` 拿到错的文件 ⇒ `inspect.getsource(cls)` 直接
    `OSError: could not find class definition`(实测)。
    ⇒ 改用**函数**的 `__code__.co_filename`(编译期记下的真实路径)。
    """
    path = getattr(cls, anchor).__code__.co_filename
    with open(path, encoding="utf-8") as fh:
        lines = fh.readlines()
    out, on = [], False
    for ln in lines:
        if not on:
            if ln.startswith("class %s" % cls.__name__):
                on = True
                out.append(ln)
            continue
        if ln.strip() and not ln[0].isspace():
            break          # 下一个顶层语句 ⇒ 类结束
        out.append(ln)
    return "".join(out)


def _code_only(src):
    """去掉整行注释, 只留可执行代码(注释里常要写清'以前这里是什么')。"""
    return "\n".join(ln for ln in src.splitlines()
                     if not ln.strip().startswith("#"))


class LockLeakBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cok-lockleak-")
        self._old_lock_file = os.environ.get("COK_ACCOUNT_LOCK_FILE")
        os.environ["COK_ACCOUNT_LOCK_FILE"] = os.path.join(self.tmp, "acct.lock")

    def tearDown(self):
        if self._old_lock_file is None:
            os.environ.pop("COK_ACCOUNT_LOCK_FILE", None)
        else:
            os.environ["COK_ACCOUNT_LOCK_FILE"] = self._old_lock_file


# ---------------------------------------------------------------- 1
class TestHunterStartReleasesLock(LockLeakBase):
    """打怪启动的每条提前退出路径都必须归还账号锁。"""

    def _engine(self):
        """造一个只用到'锁'这一个动作的假引擎。"""
        eng = cok_engine.Engine.__new__(cok_engine.Engine)
        eng.lock = threading.RLock()
        eng.op_lock = threading.RLock()
        eng.hunter = None
        eng.hunter_client = None
        eng.hunter_thread = None
        eng._hunter_lock = None
        eng._gate_lock_ctx = None
        eng._hunter_thread_started = False
        eng.account_key = "test-lockleak"
        eng.owner = "u-test"
        eng.settings = {}
        eng.hunt = {}
        eng.daemon = None
        eng.claimed = set()
        return eng

    def test_early_return_releases_lock(self):
        """体力不足这条提前 return 之后, 账号锁必须已经还回去。"""
        eng = self._engine()
        key = eng._lock_key()

        # 先模拟"gate 拿到了锁"
        ctx = cok_client.account_lock(timeout=1.0, purpose="auto-hunt", key=key)
        ctx.__enter__()
        eng._gate_lock_ctx = ctx

        # 让内层实现走"体力不足"的提前 return 分支
        eng.hunt = {"stamina": 1}
        eng.settings = {"huntMinStamina": 50}
        eng._hunter_start_impl_inner = lambda body: {
            "ok": False, "error": "当前体力低于安全阈值"}

        res = eng._hunter_start_impl({})
        self.assertFalse(res.get("ok"))

        # ★ 关键断言: 锁必须已经释放 —— 换一个线程也能拿到
        got = {}

        def other_thread():
            try:
                with cok_client.account_lock(timeout=2.0, purpose="web-poll",
                                             key=key):
                    got["ok"] = True
            except Exception as e:  # noqa: BLE001
                got["ok"] = False
                got["err"] = str(e)

        t = threading.Thread(target=other_thread)
        t.start()
        t.join(6)
        self.assertTrue(got.get("ok"),
                        "账号锁没有归还! 别的线程拿不到锁: %s" % got.get("err"))

    def test_exception_path_releases_lock(self):
        """内层实现抛异常时, 锁也必须归还。"""
        eng = self._engine()
        key = eng._lock_key()
        ctx = cok_client.account_lock(timeout=1.0, purpose="auto-hunt", key=key)
        ctx.__enter__()
        eng._gate_lock_ctx = ctx

        def boom(body):
            raise RuntimeError("故意炸")
        eng._hunter_start_impl_inner = boom

        with self.assertRaises(RuntimeError):
            eng._hunter_start_impl({})

        got = {}

        def other_thread():
            try:
                with cok_client.account_lock(timeout=2.0, purpose="web-poll",
                                             key=key):
                    got["ok"] = True
            except Exception as e:  # noqa: BLE001
                got["ok"] = False
                got["err"] = str(e)

        t = threading.Thread(target=other_thread)
        t.start()
        t.join(6)
        self.assertTrue(got.get("ok"),
                        "异常路径没有归还账号锁: %s" % got.get("err"))


# ---------------------------------------------------------------- 2
class TestStaleLockSelfHeal(LockLeakBase):
    """已经泄漏的锁必须能自愈(不用重启服务)。"""

    def test_leaked_lock_is_reclaimed(self):
        key = "reclaim-me"
        # 模拟泄漏: 一个线程拿到锁后就"消失"(不退出的那种消失)
        holder_done = threading.Event()

        def holder():
            ctx = cok_client.account_lock(timeout=1.0, purpose="auto-hunt", key=key)
            ctx.__enter__()
            # 故意不 __exit__ —— 模拟"提前 return 忘了归还"
            holder_done.set()
            time.sleep(0.2)
            # 线程结束, 但 ctx 没退出 => 锁泄漏

        t = threading.Thread(target=holder, daemon=True)
        t.start()
        holder_done.wait(3)
        t.join(3)

        # 换个线程来拿 —— 应该能自愈拿到
        ok = {"v": False}

        def taker():
            try:
                with cok_client.account_lock(timeout=3.0, purpose="web-poll",
                                             key=key):
                    ok["v"] = True
            except Exception as e:  # noqa: BLE001
                ok["err"] = str(e)

        t2 = threading.Thread(target=taker)
        t2.start()
        t2.join(8)
        self.assertTrue(ok.get("v"),
                        "泄漏的锁没有被回收: %s" % ok.get("err"))


# ---------------------------------------------------------------- 3
class TestNoCrossAccountHuntCarry(LockLeakBase):
    """切号**不能**给新号开打怪(打怪严格按账号隔离, 2026-11-23)。

    旧实现: 切号时对**新号**发 `{"action":"hunt","op":"auto-start"}`,
    把旧号的打怪"平移"过去 ⇒ 用户在 A 号开了自动打怪, 切到 B 号后
    **B 号也自己开始打怪** ⇒ 用户报「没有按账号隔离」。
    """

    def test_manager_never_auto_starts_hunt(self):
        src = _code_only(_class_source(cok_engine.EngineManager, "set_view"))
        self.assertNotIn('"op": "auto-start"', src,
                         "管理器层不许给账号自动开打怪(会串号)")
        self.assertNotIn("'op': 'auto-start'", src)
        self.assertNotIn("_carry_jobs", src,
                         "旧的'切号平移打怪'逻辑必须删掉")

    def test_carry_jobs_method_is_gone(self):
        self.assertFalse(hasattr(cok_engine.EngineManager, "_carry_jobs"),
                         "_carry_jobs 已删除: 切号不再平移打怪")


# ---------------------------------------------------------------- 4
class TestHuntStateClearsStaleError(LockLeakBase):
    """_hunt_state 拿到有效体力时必须清掉上一轮遗留的 error。"""

    def _engine(self):
        eng = cok_engine.Engine.__new__(cok_engine.Engine)
        eng.lock = threading.RLock()
        eng.hunt = {"error": "'NoneType' object has no attribute 'call'"}
        eng.daemon = type("D", (), {"client": None})()
        eng._hunter_active = lambda: True
        eng._hunter_state = lambda: {"running": True, "stamina": 137,
                                      "stamina_max": 1000}
        return eng

    def test_stale_error_removed(self):
        eng = self._engine()
        st = eng._hunt_state()
        self.assertNotIn("error", st,
                         "上一轮遗留的 error 没清掉 ⇒ 页面一直显示「读取失败」")
        self.assertEqual(st.get("stamina"), 137)

    def test_no_client_is_not_read_failure(self):
        """没有连接时不能报'读取失败' —— 那会误导用户。"""
        eng = self._engine()
        eng.hunt = {}
        eng._hunter_active = lambda: False
        st = eng._hunt_state()
        self.assertNotIn("error", st)
        self.assertIs(st.get("connected"), False)

    def test_snapshot_ebadf_is_not_read_failure(self):
        """2026-11-22 终验补漏: 轮询中途 socket 被关(EBADF),
        snapshot() 抛异常时**不能**把裸 error 甩给前端 ——
        那会让页面显示「读取失败」, 直到下一轮才覆盖。
        (线上 44056610002223 两轮稳定复现。)"""
        eng = self._engine()
        eng.hunt = {"stamina": 149, "stamina_max": 1000}
        eng._hunter_active = lambda: False

        class _Boom(object):
            def __bool__(self):
                return True
            __nonzero__ = __bool__

        eng.daemon = type("D", (), {"client": _Boom()})()
        import cok_hunt
        orig = cok_hunt.snapshot
        cok_hunt.snapshot = lambda c: (_ for _ in ()).throw(
            OSError(9, "Bad file descriptor"))
        try:
            st = eng._hunt_state()
        finally:
            cok_hunt.snapshot = orig
        self.assertNotIn("error", st,
                         "socket 瞬断(EBADF)被当成了'读取失败' ⇒ 页面误报")
        # 上一轮已知体力要保留, 别丢
        self.assertEqual(st.get("stamina"), 149)


# ---------------------------------------------------------------- 5
class TestCokMarkerMatching(unittest.TestCase):
    """`_cok_` 在 __params__ 里 —— 主匹配路径以前是死代码。"""

    def test_marker_read_from_params(self):
        import inspect
        src = inspect.getsource(cok_client.CokClient._call_once)
        self.assertIn('params.get("_cok_")', src,
                      "必须从 __params__ 里取 _cok_")


# ---------------------------------------------------------------- 6
class TestClientIoLock(unittest.TestCase):
    """同一条 socket 上并发 call 必须串行(否则互相读走响应帧)。"""

    def test_client_has_io_lock(self):
        c = cok_client.CokClient.__new__(cok_client.CokClient)
        # __init__ 走不到(要网络), 直接检查类里有这个属性
        self.assertTrue(hasattr(cok_client.CokClient, "call"))
        import inspect
        src = inspect.getsource(cok_client.CokClient.call)
        self.assertIn("_io_lock", src,
                      "call() 必须持 _io_lock —— 同 socket 并发会串帧")


# ---------------------------------------------------------------- 7
class TestAutoSquadSpecOrder(LockLeakBase):
    """RC-9: 读兵种库存必须在**连接建好之后**, 否则「开始打怪」必然失败。

    2026-11-21 线上实测: `_auto_squad_spec()` 原来跑在建连**之前**, 那时
    `self.daemon.client` 常常是 None(刚重启/刚切号/轮询还没跑起来/账号被
    按住离线) ⇒ `read_march(None)` 抛异常被吞成 `army=[]` ⇒ 报
    「没有有空闲兵的兵种(全在治疗中?), 或库存不足」⇒ **点开始打怪 100% 失败**,
    而且报错完全指错方向(用户以为兵都在治疗中)。
    """

    def _engine(self, client=None):
        eng = cok_engine.Engine.__new__(cok_engine.Engine)
        eng.lock = threading.RLock()
        eng.hunt = {}
        eng.settings = {}
        eng.daemon = type("D", (), {"client": client})()
        return eng

    def test_no_connection_reports_real_reason(self):
        """没连上游戏服时, 报错必须是"没连上", 不能说"没有空闲兵"。"""
        eng = self._engine(client=None)
        plan = eng._auto_squad_spec(50, 4, 1)
        self.assertEqual(plan.get("spec"), [])
        why = str(plan.get("why") or "")
        self.assertIn("还没连上游戏服", why,
                      "没连上时必须说明真实原因, 不能甩锅给兵种")
        self.assertNotIn("空闲兵", why)

    def test_uses_the_given_client(self):
        """必须用传进来的连接读库存(猎人连接), 而不是 self.daemon.client。"""
        eng = self._engine(client=None)
        called = []
        orig = cok_engine.cok_hunt.read_march

        def fake(cli, **kw):
            called.append(cli)
            return {"army": []}
        cok_engine.cok_hunt.read_march = fake
        try:
            plan = eng._auto_squad_spec(50, 4, 1, client="HUNTER_CLIENT")
        finally:
            cok_engine.cok_hunt.read_march = orig
        self.assertEqual(called, ["HUNTER_CLIENT"],
                         "编成计算必须用猎人那条连接读库存")
        self.assertNotIn("why", plan)

    def test_plan_computed_after_connection(self):
        """源码顺序: 建连在前, 算编成在后。"""
        import inspect
        src = inspect.getsource(cok_engine.Engine._hunter_start_impl_inner)
        i_cl = src.index("cl = self._hunter_open_client()")
        i_plan = src.index(
            "plan = self._auto_squad_spec(num, squads, mix, client=cl)")
        self.assertLess(i_cl, i_plan,
                        "算编成必须排在建连之后 —— 否则必然读到空库存")


# ---------------------------------------------------------------- 8
class TestHuntViewNoFakeStamina(LockLeakBase):
    """RC-10: 没有数据时不能给前端一个假的 "0 / 100"。"""

    def _engine(self, hold=False):
        eng = cok_engine.Engine.__new__(cok_engine.Engine)
        eng.lock = threading.RLock()
        eng.hunt = {}
        eng.settings = {"offlineHold": True} if hold else {}
        return eng

    def test_empty_hunt_is_structured(self):
        eng = self._engine()
        v = eng._hunt_view()
        self.assertIs(v.get("connected"), False)
        self.assertIsNone(v.get("stamina"))
        self.assertEqual(v.get("note"), "未连接游戏服")

    def test_offline_hold_says_disconnected(self):
        """账号被用户按住离线时, 要说"已断开(手动)", 别让用户以为是故障。"""
        eng = self._engine(hold=True)
        v = eng._hunt_view()
        self.assertIn("已断开", str(v.get("note") or ""))

    def test_existing_hunt_passthrough(self):
        eng = self._engine()
        eng.hunt = {"stamina": 88, "stamina_max": 100}
        v = eng._hunt_view()
        self.assertEqual(v.get("stamina"), 88)


# ---------------------------------------------------------------- 9
class TestHunterShapeTolerant(LockLeakBase):
    """RC-11: `self.hunter` 有三种形态, 都必须能安全处理。

    1. `None`            —— 没开过
    2. `AutoHunter` 对象 —— 正在跑(有 `.state` / `.stop()`)
    3. **`dict`**        —— 启动失败时 `_hunter_start_bg` 写进去的状态字典

    旧代码到处写 `self.hunter.state.get("running")` / `hunter.stop(...)`,
    碰到第 3 种形态就 AttributeError:
      * `/api/action` 整个 500 ⇒ **「停止打怪」按钮完全失灵**
      * 切号/删号/扫描/断开全被 except 吞掉 ⇒ 状态错乱
    """

    def _engine(self, hunter):
        eng = cok_engine.Engine.__new__(cok_engine.Engine)
        eng.lock = threading.RLock()
        eng.hunter = hunter
        eng.hunter_client = None
        eng.hunter_thread = None
        eng._hunter_lock = None
        eng._gate_lock_ctx = None
        eng._hunter_starting = False
        eng.account_key = "test-shape"
        eng.owner = "u-test"
        eng.settings = {}
        eng.hunt = {}
        eng.daemon = None
        return eng

    def test_stop_with_dict_hunter_does_not_raise(self):
        """dict 形态的 hunter: 停止必须正常返回, 不能 500。"""
        eng = self._engine({"running": False, "note": "启动失败",
                             "error": "启动打怪失败: xxx"})
        res = eng._hunter_stop(refresh=False)
        self.assertTrue(res.get("ok"))
        self.assertIsNone(eng.hunter, "dict 形态的 hunter 要被清掉")

    def test_active_is_false_for_dict_hunter(self):
        eng = self._engine({"running": False, "note": "启动失败"})
        self.assertFalse(eng._hunter_active())

    def test_state_reads_dict_hunter(self):
        eng = self._engine({"running": False, "note": "启动失败"})
        st = eng._hunter_state()
        self.assertFalse(st.get("running"))
        self.assertEqual(st.get("note"), "启动失败")

    def test_no_bare_state_access_left(self):
        """源码里不该再有裸的 `hunter.state.get(...)`(dict 形态会炸)。"""
        import io as _io
        path = getattr(cok_engine, "__file__", None)
        self.assertTrue(path, "拿不到 cok_engine 的源文件路径")
        src = _io.open(path, encoding="utf-8").read()
        bad = [ln.strip() for ln in src.split("\n")
               if 'hunter.state.get("running")' in ln
               and 'prev_hunter' not in ln
               and not ln.strip().startswith('#')]
        self.assertEqual(bad, [],
                         "还有裸的 hunter.state.get 访问: %s" % bad)


# ---------------------------------------------------------------- 10
class TestZlibHeadSkippedOnce(unittest.TestCase):
    """RC-13: zlib 头只能跳一次。

    旧代码在"无 length"分支已经 `data = data[2:]` 跳过一次, 后面
    `payload = data[2:]` 又跳一次 ⇒ 每次走心跳分支(zlib 头跨帧)就丢掉
    deflate 流的**头 2 个字节** ⇒ 解压失败 ⇒ 滑窗 1 字节重对齐把十万字节的
    载荷整个丢掉(线上 rbuf=111416 连环 "unknown type 0x.. at 0")⇒ 连接报废。
    """

    def test_no_length_branch_keeps_deflate_intact(self):
        import zlib
        raw = b"cok-bag-payload" * 64
        comp = zlib.compress(raw)        # 78 9c + deflate + adler32
        c = cok_client.CokClient.__new__(cok_client.CokClient)
        c.rbuf = comp                     # 服务端一次性把整条流推过来
        c.sock = None
        got = {}
        orig = cok_client.read_value

        def fake_read_value(reader):
            got["payload"] = reader.b
            return {"ok": True}
        cok_client.read_value = fake_read_value
        try:
            obj, ok = c._read_zlib_payload()
        finally:
            cok_client.read_value = orig
        self.assertTrue(ok, "整条 zlib 流必须在 rbuf 里就能解开")
        self.assertEqual(got.get("payload"), raw,
                         "解压结果不对 ⇒ deflate 流的字节被弄丢了")


# ---------------------------------------------------------------- 11
class TestBagRefreshReconnects(LockLeakBase):
    """RC-14: 拉背包前必须重建连接。

    服务端只在**登录后**主动下发一次 init(整包数据); 在已经跑了很久的
    老连接上显式发 login.init, 服务端根本不理 ⇒ 白等满超时才失败
    (线上 122 秒后 "拉背包失败: 命令 login.init 无响应")。
    """

    def test_bag_refresh_drops_old_connection_first(self):
        import inspect
        src = inspect.getsource(cok_engine.Engine.action)
        i_drop = src.index("self._drop_daemon_client()")
        i_pull = src.index("self._refresh_bag_snapshot()")
        self.assertLess(i_drop, i_pull,
                        "拉背包前必须先丢掉老连接(否则 login.init 不会被回应)")


if __name__ == "__main__":
    unittest.main(verbosity=2)
