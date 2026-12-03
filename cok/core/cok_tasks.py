#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定时任务调度层(声明式注册表 + 统一闸门 + 幂等账本)。

设计见 docs/SCHEDULER.md。这一层只管「**何时做 / 能否做 / 记不记账**」,
**不管做哪些子动作** —— 子动作编排仍归各业务模块(港口/天空/商城…)。

为什么要它:在此之前所有"定时任务"都是后台轮询 `_poll_locked` 的尾巴,
加一个任务就要在那条尾巴上再手写一遍守卫/去重/日志。最典型的坑:商城
`_mall_tick` 是唯一**漏掉全局闸门**的自动规则 —— "暂停全部自动化"对它无效,
照买不误(P2)。把闸门收成一个 `gate()`、默认开启、豁免要显式声明之后,
这类"忘了加守卫"的 bug 在结构上就不可能再发生。

分工(重要,改之前先读):
  * `TaskSpec`   —— 一条**声明**(key/label/间隔/周期/是否写/是否受闸门约束…)。
  * `REGISTRY`   —— 所有任务的静态表,引擎启动时就在。
  * `gate()`     —— 唯一的"能不能做"决策,**必须输出原因**(页面和日志都靠它)。
  * `run_task()` —— 过闸门 → (managed 任务)抢锁执行 → 记账。
  * `ledger_key()` / 账本 —— "这个周期的目标达成没有",落库,重启不重复。

Phase 1 的关键取舍:港口/天空/福利/积分/联盟/领地这 7 个 tick **本来就在
自己体内**按各自的子开关(如 dockAutoReward / dockAutoSend 两个独立开关)
调 `_automation_allowed` + `_automation_record`。强行把它们塞进一个单 key 的
闸门会改掉"每个子开关各自可观测"的语义。所以给 `TaskSpec` 一个 `managed`
标志:
  * `managed=False`(默认,那 7 个)—— `run_task` 只负责**安全地调一次** fn,
    闸门/记账仍由 tick 体内自理,**行为与改造前逐字节一致**。
  * `managed=True`(商城)—— `run_task` 接管闸门 + 记账,顺手修掉 P2。
