# 定时任务调度层(Scheduler)—— 设计方案

> 状态:**Phase 0/1/2/3/4 已实施** · 2026-11-24 · 区服 2223 · 线上 111.229.48.195 实测支撑
>
> 目标:把「定时任务」从**轮询的副产品**升级成**一等公民**,让加新任务从
> "改 `_poll_locked` + 自己写一遍守卫/去重/日志" 变成 "加一条声明"。
>
> **实施进度(2026-11-24)**
> - ✅ Phase 0 地基:`cok/core/cok_tasks.py`(`TaskSpec`/`REGISTRY`/`task()`/`gate()`/`run_task()`/`ledger_key()`);`task_ledger` 表 + 读写(`cok_store.task_ledger_get/set/list`)。
> - ✅ Phase 1 注册表 + 闸门:8 个 tick 已注册,`fn` 仍调原 `_xxx_tick`;`_poll_locked` 尾部改成 `_run_registry_tasks()`;**商城接入 gate(修 P2)**。
> - ✅ Phase 2 独立时钟(**方案 B:不加线程**):`_loop` 从"睡满 interval"改成每 `_loop_tick`(10s)醒一次,watchers 与每个任务**各记各的到期时刻**(`_due_work`/`_advance_schedule`/`_sleep_tick`);`_poll_locked` 拆出 `_poll_watchers`,`_poll_once(want_watch, due_specs)` 让两者各走各的时钟。被占用(打怪/扫描/App 在线)让路时**到期时刻不前移**,占用一解除 ≤10s 就补跑(修 P1),仍是单线程单连接。
> - ✅ Phase 3 持久化账本 + 真周期:商城去重从内存 `setattr` 改为 `task_ledger`;daily/weekly/monthly 用不同 `period_key`,重启不重复买。
> - ✅ Phase 4:`not_before="08:00"` + "已达上限记 `satisfied`(降噪)";`taskIntervalOverrides`/`taskDisabled` **后端已读 + 页面已接线**——看板「定时任务」卡片底部的「任务设置」区每个任务一行(启用/停用开关 + 间隔输入),走纯本地动作 `set-task-config`(只写 settings,不连游戏服),下一调度跳(≤10s)即生效。
> - ✅ 可观测看板(只读):看板页新增「定时任务」卡片(`renderSchedule`),按时间倒序显示**后台自动触发了什么 / 结果如何 / 为什么没做**;数据搭 `/api/state` 的 `automation` 块(新增 `labels` 规则键→中文名),不新增端点、不碰 `/api/action`。运维操作(停用/改间隔)留给后续后台管理。
> - ✅ 运维控件(页面可操作):看板「任务设置」区,停用/启用 + 改间隔即时写回 `settings` 并落盘(`set-task-config` → `taskDisabled`/`taskIntervalOverrides`)。数据与写动作都搭现有 `/api/state` + `/api/action`,不新增端点。
> - 回归:`cok/tests/test_scheduler.py`(22 个用例,含 Phase 2 时钟不变量 + `set-task-config`)、`cok/tests/test_webui_schedule.py`(node 沙箱渲染)、`cok/tests/e2e_schedule_board.py`(Playwright 真浏览器端到端:流水表 + 任务设置区 + 截图)全绿;全量离线用例(49 项)无新增失败。
>
> **实施时相对本设计稿的两处修正**
> 1. `gate()` 的失败退避**单独**判,不再借道 `_automation_allowed`——后者会连 paused/notify 一起判,使 `guard=False` 的豁免形同虚设。
> 2. `TaskSpec` 增加 `managed` 标志。港口/天空/福利/积分/联盟/领地这 6 个 tick **本来就在体内**按各自的子开关(如 `dockAutoReward`/`dockAutoSend`)自理闸门与记账;`managed=False` 让 `run_task` 对它们等价于老的 `_safe_tick(fn)`,**逐行为对齐**。只有商城是 `managed=True`,由 `run_task` 接管闸门(修 P2)。
>
> **Phase 2 为何选"方案 B(不加线程)"而非文档原案的独立 Scheduler 线程**
> 单账号受"同账号只允许一条连接"约束,任务与拉 watchers **必须串行**,独立线程拿不到并发收益,却要靠额外的 `_task_lock` 去防自己和 `_loop` 争同一条连接造成的 connect/disconnect 抖动与互踢。方案 B 把 `_loop` 的节拍从 300s 改成 10s,用 per-item 到期时刻实现同样的"独立时钟 + ≤10s 补跑",**零新增线程、零新增锁**,严格更简单、更安全。账号之间本就各有一个 `_loop` 线程,天然并行,不受影响。

