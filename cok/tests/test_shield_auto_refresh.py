#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""保护罩「快到期自动续时」的回归测试(零消耗, 不连游戏服)。

需求(2026-11-25): 定时检查保护罩剩余时间, 低于指定阈值就**自动使用道具续上**。

实现要点(每条都对应一个具体的坑):
  * 剩余时间的权威来源 = `show.status.item` 的 statusItems[type2=1].endTime
    (毫秒时间戳; 9223372036854775807 表示"永久", 要排除)。
  * 开罩命令 = `onekeybuff.use {type: 槽位, coverOld: 1}` —— 和网页「开启保护罩」
    完全一样; 槽位里没配道具要先 `onekeybuff.save` 写进去, 否则**服务端静默不生效**。
  * 槽位里没道具时服务端**不报错也不生效** ⇒ 必须复核 endTime 是否真的变长,
    否则每轮都白烧一次请求(还会把用户道具烧光)。
  * **最小间隔**: 距上次成功续时至少要过"道具时长" —— 否则用户把阈值配得比
    道具时长还大时, 会"续完还是低于阈值 → 再续"的烧道具循环。
  * 失败冷却: 失败后半小时内不重试。
  * 全局闸门: 暂停全部自动化 / 仅提醒模式 ⇒ 不续。

跑法: python3 cok/tests/test_shield_auto_refresh.py
"""

import argparse
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "core"))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

os.environ["COK_ACCOUNT_LOCK_FILE"] = os.path.join(
    tempfile.gettempdir(), "cok-test-shield-refresh-%d.lock" % os.getpid())

import cok_engine      # noqa: E402
import cok_tasks       # noqa: E402

FAILED = []


def check(name, cond, detail=""):
    print("  [%s] %s%s" % ("ok" if cond else "FAIL", name,
                           ("  <- " + detail) if (detail and not cond) else ""))
    if not cond:
        FAILED.append(name)
    return bool(cond)


class FakeDaemon(object):
    def __init__(self, args, client=None):
        self.args = args
        self.client = client
        self.emitted = []
        self.server_now = 0
        self.shield_end_ms = 0
        self.shield_last = 0

    def ctx(self):
        return {"today": 1, "month": 1, "now": 0, "date": "2026-11-25"}

    def emit(self, kind, payload):
        self.emitted.append((kind, payload))

    def refresh_shield_state(self):
        return self.shield_end_ms


class FakeClient(object):
    """假游戏服连接: 记录命令, 按剧本回响应。

    ⚠️ `end_ms` 是**游戏服当前视角**的罩到期时间; `onekeybuff.use` 成功后
    它会变成 `use_end_ms`(续完之后的到期时间)。这样"续之前读到的是什么、
    续之后读到的是什么"能分开 —— 之前把两者 mock 成同一个值, 续时逻辑
    里"先读现状再决定续不续"那一段根本测不出来。
    """

    def __init__(self, end_ms=0, use_end_ms=None, use_ok=True, error_code=None):
        self.end_ms = end_ms
        self.use_end_ms = use_end_ms
        self.use_ok = use_ok
        self.error_code = error_code
        self.calls = []

    def call(self, cmd, params=None, retries=1):
        self.calls.append((cmd, dict(params or {})))
        if cmd == "onekeybuff.use":
            if self.error_code:
                return {"__params__": {"errorCode": self.error_code}}
            if self.use_ok:
                new_end = self.use_end_ms if self.use_end_ms is not None else self.end_ms
                self.end_ms = new_end
                return {"__params__": {"shieldEndTime": new_end}}
            # 静默不生效: 没报错, 也没有 shieldEndTime
            return {"__params__": {}}
        if cmd == "onekeybuff.save":
            return {"__params__": {"backList": [{"type": params.get("type"),
                                                "statusList": [{"itemId": params.get("statusList")}]}]}}
        if cmd == "show.status.item":
            return {"__params__": {"statusItems": [
                {"type2": 1, "endTime": self.end_ms}] if self.end_ms else []}}
        raise AssertionError("未预期的命令 %s" % cmd)


def make_args():
    return argparse.Namespace(
        host="127.0.0.1", port=8771, account_device=False, account=None,
        interval=300, timeout=60.0, webhook=None, webhook_type="generic",
        alert_rules=[], autoshield=False, persistent=False, once=False,
        log=None, json=False,
        shield_slot=1, shield_refresh_before=300,
    )


def build_engine(client=None, end_ms=0):
    eng = cok_engine.Engine(make_args())
    eng.daemon = FakeDaemon(eng.args, client)
    eng.account_key = "acct-shield"
    eng.settings = dict(cok_engine.Engine.DEFAULT_SETTINGS)
    eng.settings_seq = {}
    eng._save_settings = lambda: None
    eng.automation_state = {"rules": {}}
    eng.automation_history = []
    eng._save_automation_history = lambda: None
    eng.daemon.shield_end_ms = end_ms
    eng._shield_specs_cache = {
        "200410": {"id": "200410", "name": "战争守护8小时", "seconds": 28800},
        "200411": {"id": "200411", "name": "战争守护24小时", "seconds": 86400},
    }
    eng._shield_slots = lambda: {"slots": [
        {"type": 1, "items": [{"id": "200410", "seconds": 28800, "no_stock": False}]},
        {"type": 2, "items": []},
    ]}
    return eng


def _now_ms():
    return int(time.time() * 1000)


# --------------------------------------------------------------- 设置项
def test_settings_exist():
    d = cok_engine.Engine.DEFAULT_SETTINGS
    for k in ("shieldAutoRefresh", "shieldAutoRefreshBefore",
              "shieldAutoRefreshSlot", "shieldAutoRefreshSpec"):
        check("DEFAULT_SETTINGS 有 %s" % k, k in d)
    check("shieldAutoRefresh 默认关", d.get("shieldAutoRefresh") is False,
          repr(d.get("shieldAutoRefresh")))
    check("默认阈值 30 分钟", d.get("shieldAutoRefreshBefore") == 30,
          repr(d.get("shieldAutoRefreshBefore")))
    check("默认跟随开罩槽位", d.get("shieldAutoRefreshSlot") == 0,
          repr(d.get("shieldAutoRefreshSlot")))


def test_set_setting_types():
    eng = build_engine()
    eng._set_setting({"key": "shieldAutoRefresh", "value": "true"})
    check("'true' -> True", eng.settings.get("shieldAutoRefresh") is True,
          repr(eng.settings.get("shieldAutoRefresh")))
    eng._set_setting({"key": "shieldAutoRefresh", "value": "false"})
    check("'false' -> False(不是 bool('false')=True)",
          eng.settings.get("shieldAutoRefresh") is False,
          repr(eng.settings.get("shieldAutoRefresh")))
    eng._set_setting({"key": "shieldAutoRefreshBefore", "value": "45"})
    check("阈值 '45' -> 45", eng.settings.get("shieldAutoRefreshBefore") == 45,
          repr(eng.settings.get("shieldAutoRefreshBefore")))
    eng._set_setting({"key": "shieldAutoRefreshBefore", "value": 99999})
    check("阈值越界 -> 夹到 1440",
          eng.settings.get("shieldAutoRefreshBefore") == 1440,
          repr(eng.settings.get("shieldAutoRefreshBefore")))
    eng._set_setting({"key": "shieldAutoRefreshBefore", "value": "abc"})
    check("阈值非数字 -> 不写入",
          eng.settings.get("shieldAutoRefreshBefore") == 1440,
          repr(eng.settings.get("shieldAutoRefreshBefore")))
    eng._set_setting({"key": "shieldAutoRefreshSlot", "value": "9"})
    check("槽位越界 -> 夹到 3",
          eng.settings.get("shieldAutoRefreshSlot") == 3,
          repr(eng.settings.get("shieldAutoRefreshSlot")))


def test_task_registered():
    cok_tasks.register_default_tasks()
    spec = cok_tasks.REGISTRY.get("shield_refresh_tick")
    check("保护罩续时任务已注册", spec is not None)
    check("任务带 enabled_key(开关关着就不连游戏服)",
          spec and spec.enabled_key == "shieldAutoRefresh")
    check("任务是写操作", spec and spec.write is True)
    check("managed=False(闸门与记账在任务体内自理)",
          spec and spec.managed is False)


# ----------------------------------------------------------- 核心判定
def test_not_refreshed_above_threshold():
    """剩余时间够长 ⇒ 不动。"""
    now = _now_ms()
    end = now + 8 * 3600 * 1000
    cli = FakeClient(end_ms=end)
    eng = build_engine(cli, end_ms=end)
    eng.settings["shieldAutoRefresh"] = True
    eng.settings["shieldAutoRefreshBefore"] = 30
    eng._shield_refresh_tick()
    check("剩余 8 小时 > 阈值 30 分钟 -> 不开罩",
          not any(c[0] == "onekeybuff.use" for c in cli.calls),
          repr(cli.calls))


def test_refreshed_below_threshold():
    """★ 核心: 剩余低于阈值 ⇒ 自动开一次罩。"""
    now = _now_ms()
    old_end = now + 10 * 60 * 1000          # 只剩 10 分钟
    new_end = now + 8 * 3600 * 1000         # 续完变成 8 小时
    cli = FakeClient(end_ms=old_end, use_end_ms=new_end)
    eng = build_engine(cli, end_ms=old_end)
    eng.settings["shieldAutoRefresh"] = True
    eng.settings["shieldAutoRefreshBefore"] = 30
    eng._shield_refresh_tick()
    used = [c for c in cli.calls if c[0] == "onekeybuff.use"]
    check("剩余 10 分钟 < 阈值 30 分钟 -> 自动开罩", len(used) == 1, repr(cli.calls))
    check("开罩参数 = {type:槽位, coverOld:1}",
          used and used[0][1].get("type") == 1 and used[0][1].get("coverOld") == 1,
          repr(used[0][1]) if used else "")
    check("成功后记住了续时时间(用于最小间隔)", eng._shield_refresh_last_at > 0)
    st = eng._shield_refresh_state()
    check("状态里是 success", st.get("last_result") == "success", repr(st.get("last_result")))


def test_refresh_when_no_shield():
    """完全没罩(剩余 0)⇒ 也应该自动开(这正是"剩余低于阈值"的字面含义)。"""
    now = _now_ms()
    new_end = now + 8 * 3600 * 1000
    cli = FakeClient(end_ms=0, use_end_ms=new_end)
    eng = build_engine(cli, end_ms=0)
    eng.settings["shieldAutoRefresh"] = True
    eng.settings["shieldAutoRefreshBefore"] = 30
    eng._shield_refresh_tick()
    check("无罩 -> 自动开罩",
          any(c[0] == "onekeybuff.use" for c in cli.calls), repr(cli.calls))


def test_switch_off_does_nothing():
    now = _now_ms()
    cli = FakeClient(end_ms=now + 1000)
    eng = build_engine(cli, end_ms=now + 1000)
    eng.settings["shieldAutoRefresh"] = False
    eng.settings["shieldAutoRefreshBefore"] = 30
    eng._shield_refresh_tick()
    check("总开关关 -> 不开罩",
          not any(c[0] == "onekeybuff.use" for c in cli.calls), repr(cli.calls))


def test_zero_threshold_does_nothing():
    now = _now_ms()
    cli = FakeClient(end_ms=now + 1000)
    eng = build_engine(cli, end_ms=now + 1000)
    eng.settings["shieldAutoRefresh"] = True
    eng.settings["shieldAutoRefreshBefore"] = 0
    eng._shield_refresh_tick()
    check("阈值 0 -> 不触发",
          not any(c[0] == "onekeybuff.use" for c in cli.calls), repr(cli.calls))


def test_paused_blocks_refresh():
    """全局暂停 / 仅提醒模式 ⇒ 不续(写操作要受闸门约束)。"""
    now = _now_ms()
    cli = FakeClient(end_ms=now + 8 * 3600 * 1000)
    eng = build_engine(cli, end_ms=now)
    eng.settings["shieldAutoRefresh"] = True
    eng.settings["shieldAutoRefreshBefore"] = 30
    eng.settings["automationPaused"] = True
    eng._shield_refresh_tick()
    check("已暂停全部自动化 -> 不开罩",
          not any(c[0] == "onekeybuff.use" for c in cli.calls), repr(cli.calls))
    eng.settings["automationPaused"] = False
    eng.settings["automationMode"] = "notify"
    eng._shield_refresh_tick()
    check("仅提醒模式 -> 不开罩",
          not any(c[0] == "onekeybuff.use" for c in cli.calls), repr(cli.calls))


def test_silent_failure_is_detected():
    """★ 服务端**静默不生效**(槽位里没道具)⇒ 要认出来, 不能报"已续上"。"""
    now = _now_ms()
    cli = FakeClient(end_ms=now + 1000, use_ok=False)
    eng = build_engine(cli, end_ms=now + 1000)
    eng.settings["shieldAutoRefresh"] = True
    eng.settings["shieldAutoRefreshBefore"] = 30
    eng._shield_refresh_tick()
    st = eng._shield_refresh_state()
    check("静默不生效 -> 判为失败", st.get("last_result") == "failed",
          repr(st.get("last_result")))
    check("失败后进入冷却(半小时内不重试)", eng._shield_refresh_fail_at > 0)
    n_before = len(cli.calls)
    eng._shield_refresh_tick()
    check("冷却期内不再发请求(不白烧)",
          len([c for c in cli.calls if c[0] == "onekeybuff.use"]) == 1,
          repr([c for c in cli.calls if c[0] == "onekeybuff.use"]))
    check("冷却期内请求数没增加", len(cli.calls) == n_before,
          "%d -> %d" % (n_before, len(cli.calls)))


def test_error_code_is_failure():
    now = _now_ms()
    cli = FakeClient(end_ms=now + 1000, error_code="E100166")
    eng = build_engine(cli, end_ms=now + 1000)
    eng.settings["shieldAutoRefresh"] = True
    eng.settings["shieldAutoRefreshBefore"] = 30
    eng._shield_refresh_tick()
    st = eng._shield_refresh_state()
    check("服务端报错 -> 判为失败", st.get("last_result") == "failed",
          repr(st.get("last_result")))
    check("失败原因里带错误码", "E100166" in str(st.get("last_note")),
          repr(st.get("last_note")))


def test_min_interval_prevents_item_burn():
    """★ 阈值 >= 道具时长时的烧道具循环必须被挡住。"""
    now = _now_ms()
    new_end = now + 8 * 3600 * 1000
    cli = FakeClient(end_ms=now + 1000, use_end_ms=new_end)
    eng = build_engine(cli, end_ms=now + 1000)
    eng.settings["shieldAutoRefresh"] = True
    eng.settings["shieldAutoRefreshBefore"] = 600      # 10 小时(比 8 小时道具还长)
    eng._shield_refresh_tick()
    check("第一次: 开了", len([c for c in cli.calls if c[0] == "onekeybuff.use"]) == 1)
    # 假装服务端又报了个"还是低于阈值"的到期时间
    cli.end_ms = now + 1000
    eng._shield_refresh_tick()
    check("第二次: 被最小间隔挡住(不再烧道具)",
          len([c for c in cli.calls if c[0] == "onekeybuff.use"]) == 1,
          repr([c for c in cli.calls if c[0] == "onekeybuff.use"]))
    st = eng._shield_refresh_state()
    check("状态说明里讲清了为什么没续", "暂不重复续" in str(st.get("last_note")),
          repr(st.get("last_note")))


def test_shorter_item_is_skipped():
    """★ 道具时长比当前剩余还短 ⇒ 不能续(续了反而把罩缩短, 白烧道具)。"""
    now = _now_ms()
    old_end = now + 5 * 3600 * 1000         # 还剩 5 小时
    cli = FakeClient(end_ms=old_end, use_end_ms=now + 1 * 3600 * 1000)  # 续完只有 1 小时
    eng = build_engine(cli, end_ms=old_end)
    # 槽位里配的是 **1 小时** 的道具(比当前剩余 5 小时还短)
    eng._shield_slots = lambda: {"slots": [
        {"type": 1, "items": [{"id": "200410", "seconds": 3600, "no_stock": False}]},
    ]}
    eng.settings["shieldAutoRefresh"] = True
    eng.settings["shieldAutoRefreshBefore"] = 360     # 阈值 6 小时(剩余 5h < 6h ⇒ 会触发)
    eng._shield_refresh_tick()
    check("道具时长(1h) < 剩余(5h) -> 跳过, 不烧道具",
          not any(c[0] == "onekeybuff.use" for c in cli.calls), repr(cli.calls))
    st = eng._shield_refresh_state()
    check("状态说明里讲清了为什么跳过", "反而更短" in str(st.get("last_note")),
          repr(st.get("last_note")))


def test_spec_writes_slot_first():
    """指定了规格 ⇒ 先 onekeybuff.save 写槽位, 再 use。"""
    now = _now_ms()
    new_end = now + 24 * 3600 * 1000
    cli = FakeClient(end_ms=now + 1000, use_end_ms=new_end)
    eng = build_engine(cli, end_ms=now + 1000)
    eng.settings["shieldAutoRefresh"] = True
    eng.settings["shieldAutoRefreshBefore"] = 30
    eng.settings["shieldAutoRefreshSpec"] = "200411"
    eng._shield_refresh_tick()
    cmds = [c[0] for c in cli.calls]
    check("先写槽位再开罩",
          "onekeybuff.save" in cmds and "onekeybuff.use" in cmds
          and cmds.index("onekeybuff.save") < cmds.index("onekeybuff.use"),
          repr(cmds))
    save = [c for c in cli.calls if c[0] == "onekeybuff.save"][0]
    check("写的是指定规格", save[1].get("statusList") == "200411", repr(save[1]))


def test_state_view_shape():
    """状态视图要带上页面/安卓端要用的字段。"""
    now = _now_ms()
    end = now + 3 * 3600 * 1000
    eng = build_engine(FakeClient(end_ms=end), end_ms=end)
    eng.settings["shieldAutoRefresh"] = True
    eng.settings["shieldAutoRefreshBefore"] = 45
    st = eng._shield_refresh_state()
    for k in ("enabled", "before_minutes", "before_seconds", "slot",
              "left_seconds", "shield_end_ms", "last_note", "last_result"):
        check("状态含 %s" % k, k in st, repr(sorted(st.keys())))
    check("阈值分钟数正确", st.get("before_minutes") == 45, repr(st.get("before_minutes")))
    check("剩余秒数正确", abs(int(st.get("left_seconds") or 0) - 3 * 3600) < 30,
          repr(st.get("left_seconds")))


def test_server_truth_beats_stale_cache():
    """★ 缓存说"快到期", 但**游戏服**说还早得很 ⇒ 不能续(否则白烧道具)。

    为什么必须信游戏服: `daemon.shield_end_ms` 是缓存, 读失败时**不会清零**;
    用户在手机上自己开罩时缓存要靠服务端推送才更新, 而推送监听经常连不上
    (线上日志里满是 "推送监听失败: 连接被服务端关闭")。
    ⇒ 缓存可能停在"旧罩还剩 1 分钟", 实际用户刚开了 24 小时的新罩。
    """
    now = _now_ms()
    real_end = now + 24 * 3600 * 1000              # 游戏服: 还有 24 小时
    cli = FakeClient(end_ms=real_end)
    eng = build_engine(cli, end_ms=now + 60 * 1000)   # 缓存: 只剩 1 分钟
    eng.settings["shieldAutoRefresh"] = True
    eng.settings["shieldAutoRefreshBefore"] = 30
    eng._shield_refresh_tick()
    check("以游戏服为准: 不续时",
          not any(c[0] == "onekeybuff.use" for c in cli.calls), repr(cli.calls))
    st = eng._shield_refresh_state()
    check("状态里说明未到阈值", "未到阈值" in str(st.get("last_note")),
          repr(st.get("last_note")))


def test_task_runs_through_registry():
    """★ 续时任务必须能被**注册表**真的调起来。

    ⚠️ 2026-11-25 线上教训: `run_task` 调 `engine._safe_tick(spec.fn)`, 而
    `_safe_tick` 内部是 `fn(*args)`(不传 engine) ⇒ 注册表里的 `lambda eng: ...`
    每轮都抛 "missing 1 required positional argument: 'eng'" ⇒ 任务静默不干活。
    这里**用真的 `_safe_tick`**(不 mock)跑一遍, 保证这条链是通的。
    """
    cok_tasks.register_default_tasks()
    spec = cok_tasks.REGISTRY.get("shield_refresh_tick")
    check("续时任务已注册", spec is not None)
    now = _now_ms()
    cli = FakeClient(end_ms=now + 1000, use_end_ms=now + 8 * 3600 * 1000)
    eng = build_engine(cli, end_ms=now + 1000)
    eng.settings["shieldAutoRefresh"] = True
    eng.settings["shieldAutoRefreshBefore"] = 30
    cok_tasks.run_task(eng, spec)
    check("注册表真的把任务跑起来了(没缺 engine 参数)",
          any(c[0] == "onekeybuff.use" for c in cli.calls), repr(cli.calls))
    check("任务函数有可读名字(日志能看出是谁炸的)",
          getattr(spec.fn, "__name__", "") not in ("", "<lambda>"),
          repr(getattr(spec.fn, "__name__", "")))


def main():
    print("== 保护罩快到期自动续时 ==")
    for fn in (
        test_settings_exist,
        test_set_setting_types,
        test_task_registered,
        test_not_refreshed_above_threshold,
        test_refreshed_below_threshold,
        test_refresh_when_no_shield,
        test_switch_off_does_nothing,
        test_zero_threshold_does_nothing,
        test_paused_blocks_refresh,
        test_silent_failure_is_detected,
        test_error_code_is_failure,
        test_min_interval_prevents_item_burn,
        test_shorter_item_is_skipped,
        test_spec_writes_slot_first,
        test_server_truth_beats_stale_cache,
        test_task_runs_through_registry,
        test_state_view_shape,
    ):
        print("-- %s" % fn.__name__)
        fn()
    print("\n%s" % ("全部通过" if not FAILED else "失败 %d 项: %s"
                    % (len(FAILED), ", ".join(FAILED))))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