"""

import time
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass(frozen=True)
class TaskSpec:
    key: str                        # 稳定 id: settings / ledger / 页面都用它
    label: str                      # 页面显示名
    fn: Callable                    # 执行体: (engine) -> dict | None
    every: int = 300                # 检查间隔(秒)
    enabled_key: str = ""           # settings 里的开关键;空 = 任务体自己判断
    write: bool = False             # 是否写游戏数据
    guard: bool = True              # 是否受全局暂停 / notify 约束(默认受约束)
    period: str = "daily"           # 幂等周期: daily / weekly / monthly / none
    needs_connection: bool = True   # 执行时是否需要活连接
    not_before: str = ""            # 时段约束 "HH:MM"(游戏服刷新之后才做)
    timeout: int = 120              # 单次执行超时(秒,预留给 Phase 2 调度器)
    managed: bool = False           # run_task 是否接管闸门+记账(见模块 docstring)


#: 全局注册表。顺序即执行顺序(与改造前 `_poll_locked` 尾部的调用顺序一致)。
REGISTRY: "dict[str, TaskSpec]" = {}


def task(spec: TaskSpec) -> TaskSpec:
    """把一条声明登记进注册表。重复 key 直接覆盖(便于测试重载)。"""
    REGISTRY[spec.key] = spec
    return spec


def task_fn(label, fn):
    """把 `lambda eng: ...` 包成**有名字**的函数。

    ⚠️ 2026-11-25: 注册表里的任务原先全是裸 lambda, `__name__` 是 `<lambda>`,
    任务一炸日志只说 "[!] <lambda> 失败: ..." —— 线上排障时完全看不出是哪个
    任务(当时 8 个任务轮流出错, 刷了 8202 行同一个 `<lambda>`)。
    ⇒ 这里统一包一层, 名字 = 任务显示名, 日志立刻可读。
    """
    def wrapper(eng):
        return fn(eng)
    wrapper.__name__ = label
    wrapper.__doc__ = fn.__doc__
    return wrapper


def ledger_key(period: str, periods: dict) -> str:
    """按周期取账本键。`periods` 来自 `Engine._task_periods(server_date)`:
    `{"day": "2026-11-24", "week": "2026-W47", "month": "2026-11"}`。

    period="none" 返回空串 —— 账本里 period_key='' 表示"只要做过一次就不再做"。
    """
    periods = periods or {}
    return {
        "daily": periods.get("day", ""),
        "weekly": periods.get("week", ""),
        "monthly": periods.get("month", ""),
        "none": "",
    }.get(str(period or "daily"), periods.get("day", ""))


def _account_busy_reason(engine) -> str:
    """账号侧占用(打怪/扫描/离线/被踢/断开)时返回原因,空 = 账号空闲可用。

    这几项"不是故障",只是"此刻轮不到定时任务碰连接"。出处见
    docs/SCHEDULER.md §3.3 与 cok_engine.py 对应行号。
    """
    try:
        if engine._hunter_active():
            return "自动打怪占用连接"
    except Exception:  # noqa: BLE001
        pass
    try:
        if engine.offline_held():
            return "已按住离线"
    except Exception:  # noqa: BLE001
        pass
    if getattr(engine, "disconnected", False):
        return "用户已断开"
    if time.time() < float(getattr(engine, "_kick_backoff_until", 0) or 0):
        return "被踢下线退避中"
    try:
        if engine._scan_status().get("running"):
            return "全图扫描占用账号"
    except Exception:  # noqa: BLE001
        pass
    return ""


def gate(engine, spec: TaskSpec) -> "tuple[bool, str]":
    """统一闸门:返回 (allow, reason)。**reason 必须有信息量**。

    `guard=True`(默认)才受"全局暂停 / 仅提醒模式"约束;想豁免必须在声明里
    显式写 `guard=False` 并注明理由。⇒ P2 那种"忘了加守卫"在结构上不可能再发生。

    ⚠️ 这里把"连续失败退避"**单独**判,不再借道 `_automation_allowed`——
    因为后者把 paused/notify 也一起判了,会让 `guard=False` 的豁免形同虚设
    (想跳过 notify 却仍被 notify 挡住)。
    """
    # 1) 全局闸门(仅对 guard=True 生效)
    if spec.guard:
        if engine.settings.get("automationPaused"):
            return False, "已暂停全部自动化"
        if engine.settings.get("automationMode") == "notify":
            return False, "仅提醒模式，不会写入游戏"

    # 2) 用户手动停用(settings.taskDisabled 里列了这个 key)
    disabled = engine.settings.get("taskDisabled") or []
    if isinstance(disabled, (list, tuple, set)) and spec.key in disabled:
        return False, "任务已停用"

    # 3) 任务自身开关(enabled_key 为空表示"由任务体自己判断")
    if spec.enabled_key and not engine.settings.get(spec.enabled_key):
        return False, "规则未开启"

    # 4) 连续失败退避(沿用 _automation_rule 的 failures/last_at,但不碰 paused/notify)
    try:
        rule = engine._automation_rule(spec.key)
        limit = max(1, int(engine.settings.get("automationMaxFailures") or 3))
        backoff = max(1, int(engine.settings.get("automationBackoffMinutes") or 15)) * 60
        if (int(rule.get("failures") or 0) >= limit
                and time.time() - int(rule.get("last_at") or 0) < backoff):
            return False, "连续失败，正在退避 %d 分钟" % (backoff // 60)
    except Exception:  # noqa: BLE001
        pass

    # 5) 账号侧占用
    busy = _account_busy_reason(engine)
    if busy:
        return False, busy
    return True, ""


def task_interval(engine, spec: TaskSpec) -> int:
    """用户可在 settings.taskIntervalOverrides 覆盖某个任务的间隔。"""
    overrides = engine.settings.get("taskIntervalOverrides") or {}
    try:
        v = int(overrides.get(spec.key))
        if v > 0:
            return v
    except (TypeError, ValueError):
        pass
    return int(spec.every)


def wants_run(engine, spec: TaskSpec) -> bool:
    """仅看**设置层**(不碰账号占用/失败退避)判断这个任务此刻值不值得尝试。

    调度循环用它决定"要不要为这个到期任务连一次游戏服":全局暂停 / 仅提醒
    (对 guard 任务)/ 用户停用 / 规则开关关 —— 这些都是静态的、不需要连接就能
    判定的,命中就别连(否则会每 `every` 秒连一次只为记一条 skip,白费流量)。

    account-busy / 失败退避这类"此刻轮不到"的判断仍留给 `gate()`:它们会变化,
    且占用解除后要立刻补跑,不能在这里把任务排除掉。
    """
    if spec.guard:
        if engine.settings.get("automationPaused"):
            return False
        if engine.settings.get("automationMode") == "notify":
            return False
    disabled = engine.settings.get("taskDisabled") or []
    if isinstance(disabled, (list, tuple, set)) and spec.key in disabled:
        return False
    if spec.enabled_key and not engine.settings.get(spec.enabled_key):
        return False
    return True


def run_task(engine, spec: TaskSpec):
    """执行一个任务。

    managed=False(港口/天空/福利/积分/联盟/领地):闸门与记账在 tick 体内自理,
    这里只"安全地调一次",行为与改造前一致(用引擎的 `_safe_tick` 吞异常)。

    managed=True(商城):这里接管闸门 + 记账(修 P2)。
    """
    if not spec.managed:
        # ⚠️⚠️ **2026-11-25 修(线上瘫了 24 小时)**:
        #   `_safe_tick` 内部是 `fn(*args, **kw)` —— **不传 engine**。
        #   改造前这里传的是**绑定方法** `self._dock_tick`(自带 self), 所以没事;
        #   改成声明式注册表后 fn 变成 `lambda eng: ...`(要 engine),
        #   少传一个参数 ⇒ **每个非 managed 任务每轮都抛**
        #   "missing 1 required positional argument: 'eng'"。
        #   ⇒ 线上港口/天空之境/福利/积分/联盟/领地/面板 7 个自动任务
        #     从 11-24 11:29 调度层上线起就全瘫了(日志里 8202 行 `<lambda> 失败`),
        #     只有商城(managed=True, 直接 `spec.fn(engine)`)还在跑。
        #   ⇒ 这里**显式把 engine 传进去**。
        return engine._safe_tick(spec.fn, engine)

    allow, reason = gate(engine, spec)
    if not allow:
        engine._automation_record(spec.key, "skipped",
                                  "%s未执行" % spec.label, reason)
        return None
    try:
        r = spec.fn(engine) or {}
    except Exception as e:  # noqa: BLE001
        print("[!] 任务 %s 执行异常: %s" % (spec.key, str(e)[:160]))
        engine._automation_record(spec.key, "failed", "%s 执行异常" % spec.label,
                                  str(e)[:160])
        return None
    if not isinstance(r, dict):
        return r
    # 任务体可能什么都没做(没配置启用项):用 silent 跳过记账,别刷屏。
    if r.get("silent"):
        return r
    status = "success" if r.get("ok", True) else "failed"
    engine._automation_record(spec.key, status,
                              r.get("note") or spec.label, r.get("error") or "")
    return r


def register_default_tasks():
    """登记现有 8 个 tick。**fn 仍调用原来的 `_xxx_tick`,内部逻辑一行不改。**

    顺序与改造前 `_poll_locked` 尾部一致(港口→天空→福利→积分→商城→联盟→领地→面板)。
    """
    REGISTRY.clear()
    task(TaskSpec(key="dock_tick", label="港口",
                  fn=task_fn("港口", lambda eng: eng._dock_tick()),
                  every=300, write=True))
    task(TaskSpec(key="sky_tick", label="天空之境",
                  fn=task_fn("天空之境", lambda eng: eng._sky_tick()),
                  every=300, write=True))
    task(TaskSpec(key="welfare_tick", label="福利中心",
                  fn=task_fn("福利中心", lambda eng: eng._welfare_tick()),
                  every=300, write=True))
    task(TaskSpec(key="score_tick", label="积分商城",
                  fn=task_fn("积分商城", lambda eng: eng._score_tick()),
                  every=300, write=True))
    # 商城:唯一 managed 任务 —— run_task 给它套上闸门(修 P2),
    # 幂等/周期/时段都在 _mall_tick 体内靠账本实现。
    task(TaskSpec(key="mall_auto_buy", label="商城自动购买",
                  fn=task_fn("商城自动购买", lambda eng: eng._mall_tick()),
                  every=300, write=True,
                  period="daily", not_before="08:00", managed=True))
    task(TaskSpec(key="alliance_tick", label="联盟面板",
                  fn=task_fn("联盟面板", lambda eng: eng._alliance_tick()),
                  every=300, period="none", write=False))
    task(TaskSpec(key="assist_auto_tick", label="领地一键完成",
                  fn=task_fn("领地一键完成", lambda eng: eng._assist_auto_tick()),
                  every=300, write=True))
    task(TaskSpec(key="assist_panel_tick", label="一键完成面板",
                  fn=task_fn("一键完成面板", lambda eng: eng._assist_panel_tick()),
                  every=300, period="none", write=False))
    # ★ 保护罩「快到期自动续时」(2026-11-25): 定时检查罩的剩余时间,
    #   低于用户阈值就自动用背包里的保护罩道具续上。
    #   间隔默认 60 秒 —— 用户报"快到期了不自动续"的根因就是 300 秒太疏:
    #   罩只剩 1 分钟时, 要干等到下一个 5 分钟跳点才续, 罩早就掉了。
    #   一条 show.status.item 只读、极轻, 1 分钟一跳没有压力。
    #   ⚠️ managed=False: 闸门与记账在 tick 体内自理(跟其它 tick 同构)——
    #   这个任务是"按需续时"(不是每天一次), 用 daily 账本会把第二天挡掉。
    task(TaskSpec(key="shield_refresh_tick", label="保护罩自动续时",
                  fn=task_fn("保护罩自动续时", lambda eng: eng._shield_refresh_tick()),
                  every=60,
                  enabled_key="shieldAutoRefresh", write=True,
                  period="none", managed=False))
    return REGISTRY