---

## 一、为什么现在要动

### 1.1 现状:任务是怎么跑的

所有"定时任务"目前都是**后台轮询的尾巴**,没有独立的调度器:

```
Engine._loop                     (cok_engine.py:2928)   每账号一个线程, 睡 interval(默认 300s)
  └─ _poll_once                  (cok_engine.py:1513)   拿 op_lock + 跨进程账号锁
       └─ _poll_locked           (cok_engine.py:1749)   连游戏服 → daemon.poll_once(拉 watchers)
            ├─ 自动签到 / 自动开罩 / webhook
            └─ 顺风车的一串 tick   (cok_engine.py:1849-1867)
                 _safe_tick(self._dock_tick)        # 港口
                 _safe_tick(self._sky_tick)         # 天空之境
                 _safe_tick(self._welfare_tick)     # 福利中心
                 _safe_tick(self._score_tick)       # 积分商城
                 _safe_tick(self._mall_tick)        # 商城自动购买
                 _safe_tick(self._alliance_tick)    # 联盟面板
                 _safe_tick(self._assist_auto_tick) # 领地一键完成
                 _safe_tick(self._assist_panel_tick)# 一键完成面板
```

⇒ **任务的触发时机 = 轮询时机**。轮询不跑, 任务就不跑; 轮询被挡, 任务全被连坐。

### 1.2 六个具体问题(每条都有证据)

| # | 问题 | 证据 |
|---|---|---|
| P1 | **调度与连接生命周期耦合** | 自动打怪占用连接时 `_poll_once` 直接返回「自动打怪占用连接, 已让出账号, 已跳过本轮」(`cok_engine.py:1534`) ⇒ **整轮 tick 全部不执行**。线上实测 2026-11-24: 打怪 07:20→08:46, 这 86 分钟内商城自动购买 **0 次触发**; 打怪一停, 08:52:24 下一轮立刻补买 |
| P2 | **闸门不统一** | 签到/开罩/港口/天空/福利/联盟/领地/积分 都先查 `_automation_allowed`(`cok_engine.py:1371`), **唯独 `_mall_tick`(`cok_engine.py:2199`)没查** ⇒ "暂停全部自动化"或切 notify 模式, 商城照样买 |
| P3 | **幂等三套并行, 语义不一** | ① 内存 `setattr(self, "mall_buy_<mall>_<target>")`(`cok_engine.py:2249/2288`, **重启即丢**) ② settings 落盘 `assistAutoLastDay`(`cok_engine.py:2444`) ③ `_task_periods`(`cok_engine.py:1110`, 只给统计用)。⇒ 商城去重重启后失效, 且 **`period` 的 weekly/monthly 根本没实现**(只比 `day` 字符串) |
| P4 | **每轮全量跑, 没有 per-task 间隔** | 一轮仅 8 个 tick 就 ~55 次游戏服请求(福利 30 + 港口 8 + 天空 5 + 商城 3 + 积分 3 + 联盟 3 + 领地 3), 还没算 watchers。**任务数线性增长 ⇒ 轮询线性变重 ⇒ 周期线性变长**。只有 `_alliance_tick`(`:2324`, 60s)和 `_assist_panel_tick`(`:2394`, 300s)自己加了节流 |
| P5 | **观测不统一** | `_safe_tick`(`cok_engine.py:1997`)吞异常只 `print` 一行; 有些任务走 `_automation_record`(`:1317`), 有些不走 ⇒ 线上排障只能翻 journal, 页面看不到"为什么没做" |
| P6 | **配置写死在代码里** | 间隔/周期散在类常量里, 用户改不了; UI 上有「每天/每周/每月」下拉(`cok_webui.js:1711`), 但后端 weekly/monthly 无实现 ⇒ **UI 承诺了后端没做的功能** |

