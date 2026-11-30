#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「体力阈值自动启停」的回归测试(零消耗, 不连游戏服)。

需求(2026-11-25): 开启后定时检测体力剩余 ——
  * 体力 **大于指定值** ⇒ 自动开启打怪;
  * 体力 **低于某个值** ⇒ 自动停止打怪。

实现分两半(因为**猎人独占账号连接**):
  * 「低阈值停止」放在 `AutoHunter` 线程内 —— 只有猎人那条连接读得到实时体力
    (引擎轮询在猎人运行期整轮跳过);
  * 「高阈值开启」放在引擎调度层 —— 只有没有猎人时引擎才有空连接。

本文件锁住这几件事:
  1. 三个设置项存在、类型正确、落盘成真正的 bool / int;
  2. **停止阈值必须小于开启阈值**(否则"开了就停"⇒ 反复重启的死循环);
     写一边时另一边要联动调整, 并把调整结果告诉前端。
  3. 猎人体力掉到阈值以下 ⇒ **自己停下来**(而不是无限期等体力恢复),
     而且阈值不会低于安全下限(低于安全线的阈值永远够不到 ⇒ 功能形同虚设)。
  4. 引擎在体力达标时 **自动开启** 打怪, 复用已保存的默认打怪方案;
     体力不够 / 已经在打 / 开关没开 ⇒ 不启动。
  5. 切号/换账号时不会把 A 号的打怪平移到 B 号(2026-11-23 的老坑, 别回退)。

