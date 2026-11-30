#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**自动打怪严格按账号隔离** 回归测试(2026-11-23, 全离线)。

**用户报的 bug**: 「一个账号开启自动打怪后, 其他账号也开启了,
没有按账号隔离」。

**根因**: `EngineManager._carry_jobs()` —— 切号(切到别的账号看)时,
管理器会**对新号发** `{"action": "hunt", "op": "auto-start"}`,
把旧号的打怪"平移"到新号。

⇒ 用户在 A 号点了「开始打怪」, 切到 B 号看一眼 → **B 号自己也开始打怪**,
而且用的是 B 号的默认编成(不是 A 号那套设置)。两个号同时在打,
体力和兵一起烧 —— 这就是"没按账号隔离"。

**修法**: 切号只换 view 指针。
  * 旧号(A)正在打怪 ⇒ 它被留在**后台并行集**里, 继续在**它自己**的账号上打
    (`_switch_view_locked` 已经在做这件事, 本测试一并锁住, 防止修串号时
     把"旧号继续打"也修没了);
  * 新号(B)**绝不会被自动开启打怪** —— 要打怪由用户自己点「开始打怪」。

这里锁住的不变量:
  1. 切号不给新号发 hunt/auto-start;
  2. 切号时旧号仍在打怪 ⇒ 旧号进后台并行集, 引擎不被停;
  3. 在 B 号自己开打怪 ⇒ 只有 B 号的引擎收到动作, A 号不受影响;
  4. 切回 A 号(A 本来就在打)⇒ 不会重复开;
  5. 管理器层源码里不许再出现给账号自动开打怪的调用(防复发)。

跑法:
    python3 cok/tests/test_hunt_account_isolation.py
"""
import argparse
import inspect
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for p in (os.path.join(ROOT, "core"), ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

_TMP = tempfile.mkdtemp(prefix="cok-hunt-isolation-")
os.environ["COK_ACCOUNTS_DIR"] = os.path.join(_TMP, "accounts")
os.environ["COK_DATA_ROOT"] = os.path.join(_TMP, "data")
os.environ.pop("COK_ACCOUNT_LOCK_FILE", None)

import cok_accounts as accounts  # noqa: E402
import cok_engine  # noqa: E402
import cok_web  # noqa: E402

UID_A = "880011001111"        # 用户先开打怪的号
UID_B = "880022002222"        # 用户切过去看的另一个号
UID_C = "880033003333"        # 第三个号(用来看多号并存)

FULL = {"pfId": "x", "platformToken": "x", "deviceId": "x", "uuid": "x",
        "buildCode": "x", "signCode": "x"}


class FakeEngine(object):
    """假引擎: 记录收到的每个 action, 不连网不开线程。

    ⚠️ `hunter` 用 **dict 形态**({"running": True}) —— 真实引擎里
    `self.hunter` 有三种形态(None / AutoHunter 对象 / 状态字典),
    管理器判断"这个号在不在打"时必须都认(见 `_eng_hunting`)。
    这里用 dict 形态, 顺便逼代码走对分支。
    """

    def __init__(self, args, pinned_key=None):
        self.pinned_key = pinned_key
        self.key = pinned_key or ""
        self.started = False
        self.stopped = False
        self.hunter = None
        self.actions = []          # 收到的 action(按顺序)

    # -- 生命周期 --
    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    # -- 打怪态 --
    def _hunter_active(self):
        h = self.hunter
        if isinstance(h, dict):
            return bool(h.get("running"))
        st = getattr(h, "state", None)
        return bool(st and st.get("running"))

    def _overview_summary(self):
        return {"hunting": self._hunter_active()}

    # -- 动作 --
    def action(self, body):
        body = dict(body or {})
        self.actions.append(body)
        if body.get("action") == "hunt" and body.get("op") == "auto-start":
            self.hunter = {"running": True}
            return {"ok": True, "starting": True}
        if body.get("action") == "hunt" and body.get("op") == "auto-stop":
            self.hunter = None
            return {"ok": True, "note": "已停止"}
        return {"ok": True}

    # -- 切号时管理��会碰到的两个方法 --
    def sync_in_background(self):
        pass

    def _alliance_tick(self, force=False):
        pass


class FakeArgs(object):
    pass


def _class_source(cls, anchor):
    """取某个类的源码(绕开本项目的"模块转发层")。

    ⚠️ 为什么不能直接 `inspect.getsource(cls)`: 本项目用共享模块转发层
    (cok_web_shared 是根, cok_engine / cok_web 是转发层), 转发层的
    `__getattribute__` 会把 `module.__file__` 也**转发成根模块的** ⇒
    `inspect.getfile(cls)` 拿到的是错的文件 ⇒ `inspect.getsource(cls)`
    直接 `OSError: could not find class definition`(实测)。
    ⇒ 改用**函数**的 `__code__.co_filename`(编译期记下的真实路径),
    再从真文件里切出这个类的代码块。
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
    """去掉整行注释, 只留可执行代码。

    为什么: 源码里经常要**写清楚**"以前这里发过 auto-start"(解释性注释),
    那是给人看的, 不是行为。守卫只该盯**代码**。
    """
    return "\n".join(ln for ln in src.splitlines()
                     if not ln.strip().startswith("#"))