### 1.3 成本曲线

| 任务数 | 每轮游戏服请求 | 轮询周期(实测) | 备注 |
|---|---|---|---|
| 8(现状) | ~55 + watchers | 300s | 一轮全部跑 |
| 15 | ~100 + watchers | 300s | 轮询变慢, 实际周期 > 300s |
| 30 | ~200 + watchers | 600s+ | 开始明显挤占账号在线时间 |

⇒ **"再往 `_poll_locked` 尾部堆 tick" 这条路是死的**。

---

## 二、目标与非目标

### 2.1 目标

1. **加任务 = 加一条声明 + 一个执行体**, 不改调度主循环。
2. **任务的时钟独立于轮询** —— 轮询被挡/变慢, 不影响任务的到期判断; 打怪结束后任务**立刻补跑**, 不必等下一轮。
3. **闸门统一且默认开启** —— 想豁免必须显式声明, 杜绝 P2 那种漏网。
4. **幂等持久化且周期真实** —— 重启不丢; daily/weekly/monthly 三种周期都正确。
5. **每个任务在页面上可观测** —— 上次执行、下次执行、为什么没做、失败几次。
6. **单账号一次只占一条游戏服连接** —— 与服务端"同账号单连接"限制一致, 不引入互踢。

### 2.2 非目标(明确不做)

| 不做 | 理由 |
|---|---|
| 引入 Celery / Redis / 消息队列 | 单机多账号、每账号几十条规则, 量级远达不到需要外部中间件; 换来的是部署与运维复杂度, 收益≈0。**进程内调度器 + DB 账本就够** |
| 做"任务编排 DSL" | 游戏里那个「一键完成」本身就是**客户端逐项发各自的命令**, 不是一条总命令(见 `docs/ASSIST.md`)。框架只管**何时做/能否做/记不记账**, **不管做哪些子动作** —— 子动作编排仍归各模块 |
| 让任务并发跑 | 游戏服同账号只允许一条连接, 并发只会互踢。**每账号单 worker 串行** |
| 改动任务本身的业务逻辑 | 本次只重构**调度外壳**, 各 tick 内部逻辑一行不改(见 §7 不变量) |
| 精确到秒的定时 | 引擎是"轮询式"的, 服务端数据也是"刷新式"的; 精确调度是伪需求, 用 `every` + `not_before` 表达即可 |

---

## 三、目标架构

### 3.0 总览

```
┌─────────────────────────────────────────────────────────────┐
│ TaskRegistry  声明式注册表(静态)                             │
│   key / label / fn / every / write / guard / period / ...   │
└───────────────┬─────────────────────────────────────────────┘
                │ 引擎启动时构建; settings 决定 enabled
                ▼
┌─────────────────────────────────────────────────────────────┐
│ Scheduler  每账号一个, 独立线程, tick=10s                   │
│   · 到期判断只看"自己的时钟" + 游戏服日期                     │
│   · 到期 → 入队 → worker 串行执行                            │
│   · 被 gate 挡住 → 记"跳过:原因" → 下个周期再试              │
└───────────────┬─────────────────────────────────────────────┘
                │ 执行前先过 gate
                ▼
┌─────────────────────────────────────────────────────────────┐
│ gate(spec) → (allow, reason)                                │
│   全局暂停 / notify / 任务开关 / 失败退避 /                   │
│   账号占用(打怪·扫描·其它工具) / 离线按住 / 被踢退避          │
└───────────────┬─────────────────────────────────────────────┘
                │ allow
                ▼
┌─────────────────────────────────────────────────────────────┐
│ Runner  拿 op_lock + 跨进程账号锁 → 执行 → 记账              │
│   · 复用 daemon.client(搭车) 或自己 ensure_connection()      │
│   · 结果写 _automation_record + task_ledger                  │
└─────────────────────────────────────────────────────────────┘
```

### 3.1 任务注册表(`TaskSpec`)

新增任务只需两样东西:**一条声明** + **一个执行体**。