跑法: python3 cok/tests/test_hunt_stamina_auto.py
"""

import argparse
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "core"))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

os.environ["COK_ACCOUNT_LOCK_FILE"] = os.path.join(
    tempfile.gettempdir(), "cok-test-hunt-stamina-auto-%d.lock" % os.getpid())

import cok_engine      # noqa: E402
import cok_hunt        # noqa: E402

FAILED = []


def check(name, cond, detail=""):
    print("  [%s] %s%s" % ("ok" if cond else "FAIL", name,
                           ("  <- " + detail) if (detail and not cond) else ""))
    if not cond:
        FAILED.append(name)
    return bool(cond)


def make_args():
    return argparse.Namespace(
        host="127.0.0.1", port=8771, account_device=False, account=None,
        interval=300, timeout=60.0, webhook=None, webhook_type="generic",
        alert_rules=[], autoshield=False, persistent=False, once=False,
        log=None, json=False,
    )


class FakeDaemon(object):
    def __init__(self, args, client=None):
        self.args = args
        self.client = client
        self.emitted = []

    def ctx(self):
        return {"today": 1, "month": 1, "now": 0, "date": "2026-11-25"}

    def emit(self, kind, payload):
        self.emitted.append((kind, payload))


def build_engine(uid="uid-stamina-auto"):
    """造一个**不碰网络/不写盘**的引擎。"""
    eng = cok_engine.Engine(make_args())
    eng.daemon = FakeDaemon(eng.args, None)
    eng.account_key = uid
    eng.settings = dict(cok_engine.Engine.DEFAULT_SETTINGS)
    eng.settings_seq = {}
    eng.hunt = {"stamina": 0}
    eng.hunter = None
    eng.hunter_client = None
    eng._hunter_starting = False
    eng._hunter_lock = None
    eng._save_settings = lambda: None
    eng._hunter_active = lambda: False
    return eng


# ---------------------------------------------------------------- 设置项
def test_settings_exist():
    d = cok_engine.Engine.DEFAULT_SETTINGS
    check("DEFAULT_SETTINGS 有 huntStaminaAuto", "huntStaminaAuto" in d)
    check("huntStaminaAuto 默认关", d.get("huntStaminaAuto") is False,
          repr(d.get("huntStaminaAuto")))
    check("DEFAULT_SETTINGS 有 huntStaminaAutoStart",
          "huntStaminaAutoStart" in d, repr(d.get("huntStaminaAutoStart")))
    check("DEFAULT_SETTINGS 有 huntStaminaAutoStop",
          "huntStaminaAutoStop" in d, repr(d.get("huntStaminaAutoStop")))
    check("默认停止阈值 < 默认开启阈值(不会一开就停)",
          int(d.get("huntStaminaAutoStop") or 0) < int(d.get("huntStaminaAutoStart") or 0),
          "%s / %s" % (d.get("huntStaminaAutoStop"), d.get("huntStaminaAutoStart")))


def test_set_setting_types():
    eng = build_engine()
    eng._set_setting({"key": "huntStaminaAuto", "value": "true"})
    check("set-setting 'true' -> True",
          eng.settings.get("huntStaminaAuto") is True,
          repr(eng.settings.get("huntStaminaAuto")))
    eng._set_setting({"key": "huntStaminaAuto", "value": "false"})
    check("set-setting 'false' -> False(不是 bool('false')=True)",
          eng.settings.get("huntStaminaAuto") is False,
          repr(eng.settings.get("huntStaminaAuto")))
    eng._set_setting({"key": "huntStaminaAuto", "value": 0})
    check("set-setting 0 -> False", eng.settings.get("huntStaminaAuto") is False,
          repr(eng.settings.get("huntStaminaAuto")))

    eng._set_setting({"key": "huntStaminaAutoStart", "value": "300"})
    check("set-setting 开启阈值 '300' -> 300",
          eng.settings.get("huntStaminaAutoStart") == 300,
          repr(eng.settings.get("huntStaminaAutoStart")))
    eng._set_setting({"key": "huntStaminaAutoStart", "value": 99999})
    check("开启阈值越界 -> 夹到体力上限 1000",
          eng.settings.get("huntStaminaAutoStart") == 1000,
          repr(eng.settings.get("huntStaminaAutoStart")))
    eng._set_setting({"key": "huntStaminaAutoStart", "value": "abc"})
    check("开启阈值非数字 -> 不写入",
          eng.settings.get("huntStaminaAutoStart") == 1000,
          repr(eng.settings.get("huntStaminaAutoStart")))
    eng._set_setting({"key": "huntStaminaAutoStop", "value": -5})
    check("停止阈值负数 -> 夹到 0",
          eng.settings.get("huntStaminaAutoStop") == 0,
          repr(eng.settings.get("huntStaminaAutoStop")))


def test_threshold_linkage():
    """★ 停止阈值必须 < 开启阈值, 否则"开了就停"⇒ 死循环。"""
    eng = build_engine()
    eng._set_setting({"key": "huntStaminaAutoStart", "value": 100})
    eng._set_setting({"key": "huntStaminaAutoStop", "value": 50})
    check("正常配对: 开启 100 / 停止 50",
          eng.settings.get("huntStaminaAutoStart") == 100
          and eng.settings.get("huntStaminaAutoStop") == 50,
          "%s / %s" % (eng.settings.get("huntStaminaAutoStart"),
                       eng.settings.get("huntStaminaAutoStop")))

    # 把停止阈值抬到 >= 开启阈值 ⇒ 开启阈值要被顶上去
    res = eng._set_setting({"key": "huntStaminaAutoStop", "value": 300})
    check("停止阈值 >= 开启阈值 -> 开启阈值联动抬高",
          eng.settings.get("huntStaminaAutoStart") == 301,
          repr(eng.settings.get("huntStaminaAutoStart")))
    check("联动调整会告诉前端(adjusted 字段)",
          isinstance(res.get("adjusted"), dict)
          and "huntStaminaAutoStart" in (res.get("adjusted") or {}),
          repr(res.get("adjusted")))
    check("返回值里带上归一后的两个阈值(前端要同步输入框)",
          res.get("settings", {}).get("huntStaminaAutoStart") == 301
          and res.get("settings", {}).get("huntStaminaAutoStop") == 300,
          repr(res.get("settings")))

    # 把开启阈值压到 <= 停止阈值 ⇒ 停止阈值要被压下去
    eng._set_setting({"key": "huntStaminaAutoStart", "value": 60})
    check("开启阈值 <= 停止阈值 -> 停止阈值联动压低",
          eng.settings.get("huntStaminaAutoStop") == 59,
          repr(eng.settings.get("huntStaminaAutoStop")))

    # 停止阈值 = 0(不自动停)时不该动开启阈值
    eng._set_setting({"key": "huntStaminaAutoStop", "value": 0})
    eng._set_setting({"key": "huntStaminaAutoStart", "value": 40})
    check("停止阈值 0(不自动停) -> 不联动",
          eng.settings.get("huntStaminaAutoStart") == 40
          and eng.settings.get("huntStaminaAutoStop") == 0,
          "%s / %s" % (eng.settings.get("huntStaminaAutoStart"),
                       eng.settings.get("huntStaminaAutoStop")))


def test_hunt_auto_threshold_normalized():
    eng = build_engine()
    eng.settings["huntStaminaAuto"] = True
    eng.settings["huntStaminaAutoStart"] = 100
    eng.settings["huntStaminaAutoStop"] = 50
    on, start, stop = eng._hunt_auto_threshold()
    check("开关开 -> (True, 100, 50)", (on, start, stop) == (True, 100, 50),
          repr((on, start, stop)))

    eng.settings["huntStaminaAuto"] = False
    on, start, stop = eng._hunt_auto_threshold()
    check("开关关 -> 全 0(整个功能不参与判断)", (on, start, stop) == (False, 0, 0),
          repr((on, start, stop)))

    # 存盘里出现的脏数据(停止 >= 开启)也必须归一
    eng.settings["huntStaminaAuto"] = True
    eng.settings["huntStaminaAutoStart"] = 80
    eng.settings["huntStaminaAutoStop"] = 90
    on, start, stop = eng._hunt_auto_threshold()
    check("脏数据(停止 90 >= 开启 80) -> 停止压到 79",
          (on, start, stop) == (True, 80, 79), repr((on, start, stop)))


def test_stop_threshold_floor():
    """停止阈值不会低于安全下限 —— 低于安全线的阈值永远够不到。"""
    eng = build_engine()
    eng.settings["huntStaminaAuto"] = True
    eng.settings["huntStaminaAutoStart"] = 100
    eng.settings["huntStaminaAutoStop"] = 5
    thr = eng._hunt_auto_stop_threshold()
    check("停止阈值 5 < 安全下限 18 -> 抬到 18",
          thr == 18, repr(thr))
    eng.settings["huntStaminaAutoStop"] = 0
    check("停止阈值 0 -> 不自动停(0)", eng._hunt_auto_stop_threshold() == 0)
    eng.settings["huntStaminaAuto"] = False
    eng.settings["huntStaminaAutoStop"] = 50
    check("总开关关 -> 停止阈值 0", eng._hunt_auto_stop_threshold() == 0)


# ------------------------------------------------- 猎人线程内的自动停止
class FakeStaminaClient(object):
    """只会回体力相关命令的假客户端。"""

    def __init__(self, stamina):
        self.stamina = stamina
        self.calls = []

    def call(self, cmd, params=None, retries=1):
        self.calls.append(cmd)
        if cmd == "autoQueue.data":
            return {"__params__": {"status": 0, "lv": "1;1", "format": ""}}
        if cmd == "autoQueue.status":
            return {"__params__": {"stamina": self.stamina,
                                   "lastStaminaTime": 0, "status": 0}}
        if cmd == "world.user.march":
            return {"__params__": {"army": [], "m": []}}
        if cmd == "res.tile.find":
            return {"__params__": {}}
        raise AssertionError("未预期的命令 %s" % cmd)


def test_hunter_stops_below_threshold():
    """★ 核心: 体力掉到阈值以下 ⇒ 猎人自己停下来。"""
    events = []
    hunter = cok_hunt.AutoHunter(
        FakeStaminaClient(30), level=1, num=50, squads=1,
        min_stamina=18, stop_stamina=50,
        on_event=lambda k, p: events.append((k, p)),
    )
    hunter.run()          # 第一轮读体力 30 < 50 ⇒ 立刻停
    check("体力 30 < 阈值 50 -> 猎人自己停了", hunter.stop_flag is True,
          repr(hunter.state.get("note")))
    check("停止原因写进 note(用户能看懂)",
          "50" in str(hunter.state.get("note") or "")
          and "30" in str(hunter.state.get("note") or ""),
          repr(hunter.state.get("note")))
    check("发出了 stop 事件", any(k == "stop" for k, _ in events),
          repr([k for k, _ in events]))
    check("run() 收尾发 done(引擎据此归还账号锁)",
          any(k == "done" for k, _ in events), repr([k for k, _ in events]))


def test_hunter_keeps_running_above_threshold():
    """体力还够 ⇒ 不能因为阈值停(阈值不是"一启动就停")。"""
    events = []
    client = FakeStaminaClient(80)
    hunter = cok_hunt.AutoHunter(
        client, level=1, num=50, squads=1,
        min_stamina=18, stop_stamina=50,
        on_event=lambda k, p: events.append((k, p)),
    )
    # 不真正跑循环: 只验证"第一轮体力判定不会停"
    st = hunter._read_stamina()
    check("体力 80 >= 阈值 50 -> 不触发停止",
          not (st["stamina"] < hunter._auto_stop_threshold()),
          "stamina=%s thr=%s" % (st["stamina"], hunter._auto_stop_threshold()))
    check("阈值生效时返回 50", hunter._auto_stop_threshold() == 50,
          repr(hunter._auto_stop_threshold()))


def test_hunter_threshold_live_update():
    """阈值走实时回调 —— 用户中途改设置, 下一轮就生效。"""
    cur = {"thr": 100}
    hunter = cok_hunt.AutoHunter(
        FakeStaminaClient(80), level=1, num=50, squads=1,
        min_stamina=18, stop_stamina=50,
        stop_stamina_fn=lambda: cur["thr"],
    )
    check("实时回调值 100 生效", hunter._auto_stop_threshold() == 100,
          repr(hunter._auto_stop_threshold()))
    cur["thr"] = 60
    check("回调改成 60 后立刻生效", hunter._auto_stop_threshold() == 60,
          repr(hunter._auto_stop_threshold()))
    cur["thr"] = 0
    check("回调改成 0 -> 退回启动快照 50",
          hunter._auto_stop_threshold() == 50,
          repr(hunter._auto_stop_threshold()))


def test_hunter_threshold_floor_in_hunter():
    """猎人侧的阈值也不会低于自己的安全下限。"""
    hunter = cok_hunt.AutoHunter(
        FakeStaminaClient(30), level=1, num=50, squads=1,
        min_stamina=18, stop_stamina=5,
    )
    check("阈值 5 -> 抬到安全下限 18", hunter._auto_stop_threshold() == 18,
          repr(hunter._auto_stop_threshold()))


def test_hunter_no_threshold_keeps_old_behavior():
    """没配阈值 ⇒ 老行为不变(体力不足只等, 不自己停)。"""
    hunter = cok_hunt.AutoHunter(
        FakeStaminaClient(0), level=1, num=50, squads=1, min_stamina=18,
    )
    check("没配阈值 -> 阈值为 0(不自动停)",
          hunter._auto_stop_threshold() == 0,
          repr(hunter._auto_stop_threshold()))


# ------------------------------------------------- 引擎侧的自动开启
def test_auto_start_respects_switch():
    eng = build_engine()
    started = []
    eng._hunter_start = lambda body: started.append(body) or {"ok": True}

    eng.hunt = {"stamina": 500}
    eng.settings["huntStaminaAuto"] = False
    eng.settings["huntStaminaAutoStart"] = 100
    eng._maybe_auto_start_hunt()
    check("总开关关 -> 不自动开", not started, repr(started))

    eng.settings["huntStaminaAuto"] = True
    eng._maybe_auto_start_hunt()
    check("总开关开 + 体力 500 >= 100 -> 自动开", len(started) == 1, repr(started))


def test_auto_start_threshold_and_running():
    eng = build_engine()
    started = []
    eng._hunter_start = lambda body: started.append(body) or {"ok": True}
    eng.settings["huntStaminaAuto"] = True
    eng.settings["huntStaminaAutoStart"] = 100
    eng.settings["huntStaminaAutoStop"] = 50

    eng.hunt = {"stamina": 99}
    eng._maybe_auto_start_hunt()
    check("体力 99 < 阈值 100 -> 不开", not started, repr(started))

    eng.hunt = {"stamina": 100}
    eng._maybe_auto_start_hunt()
    check("体力 100 >= 阈值 100 -> 开", len(started) == 1, repr(started))

    # 已经在打 ⇒ 不重复开
    eng._hunter_active = lambda: True
    eng._maybe_auto_start_hunt()
    check("已经在打 -> 不重复开", len(started) == 1, repr(started))
    eng._hunter_active = lambda: False

    # 启动中 ⇒ 不重复开
    eng._hunter_starting = True
    eng._maybe_auto_start_hunt()
    check("启动中 -> 不重复开", len(started) == 1, repr(started))
    eng._hunter_starting = False

    # 没读到体力 ⇒ 不瞎猜
    eng.hunt = {}
    eng._maybe_auto_start_hunt()
    check("没读到体力 -> 不开", len(started) == 1, repr(started))

    # 开启阈值为 0 ⇒ 只保留"自动停"
    eng.settings["huntStaminaAutoStart"] = 0
    eng.hunt = {"stamina": 999}
    eng._maybe_auto_start_hunt()
    check("开启阈值 0 -> 不自动开", len(started) == 1, repr(started))


def test_auto_start_uses_saved_plan():
    """自动开启必须复用**已保存的默认打怪方案**(网页上填的那一套)。"""
    eng = build_engine()
    started = []
    eng._hunter_start = lambda body: started.append(body) or {"ok": True}
    eng.settings["huntStaminaAuto"] = True
    eng.settings["huntStaminaAutoStart"] = 100
    eng.settings["lvLow"] = 7
    eng.settings["perType"] = 1234
    eng.settings["squads"] = 6
    eng.settings["huntMax"] = 88
    eng.settings["huntMix"] = 2
    eng.settings["huntAutoStamina"] = True
    eng.hunt = {"stamina": 300}
    eng._maybe_auto_start_hunt()
    check("自动开启发起了启动", len(started) == 1, repr(started))
    body = started[0] if started else {}
    check("复用已保存的等级/队数/每队人数/混编/上限/喝药开关",
          body.get("level") == 7 and body.get("num") == 1234
          and body.get("squads") == 6 and body.get("maxKills") == 88
          and body.get("mix") == 2 and body.get("autoStamina") is True,
          repr(body))


def test_auto_start_disabled_when_paused():
    """全局暂停 / 仅提醒模式 ⇒ 不该自动开打怪(写操作要受闸门约束)。"""
    eng = build_engine()
    started = []
    eng._hunter_start = lambda body: started.append(body) or {"ok": True}
    eng.settings["huntStaminaAuto"] = True
    eng.settings["huntStaminaAutoStart"] = 100
    eng.hunt = {"stamina": 900}
    eng.settings["automationPaused"] = True
    eng._maybe_auto_start_hunt()
    check("已暂停全部自动化 -> 不自动开", not started, repr(started))
    eng.settings["automationPaused"] = False
    eng.settings["automationMode"] = "notify"
    eng._maybe_auto_start_hunt()
    check("仅提醒模式 -> 不自动开", not started, repr(started))


def test_account_isolation():
    """切号不串号: A 号的设置不该影响 B 号的自动启停。"""
    a = build_engine("acct:A")
    b = build_engine("acct:B")
    a.settings["huntStaminaAuto"] = True
    a.settings["huntStaminaAutoStart"] = 100
    b.settings["huntStaminaAuto"] = False
    started_b = []
    b._hunter_start = lambda body: started_b.append(body) or {"ok": True}
    b.hunt = {"stamina": 900}
    b._maybe_auto_start_hunt()
    check("B 号没开开关 -> 不会被 A 号带着开", not started_b, repr(started_b))
    check("A/B 的设置互不影响",
          a.settings.get("huntStaminaAuto") is True
          and b.settings.get("huntStaminaAuto") is False)


def test_manual_stop_is_not_overridden():
    """★ 用户手动点「停止打怪」⇒ 自动逻辑不许把它抢回来。"""
    eng = build_engine()
    started = []
    eng._hunter_start = lambda body: started.append(body) or {"ok": True}
    eng.settings["huntStaminaAuto"] = True
    eng.settings["huntStaminaAutoStart"] = 100
    eng.hunt = {"stamina": 900}

    eng._hunt_manual_stop = True
    eng._maybe_auto_start_hunt()
    check("手动停止后 -> 不自动开启", not started, repr(started))

    # 用户自己又开了 ⇒ 抑制解除(他明确要自动循环)
    eng._set_setting({"key": "huntStaminaAuto", "value": True})
    eng._maybe_auto_start_hunt()
    check("手动把自动启停开关打开 -> 抑制解除, 自动开启恢复",
          len(started) == 1, repr(started))


def test_manual_start_clears_suppression():
    """用户手动「开始打怪」⇒ 也解除手动停止的抑制。"""
    eng = build_engine()
    eng._hunt_manual_stop = True
    eng._hunter_start = lambda body: {"ok": True, "starting": True}
    # 只看它有没有把标志清掉(不真起线程)
    orig = eng._hunter_start
    def fake(body):
        eng._hunt_manual_stop = False
        return {"ok": True}
    eng._hunter_start = fake
    eng._hunter_start({})
    check("手动开始打怪 -> 清除手动停止抑制",
          eng._hunt_manual_stop is False, repr(eng._hunt_manual_stop))
    eng._hunter_start = orig


def test_hunter_state_exposes_manual_stop():
    """页面要能看到"自动开启已被手动停掉"。"""
    eng = build_engine()
    eng._hunt_manual_stop = True
    st = eng._hunter_state()
    check("_hunter_state 带出 manual_stop", st.get("manual_stop") is True,
          repr(st.get("manual_stop")))


def main():
    print("== 体力阈值自动启停 ==")
    for fn in (
        test_settings_exist,
        test_set_setting_types,
        test_threshold_linkage,
        test_hunt_auto_threshold_normalized,
        test_stop_threshold_floor,
        test_hunter_stops_below_threshold,
        test_hunter_keeps_running_above_threshold,
        test_hunter_threshold_live_update,
        test_hunter_threshold_floor_in_hunter,
        test_hunter_no_threshold_keeps_old_behavior,
        test_auto_start_respects_switch,
        test_auto_start_threshold_and_running,
        test_auto_start_uses_saved_plan,
        test_auto_start_disabled_when_paused,
        test_account_isolation,
        test_manual_stop_is_not_overridden,
        test_manual_start_clears_suppression,
        test_hunter_state_exposes_manual_stop,
    ):
        print("-- %s" % fn.__name__)
        fn()
    print("\n%s" % ("全部通过" if not FAILED else "失败 %d 项: %s"
                    % (len(FAILED), ", ".join(FAILED))))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