def _seed_accounts():
    for uid, label in ((UID_A, "号A"), (UID_B, "号B"), (UID_C, "号C")):
        accounts.save_account(dict(FULL, gameUid=uid, roleName=label),
                              label=label)
    accounts.set_active_key(UID_A)


class HuntIsolationBase(unittest.TestCase):
    def setUp(self):
        _seed_accounts()
        self._real_engine = cok_web.Engine
        cok_web.Engine = FakeEngine
        cok_web.EngineManager.PARALLEL_FILE = os.path.join(
            accounts.ACCOUNTS_DIR, ".parallel")
        self.m = cok_web.EngineManager(FakeArgs())
        self.m.start()

    def tearDown(self):
        cok_web.Engine = self._real_engine
        shutil.rmtree(_TMP, ignore_errors=True)
        # 账号库是模块级目录, 下个用例要重新 seed
        os.makedirs(os.path.join(_TMP, "accounts"), exist_ok=True)

    # -- 工具 --
    def eng(self, key):
        return self.m.engines.get(key)

    def hunt_actions(self, key):
        """该引擎收到的"开/停打怪"动作。"""
        e = self.eng(key)
        if e is None:
            return []
        return [a for a in e.actions
                if a.get("action") == "hunt"
                and a.get("op") in ("auto-start", "auto-stop")]

    def start_hunt(self, key):
        """在指定账号上开打怪(模拟用户在页面上点「开始打怪」)。"""
        return self.m.engine_for(key).action({"action": "hunt",
                                              "op": "auto-start"})