```python
# cok/core/cok_tasks.py(新文件)
from dataclasses import dataclass, field
from typing import Callable, Optional

@dataclass(frozen=True)
class TaskSpec:
    key: str                       # 稳定 id: settings / ledger / 页面都用它
    label: str                     # 页面显示名
    fn: Callable                   # 执行体: (engine) -> dict
    every: int = 300               # 检查间隔(秒)
    enabled_key: str = ""          # 读 settings 的哪个键决定开关(空=总是跑)
    write: bool = False            # 写操作(会改游戏数据)
    guard: bool = True             # 是否走 gate() —— 默认 True, 豁免要显式写
    period: str = "daily"          # 幂等周期: daily / weekly / monthly / none
    needs_connection: bool = True  # 执行时是否需要活连接
    not_before: str = ""           # 时段约束 "HH:MM"(游戏服刷新之后才做)
    timeout: int = 120             # 单次执行超时(秒)

REGISTRY: dict[str, TaskSpec] = {}

def task(spec: TaskSpec):
    REGISTRY[spec.key] = spec
    return spec
```

注册示例(把现有 8 个 tick 搬进来):

```python
@task(TaskSpec(
    key="mall_auto_buy", label="商城自动购买",
    fn=lambda eng: eng._mall_tick(),
    every=300, enabled_key="", write=True, guard=True,
    period="daily", not_before="08:00",
))
def _t_mall():
    ...
```

> ⚠️ `enabled_key=""` 表示"只要 `mallAutoBuy` 里有 enabled 项就跑"(由任务体自己判断)。
> 需要独立开关的任务(如 `autoWelfare`)直接填 `enabled_key="autoWelfare"`。

### 3.2 调度器(独立时钟)

```python
class Scheduler:
    """每账号一个。**只管时钟**, 不管连接 —— 连接由 Runner 决定。"""

    def __init__(self, engine, tick: float = 10.0):
        self.engine = engine
        self.tick = tick
        self._next: dict[str, float] = {}     # key -> 下次到期时间戳
        self._queue: deque[str] = deque()      # 到期的任务 key
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._loop, name="cok-sched-%s" % self.engine.account_key,
                         daemon=True).start()

    def _loop(self):
        while not self._stop.is_set():
            now = time.time()
            for spec in REGISTRY.values():
                if not self._enabled(spec):
                    continue
                if now >= self._next.get(spec.key, 0):
                    self._queue.append(spec.key)
                    self._next[spec.key] = now + spec.every
            self._drain()
            self._stop.wait(self.tick)

    def _drain(self):
        """单 worker 串行执行。同一账号同刻只有一条游戏服连接, 不能并发。"""
        while self._queue:
            key = self._queue.popleft()
            spec = REGISTRY.get(key)
            if spec is None:
                continue
            try:
                run_task(self.engine, spec)
            except Exception as e:
                print("[!] 任务 %s 执行异常: %s" % (key, str(e)[:160]))
```

要点:
- **tick=10s** ⇒ 到期精度最差 10 秒, 完全够用(游戏服本身是"刷新式"的)。
- **`_next` 在入队时就推进** ⇒ 一个任务执行再慢, 也不会堆积成一串重复执行。
- **scheduler 线程不持有 `op_lock`** ⇒ 它只排队; 真正执行时才抢锁。

### 3.3 统一闸门 `gate(spec)`

把所有"什么情况下不能做"收成一个决策函数, **并且必须输出原因**(页面和日志都靠它)。

```python
def gate(engine, spec) -> tuple[bool, str]:
    # 1) 全局闸门
    if engine.settings.get("automationPaused"):
        return False, "已暂停全部自动化"
    if spec.guard and engine.settings.get("automationMode") == "notify":
        return False, "仅提醒模式，不会写入游戏"

    # 2) 任务自身开关
    if spec.enabled_key and not engine.settings.get(spec.enabled_key):
        return False, "规则未开启"

    # 3) 连续失败退避(沿用现有 _automation_allowed 的逻辑)
    ok, reason = engine._automation_allowed(spec.key)
    if not ok:
        return False, reason

    # 4) 账号侧占用
    if engine._hunter_active():
        return False, "自动打怪占用连接"
    if engine.offline_held():
        return False, "已按住离线"
    if engine.disconnected:
        return False, "用户已断开"
    if time.time() < engine._kick_backoff_until:
        return False, "被踢下线退避中"
    if engine._scan_status().get("running"):
        return False, "全图扫描占用账号"

    # 5) 写操作的额外约束在任务体内做(价格/数量上限/额度)
    return True, ""
```

