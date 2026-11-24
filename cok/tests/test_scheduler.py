#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定时任务调度层回归(docs/SCHEDULER.md 的 Phase 1/3/4)。

锁住四件事,每件都对应文档里一个具体问题:
  * P2  —— 商城 tick 终于过统一闸门: "暂停全部自动化"后不再购买。
  * gate 的 guard 语义 —— guard=False 才豁免 paused/notify;失败退避独立判。
  * P3  —— 账本持久化 + 真周期(daily/weekly/monthly 用不同 period_key)。
  * P4  —— "已达上限"记 satisfied(本周期不再重试、不再刷屏);失败不记账(下轮重试)。

全程离线:store 切内存库,游戏服连接用假对象。
跑法: python3 cok/tests/test_scheduler.py
"""

import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "core"))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

import cok_mall  # noqa: E402
import cok_store as _store  # noqa: E402
import cok_tasks as _tasks  # noqa: E402
import cok_web  # noqa: E402

FAILED = []


def check(name, cond, detail=""):
    print("  [%s] %s%s" % ("ok" if cond else "FAIL", name,
                           ("  <- " + detail) if (detail and not cond) else ""))
    if not cond:
        FAILED.append(name)
    return cond


class FakeDaemon(object):
    def __init__(self, client=None, date="2026-11-24"):
        self.client = client
        self.events = []
        self.server_now = None          # 让 _game_time_reached 退回本机时间
        self._date = date

    def emit(self, kind, payload):
        self.events.append((kind, payload))

    def ctx(self):
        return {"date": self._date}


def stub_engine(client=None, date="2026-11-24"):
    eng = cok_web.Engine.__new__(cok_web.Engine)
    eng.lock = threading.RLock()
    eng.op_lock = threading.RLock()
    eng.daemon = FakeDaemon(client, date)
    eng.connected = False
    eng.hunter = None
    eng.hunter_client = None
    eng.account_key = "acct-test"
    eng.owner = ""
    eng.names = {}
    eng.disconnected = False
    eng._kick_backoff_until = 0.0
    eng.mall_states = {"ready": {"ok": True}}   # 跳过只读初始化
    eng.mall_auto_buy = {}
    eng.mall_auto_buy_last_note = ""
    eng.mall_auto_buy_last_at = 0
    eng.automation_state = {"rules": {}}
    eng.automation_history = []
    eng.settings = dict(cok_web.Engine.DEFAULT_SETTINGS)
    eng._save_automation_history = lambda: None
    eng._hunter_active = lambda: False
    eng.offline_held = lambda: False
    eng._scan_status = lambda idx=None: {"running": False}
    eng._game_time_reached = lambda hhmm: True
    # Phase 2 独立时钟:计时字段 + 假 args.interval(watchers 周期)。
    class _Args(object):
        interval = 300
    eng.args = _Args()
    eng._loop_tick = 10.0
    eng._watch_next = 0.0
    eng._task_next = {}
    eng._task_skip_reason = {}
    eng._last_work_at = 0.0
    # 运维动作(set-task-config)落盘桩:只记一次,不真写文件。
    eng.settings_seq = {}
    eng._saved = []
    eng._save_settings = lambda: eng._saved.append(dict(eng.settings))
    return eng


def _goods(target_id, price=10, already=0, limit=0):
    return {"targetId": target_id, "name": "货%s" % target_id,
            "price": price, "alreadyBuyTimes": already, "buyTimes": limit}


def _install_mall(eng, goods_list, buy_ok=True):
    """替换 cok_mall.list_mall / buy_mall_item,返回购买记录列表。"""
    buys = []
    eng.daemon.client = object()

    def fake_list(cli, mall_id):
        return {"ok": True, "mallId": str(mall_id), "goods": list(goods_list)}

    def fake_buy(cli, mall_id, target_id, num=1, force_buy=0):
        buys.append((str(mall_id), str(target_id), num))
        if buy_ok:
            return {"ok": True, "costNum": 10}
        return {"ok": False, "errorCode": 350173, "error": "失败"}

    cok_mall.list_mall = fake_list
    cok_mall.buy_mall_item = fake_buy
    return buys


_ORIG_LIST = cok_mall.list_mall
_ORIG_BUY = cok_mall.buy_mall_item


def _restore_mall():
    cok_mall.list_mall = _ORIG_LIST
    cok_mall.buy_mall_item = _ORIG_BUY


def test_mall_spec_is_managed_and_guarded():
    spec = _tasks.REGISTRY.get("mall_auto_buy")
    check("商城任务已注册", spec is not None)
    check("商城是 managed(由 run_task 接管闸门)", spec and spec.managed is True)
    check("商城 guard=True(受全局暂停约束)", spec and spec.guard is True)
    check("商城声明了 08:00 购买时段", spec and spec.not_before == "08:00")


def test_paused_blocks_mall_gate():
    """★ P2 核心: 暂停全部自动化后,商城闸门必须挡住。"""
    eng = stub_engine()
    eng.settings["automationPaused"] = True
    spec = _tasks.REGISTRY["mall_auto_buy"]
    allow, reason = _tasks.gate(eng, spec)
    check("暂停时商城被闸门挡住", allow is False)
    check("原因是已暂停", "暂停" in reason, reason)


def test_notify_mode_blocks_guarded_task():
    eng = stub_engine()
    eng.settings["automationMode"] = "notify"
    allow, reason = _tasks.gate(eng, _tasks.REGISTRY["mall_auto_buy"])
    check("仅提醒模式挡住写任务", allow is False)
    check("原因是仅提醒", "提醒" in reason, reason)


def test_guard_false_exempts_paused_but_not_backoff():
    """guard=False 才豁免 paused/notify;失败退避仍独立生效(修正文档里的 bug)。"""
    eng = stub_engine()
    eng.settings["automationPaused"] = True
    spec = _tasks.TaskSpec(key="probe", label="探针",
                           fn=lambda e: {"ok": True}, guard=False)
    allow, _ = _tasks.gate(eng, spec)
    check("guard=False 时暂停不挡它", allow is True)

    eng2 = stub_engine()
    rule = eng2._automation_rule("probe")
    rule["failures"] = 9
    rule["last_at"] = int(time.time())
    allow2, reason2 = _tasks.gate(eng2, spec)
    check("guard=False 仍受失败退避约束", allow2 is False)
    check("退避原因可读", "退避" in reason2, reason2)


def test_account_busy_blocks_with_reason():
    eng = stub_engine()
    eng._hunter_active = lambda: True
    allow, reason = _tasks.gate(eng, _tasks.REGISTRY["mall_auto_buy"])
    check("打怪占用时被挡", allow is False)
    check("原因点名打怪", "打怪" in reason, reason)


def test_run_task_records_skip_reason_for_mall():
    """★ P2 可观测: 被挡时 run_task 要落一条 skipped+原因,页面才看得到。"""
    eng = stub_engine()
    eng.settings["automationPaused"] = True
    _tasks.run_task(eng, _tasks.REGISTRY["mall_auto_buy"])
    rule = eng._automation_rule("mall_auto_buy")
    check("商城被挡记成 skipped", rule.get("last_result") == "skipped",
          rule.get("last_result"))
    check("skipped 带上原因", "暂停" in (rule.get("last_reason") or ""),
          rule.get("last_reason"))


def test_ledger_key_per_period():
    periods = cok_web.Engine._task_periods("2026-11-24")
    check("daily → 日期", _tasks.ledger_key("daily", periods) == "2026-11-24",
          periods.get("day"))
    check("weekly → ISO 周", _tasks.ledger_key("weekly", periods) == periods["week"],
          periods.get("week"))
    check("monthly → 月份", _tasks.ledger_key("monthly", periods) == "2026-11",
          periods.get("month"))
    check("none → 空串", _tasks.ledger_key("none", periods) == "")
    check("周 / 月 键不同", periods["week"] != periods["month"])


def test_mall_buys_once_then_ledger_blocks():
    """买成功记 done;同周期再跑不重复买。"""
    _store.use_memory()
    eng = stub_engine()
    eng.mall_auto_buy = {"15": [{"targetId": "t1", "enabled": True, "num": 1,
                                 "period": "daily"}]}
    buys = _install_mall(eng, [_goods("t1", price=10, already=0, limit=5)])
    try:
        eng._mall_tick()
        first = len(buys)
        eng._mall_tick()
        second = len(buys)
    finally:
        _restore_mall()
    check("第一轮买了一次", first == 1, "buys=%d" % first)
    check("第二轮账本挡住不重复买", second == 1, "buys=%d" % second)
    led = _store.task_ledger_get("acct-test", "mall_auto_buy", "15_t1", "2026-11-24")
    check("账本记为 done", led and led.get("status") == "done", str(led))


def test_mall_already_at_limit_records_satisfied():
    """★ P4: 服务端说已达上限 → 记 satisfied,不买、本周期不再重试。"""
    _store.use_memory()
    eng = stub_engine()
    eng.mall_auto_buy = {"15": [{"targetId": "t2", "enabled": True, "num": 1,
                                 "period": "daily"}]}
    buys = _install_mall(eng, [_goods("t2", already=5, limit=5)])
    try:
        eng._mall_tick()
    finally:
        _restore_mall()
    check("已达上限不购买", len(buys) == 0, "buys=%d" % len(buys))
    led = _store.task_ledger_get("acct-test", "mall_auto_buy", "15_t2", "2026-11-24")
    check("记为 satisfied", led and led.get("status") == "satisfied", str(led))


def test_mall_buy_failure_not_recorded():
    """购买失败不写账本 ⇒ 下一轮还能再试(不变量 I5)。"""
    _store.use_memory()
    eng = stub_engine()
    eng.mall_auto_buy = {"15": [{"targetId": "t3", "enabled": True, "num": 1,
                                 "period": "daily"}]}
    buys = _install_mall(eng, [_goods("t3", already=0, limit=5)], buy_ok=False)
    try:
        eng._mall_tick()
        eng._mall_tick()
    finally:
        _restore_mall()
    check("失败后下一轮仍会重试", len(buys) == 2, "buys=%d" % len(buys))
    led = _store.task_ledger_get("acct-test", "mall_auto_buy", "15_t3", "2026-11-24")
    check("失败不写账本", led is None, str(led))


def test_mall_weekly_vs_daily_period_key():
    """选 weekly 的条目,账本键是 ISO 周,不是日 ⇒ 一周内只买一次。"""
    _store.use_memory()
    eng = stub_engine()
    eng.mall_auto_buy = {"15": [{"targetId": "tw", "enabled": True, "num": 1,
                                 "period": "weekly"}]}
    _install_mall(eng, [_goods("tw", already=0, limit=5)])
    try:
        eng._mall_tick()
    finally:
        _restore_mall()
    periods = cok_web.Engine._task_periods("2026-11-24")
    led_week = _store.task_ledger_get("acct-test", "mall_auto_buy", "15_tw",
                                      periods["week"])
    led_day = _store.task_ledger_get("acct-test", "mall_auto_buy", "15_tw",
                                     "2026-11-24")
    check("周期键记在 ISO 周上", led_week and led_week.get("status") == "done",
          str(led_week))
    check("不会误记到日期键上", led_day is None, str(led_day))


def test_mall_waits_before_window():
    """未到 08:00: 不购买、不写账本(避免把新一天提前标 satisfied)。"""
    _store.use_memory()
    eng = stub_engine()
    eng._game_time_reached = lambda hhmm: False
    eng.mall_auto_buy = {"15": [{"targetId": "t4", "enabled": True, "num": 1,
                                 "period": "daily"}]}
    buys = _install_mall(eng, [_goods("t4", already=0, limit=5)])
    try:
        r = eng._mall_tick()
    finally:
        _restore_mall()
    check("未到时段不购买", len(buys) == 0, "buys=%d" % len(buys))
    check("返回 waiting 状态", r.get("status") == "waiting", str(r))
    led = _store.task_ledger_get("acct-test", "mall_auto_buy", "15_t4", "2026-11-24")
    check("未到时段不写账本", led is None, str(led))


def test_non_managed_task_equivalent_to_safe_tick():
    eng = stub_engine()
    calls = []
    eng._safe_tick = lambda fn, *a, **k: calls.append(getattr(fn, "__name__", "?"))
    spec = _tasks.TaskSpec(key="x", label="x", fn=lambda e: None, managed=False)
    _tasks.run_task(eng, spec)
    check("非 managed 任务走 _safe_tick", len(calls) == 1, "calls=%d" % len(calls))
    check("非 managed 不额外记账",
          eng._automation_rule("x").get("last_result") == "waiting")


# ---------------- Phase 2 独立时钟(_loop 节拍) ----------------

def test_due_work_all_due_when_fresh():
    """刚起来(所有 next=0): watchers 该拉, 全部任务到期。"""
    eng = stub_engine()
    want_watch, due = eng._due_work(1000.0)
    check("刚起来 watchers 到期", want_watch is True)
    keys = [s.key for s in due]
    check("8 个任务全部到期", len(keys) == len(_tasks.REGISTRY),
          "due=%d" % len(keys))
    check("顺序与注册表一致", keys == list(_tasks.REGISTRY.keys()), str(keys))


def test_advance_then_nothing_due():
    """做完一跳并推进后, 不到间隔时再看 ⇒ 什么都不到期(该睡 tick)。"""
    eng = stub_engine()
    now = 1000.0
    want_watch, due = eng._due_work(now)
    eng._advance_schedule(now, want_watch, due)
    # 100 秒后(< interval 300 且 < every 300)
    w2, d2 = eng._due_work(now + 100)
    check("watchers 未到期", w2 is False)
    check("任务未到期", len(d2) == 0, "due=%d" % len(d2))
    # 到 300 秒后重新到期
    w3, d3 = eng._due_work(now + 300)
    check("满间隔后 watchers 再到期", w3 is True)
    check("满间隔后任务再到期", len(d3) == len(_tasks.REGISTRY))


def test_occupied_does_not_advance_due_time():
    """★ Phase 2 核心: 被占用让路而没做 ⇒ 到期时刻不前移, 下一跳仍到期。"""
    eng = stub_engine()
    now = 1000.0
    want_watch, due = eng._due_work(now)
    check("先确认有任务到期", len(due) > 0)
    # 模拟 _poll_once 返回"让出账号": _loop 不会调 _advance_schedule。
    # 占用解除后(哪怕只过了 1 秒), 同样这批任务仍然到期, 立刻补跑。
    w2, d2 = eng._due_work(now + 1)
    check("1 秒后 watchers 仍到期(没被前移)", w2 is True)
    check("1 秒后任务仍全部到期(没被前移)", len(d2) == len(due),
          "due=%d" % len(d2))


def test_independent_clocks_watch_vs_task():
    """watchers 与任务各走各的时钟: 可以只到期一边。"""
    eng = stub_engine()
    now = 2000.0
    # watchers 还没到, 但某个任务到了
    eng._watch_next = now + 200
    eng._task_next = {k: now + 200 for k in _tasks.REGISTRY}
    eng._task_next["mall_auto_buy"] = now - 1    # 只有商城到期
    want_watch, due = eng._due_work(now)
    check("watchers 未到期", want_watch is False)
    keys = [s.key for s in due]
    check("只有到期的那个任务入列", keys == ["mall_auto_buy"], str(keys))


def test_paused_task_excluded_and_advanced():
    """暂停全部自动化: guard 任务从 due 里排除, 且推进到期时刻(不每 10s 重判)。"""
    eng = stub_engine()
    eng.settings["automationPaused"] = True
    now = 1000.0
    want_watch, due = eng._due_work(now)
    keys = [s.key for s in due]
    check("暂停时商城(guard)不在 due 里", "mall_auto_buy" not in keys, str(keys))
    check("被设置层否掉的任务已推进到期时刻",
          eng._task_next.get("mall_auto_buy", 0) > now,
          str(eng._task_next.get("mall_auto_buy")))


# ---------------- 运维动作 set-task-config(停用/改间隔) ----------------

def test_set_task_config_disable_and_reenable():
    eng = stub_engine()
    r = eng._set_task_config({"key": "alliance_tick", "disabled": True})
    check("停用返回 ok", r.get("ok") is True)
    check("停用写进 taskDisabled", "alliance_tick" in eng.settings["taskDisabled"])
    check("落盘被调用", len(eng._saved) >= 1)
    # gate 应当据此挡住
    allow, reason = _tasks.gate(eng, _tasks.REGISTRY["alliance_tick"])
    check("停用后 gate 挡住", allow is False)
    check("原因是已停用", "停用" in reason, reason)
    # 再启用
    r2 = eng._set_task_config({"key": "alliance_tick", "disabled": False})
    check("重新启用后移出 taskDisabled",
          "alliance_tick" not in eng.settings["taskDisabled"])
    check("启用后 gate 放行(联盟只读, 不受暂停影响)",
          _tasks.gate(eng, _tasks.REGISTRY["alliance_tick"])[0] is True)


def test_set_task_config_override_interval():
    eng = stub_engine()
    r = eng._set_task_config({"key": "welfare_tick", "every": 600})
    check("改间隔返回 ok", r.get("ok") is True)
    check("间隔覆盖写入 settings",
          eng.settings["taskIntervalOverrides"].get("welfare_tick") == 600)
    check("task_interval 反映覆盖值",
          _tasks.task_interval(eng, _tasks.REGISTRY["welfare_tick"]) == 600)
    # 清除覆盖(every=0)回到默认
    eng._set_task_config({"key": "welfare_tick", "every": 0})
    check("清除覆盖后回默认 300",
          _tasks.task_interval(eng, _tasks.REGISTRY["welfare_tick"]) == 300)


def test_set_task_config_clamps_and_rejects():
    eng = stub_engine()
    eng._set_task_config({"key": "mall_auto_buy", "every": 1})
    check("间隔下限夹到 10 秒",
          eng.settings["taskIntervalOverrides"].get("mall_auto_buy") == 10)
    r = eng._set_task_config({"key": "不存在的任务", "disabled": True})
    check("未知任务被拒", r.get("ok") is False)


def test_scheduler_tasks_snapshot_shape():
    eng = stub_engine()
    eng.settings["taskDisabled"] = ["alliance_tick"]
    eng.settings["taskIntervalOverrides"] = {"welfare_tick": 600}
    tasks = eng._scheduler_tasks()
    check("覆盖了全部注册任务", len(tasks) == len(_tasks.REGISTRY))
    by = {t["key"]: t for t in tasks}
    check("停用项 disabled=True", by["alliance_tick"]["disabled"] is True)
    check("覆盖项 every=600", by["welfare_tick"]["every"] == 600)
    check("商城标注为写操作", by["mall_auto_buy"]["write"] is True)


def main():
    tests = [
        test_mall_spec_is_managed_and_guarded,
        test_paused_blocks_mall_gate,
        test_notify_mode_blocks_guarded_task,
        test_guard_false_exempts_paused_but_not_backoff,
        test_account_busy_blocks_with_reason,
        test_run_task_records_skip_reason_for_mall,
        test_ledger_key_per_period,
        test_mall_buys_once_then_ledger_blocks,
        test_mall_already_at_limit_records_satisfied,
        test_mall_buy_failure_not_recorded,
        test_mall_weekly_vs_daily_period_key,
        test_mall_waits_before_window,
        test_non_managed_task_equivalent_to_safe_tick,
        test_due_work_all_due_when_fresh,
        test_advance_then_nothing_due,
        test_occupied_does_not_advance_due_time,
        test_independent_clocks_watch_vs_task,
        test_paused_task_excluded_and_advanced,
        test_set_task_config_disable_and_reenable,
        test_set_task_config_override_interval,
        test_set_task_config_clamps_and_rejects,
        test_scheduler_tasks_snapshot_shape,
    ]
    for fn in tests:
        print("== %s ==" % fn.__name__)
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            FAILED.append("%s 抛异常: %s" % (fn.__name__, e))
    if FAILED:
        print("\n❌ 失败 %d 项:" % len(FAILED))
        for name in FAILED:
            print("  - %s" % name)
        return 1
    print("\n✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