class TestSwitchDoesNotStartHuntOnNewAccount(HuntIsolationBase):
    """核心回归: 切号**不许**给新号开打怪。"""

    def test_switch_does_not_auto_start_hunt(self):
        self.start_hunt(UID_A)                       # A 号开打怪
        self.assertTrue(self.eng(UID_A)._hunter_active(), "A 号在打怪")

        r = self.m.set_view(UID_B)                   # 切到 B 号

        self.assertTrue(r.get("ok"), "切号成功: %s" % r)
        self.assertEqual(self.hunt_actions(UID_B), [],
                         "切号后 B 号被自动开了打怪(串号了!)")
        self.assertFalse(self.eng(UID_B)._hunter_active(),
                         "B 号不该在打怪")

    def test_switch_reports_background_hunt(self):
        """切号后要告诉前端"旧号还在后台打怪", 免得用户以为打怪丢了。"""
        self.start_hunt(UID_A)
        r = self.m.set_view(UID_B)
        self.assertEqual(r.get("background_hunt"), UID_A,
                         "没报告旧号仍在后台打怪: %s" % r)
        self.assertEqual(r.get("prev"), UID_A)

    def test_switch_without_hunt_reports_nothing(self):
        """没人打怪时不该报"后台有打怪"(否则前端会显示假提示)。"""
        r = self.m.set_view(UID_B)
        self.assertEqual(r.get("background_hunt"), "",
                         "没有打怪却报告了后台打怪: %s" % r)

    def test_switch_back_does_not_duplicate_hunt(self):
        """切回还在打怪的旧号 ⇒ 不能再开一次(会两个猎人抢一个账号)。"""
        self.start_hunt(UID_A)
        self.m.set_view(UID_B)
        r = self.m.set_view(UID_A)
        self.assertTrue(r.get("ok"))
        self.assertEqual(len([a for a in self.hunt_actions(UID_A)
                               if a.get("op") == "auto-start"]), 1,
                         "切回旧号又开了一次打怪: %s" % self.hunt_actions(UID_A))


class TestOldAccountKeepsHuntingInBackground(HuntIsolationBase):
    """修串号**不能**把"旧号继续打"一起修没了。"""

    def test_old_account_stays_in_parallel_set(self):
        self.start_hunt(UID_A)
        self.m.set_view(UID_B)
        self.assertIn(UID_A, self.m.parallel,
                      "旧号没留在后台并行集 ⇒ 它的打怪会被 _prune 停掉")
        self.assertFalse(self.eng(UID_A).stopped,
                         "旧号引擎被停了(打怪会一起没)")
        self.assertTrue(self.eng(UID_A)._hunter_active(),
                        "旧号的打怪被停了")

    def test_old_account_not_pruned(self):
        self.start_hunt(UID_A)
        self.m.set_view(UID_B)
        self.assertIn(UID_A, self.m.engines,
                      "旧号引擎被 prune 掉了")
        # 再切一次别的号, 它还得活着(后台托管是持久的)
        self.m.set_view(UID_C)
        self.assertIn(UID_A, self.m.engines,
                      "再切号后旧号引擎被 prune 掉了")
        self.assertTrue(self.eng(UID_A)._hunter_active())


class TestHuntStartIsPerAccount(HuntIsolationBase):
    """在 B 号开打怪 ⇒ 只有 B 号受影响。"""

    def test_start_on_b_does_not_touch_a(self):
        self.start_hunt(UID_A)
        before = len(self.hunt_actions(UID_A))
        self.start_hunt(UID_B)
        self.assertEqual(len(self.hunt_actions(UID_A)), before,
                         "B 号开打怪动到了 A 号")
        self.assertTrue(self.eng(UID_A)._hunter_active())
        self.assertTrue(self.eng(UID_B)._hunter_active())

    def test_stop_on_b_does_not_stop_a(self):
        self.start_hunt(UID_A)
        self.start_hunt(UID_B)
        self.m.engine_for(UID_B).action({"action": "hunt", "op": "auto-stop"})
        self.assertTrue(self.eng(UID_A)._hunter_active(),
                        "停 B 号把 A 号也停了")
        self.assertFalse(self.eng(UID_B)._hunter_active())


class TestManagerSourceGuard(unittest.TestCase):
    """源码级守卫: 防有人再把"切号自动开打怪"加回来。"""

    def test_manager_never_dispatches_auto_start(self):
        src = _code_only(_class_source(cok_engine.EngineManager, "set_view"))
        self.assertNotIn('"op": "auto-start"', src,
                         "管理器层不许给账号自动开打怪(会串号)")
        self.assertNotIn("'op': 'auto-start'", src)
        self.assertNotIn("_carry_jobs", src,
                         "旧的'切号平移打怪'逻辑必须删掉")
        self.assertFalse(hasattr(cok_engine.EngineManager, "_carry_jobs"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