> **设计原则**: `guard=True` 是**默认值**。想跳过全局暂停/notify, 必须显式写 `guard=False` 并在注释里写清理由。
> ⇒ P2(`_mall_tick` 漏守卫)这类 bug **在结构上不可能再发生**。
>
> "App 在线让出账号"(`cok_engine.py:1539`)按 `persistent` 决定, 且 App 在线探测走 adb
> (`cok_web_shared.py:136 _probe_app_online`)⇒ **云端服务器上没有设备, 恒为 False, 不构成阻塞**。

### 3.4 幂等账本(持久化)

把"今天买过"这类散落的内存标记, 统一成**按账号落库的账本**。

```
表 task_ledger(account_key, task, item, period_key, status, at, detail)
  UNIQUE(account_key, task, item, period_key)
```

```python
def ledger_key(period: str, periods: dict) -> str:
    return {"daily": periods["day"],          # 2026-11-24
            "weekly": periods["week"],        # 2026-W47  (ISO 周)
            "monthly": periods["month"],      # 2026-11
            "none": ""}.get(period, periods["day"])
```

语义从「这一轮试过没有」改成「**目标达成没有**」:

| 情况 | 旧语义 | 新语义 |
|---|---|---|
| 买成功 | 记内存标记 | 写 `status=done`, `period_key=2026-11-24` |
| 服务端说已达上限 | 不记 ⇒ 每轮重试, 每轮刷一条日志噪音 | 写 `status=satisfied`(已达上限即视为目标达成) ⇒ **不再重试, 不再刷屏** |
| 读不到 / 连接失败 | 不记 | **不写账本** ⇒ 下一轮再试(和 `_assist_auto_tick` 的处理一致, `cok_engine.py:2441`) |
| 进程重启 | 标记丢失 ⇒ 重复尝试 | 账本在 DB ⇒ **不重复** |

周期键直接复用现成的 `_task_periods`(`cok_engine.py:1110`), 它已经算好了
`day` / `week`(ISO) / `month` ⇒ **weekly / monthly 这次真实现**, P3 一并解决。

> UI 上那个「每天/每周/每月」下拉(`cok_webui.js:1711`)从此**名副其实**。

### 3.5 执行器与连接策略

```python
def run_task(engine, spec):
    allow, reason = gate(engine, spec)
    if not allow:
        engine._automation_record(spec.key, "skipped", "%s未执行" % spec.label, reason)
        return
    if spec.not_before and not _after(engine, spec.not_before):
        engine._automation_record(spec.key, "waiting", "%s未到执行时段" % spec.label,
                                  "游戏服 %s 后刷新" % spec.not_before)
        return
    # 时段/闸门都过了, 才开始抢连接
    with engine.op_lock:
        with cok_client.account_lock(timeout=0.0, purpose="task:" + spec.key,
                                      key=engine._lock_key()):
            cli = engine.daemon.client or engine._ensure_client_for_task()
            r = spec.fn(engine) or {}
    engine._automation_record(spec.key, "success" if r.get("ok") else "failed",
                              r.get("note") or spec.label, r.get("error") or "")
```

连接策略(**关键约束**):

- 游戏服**同账号只允许一条连接** ⇒ 任务执行**必须**持 `op_lock` + 跨进程 `account_lock`,
  与轮询串行化。这跟现在一样。
- **但"时钟"独立了**: 任务到期不依赖轮询跑过。轮询被挡 ⇒ 任务照样到期、照样排队、
  照样记"跳过:自动打怪占用连接", 打怪一结束**下一个 tick(≤10s)就补跑**,
  而不是像现在要等一整轮 5 分钟。
- 任务优先**搭车**已有连接(`daemon.client`); 没有才自己建, 用完按 `persistent` 决定是否断开。

### 3.6 观测与页面

复用现成的 `_automation_record`(`:1317`)和 `_automation_snapshot`(`:1383`),
把 `TaskSpec` 的信息带进快照:

```json
{
  "key": "mall_auto_buy", "label": "商城自动购买",
  "enabled": true, "status": "success",
  "reason": "商城 132 已购买 科研石 ×200",
  "last_at": 1795480344, "last_success_at": 1795480344,
  "next_at": 1795480644, "every": 300, "write": true,
  "period": "daily", "failures": 0,
  "last_error": "", "skipped_reason": ""
}
```

⇒ 页面上每个自动化规则都能回答三个问题:**上次做了什么 / 下次什么时候 / 为什么这次没做**。

---

## 四、关键设计决策

### D1 为什么不用 Celery / Redis

单机多账号, 每账号几十条规则, 最坏情况也就**几十个线程级并发**。
Celery 带来的是 broker 依赖、序列化契约、任务重试语义、部署运维 —— 全部是成本,
不是收益。**进程内线程 + DB 账本**能满足全部需求, 且失败可以直接看到堆栈。

### D2 为什么调度器要独立于连接

因为**连坐是当前最大的故障面**。线上实测 86 分钟的商城静默, 根因就是
"任务 = 轮询的尾巴"。把时钟和连接拆开之后:
- 轮询慢 → 任务不受影响
- 打怪/扫描占用 → 任务记"跳过:原因", 恢复后立刻补跑
- 排查时能一眼区分"**没到点**" / "**被挡了**" / "**跑了但失败**"

### D3 为什么闸门"默认开启"

P2 是个真实发生过、且**只有加断言/加测试才会暴露**的 bug
(`_mall_tick` 是唯一漏网的自动规则)。
**默认开启 + 豁免要显式声明** 把"忘了"从可能变成不可能; 审查时只需看"谁声明了豁免"。

### D4 为什么账本语义是"目标达成"

"这轮试过没有"会导致:
- 服务端已达上限 → 每轮重试 + 每轮刷日志(线上 24h 刷了 142 条)
- 连接失败 → 要么误记(永久不重试), 要么不记(每轮重试)

"目标达成没有"三态清晰: `done` / `satisfied`(外部已满足) / 不写(下次再试)。

### D5 为什么读写任务要分开

读任务(商城列表/联盟面板/领地面板)失败没有副作用, 可以随便重试。
写任务(购买/领取/捐献)失败可能**已经生效了一部分**, 重试前必须确认状态。
⇒ `TaskSpec.write` 显式标注, `gate` 对写任务可以额外收紧(如"必须确认连接健康")。

### D6 为什么"一键完成"的编排不进框架

游戏内那个按钮 = **客户端遍历面板, 逐项调各自的 `doTask`**(见 `docs/ASSIST.md` 第二节),
不存在一条总命令。所以框架**不能**假设"任务 = 一个动作"。
`cok_assist.run_all()` 的逐项编排**留在业务模块里**, 框架只负责在正确的时间调它一次。

---

## 五、数据模型

### 5.1 `TaskSpec` 字段表

| 字段 | 类型 | 默认 | 含义 |
|---|---|---|---|
| `key` | str | 必填 | 稳定 id, settings / ledger / 页面 / 历史共用 |
| `label` | str | 必填 | 页面显示名 |
| `fn` | Callable | 必填 | `(engine) -> dict`, 返回 `{"ok":bool,"note":str,"error":str}` |
| `every` | int | 300 | 检查间隔(秒) |
| `enabled_key` | str | "" | settings 里的开关键; 空 = 任务体自己判断 |
| `write` | bool | False | 是否写游戏数据 |
| `guard` | bool | True | 是否受全局暂停 / notify 约束 |
| `period` | str | "daily" | 幂等周期: daily / weekly / monthly / none |
| `needs_connection` | bool | True | 执行时是否需要活连接 |
| `not_before` | str | "" | 时段约束 "HH:MM"(游戏服刷新之后) |
| `timeout` | int | 120 | 单次执行超时(秒) |

### 5.2 `task_ledger` 表

| 列 | 类型 | 说明 |
|---|---|---|
| `account_key` | TEXT | 按账号隔离 |
| `task` | TEXT | TaskSpec.key |
| `item` | TEXT | 任务内的子键(如 targetId); 顶层任务用 "" |
| `period_key` | TEXT | `2026-11-24` / `2026-W47` / `2026-11` |
| `status` | TEXT | `done` / `satisfied` / `failed` |
| `at` | INTEGER | 落账时间 |
| `detail` | TEXT | 备注 |

唯一键: `(account_key, task, item, period_key)`

### 5.3 `settings` 新增键

| 键 | 默认 | 说明 |
|---|---|---|
| `taskIntervalOverrides` | `{}` | `{taskKey: 秒}` 用户可调间隔 |
| `taskDisabled` | `[]` | 用户手动停用的任务 key 列表 |

---

## 六、迁移路径

> **原则: 每一步都可独立上线、可独立回滚, 且不改变任何用户可见行为(Phase 1 除外)。**

### Phase 0｜地基(不动行为)

- 建 `cok/core/cok_tasks.py`: `TaskSpec` + `REGISTRY` + `task()` 装饰器
- 建 `task_ledger` 表(store 层加读写)
- 加 `_task_periods` 的 `ledger_key()` 辅助
- **验收**: 新增文件无副作用, 现有测试全绿

### Phase 1｜注册表 + 闸门(纯重构, 行为对齐)

- 8 个 tick 全部注册成 `TaskSpec`; **`fn` 仍调用原来的 `_xxx_tick`, 内部逻辑一行不改**
- 抽出 `gate(spec)`, 把 `_automation_allowed` 复用进来
- **`_mall_tick` 接入 gate** ⇒ 顺手修掉 P2(暂停时商城不再买)
- `_poll_locked` 末尾改成 `for spec in REGISTRY.values(): run_task(...)`(**行为等价**)
- **验收**:
  - 现有离线回归全绿
  - 线上灰度一个账号 24h, 对比 `journalctl | grep mall_auto_buy` 的事件数与结果一致
  - 页面能显示每条规则的"上次/下次/原因"
- **回滚**: 还原 `_poll_locked` 尾部即可, 无数据迁移

### Phase 2｜独立调度器

- 加 `Scheduler` 线程; `_loop` 只保留"拉 watchers + 页面刷新"
- tick 执行移交给 scheduler; **`_loop` 与 scheduler 互斥**(同一时刻只有一个在跑任务),
  用一个 `engine._task_lock` 串行化
- **验收**:
  - 打怪占用期间, 商城任务能记"跳过:自动打怪占用连接"; 打怪结束后 **≤10s 内**补买(旧行为要等整轮 5 分钟)
  - 一轮轮询的游戏服请求数从 ~55 降到 ~watchers
  - 页面刷新耗时下降
- **风险**: 连接生命周期(任务自己建的连接要不要断) —— 用 `persistent` 决策, 与轮询共用同一把 `op_lock`

### Phase 3｜持久化账本 + 真周期

- `_mall_tick` 的内存标记 → `task_ledger`
- `period` 的 weekly / monthly 真正生效(周期键取 `_task_periods`)
- 服务重启不再重复尝试购买
- **验收**:
  - 重启服务后, 当天已买过的商品**不再**发起 mall.buy
  - 选「每周」的条目 7 天内只买一次
- **注意**: `last_key` 不含 period ⇒ 中途改下拉框会让去重失效(旧 bug), 账本按
  `(task, item, period_key)` 唯一 ⇒ **改周期 = 新周期键 = 重新评估**, 语义正确

### Phase 4｜时段约束 + 降噪

- 商城接 `not_before="08:00"`(游戏服限购刷新时间, 见 §8.2)
- "已达上限"改记 `satisfied` ⇒ **不再每轮刷屏**(线上 24h 的 142 条噪音消失)
- `taskIntervalOverrides` / `taskDisabled` 接到页面

---

## 七、不变量(重构期间**必须**保持的行为)

这几条是回归测试的锚点, 每一条都对应一个已经踩过的坑:

| # | 不变量 | 出处 |
|---|---|---|
| I1 | 自动打怪占用账号时, **其它账号的轮询不受影响** | `cok_engine.py:1529` |
| I2 | 自动打怪占用时**不得**重建连接(会互踢) | `cok_engine.py:1530-1534` |
| I3 | "账号被其他工具占用"**不算故障**, 不写 `last_error` | `cok_engine.py:1551-1556` |
| I4 | `_safe_tick` 里任一子任务抛异常, **不得**带崩整轮刷新 | `cok_engine.py:1997-2011` |
| I5 | 商城购买失败**不得**标记"已完成"(否则当天不再重试) | §3.4 三态 |
| I6 | 切号时旧号的后台作业**留在旧号**, 不得平移到新号 | `_switch_view_locked` |
| I7 | 轮询全程持 `op_lock`, 但 `lock` 只保护内存状态(毫秒级) | `cok_engine.py:1518-1522` |
| I8 | `autoPoll` 关闭 ⇒ 不连游戏服, 只等手动刷新 | `cok_engine.py:3010` |
| I9 | `offlineHold` 持久生效(重启后仍是离线态) | `cok_engine.py:2993` |
| I10 | 被踢下线按 `kickReconnectPolicy` 三种策略分别处理 | `cok_engine.py:1567` |

---

## 八、附录

### 8.1 现有 8 个 tick 归类

| tick | 行号 | 类型 | 建议 period | 建议 every | 备注 |
|---|---|---|---|---|---|
| `_dock_tick` | 1871 | 读+写 | daily | 300 | 领取/分派两个独立开关, 建议拆成两个 spec |
| `_sky_tick` | 2013 | 读+写 | daily | 300 | 领奖/探索两个开关, 建议拆 |
| `_welfare_tick` | 2589 | 读+写 | daily | 300 | ~30 次请求, **最重**, 建议 600 |
| `_score_tick` | 2132 | 读+写 | daily | 300 | |
| `_mall_tick` | 2199 | 读+写 | daily | 300 | + `not_before="08:00"` |
| `_alliance_tick` | 2326 | 只读 | none | 60 | 已有 60s 节流 |
| `_assist_auto_tick` | 2409 | 写 | daily | 300 | 幂等范本(持久化 `assistAutoLastDay`) |
| `_assist_panel_tick` | 2391 | 只读 | none | 300 | 已有 300s 节流 |

### 8.2 游戏服时间语义(决定 `not_before` 取值)

线上实测 2026-11-24, 商城 `refreshTime`:
- mallId 132 → `2026-11-25 08:00:00 CST`
- mallId 147 / 148 → `2026-11-24 08:00:00 CST`

⇒ **游戏服商城限购每天北京时间 08:00 重置**。08:00 前引擎每轮判定"已达上限",
08:00 后第一轮就真下单 ⇒ 实际购买窗口 = **08:00 ~ 08:05**。

其他周期语义来自 `_task_periods`(`cok_engine.py:1110`), 用**服务器日期**而非本地时间:
`day=2026-11-24` / `week=2026-W47`(ISO 周) / `month=2026-11`。

### 8.3 排查用命令

```bash
# 任务执行节奏(时间戳间隔 = 每个任务的 every)
journalctl -u cok-console --since '-24h' --no-pager | grep mall_auto_buy

# 被跳过时看原因
journalctl -u cok-console --since '-24h' --no-pager | grep -E 'skipped|跳过'

# 账本(重启后是否重复购买)
sqlite3 /root/cok-deploy/cok/data/platform.db \
  "select account_key,task,item,period_key,status,at from task_ledger order by at desc limit 20;"
```

---

## 九、待决事项

| # | 问题 | 建议 |
|---|---|---|
| Q1 | 任务执行是否允许**主动建连**(不搭车)? | 建议允许, 但必须持 `op_lock` + 账号锁, 且 `persistent=False` 时用完即断 |
| Q2 | `not_before` 用**游戏服时间**还是本机时间? | 游戏服时间(与 `refreshTime` 对齐), 本机时间会因服务器时区/漂移失准 |
| Q3 | 写任务的失败重试由谁负责? | 调度器只管"到期就试", **重试节奏由 `every` + 失败退避**共同决定; 不引入任务级重试队列 |
| Q4 | `dock`/`sky` 的读+写混合 tick 要不要拆? | 建议 Phase 2 后拆(读一份状态、写作一份), 否则节流粒度仍然粗 |
| Q5 | 账本放在现有 `platform.db` 还是独立库? | 现有库(已有 `_store.archive_list` 等模式), 不新增部署依赖 |
