# -*- coding: utf-8 -*-
"""cok_web 引擎层（从 cok_web.py 拆出，代码逐字搬移，未改一行逻辑）。

含 Engine / EngineManager / PlatformManager 三个类：一个账号一个引擎，
引擎只管「跑号」，不知道 HTTP 的存在。
"""
import os as _os
import sys as _sys

_PKG_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _os.path.isdir(_PKG_ROOT) and _PKG_ROOT not in _sys.path:
    _sys.path.insert(0, _PKG_ROOT)
_CORE = _os.path.join(_PKG_ROOT, "core")
if _os.path.isdir(_CORE) and _CORE not in _sys.path:
    _sys.path.insert(0, _CORE)

import cok_paths  # noqa: E402
import cok_store as _store  # noqa: E402   # 业务状态入库（配置/运行态/索引）
import cok_identity as _identity  # noqa: E402   # 账号概念的唯一真相层
import cok_tasks as _tasks  # noqa: E402   # 定时任务调度层（注册表/闸门/账本）
from cok_errorlog import quiet as _quiet  # noqa: E402   # 异常留痕（替代 except: pass）
from cok_paths import resource as _res  # noqa: E402
from cok_paths import data_dir as _pkg_data_dir  # noqa: E402
import argparse
import copy
import datetime
import json
import os
import secrets
import signal
import sys
import re
import subprocess
import threading
import time
import traceback
import webbrowser
from urllib.parse import parse_qs  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


from cok_web_shared import *  # noqa: F401,F403  （共享层：常量/别名/小工具）

from cok_web_shared import bind_shared_module as _bind_shared_module

_ENGINE_SHARED_FORWARD = (
    'ACCOUNT_REQUIRED',
    'ACCOUNT_REQUIRED_EXCEPT_CN1',
    'account_missing_fields',
    'ADB_CANDIDATES',
    'ASSIST_RES_TYPES',
    'ASSIST_SCIENCE_TYPE',
    'BaseHTTPRequestHandler',
    'CHANNEL_IMPORT_ERROR',
    'CHANNEL_IMPORT_REASON',
    'D',
    'DOCK_DISABLED_CODE',
    'GAME_PKG',
    'GAME_SERVER_ACTIONS',
    'HERE',
    'MANAGER_ACTIONS',
    'MAX_EVENTS',
    'PLATFORM_IMPORT_ERROR',
    'PLATFORM_STOP_APP',
    'TOKEN_FILE',
    'ThreadingHTTPServer',
    '_APP_ONLINE_CACHE',
    '_APP_ONLINE_LOCK',
    '_APP_ONLINE_TTL',
    '_CORE',
    '_PKG_ROOT',
    '_RES_CACHE',
    '_RES_FILES',
    '_RES_MTIME',
    '_STATE_CACHE',
    '_STATE_TTL',
    '_is_dock_disabled',
    '_login_required_page',
    '_os',
    '_pkg_data_dir',
    '_probe_app_online',
    '_res',
    '_resource',
    '_resource_bytes',
    '_scan_child_nice',
    '_store',
    '_sys',
    'accounts',
    'app_online_cached',
    'argparse',
    'channel',
    'clear_app_online_cache',
    'cok_alliance',
    'cok_assist',
    'cok_channels',
    'cok_client',
    'cok_daily_quest',
    'cok_dock',
    'cok_excel',
    'cok_hunt',
    'cok_map',
    'cok_paths',
    'cok_rally',
    'cok_scoremall',
    'cok_mall',
    'cok_sky',
    'cok_stamina',
    'cok_users',
    'cok_welfare',
    'copy',
    'datetime',
    'json',
    'load_account',
    'os',
    'parse_qs',
    'platform',
    're',
    'read_or_make_token',
    'secrets',
    'set_platform_stop_app',
    'signal',
    'subprocess',
    'sys',
    'threading',
    'time',
    'traceback',
    'webbrowser',
)

#: id-names.json 是 ~7.5MB 的**只读静态表**(道具/建筑/奖励名)。过去每个
#: Engine 在 __init__ 里各 load 一份 —— N 个账号就解析并常驻 N 份同样的大 JSON。
#: 这张表全程只读(代码里只有 self.names.get(...)), 所以进程级共享一份即可。
_NAMES_CACHE = None
_NAMES_LOCK = threading.Lock()

#: 读不到时的空骨架(每次返回同一个只读形状, 不建新 dict)
_NAMES_EMPTY = {
    "queue_types": {}, "overview_types": {}, "items": {}, "luaxml": {},
    "tasks": {}, "story_tasks": {}, "story_chapters": {}, "rewards": {},
}


def _load_names_shared():
    """进程级单例: 解析一次 id-names.json, 之后所有 Engine 共用同一份。"""
    global _NAMES_CACHE
    if _NAMES_CACHE is not None:
        return _NAMES_CACHE
    with _NAMES_LOCK:
        if _NAMES_CACHE is not None:
            return _NAMES_CACHE
        try:
            with open(_res("id-names.json"), encoding="utf-8") as f:
                d = json.load(f)
            _NAMES_CACHE = {
                "queue_types": d.get("queue_types") or {},
                "overview_types": d.get("overview_types") or {},
                "items": d.get("item_names") or {},
                "luaxml": d.get("luaxml_names") or {},
                "tasks": d.get("task_names") or {},
                "story_tasks": d.get("story_tasks") or {},
                "story_chapters": d.get("story_chapters") or {},
                "rewards": d.get("reward_names") or {},
            }
        except Exception:
            # 读失败不缓存空表: 下次(比如资源补齐后)还能再试一次。
            return _NAMES_EMPTY
        return _NAMES_CACHE


# 进程启动即登记定时任务注册表(静态、无副作用)。fn 仍调用各 `_xxx_tick`,
# 内部逻辑一行不改 —— 见 docs/SCHEDULER.md Phase 1 与 cok_tasks.py。
_tasks.register_default_tasks()


class Engine(object):
    """后台引擎: 轮询监控 + 收集 push + 执行写操作。"""

    def __init__(self, args, pinned_key=None, owner=None):
        # pinned_key: 并行模型下, 这个引擎**只**服务这个账号(gameUid), 不跟
        # 全局 active 指针走。单引擎(切换模型)时为 None, 行为同 Phase 1。
        self.pinned_key = pinned_key
        # 每个引擎要有**自己**的 args, 否则多个引擎共享同一个 args.account
        # 会互相踩(A 解析完账号写进 args.account, B 看到就不再解析了)。
        self.args = copy.copy(args)
        if pinned_key:
            self.args.account = None
        self.lock = threading.RLock()      # 状态锁: 只保护内存, 毫秒级持有
        self.op_lock = threading.RLock()   # 操作锁: 串行化对游戏服的操作(含网络 I/O)
        self.events = []
        self.states = {}
        self.hunt = {}
        self.hunter = None
        self.hunter_client = None
        self.hunter_thread = None
        self.gold = None
        self.connected = False
        # 用户**主动断开**: 置位后轮询循环停在离线态, 不再自动连游戏服,
        # 直到用户点「重连」/「立即刷新」才清除。与 autoPoll(持久偏好)分开:
        # 这个是"此刻我要离线", 一次性闸门。
        self.disconnected = False
        self.last_error = None
        # 被服务端踢下线后的退避截止时间戳(秒)。backoff 策略置位, 循环到点前
        # 不重连 —— 给手机一个稳定在线窗口, 不再互踢。0 = 不在退避中。
        self._kick_backoff_until = 0.0
        self.autoshield_enabled = args.autoshield
        self.persistent = bool(getattr(args, "persistent", False))
        self.last_poll = 0.0
        self.app_yield = False
        self._suspend_poll = False
        self._poll_suspend_until = 0.0
        self._app_online_flag = False
        # 切换账号会触发 sync_in_background; 快速来回切会堆出多条线程抢 op_lock。
        # 这个闸门保证"同一时刻只有一条即时同步线程", 已在跑就不再起。
        self._sync_inflight = False
        # 最近一次**成功**轮询的时间戳(秒); 0 表示还没成功过。健康看门狗用它
        # 判断某个后台账号是不是静默卡住了(长时间没有成功轮询)。
        self.last_ok_poll = 0.0
        # 上一次 stop_app() 是否真的把游戏 App 停掉了(用来判断"被服务端踢掉"
        # 的真实原因, 好给用户一条能照做的提示)
        self._app_stopped = False
        self.names = self._load_names()
        self.settings = self._load_settings()
        self._settings_account_key = ""
        self.automation_state = {"rules": {}}
        self.automation_history = self._load_automation_history()
        # 任务达成统计按账号落盘。历史只从首次看到任务状态后开始累计，避免把
        # 安装前未知的已完成任务伪造成今天的成果。
        self.task_stats = self._load_task_stats()
        self.account_error = ""
        self.account_source = ""
        self.account_note = ""      # 凭据来源的补充说明(设备号登不上时写这里)
        # 渠道(果盘)登录会话缓存: sid -> {at, account, authEnvelope, guopanUid, items}
        # 只在内存里, 30 分钟过期; 凭据(信封)不经过前端。
        self._chan_sessions = {}
        # 多账号: 当前选中账号的 id(gameUid)与显示名; 空表示还没锁定具体账号
        self.account_key = ""
        self.account_label = ""
        # 平台层归属(多用户平台): 这个引擎服务哪个用户。空 = 单用户/本地模式。
        # 用于: ① 账号查询按 owner 过滤 ② 账号锁加 uid 命名空间(防跨用户抢号)
        self.owner = str(owner or "")
        self._hunter_lock = None
        self._gate_lock_ctx = None
        # 打怪**启动流程**进行中(2026-11-22 线上根因):
        #   启动流程会先建好猎人连接(self.hunter_client = cl), 再读兵种库存,
        #   最后才起猎人线程。这中间**猎人还没 running**, 于是:
        #     · 轮询线程的 `_close_stale_hunter_client()` 看到"没在跑"就把这条
        #       连接关掉 -> 启动线程读库存直接 [Errno 9] Bad file descriptor
        #       (线上 2026-11-21 20:36:14 / 2026-11-22 08:26:33 两次实录);
        #     · 用户点「停止打怪」/「断开」也会把正在启动的连接一把掀掉。
        #   ⇒ 用这两个标志把"启动中"这个窗口显式标出来, 别人不许动这条连接。
        self._hunter_starting_active = False
        # 启动流程被用户中途取消时的原因(空 = 没被取消)。
        self._hunter_cancel_note = ""
        # 打怪从停客户端到猎人线程真正标记 running 之间也必须独占账号。
        # 仅检查 hunter.state["running"] 会留下一个建连空窗，后台轮询可能
        # 在这段时间新开连接并被服务端互踢。
        self._hunter_starting = False
        # ★ 用户**手动**点过「停止打怪」(2026-11-25 体力阈值自动启停配套):
        #   手动停止是**显式意图**, 自动逻辑不许把它抢回来 —— 否则用户点完停止,
        #   下一轮巡检一看"体力还够"就又把打怪开起来, 停都停不掉。
        #   解除方式: 用户再点一次「开始打怪」(或把自动启停开关关掉再打开)。
        #   注意: **猎人自己**因为体力低于阈值而停, **不会**置这个标志 ——
        #   那正是自动循环的一环, 必须能自己接上。
        self._hunt_manual_stop = False
        # 全图扫描的**启动宽限窗口**(2026-11-22 交互修复): 扫描器是独立进程,
        # 它要先**等着拿**账号锁(timeout=120)才真正开扫, 拿到锁之前既不写
        # `meta.scanning` 也还没持锁 ⇒ `_scan_status()` 这几秒一直是 False ⇒
        # 页面点完扫描后"扫描中"按钮不置灰、"停止"不高亮(实测约 7 秒的空窗)。
        # 打怪靠 `_hunter_starting` 这个**启动即置位**的标志躲过了同样的坑,
        # 扫描缺一个对等物。⇒ pid 一写就把这个窗口撑到 now+N 秒, 窗口内 +
        # 进程还活着 ⇒ 当作 running 显示; 真正开扫(meta.scanning 置位)或窗口
        # 到期后自然让位给真实信号。置 0 = 不在启动窗口。
        self._scan_starting_until = 0.0
        self.shield_state = {}
        # ★ 保护罩「快到期自动续时」的运行态(2026-11-25):
        #   _shield_refresh_last_at —— 上次**成功**续时的时间戳(用于最小间隔);
        #   _shield_refresh_fail_at —— 上次**失败**的时间戳(半小时冷却);
        #   shield_refresh_state    —— 给页面/安卓端看的说明文字与结果。
        self._shield_refresh_last_at = 0
        self._shield_refresh_fail_at = 0
        self.shield_refresh_state = {}
        # 背包快照(login.init 实时拉取): {"at": 秒, "items": [原始条目]}
        # None = 还没拉过。保护罩下拉/药水数量/加速道具都从这里来,
        # 不再依赖 frida 时代的 bag-items.json(服务器上根本采不到)。
        # 按账号落盘(accounts/<uid>.bag.json), 启动时 _ensure_account 后加载。
        self.bag_snapshot = None
        # 背包正在后台拉取中(login.init ~45 秒): 置位期间 push-watch 不碰连接,
        # 轮询循环也不重复发起拉取。
        self._bag_refreshing = False
        # 上次自动拉背包的时间戳(秒); 轮询循环按 TTL 定时补一次。
        self._bag_auto_at = 0.0
        self.persistent_arg = self.persistent
        # ⚠⚠ 自动开罩靠的是**服务端推送**(push.world.injured), 而推送是在
        # "等命令响应"时从 socket 读出来的 —— **短连接根本收不到**
        # (轮完就断开, 被攻击那一下多半发生在轮询窗口之外)。
        # 以前只在页面里**勾选**开关的那一刻才切常驻, 于是:
        #   设置文件里已经开着 autoShield / 重启了控制台 → 开关还在,
        #   连接却退回短连接 → 自动开罩**静默失效**(完全不报错)。
        # 这里按设置补上, 让"开着开关"和"常驻连接"始终一致。
        if self.settings.get("autoShield"):
            self.persistent = True
        self.dock_state = {}
        self.dock_disabled = False
        # 天空之境(TheHeavens)探索/领奖状态
        self.sky_state = {}
        self.sky_disabled = False
        # 福利中心(每日好礼 / 龙之馈赠)的读取与领取状态
        self.welfare_state = {}
        # 积分商城(ScoreMall, 积分任务奖励)状态
        self.score_state = {}
        # 商城状态: {mallId: {ok, goods, ...}}
        self.mall_states = {}
        # 商城自动购买配置: {mallId: [{targetId,name,period,maxPrice,num,enabled}]}
        # 从 settings 恢复(DB 权威 + 文件兜底, 按账号隔离) —— 以前只存内存,
        # 服务一重启(部署/回收)就丢, 表现为"勾选后刷新又变未勾选"。
        self.mall_auto_buy = self._clean_mall_auto_buy(
            self.settings.get("mallAutoBuy"))
        # 联盟(科技树/任务板/捐献/使命/商店)状态
        self.alliance_state = {}
        self.alliance_at = 0.0
        self.alliance_error = ""
        # 联盟自动捐献的最近一次结果(给页面显示)
        self.alliance_auto = {}
        # 领地自动收取: 上次执行时间(秒), 用来节流
        self.assist_at = 0.0
        # 「一键完成」面板清单(13 项)与上次状态
        self.assist_panel = []
        self.assist_panel_at = 0.0
        # 自动开罩的"推送监听"心跳次数(页面显示, 用来确认它确实在跑)
        self.shield_watch_ticks = 0
        # 当前卡在哪一步(排障用: 轮询各阶段 + 推送监听)
        self.phase = "启动中"
        self.shield_watch_interval = int(getattr(args, "shield_watch_interval", 20) or 20)
        # 每个设置键的写入序号: 前端连续输入会并发 POST, 用序号挡住乱序覆盖
        self.settings_seq = {}
        # ⚠️ 用引擎**自己**的 args(可能是副本): daemon 连接时读 args.account,
        # 并行模型下每个引擎的账号不同, 不能共用同一个 args。
        self.daemon = D.Daemon(self.args)
        # 接管 emit: 事件同时进内存流(供网页显示)
        orig_emit = self.daemon.emit

        def emit(kind, payload):
            orig_emit(kind, payload)
            # 真实领取 = 权威计数源。签到成功发 sign, 每领一笔发 claim_result,
            # 都从这里汇聚 —— 手动按钮和后台自动都走 daemon.emit, 口径统一。
            try:
                self._record_from_event(kind, payload)
            except Exception:  # noqa: BLE001  记账失败绝不能拖垮事件流
                pass
            with self.lock:
                self.events.append({
                    "ts": time.strftime("%H:%M:%S"),
                    "kind": kind,
                    "data": payload,
                })
                if len(self.events) > MAX_EVENTS:
                    del self.events[:-MAX_EVENTS]
        self.daemon.emit = emit
        self._stop = threading.Event()
        self._thread = None
        # ── 定时任务"独立时钟"(Phase 2, 见 docs/SCHEDULER.md)──────────────
        # 以前 _loop 睡满 interval(默认 300s)才醒一次 ⇒ 任务 = 轮询的尾巴:
        # 打怪/扫描占用整轮期间任务全被连坐, 占用解除也要等下一整轮才补跑
        # (线上实测 86 分钟商城静默)。现在 _loop 每 _loop_tick 秒醒一次,
        # watchers 和每个任务**各记各的到期时刻**: 到期且账号空闲才连一次做掉,
        # 账号被占用时只是"还没轮到", 占用一解除 ≤_loop_tick 秒就补上。
        # 仍是**单线程、单连接、串行** —— 同账号只允许一条连接, 不引入第二条线程。
        self._loop_tick = 10.0
        # watchers(页面总览数据)下次到期时间戳; 0 = 立刻该拉。
        self._watch_next = 0.0
        # 每个任务 key -> 下次到期时间戳。到期才跑, 跑过才前移。
        self._task_next = {}
        # 某任务上次记过的"跳过原因", 抑制每 10s 一条的重复 skip 记录。
        self._task_skip_reason = {}
        # 诊断: 最近一次真正连游戏服做事(拉 watchers 或跑任务)的时间戳。
        self._last_work_at = 0.0
        # ───────────────────────────────────────────────────────────────────

    def _load_names(self):
        """id -> 中文名(道具/建筑/奖励/任务/队列类型/概览类型)。

        走进程级单例(`_load_names_shared`): 这张 ~7.5MB 的表是只读的,
        所有账号引擎共用一份, 不再每个号各解析一遍。
        """
        return _load_names_shared()

    def _ensure_account(self):
        """确保有可用账号。

        账号来源按优先级:
          0. **账号库里显式选中的账号**(多账号) —— 用户在页面上切过账号就用它,
             凭据直接取自注册表, 不依赖设备在不在。
          1. **设备 SharedPreferences** —— 最新最准, 设备在时优先用
          2. **内置 ACCOUNT**(cok_client.ACCOUNT) —— 从线上登录请求复原的凭据,
             pfId / gameUid / deviceId / uuid / signCode / buildCode 齐全。
             signCode 是从 APK 签名证书派生的静态值, 所以**不依赖设备也能登录**
             (2026-10-25 实测: 设备完全没连上, 直连登录依然成功)。

        设备临时掉线(USB/无线都扫不到)时, 控制台照常工作 ——
        读不到设备账号就退回内置凭据, 只在页面提示"当前用的是内置凭据"。
        """
        if getattr(self.args, "account", None):
            return True
        # 0) 账号来源:
        #    - 并行模型: 引擎被钉在 pinned_key 上, 只认自己的账号;
        #    - 切换模型: 跟随账号库的 active 指针(平台模式下是**该用户**的)。
        if self.pinned_key:
            active = self.pinned_key
        else:
            try:
                active = accounts.get_active_key(owner=self.owner or None)
            except Exception:  # noqa: BLE001
                active = ""
        if active:
            reg = accounts.get_account(active) or {}
            # 平台层: 拿到的账号必须属于自己 —— 别人名下的号在这里等于"不存在"。
            # (防的是越权: 直接构造 ?account=<别人的 uid> 来读别人的号。)
            if getattr(self, "owner", "") and accounts.owner_of(active) != self.owner:
                self.account_error = ""
                return False
            # 凭据完整性**统一走账号身份层**判断(cok_identity.missing_fields):
            # 它除了查空值, 还会查"是不是脱敏占位符" ——
            # 公开仓库 / 老导入包里 `<baseActiveKey>` 这类占位符当真值用会
            # 登录成功但服务端丢弃所有指令(界面全空, 极难查)。
            reg_missing = _identity.missing_fields(reg)
            if reg and not reg_missing:
                reg = dict(reg)
                reg.setdefault("host", getattr(self.args, "game_host", None)
                               or cok_client.DEFAULT_HOST)
                reg.setdefault("port", int(getattr(self.args, "game_port", None)
                                           or cok_client.DEFAULT_PORT))
                self._apply_account_meta(
                    reg, "账号库:" + (accounts.account_label(reg) or active))
                self.account_error = ""
                return True
            if reg and reg_missing:
                # ⚠ 账号库里有这个号, 但凭据不全 —— **不能**静默改用别的号!
                #    静默换号 = 用户以为在操作 A 号, 实际动的是 B 号。
                #    宁可明说"这个号缺字段", 也不要替用户做决定。
                self.account_error = (
                    "账号 %s 的凭据不完整(缺 %s); 请在「账号」页重新添加该账号, "
                    "不要让它回退到别的账号"
                    % (accounts.account_label(reg) or active, ", ".join(reg_missing)))
                # 补一句"怎么补" —— 少了这一步用户只能干瞪眼:
                # signCode 来自渠道包的签名证书, 删掉这个号、用「果盘账号登录」
                # 重新添加(或从手机「本机导入」)就能自动带回。
                if "signCode" in reg_missing:
                    self.account_error += (
                        "; signCode 跟渠道包的签名证书有关, 删掉这个号再用"
                        "「果盘账号登录」重新添加即可自动补上")
                return False
        acc = {}
        try:
            acc = load_account()
        except Exception as e:  # noqa: BLE001
            self.account_error = "读不到设备账号: %s" % str(e)[:120]
        missing = account_missing_fields(acc)
        if not missing:
            self._apply_account_meta(acc, "设备")
            self.account_error = ""
            return True
        # 设备不可用 -> 退回内置凭据
        # (走身份层 for_client: 模板打底 + 公共字段真值, 占位符不会被当真值)
        builtin = _identity.for_client(None)
        # 游戏服地址: 内置凭据里没有 host/port, 用**游戏服**地址(不是网页监听地址)
        builtin.setdefault("host", getattr(self.args, "game_host", None)
                           or cok_client.DEFAULT_HOST)
        builtin.setdefault("port", int(getattr(self.args, "game_port", None)
                                        or cok_client.DEFAULT_PORT))
        b_missing = account_missing_fields(builtin)
        if b_missing:
            self.account_error = ("设备未连接或 App 未登录(账号缺 %s); "
                                  "请插好数据线/确认无线调试, 再点一次刷新"
                                  % ", ".join(missing))
            return False
        self._apply_account_meta(builtin, "内置凭据(设备未连接)")
        self.account_error = ""
        print("[*] 设备账号不可用, 改用内置凭据: %s" % ", ".join(missing))
        return True

    def _apply_account_meta(self, acc, source):
        """settle 一个账号: 记住凭据 / 来源 / id / 显示名, 并切换数据目录。

        数据目录只有在这个账号**已登记进账号库**时才隔离到各自子目录
        (多账号模式); 没登记时保持历史行为(数据落在 protocol 根目录,
        旧的 map-index.json 照常可用) —— 这样单账号老用法完全不受影响。
        """
        self.args.account = acc
        self.account_source = source
        key = accounts.account_key(acc)
        self.account_key = key
        reg = accounts.get_account(key) if key else None
        self.account_label = ((accounts.account_label(reg) if reg else None)
                              or accounts.account_label(acc) or key)
        # 只有登记进账号库的账号才隔离(独立数据目录 + 独立锁); 否则走历史行为。
        self.account_isolated = bool(reg)
        # 账号确认后切到其独立的自动化配置、规则状态与执行历史。
        # 未登记账号保持老版本的全局配置文件，兼容现有单账号使用方式。
        if self._settings_account_key != key:
            self._settings_account_key = key
            self.settings = self._load_settings()
            # 商城定时购买配置按账号隔离: 换号时从新账号的 settings 重载,
            # 否则内存里还留着上一个号的配置。
            self.mall_auto_buy = self._clean_mall_auto_buy(
                self.settings.get("mallAutoBuy"))
            self.automation_state = {"rules": {}}
            self.automation_history = self._load_automation_history()
            self.task_stats = self._load_task_stats()
            # 账号一确定就回填缓存 —— 不能等 `_poll_once()` 的 on_state。
            # 原因很实在：首轮轮询要**联网拉数据**，弱网下要十几秒；
            # 那之前页面上 `states` 是空的，卡片一片"未加载"，
            # 而库里明明存着上次的 overview/buildQueue（同一账号、同一 owner）。
            # 顺带把"重启后卡片一直空着"和"数据过期"两种情况分开了：
            # 有内容就是回填生效，没内容就是还没轮询到。
            self._restore_states()
            # 背包快照也按账号隔离: 换账号时先清掉内存里上一个号的快照,
            # 再从这个号自己的 bag.json 加载(没有就保持 None, 等拉取)。
            # (settle 阶段的单次赋值, 和上面 _restore_states 一样不持锁)
            self.bag_snapshot = None
            self._bag_auto_at = 0.0
            self._load_bag_from_disk()
        # 这两个模块的数据目录现在是**按账号的作用域**(cok_scope), 不再是
        # 进程内全局。同进程里 N 个引擎并行轮询时, 各写各的桶 —— 原来
        # "谁最后解析账号谁赢"(A 号的索引/boss 注册表写进 B 号文件)的问题
        # 从根上没了。
        # 同时显式路径也照样传(`_index_path()` / rally 调用点的 `uid=`),
        # 两条路指向同一份目录, 互相印证。
        try:
            d = accounts.data_dir(key) if reg else None
        except Exception:  # noqa: BLE001
            d = None
        if reg:
            cok_map.set_data_dir(d, uid=key)
            cok_rally.set_data_dir(d, uid=key)

    def _lock_key(self):
        """当前账号用于账号锁的 key。

        只要已经解析出 gameUid，就必须按它分锁。未入库的旧默认引擎若继续
        使用全局锁，而新建的账号引擎使用 uid 锁，同一账号会绕过彼此的互斥，
        导致两条连接被服务端互踢。没有可用 uid 时才回退历史全局锁。

        平台模式下再套一层 **owner 命名空间**(`owner/key`): 两台设备登录同一个
        游戏账号时, 服务端同样只允许一个连接 —— 但那应该由"账号"本身来裁决,
        不该让 A 用户的操作把 B 用户的同号锁死(反过来也一样)。
        ⇒ 锁按 `用户/账号` 分, 语义清晰: 平台内"谁在用"由平台自己管。
        """
        owner = getattr(self, "owner", "")
        if owner and self.account_key:
            return "%s/%s" % (owner, self.account_key)
        return self.account_key or None

    def _hunter_active(self):
        """自动打怪是否正在占用或交接账号连接。"""
        if getattr(self, "_hunter_starting", False):
            return True
        hunter = self.hunter
        state = hunter if isinstance(hunter, dict) else getattr(hunter, "state", None)
        return bool(state and state.get("running"))

    def _account_connection_owner(self):
        """这个账号的连接现在被谁占着? None = 空闲。

        ⚠️ 游戏服同账号**只保留最新的一条连接**(实测 2026-11-16: 同账号
        开第二条连接, 旧的那条立刻被服务端关闭)。所以"谁在用这个账号的
        连接"必须是**全局唯一**的:
        * 猎人(AutoHunter)跑着 -> 连接归猎人
        * 扫描器占着 -> 连接归扫描器
        * 都没 -> 连接归网页自己

        返回值是给人看的名字("hunter"/"scan"), 用来拼提示语。
        """
        if self._hunter_active():
            return "hunter"
        if self._scan_holds_account():
            return "scan"
        return None

    def _assert_account_free(self, what=""):
        """账号已经被别的任务占用时抛 AccountBusy(**不要**再建第二条连接)。

        这是引擎层的"让路"闸门: 网页自己的轮询/手动操作如果发现账号正被
        自动打怪(或扫描)占用, 就直接放弃本轮 —— 千万别去建第二条连接,
        服务端会立刻把猎人那条踢掉(2026-11-16 服务器实测的根因)。
        """
        owner = self._account_connection_owner()
        if not owner:
            return
        who = "自动打怪" if owner == "hunter" else "全图扫描"
        raise cok_client.AccountBusy(
            "%s正占着这个账号的连接, %s已跳过(游戏服同账号只允许一条连接)"
            % (who, what or "本次操作"))

    def _close_hunter_client(self):
        """关掉并清空猎人那条连接(猎人已经不再用它了)。"""
        with self.lock:
            hc = self.hunter_client
            self.hunter_client = None
        if hc is not None:
            try:
                hc.close()
            except Exception:  # noqa: BLE001
                pass

    def _close_stale_hunter_client(self):
        """猎人已经不跑了、但它的连接还挂着 -> 关掉, 把账号还回来。

        ⚠️ 不关会怎样(2026-11-16 线上反馈):
        socket 还活着 -> 进程内「同账号只允许一条活连接」的登记表认为
        有人占着这个账号 -> 网页点「重连」被自己拦下 -> 报「账号正被占用」,
        而实际上"所有连接都已经断开了"。

        猎人**还在跑**时绝不能关(那是它正在用的连接)。

        ⚠️⚠️ 2026-11-21 加: **猎人线程死了但账号锁还挂着**也要一并收拾。
        猎人线程自己跑完/崩掉时, 归还账号锁靠的是它 emit("done"/"stopped");
        万一它没走到那一步(线程被杀、emit 抛异常), 锁就永远挂着 ⇒
        这个号的所有网页功能(轮询/体力/保护罩/背包/打怪)全被"占用"挡住。
        ⇒ 这里兜底: 线程不在了 ⇒ 锁必须还回来。
        """
        with self.lock:
            hunter = self.hunter
            state = hunter if isinstance(hunter, dict) else getattr(hunter, "state", None)
            running = bool(state and state.get("running"))
            hc = self.hunter_client
            started = bool(getattr(self, "_hunter_thread_started", False))
            thread = getattr(self, "hunter_thread", None)
            # ⚠️⚠️ **2026-11-22 线上根因**: 猎人**启动流程进行中**时, 它刚建好的
            #    连接(`self.hunter_client`)正在被启动线程用来读兵种库存。
            #    以前这里只看"running" —— 启动中 running 还是 False ⇒
            #    **轮询线程会把这条连接关掉** ⇒ 启动线程读库存时
            #    `[Errno 9] Bad file descriptor` ⇒ 「点开始打怪失败」。
            #    (线上实录: 2026-11-21 20:36:14 / 2026-11-22 08:26:33)
            #    ⇒ 启动中的连接谁都不许动。
            starting = bool(getattr(self, "_hunter_starting_active", False))
        if starting:
            return
        # 猎人线程已经不在了(死了/根本没起来) -> 账号锁必须归还
        if started and not (thread and thread.is_alive()):
            self._release_hunter_lock()
            with self.lock:
                self._hunter_thread_started = False
        if running or hc is None:
            return
        self._close_hunter_client()

    def _close_leftover_clients(self):
        """关掉本进程里连到**这个区服游戏端**的所有 CokClient(不只登记在册的)。

        ⚠️ 为什么要这个(2026-11-20 线上「无法断开连接」):
        `drop_identity` 只清"登记在册"的连接; 但进程里还可能有**没登记上**的
        (并行引擎自己 new 的、建连后 claim 失败的、上一轮同步残留的)。
        用户点「断开连接」时期待的是"这个号彻底下线"—— 只要还剩一条连着,
        服务端就不让别人上(手机 App 会被顶/顶不上)。
        这里按 socket 实测: lsof 拿本进程所有 TCP 连接, 对端端口 = 区服端口
        的一律 close, 同时把 CokClient.sock 置 None(它的 close() 会重复 close,
        无害), 并注销登记。
        """
        import subprocess
        try:
            out = subprocess.run(["lsof", "-nP", "-iTCP", "-a", "-p",
                                  str(os.getpid())],
                                 capture_output=True, text=True, timeout=8)
        except Exception:  # noqa: BLE001
            return 0
        if out.returncode != 0 or not out.stdout:
            return 0
        try:
            gh, gp = self._hunter_host_port()
            ports = {int(gp)}
            extra = getattr(self.args, "login_port", None)
            if extra:
                ports.add(int(extra))
        except Exception:  # noqa: BLE001
            return 0
        fds = []
        for line in out.stdout.splitlines()[1:]:
            cols = line.split()
            if len(cols) < 9 or cols[4] != "TCP":
                continue
            name = cols[8]
            if "->" not in name:
                continue
            peer = name.split("->")[-1]
            try:
                p = int(str(peer).rsplit(":", 1)[-1])
            except Exception:  # noqa: BLE001
                continue
            if p not in ports:
                continue
            try:
                fds.append(int(cols[3].rstrip("urw")))
            except Exception:  # noqa: BLE001
                continue
        n = 0
        for fd in fds:
            try:
                os.close(fd)
                n += 1
            except Exception:  # noqa: BLE001
                continue
        if n:
            log("[*] 已关掉 %d 条到游戏服的残留 socket" % n)
        return n

    # ---------- 连接身份 / 残留清理 ----------
    def _conn_identity_now(self):
        """这个账号当前的"连接身份"(gameUid@host:port), 算不出返回 None。

        断开/重连时要用它去登记表里把**这个身份**的连接全收干净 ——
        进程里可能同账号有多条(网页自己的、并行引擎的、猎人残留),
        只关手里那条是不够的(2026-11-20「无法断开连接」的根因)。
        """
        try:
            acc = getattr(self.args, "account", None) or {}
            gh, gp = self._hunter_host_port()
            return cok_client.conn_identity(acc, gh, gp)
        except Exception:  # noqa: BLE001
            return None

    def _set_hunter_starting(self, value):
        with self.lock:
            self._hunter_starting = bool(value)

    def _busy_overlay(self):
        """"正在启动打怪…"这层遮罩的可见性。

        ⚠️ 网页按钮的 spinner 只活在那一次 HTTP 请求里; 请求一返回按钮就复原,
        但**打怪还在后台启动**(建连/开号/喝药都要时间)。以前这时候页面
        既不显示"启动中"也没有进度, 用户看到的就是"点了没反应/一直启动中"。
        现在把启动态做成引擎里的一份真实状态, 页面按它显示遮罩与阶段。
        """
        with self.lock:
            if getattr(self, "_hunter_starting", False):
                return {"starting": True,
                        "stage": getattr(self, "_hunter_stage", "") or "准备中",
                        "since": getattr(self, "_hunter_starting_at", 0)}
        return {"starting": False}

    def _set_hunter_stage(self, text):
        """记录打怪启动到了哪一步(给页面显示, 也便于日志定位卡在哪)。"""
        with self.lock:
            self._hunter_stage = str(text or "")

    def _busy_wait(self, timeout, fn, *a, **kw):
        """在**后台线程**里跑一个同步操作, 最多等 timeout 秒。

        为什么要这么包一层: 打怪启动是个长活(建连 + 停 App + 拿锁 + 匹配编队),
        以前整个跑在 HTTP 请求线程里 —— 前端转圈转到超时, 用户看到的就是
        "一直启动中"。后台线程跑 + 主线程带超时等, 页面能立刻拿到
        "已受理, 启动中" 这样的反馈, 而不是无限转圈。

        返回 (done, result): done=False 表示还在跑(result 是 None)。
        """
        box = {}

        def runner():
            try:
                box['r'] = fn(*a, **kw)
            except Exception as e:  # noqa: BLE001
                box['e'] = e

        t = threading.Thread(target=runner, name="cok-busy-%s" % (timeout,),
                             daemon=True)
        t.start()
        t.join(timeout)
        if t.is_alive():
            return False, None
        if 'e' in box:
            raise box['e']
        return True, box.get('r')

    # ---- 每账号的数据文件路径(并行模型的地基) ----
    # ⚠️ cok_map 的数据目录是**进程内全局**(DEFAULT_INDEX 等)。单引擎时靠
    # _ensure_account -> set_data_dir 把全局指到当前账号就够了; 但并行模型
    # (同进程多个引擎各跑各的轮询线程)会互相覆盖这个全局 —— A 可能读到 B 的
    # 索引。所以引擎读写索引一律走**显式路径**(下面三个), 不再依赖全局状态。
    def _data_dir(self):
        """本引擎账号的数据目录; 未隔离账号退回**可写的**数据根目录。

        ⚠ 原来这里回退到 `cok_map._HERE`(模块所在目录)。在安卓端模块在
        Chaquopy 的 assets 里, 于是 automation-history.json / map-index.json
        这些**运行时文件被写进只读的打包资源目录** —— 重装即丢, 还污染 APK。
        现在统一回退到 `accounts.DATA_ROOT`(安卓端 = files/cok/data)。
        """
        if getattr(self, "account_isolated", False) and self.account_key:
            try:
                return accounts.data_dir(self.account_key)
            except Exception:  # noqa: BLE001
                pass
        try:
            os.makedirs(accounts.DATA_ROOT, exist_ok=True)
            return accounts.DATA_ROOT
        except Exception:  # noqa: BLE001
            return cok_map._HERE

    def _index_path(self):
        return os.path.join(self._data_dir(), "map-index.json")

    def _history_path(self):
        return os.path.join(self._data_dir(), "scan-history.json")

    def _record_scan_history(self, rec):
        """记一条扫描历史（库 + 文件）。

        库那份让管理页/别的进程能直接查"这个号最近扫了什么"，
        文件那份是扫描器写的快照 —— 两边都写，谁活着都能读到。
        """
        try:
            _store.archive_add("scan", self.account_key or "",
                               getattr(self, "owner", "") or "",
                               dict(rec or {}))
        except Exception as e:
            _quiet(e, "扫描归档入库")
        try:
            # ⚠️ 必须带 account_key —— 否则 cok_map.record_scan 里的
            #    account_state_set 拿到空字符串会直接跳过(它的设计如此),
            #    结果就是"扫描跑完了, 页面/管理页却一片空白"。
            rec.setdefault("account_key", self.account_key or "")
            cok_map.record_scan(dict(rec), uid=(self.account_key or None))
            # 库那份再同步一次(文件里的 runs 可能已经被别的进程更新过)
            _store.account_state_set(
                self.account_key or "",
                scan_history=cok_map.load_history(self._history_path()))
        except Exception as e:
            _quiet(e, "扫描历史上库")

    def _pid_path(self):
        return os.path.join(self._data_dir(), "scan.pid")

    def stop_app(self):
        """把 App 停掉, 把账号让出来。

        **必须做**: 游戏服同账号只允许一个连接, App 在线时网页连上去会被服务端
        主动踢掉(表现为"连接被服务端关闭"), 看起来像命令不被接受, 其实是被互踢。

        账号可来自多个渠道包。不能固定停止 nearme 国服包: 当前账号若是果盘等
        渠道包, 真正持有游戏连接的进程仍会在线，随后必然和自动打野连接互踢。

        安卓设备上没有 adb, 所以先走平台钩子(ActivityManager 杀进程);
        钩子不存在或失败再退回 adb(桌面端)。
        """
        account = getattr(self.args, "account", None) or {}
        package = str(account.get("packageName") or GAME_PKG).strip() or GAME_PKG
        hook = PLATFORM_STOP_APP
        if hook is not None:
            try:
                if hook(package):
                    self._app_stopped = True
                    return True
            except Exception:  # noqa: BLE001  钩子失败不算致命, 继续试 adb
                pass
        for adb in ADB_CANDIDATES:
            try:
                result = subprocess.run([adb, "shell", "am", "force-stop", package],
                               capture_output=True, timeout=8)
                if result.returncode == 0:
                    self._app_stopped = True
                    return True
            except Exception:
                continue
        self._app_stopped = False
        return False

    # ---------- 设置持久化(跨刷新/跨浏览器) ----------
    SETTINGS_FILE = os.path.join(_pkg_data_dir(), "web-settings.json")
    # 默认值: 保证页面回填时每一项都有值, 不会出现"上限空着、下限填了"的乱象
    DEFAULT_SETTINGS = {
        "autoSign": False, "autoShield": False, "cover": True,
        "autoPoll": True, "hookType": "generic", "hookURL": "",
        # 用户主动断开后的**持久**离线意图(账号级, 跨重启有效)。
        # 和一次性的内存闸门 self.disconnected 分工:
        #   disconnected —— "此刻我要离线", 进程重启就没了;
        #   offlineHold  —— "这个号我按住了, 别自动连", 落盘, 重启后循环照样停住。
        # 为什么必须落盘: 服务器上没有 adb, `app_online()` 恒为 False, "手机在玩
        # 就让路"那道安全网失效; 一旦重启/批量刷新把内存闸门清掉, 引擎就会无条件
        # 连游戏服, 把手机顶下线。把断开意图持久化, 才真正"断得住"。
        "offlineHold": False,
        # 被手机/其它端挤下线(服务端互踢, "连接被服务端关闭")后的处理策略。
        # 服务器上没 adb, web 轮询连上去就会把手机顶掉, 手机再登又把 web 顶掉 ——
        # 不加策略就是无休止互踢。三选一:
        #   backoff   —— 退避 kickReconnectMinutes 分钟再重试(默认, 给手机一个稳定窗口)
        #   stop      —— 停在离线, 直到用户手动「重连」(等价于被踢即 offlineHold)
        #   immediate —— 老行为: 下一轮立刻重连(会继续和手机互踢)
        "kickReconnectPolicy": "backoff",
        # backoff 策略的退避分钟数(1~720)。
        "kickReconnectMinutes": 10,
        "lvLow": 1, "lvHigh": 1,
        "perType": 50, "squads": 4, "huntMax": 0,
        # 福利中心(每日好礼/龙之馈赠)自动领取
        "autoWelfare": False,
        # 积分商城积分任务: 可领时自动领(领奖, 风险低), 默认关
        "scoreAutoClaim": False,
        # 积分商城自动购买(按用户勾选的商品、周期购买): 默认关
        "scoreAutoBuy": False,
        # 港口(码头航海贸易)自动: 默认都关, 由用户显式打开
        "dockAutoReward": False, "dockAutoSend": False,
        # 天空之境(探索消耗战力/部队, 风险高): 默认都关, 由用户显式打开
        "skyAutoReward": False, "skyAutoExplore": False,
        # 自动化安全策略。所有会写入游戏的后台规则都在服务端检查这些值，
        # 不能仅靠手机 UI 约束。
        "automationPaused": False,
        "automationMode": "execute",  # execute | notify
        "automationMaxFailures": 3,
        "automationBackoffMinutes": 15,
        # 只有需要人处理的自动化异常才进入手机提醒。all = 每次失败，
        # failures = 达到连续失败阈值后提醒，off = 不提醒。
        "automationAlertLevel": "failures",
        # 体力安全阈值(低于它就不派队/自动喝药)。猎人内部会再取
        # max(阈值, 单次出征消耗 9 点) —— 比一次出征还低没有意义。
        "huntMinStamina": 18,
        # 体力不足时自动喝体力药水（背包 200380/200381/200382）。2026-11-17 修：
        # 这个键以前**既不在 DEFAULT_SETTINGS、也不在 hunter() 的落盘白名单里**，
        # 于是 settings.get("huntAutoStamina") 恒为 None ⇒ auto_stamina 永远是 False
        # —— 用户的原始反馈「开启自动使用体力药水，但是没有使用」就是这个原因。
        "huntAutoStamina": False,
        # ★ 体力阈值自动启停(2026-11-25 新功能):
        #   打开后引擎会定时读体力 ——
        #     体力 >= huntStaminaAutoStart ⇒ **自动开启**打怪(用已保存的打怪方案);
        #     体力 <  huntStaminaAutoStop  ⇒ **自动停止**打怪(猎人线程内判定)。
        #   两个阈值都能单独配(设 0 = 不启用那一侧)。
        #   ⚠️ 停止阈值必须**小于**开启阈值, 否则"开了就立刻停"会变成死循环;
        #     `_set_setting` 会在写入时自动把另一边拉回合法区间。
        "huntStaminaAuto": False,
        "huntStaminaAutoStart": 100,
        "huntStaminaAutoStop": 50,
        # ★ 保护罩「快到期自动续时」(2026-11-25):
        #   定时检查保护罩剩余时间, 低于阈值就**自动用背包里的保护罩道具续上**
        #   (命令与手动开罩完全一样: onekeybuff.use {type:槽位, coverOld:1})。
        #   与「被攻击自动开罩」(autoShield) 是两回事:
        #     * autoShield      —— 靠服务端推送触发(被攻击/被侦查), 只在**无罩**时开;
        #     * shieldAutoRefresh —— **定时**检查, 罩快到期就续(哪怕罩还在)。
        "shieldAutoRefresh": False,
        # 阈值: 剩余时间(分钟)低于它就续。0/未设 = 不启用。
        "shieldAutoRefreshBefore": 30,
        # 用哪个槽位开罩: 0 = 跟随网页「开启保护罩」用的那个槽位;
        # 1/2/3 = 指定槽位(onekeybuff 预设)。
        "shieldAutoRefreshSlot": 0,
        # 用哪个道具(保护罩规格 id): 空 = 用槽位里已经配好的道具。
        "shieldAutoRefreshSpec": "",
        # 打怪兵种配比: 每队最多几种兵(1~4 的整数), 1 = 每队一种兵
        "huntMix": 1,
        "skyMinPower": 0,
        "dockMinResourceReserve": 0,
        # 商城(独立 Tab)定时购买配置: {mallId: [{targetId,name,period,maxPrice,num,enabled}]}
        # 以前只存在内存 self.mall_auto_buy, 服务一重启(部署/回收)就没了 ——
        # 表现为"勾选启用后刷新页面又变回未勾选"。落进 settings(DB 权威 + 文件兜底,
        # 按账号隔离)后跨重启保留。
        "mallAutoBuy": {},
        # 定时任务调度层(见 docs/SCHEDULER.md)用户可调项:
        #   taskIntervalOverrides —— {taskKey: 秒} 覆盖某任务的检查间隔;
        #   taskDisabled          —— 用户手动停用的任务 key 列表。
        # 默认空 = 全部按注册表声明的间隔跑、都不停用。
        "taskIntervalOverrides": {},
        "taskDisabled": [],
    }

    @staticmethod
    def _clean_mall_auto_buy(cfg):
        """把商城定时购买配置规整成统一结构, 保存与加载共用同一套清洗。

        入参: {mallId: [{targetId,name,period,maxPrice,num,forceBuy,enabled}]}
        非法 mallId / 缺 targetId 的条目直接丢弃, 不让脏数据进内存或落盘。
        """
        clean = {}
        if not isinstance(cfg, dict):
            return clean
        for mid, items in cfg.items():
            if not isinstance(items, list):
                continue
            clean_items = []
            for it in items:
                if not isinstance(it, dict):
                    continue
                tid = str(it.get("targetId") or "").strip()
                if not tid:
                    continue
                try:
                    num = int(it.get("num") or 1)
                except (TypeError, ValueError):
                    num = 1
                try:
                    force_buy = int(it.get("forceBuy") or 0)
                except (TypeError, ValueError):
                    force_buy = 0
                max_price = it.get("maxPrice")
                if max_price is not None:
                    try:
                        max_price = float(max_price)
                    except (TypeError, ValueError):
                        max_price = None
                clean_items.append({
                    "targetId": tid,
                    "name": str(it.get("name") or ""),
                    "period": str(it.get("period") or "daily"),
                    "maxPrice": max_price,
                    "num": max(1, num),
                    "forceBuy": force_buy,
                    "enabled": bool(it.get("enabled", False)),
                })
            clean[str(mid)] = clean_items
        return clean

    AUTOMATION_RULES = (
        ("autoSign", "每日签到"),
        ("autoShield", "被攻击自动保护"),
        ("autoWelfare", "福利自动领取"),
        ("scoreAutoClaim", "积分任务自动领取"),
        ("scoreAutoBuy", "积分商城自动购买"),
        ("dockAutoReward", "港口自动领取"),
        ("dockAutoSend", "港口自动分派"),
        ("skyAutoReward", "天空之境自动领奖"),
        ("skyAutoExplore", "天空之境自动探索"),
        ("allianceDonate", "联盟自动捐献"),
        ("allianceSignIn", "联盟自动签到"),
        ("assistAuto", "一键完成自动执行"),
        # ★ 体力阈值自动启停(2026-11-25): 登记成一条"规则", 让它在自动化看板里
        #   可见可查(用户能看到自己到底开没开), 而不是藏在设置项里。
        ("huntStaminaAuto", "体力阈值自动启停"),
        # ★ 保护罩快到期自动续时(2026-11-25): 定时检查, 罩快到期就自动用道具续上
        ("shieldAutoRefresh", "保护罩自动续时"),
    )

    def _load_settings(self):
        d = {}
        # 1) 库优先（跨进程/重启后可查；平台模式下每人一份）
        from_db = self._load_settings_db()
        if from_db is not None:
            merged = dict(self.DEFAULT_SETTINGS)
            merged.update(from_db)
            return merged
        # 2) 文件兜底（老部署升级 / 库不可写）
        try:
            with open(self._settings_file(), encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                d = loaded
        except Exception:
            # 首次把旧的全局配置平滑带入账号独立配置；之后不会再共享。
            if self._settings_file() != self.SETTINGS_FILE:
                try:
                    with open(self.SETTINGS_FILE, encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        d = loaded
                except Exception as e:
                    # 首次把旧的全局配置平滑带入账号独立配置；之后不会再共享。
                    _quiet(e, "迁移全局配置")
        merged = dict(self.DEFAULT_SETTINGS)
        merged.update(d)
        return merged

    def _save_settings(self):
        # 先落库：DB 是权威（跨进程/重启后可查），文件只是快照。
        # 顺序很重要 —— 文件写失败还有 DB 兜着，反过来就只剩"看着有、其实没有"。
        try:
            self._save_settings_db()
        except Exception as e:
            _quiet(e, "配置落库")
        try:
            path = self._settings_file()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.settings, f, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
        except Exception as e:
            # 文件写失败**不是小事**: DB 那边可能也没成, 用户改了配置一重启就丢。
            _quiet(e, "配置写文件")

    def _load_settings_db(self):
        """从库里读配置；没有就返回 None（让文件那边兜）。

        读不到**不算错误**：老部署升级上来时库里是空的，此时该用文件那份。
        """
        try:
            if getattr(self, "account_isolated", False) and self.account_key:
                got = _store.account_settings_db_get(self.account_key, None)
            else:
                got = _store.user_settings_get(getattr(self, "owner", ""), None)
        except Exception:
            return None
        if isinstance(got, dict) and got:
            return got
        return None

    def _save_settings_db(self):
        """把当前配置写进库。

        账号就是隔离边界, 所以**按归属二选一写**, 和 `_load_settings_db()`
        的读取优先级严格对齐：
          * 已入库账号 → 只写 `acct:<gameUid>`（账号级）。
            过去这里**同时**覆写 `owner:<uid>`：A 号一存就把用户级写成 A 的配置,
            B 号再存又写成 B 的 —— 用户级那份被反复串写, 成了"最后一个保存的号"
            的影子配置, 一旦 DB 兜底/未入库账号去读它就读到别人的开关。
          * 未入库账号 → 写 `owner:<uid>`（用户级, 平台模式）或全局（单用户）。
        读那支按同样条件取, 所以"改了开关引擎重载走另一支"不会发生。
        """
        doc = dict(self.settings or {})
        owner = getattr(self, "owner", "")
        if getattr(self, "account_isolated", False) and self.account_key:
            try:
                _store.account_settings_db_set(self.account_key, doc)
            except Exception as e:
                _quiet(e, "配置落库")
            return
        try:
            _store.user_settings_put(owner, doc)
        except Exception as e:
            _quiet(e, "配置落库")

    def _settings_file(self):
        # 账号就是隔离边界: 已入库账号一律落到**自己**的数据目录, 和同一用户名下
        # 的其它号互不干扰。gameUid 服务端唯一且注册表里一个 gameUid 只归一个
        # owner, 所以账号级路径天然不会跨用户撞车。
        if getattr(self, "account_isolated", False) and self.account_key:
            return accounts.data_path(self.account_key, "automation-settings.json")
        # 未入库账号(临时/设备带入)没有独立 gameUid 目录: 平台模式下按**用户**
        # 兜底, 避免两个人的未入库号都落到全局 data/ 互相覆盖; 单用户模式回退全局。
        owner = getattr(self, "owner", "")
        if owner:
            return os.path.join(accounts.DATA_ROOT, "u", accounts.safe_key(owner),
                                "web-settings.json")
        return self.SETTINGS_FILE

    def _automation_history_path(self):
        return os.path.join(self._data_dir(), "automation-history.json")

    def _task_stats_path(self):
        return os.path.join(self._data_dir(), "task-stats.json")

    def _load_task_stats(self):
        """读取任务达成事件账本；损坏或旧格式时从干净基线重新开始。"""
        # 库优先（跨进程可查）；文件是快照
        try:
            from_db = _store.account_state_get(self.account_key or "")
            if isinstance(from_db, dict) and from_db.get("task_stats"):
                data = dict(from_db["task_stats"])
                if isinstance(data.get("events"), list):
                    data.setdefault("version", 1)
                    data.setdefault("started_at", int(time.time()))
                    data.setdefault("baseline", {})
                    data.setdefault("current", {})
                    return data
        except Exception as e:
            _quiet(e, "读任务统计")
        try:
            with open(self._task_stats_path(), encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("events"), list):
                data.setdefault("version", 1)
                data.setdefault("started_at", int(time.time()))
                data.setdefault("baseline", {})
                data.setdefault("current", {})
                return data
        except Exception as e:
            _quiet(e, "读任务统计")
        return {"version": 1, "started_at": int(time.time()), "baseline": {},
                "current": {}, "events": []}

    def _save_task_stats(self):
        # 同 settings：先库后文件
        try:
            _store.account_state_set(
                self.account_key or "",
                task_stats=dict(self.task_stats or {}))
        except Exception as e:
            _quiet(e, "写任务统计")
        try:
            path = self._task_stats_path()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            self.task_stats["events"] = (self.task_stats.get("events") or [])[-1000:]
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.task_stats, f, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, path)
        except Exception as e:
            _quiet(e, "写任务统计")

    @staticmethod
    def _task_periods(server_date):
        """将服务器日期归一为日 / ISO 周 / 月，时区不再由手机本地时间猜。"""
        try:
            day = datetime.date.fromisoformat(str(server_date)[:10])
        except (TypeError, ValueError):
            day = datetime.datetime.now().date()
        iso = day.isocalendar()
        return {"day": day.isoformat(), "week": "%04d-W%02d" % (iso[0], iso[1]),
                "month": day.strftime("%Y-%m")}

    @staticmethod
    def _task_snapshot(states):
        """从 watcher 的只读状态提取可稳定比较的任务键。"""
        states = states or {}
        daily = states.get("dailyQuest") or {}
        lord = states.get("lordTask") or {}
        story = states.get("storyTask") or {}
        sign = states.get("dailySign") or {}
        ready = sorted(str(x.get("id")) for x in (daily.get("可领日常任务") or [])
                       if isinstance(x, dict) and x.get("id") is not None)
        weekly = sorted(str(x) for x in (daily.get("周任务可领奖励") or []) if x is not None)
        finished_story = sorted(str(x.get("id")) for x in (story.get("任务") or [])
                               if isinstance(x, dict) and str(x.get("state")) == "1"
                               and x.get("id") is not None)
        return {
            "signed": sign.get("今日已签") is True,
            "daily_ready": ready,
            "weekly_ready": weekly,
            "week_end": str(daily.get("周结束时间") or ""),
            "lord_claimed": int(lord.get("已领档位数") or 0),
            "lord_remaining": int(lord.get("未完成任务数") or 0),
            "story_finished": finished_story,
            "story_total": int(story.get("任务数") or len(story.get("任务") or [])),
        }

    def _record_task_stat(self, kind, count, periods, detail="", source="sync"):
        """记录一条实际达成；detail 保留给移动端展示具体任务/奖励。"""
        count = int(count or 0)
        if count <= 0:
            return
        self.task_stats.setdefault("events", []).append({
            "at": int(time.time()), "kind": kind, "count": count,
            "detail": str(detail or ""), "source": source,
            "day": periods["day"], "week": periods["week"], "month": periods["month"],
        })

    def _record_task_completion(self, kind, count=1, detail="", source="manual"):
        """供真实成功操作调用，以服务端日期归档而不是设备本地日期。"""
        with self.lock:
            self._record_task_stat(kind, count, self._task_periods(self.daemon.ctx().get("date")),
                                   detail=detail, source=source)
            self._save_task_stats()

    def _record_hunt_kills(self, kills):
        """把自动打怪的**累计击杀数**记进"任务达成明细"(只记累计数, 不记明细)。

        用**增量**记账: 只有比上次多出来的部分才算新击杀,
        否则会把累计值反复累加(每轮 tick 都加一次 -> 数字暴涨)。

        返回本次记入的数量(0 = 没有新增击杀)。
        """
        try:
            n = int(kills or 0)
        except (TypeError, ValueError):
            return 0
        seen = int(getattr(self, "_hunt_kills_seen", 0) or 0)
        delta = n - seen
        if delta <= 0:
            return 0
        self._hunt_kills_seen = n
        try:
            # detail 留空 -> 面板上只显示"打怪击杀 N", 不展开明细
            self._record_task_completion("hunt_kills", delta, "", source="auto")
        except Exception:  # noqa: BLE001
            pass
        return delta

    def _record_from_event(self, kind, payload):
        """从 daemon 事件里提取**真实领取**并记账(权威计数源)。

        - sign         : 签到成功(有奖励且无错误码) -> 每服务器日至多一次
        - claim_result : 每领到一笔奖励(award 非空) -> 按 taskKind 归类
        港口 / 好礼 / 天空走各自的 _record_task_completion, 不在这里重复。
        """
        if not isinstance(payload, dict):
            return
        if kind == "sign":
            if payload.get("errorCode"):
                return
            # daemon 只在 monthlySign.sign **写成功**后才 emit "sign"(已签走
            # sign_skip, 失败走 sign_error), 所以"无错误码"即视为真实签到;
            # 不强求 reward 非空, 避免个别无奖励返回被漏记。
            day = self._task_periods(self.daemon.ctx().get("date"))["day"]
            with self.lock:
                for ev in (self.task_stats.get("events") or []):
                    if ev.get("kind") == "sign" and ev.get("day") == day:
                        return   # 当天已记过签到, 不重复
            self._record_task_completion("sign", 1, "每日签到", source="auto")
            return
        if kind == "claim_result":
            if payload.get("errorCode"):
                return
            award = payload.get("award")
            if not award:
                return   # 没真领到(award 为空)就不算达成
            task_kind = payload.get("taskKind") or "task_reward"
            detail = ""
            try:
                if isinstance(award, list):
                    detail = ", ".join(self._reward_text(award))
            except Exception:  # noqa: BLE001
                detail = ""
            if not detail:
                detail = {"lord_milestone": "领主任务阶段奖励",
                          "weekly_reward": "周任务奖励",
                          "story_task": "主线任务奖励"}.get(task_kind, "任务奖励")
            self._record_task_completion(task_kind, 1, detail, source="auto")
            return

    def _update_task_stats(self, states, server_date):
        """刷新"当前周期状态"展示用的快照 —— **不再用差分计数**。

        旧做法是对比上一轮快照里"可领"的任务来计数, 但"可领"≠"已领":
        一个任务只要可领却没领, 跨天/跨周会被反复记; 装控制台当天已完成的
        部分又会被首轮基线整段吞掉。真实的日/周/月计数现在改由
        `_record_from_event` 在**领取成功**时写入(见 emit 包装)。
        这里只维护 `current`, 给页面"当前状态"那行用。
        """
        current = self._task_snapshot(states)
        with self.lock:
            self.task_stats["current"] = current
            self.task_stats.setdefault("baseline", {})
            self._save_task_stats()

    def _task_stats_view(self):
        """返回看板所需的周期汇总和当前周期任务状态。"""
        doc = self.task_stats or {}
        events = doc.get("events") or []
        periods = self._task_periods(self.daemon.ctx().get("date"))
        labels = {"sign": "每日签到", "daily_task": "日常任务", "weekly_reward": "周任务奖励",
                  "lord_milestone": "领主任务阶段", "story_task": "主线任务",
                  "dock_reward": "港口领取", "dock_cargo_reward": "码头宝箱领取",
                  "welfare_daily": "每日好礼", "welfare_dragon": "龙之馈赠",
                  "sky_reward": "天空之境探索奖励",
                  "sky_explore": "天空之境探索",
                  # 打怪: 只记累计击杀数(不记明细)
                  "hunt_kills": "打怪击杀"}
        out = {"started_at": int(doc.get("started_at") or 0), "current": doc.get("current") or {},
               "periods": {}}
        for name, value in periods.items():
            breakdown = {}
            for item in events:
                if item.get(name) == value:
                    kind = item.get("kind")
                    row = breakdown.setdefault(kind, {"count": 0, "details": {}})
                    count = int(item.get("count") or 0)
                    row["count"] += count
                    detail = str(item.get("detail") or "")
                    if detail:
                        row["details"][detail] = row["details"].get(detail, 0) + count
            rows = []
            for key, row in sorted(breakdown.items()):
                rows.append({"key": key, "label": labels.get(key, key), "count": row["count"],
                             "details": [{"label": detail, "count": count}
                                         for detail, count in sorted(row["details"].items())]})
            out["periods"][name] = {"label": value, "total": sum(row["count"] for row in breakdown.values()),
                                    "breakdown": rows}
        return out

    def _load_automation_history(self):
        # 库优先：管理页/别的进程写入的历史也要能看到。
        # 归档表按行存（只追加），取最近 300 条 —— 和文件那份的窗口一致。
        try:
            rows = _store.archive_list(kind="automation",
                                       key=self.account_key or "", limit=300)
            if rows:
                return [r["doc"] for r in rows]
        except Exception as e:
            _quiet(e, "读自动化历史")
        try:
            with open(self._automation_history_path(), encoding="utf-8") as f:
                data = json.load(f)
            return data[-300:] if isinstance(data, list) else []
        except Exception:
            return []

    def _save_automation_history(self):
        # 库那份是**按行追加**的（见 `_automation_record`），这里只负责文件快照
        try:
            path = self._automation_history_path()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.automation_history[-300:], f, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception as e:
            _quiet(e, "写自动化历史")

    def _automation_rule(self, key):
        rule = self.automation_state.setdefault("rules", {}).setdefault(key, {})
        rule.setdefault("last_at", 0)
        rule.setdefault("last_success_at", 0)
        rule.setdefault("last_result", "waiting")
        rule.setdefault("last_reason", "等待下一次检查")
        rule.setdefault("failures", 0)
        return rule

    def _automation_record(self, key, status, summary, reason="", source="auto", force=False):
        now = int(time.time())
        rule = self._automation_rule(key)
        # 正常等待是高频巡检的预期结果。状态和原因没有变化时不反复写历史，
        # 否则 8 条规则会很快冲掉用户真正需要查看的成功/失败记录。
        if (not force and status == "waiting" and rule.get("last_result") == status
                and rule.get("last_reason") == (reason or summary)
                and now - int(rule.get("last_at") or 0) < 3600):
            return
        rule.update({"last_at": now, "last_result": status,
                     "last_reason": reason or summary})
        if status == "success":
            rule["last_success_at"] = now
            rule["failures"] = 0
        elif status == "failed":
            rule["failures"] = int(rule.get("failures") or 0) + 1
        else:
            rule["failures"] = int(rule.get("failures") or 0)
        record = {"id": "%d-%s" % (now * 1000, key), "at": now,
                  "account_key": self.account_key, "source": source,
                  "rule": key, "status": status, "summary": summary,
                  "reason": reason, "attempt": int(rule.get("failures") or 0) + 1}
        self.automation_history.append(record)
        self.automation_history = self.automation_history[-300:]
        # 按行写进归档（history 只追加、不重写，避免每次改都重排 300 条）
        try:
            _store.archive_add("automation", self.account_key or "",
                               getattr(self, "owner", "") or "", record,
                               size=len(self.automation_history))
        except Exception as e:
            _quiet(e, "落库")
        self._save_automation_history()

    def _automation_alerts(self):
        """当前真正需要人工关注的自动化异常，供原生端待办和通知共用。"""
        level = self.settings.get("automationAlertLevel", "failures")
        if level == "off":
            return []
        threshold = max(1, int(self.settings.get("automationMaxFailures") or 3))
        alerts = []
        for key, label in self.AUTOMATION_RULES:
            state = self._automation_rule(key)
            failures = int(state.get("failures") or 0)
            if state.get("last_result") != "failed":
                continue
            if level == "failures" and failures < threshold:
                continue
            alerts.append({"key": key, "label": label,
                           "reason": state.get("last_reason") or "自动化执行失败",
                           "failures": failures,
                           "last_at": int(state.get("last_at") or 0),
                           "backoff": failures >= threshold})
        return alerts

    def _automation_allowed(self, key):
        if self.settings.get("automationPaused"):
            return False, "已暂停全部自动化"
        if self.settings.get("automationMode") == "notify":
            return False, "仅提醒模式，不会写入游戏"
        rule = self._automation_rule(key)
        limit = max(1, int(self.settings.get("automationMaxFailures") or 3))
        backoff = max(1, int(self.settings.get("automationBackoffMinutes") or 15)) * 60
        if int(rule.get("failures") or 0) >= limit and time.time() - int(rule.get("last_at") or 0) < backoff:
            return False, "连续失败，正在退避 %d 分钟" % (backoff // 60)
        return True, ""

    def _automation_snapshot(self):
        rules = []
        for key, label in self.AUTOMATION_RULES:
            state = dict(self._automation_rule(key))
            enabled = bool(self.settings.get(key, False))
            if self.settings.get("automationPaused"):
                status, reason = "paused", "已暂停全部自动化"
            elif not enabled:
                status, reason = "disabled", "规则未开启"
            elif self.settings.get("automationMode") == "notify":
                status, reason = "notify", "仅提醒，不会写入游戏"
            else:
                status, reason = state.get("last_result", "waiting"), state.get("last_reason", "等待下一次检查")
            rules.append(dict(key=key, label=label, enabled=enabled, status=status,
                              reason=reason, last_at=state.get("last_at", 0),
                              last_success_at=state.get("last_success_at", 0),
                              failures=state.get("failures", 0),
                              next_check_at=int(self.last_poll or 0) + int(self.args.interval or 300)))
        return {"paused": bool(self.settings.get("automationPaused")),
                "mode": self.settings.get("automationMode", "execute"),
                "rules": rules, "history": list(reversed(self.automation_history[-80:])),
                "alerts": self._automation_alerts(),
                # 规则键 -> 显示名。看板的动作流水按 `rule` 键展示,需要把
                # autoWelfare / dockAutoReward / mall_auto_buy 这种键翻成中文名。
                # 覆盖两处来源:① AUTOMATION_RULES 那 12 条子开关;② 定时任务
                # 注册表(含商城 mall_auto_buy —— 它不在 AUTOMATION_RULES 里,
                # 不补上看板就只能显示裸 key)。纯只读,不影响 rules 的统计口径。
                "labels": self._task_labels(),
                # 定时任务的可运维视图(显示名/间隔/停用/周期/写),给看板任务设置区。
                "tasks": self._scheduler_tasks(),
                "policy": {k: self.settings.get(k) for k in (
                    "automationMaxFailures", "automationBackoffMinutes", "automationAlertLevel", "huntMinStamina",
                    "skyMinPower", "dockMinResourceReserve",
                    # ★ 体力阈值自动启停(2026-11-25): 安卓端策略页要显示/可改
                    "huntStaminaAuto", "huntStaminaAutoStart", "huntStaminaAutoStop")}}

    def _task_labels(self):
        """规则键 -> 中文显示名,给看板的动作流水翻译 `rule` 键。

        合并两处:① AUTOMATION_RULES 那 12 条子开关;② 定时任务注册表
        (`cok_tasks.REGISTRY`,含商城 mall_auto_buy)。注册表后合并,保证
        像 mall_auto_buy 这种只在注册表里的键也有名字。
        """
        labels = {key: label for key, label in self.AUTOMATION_RULES}
        try:
            for key, spec in _tasks.REGISTRY.items():
                labels.setdefault(key, spec.label)
        except Exception:  # noqa: BLE001
            pass
        return labels

    def _scheduler_tasks(self):
        """注册表里每个定时任务的"可运维"视图,给看板的任务设置区渲染。

        纯只读: 显示名 / 生效间隔(含用户覆盖)/ 是否被用户停用 / 周期 / 是否写
        操作。停用与间隔由 `set-task-config` 动作写回 settings。
        """
        disabled = self.settings.get("taskDisabled") or []
        if not isinstance(disabled, (list, tuple, set)):
            disabled = []
        out = []
        try:
            for key, spec in _tasks.REGISTRY.items():
                out.append({
                    "key": key,
                    "label": spec.label,
                    "every": _tasks.task_interval(self, spec),
                    "default_every": int(spec.every),
                    "disabled": key in disabled,
                    "period": spec.period,
                    "write": bool(spec.write),
                })
        except Exception:  # noqa: BLE001
            pass
        return out

    def _record_manual_action(self, act, result):
        if act == "refresh-now":
            return
        labels = {"sign": "手动签到", "claim": "手动领取任务奖励",
                  "assist-onekey": "手动收取领地资源", "shield": "手动开启保护罩",
                  "speedup": "手动加速队列", "hunt": "手动打怪操作",
                  "dock": "手动港口操作", "sky": "手动天空之境操作",
                  "welfare": "手动领取福利", "score": "手动积分商城操作"}
        if act not in labels:
            return
        ok = bool((result or {}).get("ok", False))
        note = str((result or {}).get("errorText") or (result or {}).get("errorCode")
                   or (result or {}).get("hint") or (result or {}).get("note")
                   or (result or {}).get("error") or "已提交")
        self._automation_record(act, "success" if ok else "failed", labels[act], note, source="manual")

    def app_online(self):
        """检测 App 是否在跑(游戏服同账号只允许一个连接, 必须互相让路)。

        走**进程内共享缓存**: 多个引擎对同一台设备不再各自 shell adb,
        TTL 内复用同一次探测结果。
        """
        value = app_online_cached()
        self._app_online_flag = value
        return value

    # ---------- 生命周期 ----------
    def start(self):
        self._thread = threading.Thread(target=self._loop, name="cok-web-engine", daemon=True)
        self._thread.start()

    def stop(self):
        """停止后台引擎，并立即放弃它持有的游戏服连接。

        EngineManager 在账号导入/切换时会 prune 旧引擎。只置 stop 标志会让
        已建立的连接等到下一轮循环才释放，新引擎若连接同账号就会被服务端
        互踢。关闭 socket 是可重入的，故意不等待可能卡住的网络 I/O。
        """
        self._stop.set()
        try:
            self._hunter_stop()
        except Exception:  # noqa: BLE001
            pass
        cli = self.daemon.client
        self.daemon.client = None
        if cli is not None:
            try:
                cli.close()
            except Exception:  # noqa: BLE001
                pass
        with self.lock:
            self.connected = False
            self._hunter_starting = False

    def sync_in_background(self):
        """Request an immediate first snapshot without holding an API response open.

        A newly imported channel account may have auto-poll disabled from a prior
        account's settings.  In that case the normal loop intentionally stays
        idle, which left the mobile UI looking as if importing had done nothing.
        This one-shot read is explicit user intent and is serialized by op_lock.
        """
        with self.lock:
            # 去重: 已有一条即时同步线程在跑就不再起 —— 快速来回切账号时,
            # 多条线程会一起抢 op_lock, 反而让切换更慢更不连贯。
            if self._sync_inflight:
                return
            # 被用户显式按住离线的号: 切过去"看一眼"不等于要重连。这里**不**发起
            # 同步(发起就会连游戏服, 把手机顶下线) —— 停在离线, 等用户点「重连」。
            if self.offline_held():
                self.disconnected = True
                self.connected = False
                self.phase = "已断开"
                return
            self._sync_inflight = True
            self.disconnected = False
            self.phase = "正在同步"

        def run():
            try:
                result = self.refresh_now()
                if not result.get("ok"):
                    note = str(result.get("note") or "")
                    with self.lock:
                        # ⚠️⚠️ **2026-11-22**: "让出账号"(自动打怪占用连接 / App 在线)
                        #    是**设计内**的让路, **不是故障**。
                        #    以前一律写成 phase="同步失败" + last_error=原因
                        #    ⇒ 页面顶灯报「连接异常」、诊断里也挂一条错误 ——
                        #    线上实测: 打怪运行时点「重连」就变成这样。
                        #    ⇒ 让路只改 phase, 不写 last_error(还顺手清掉上一轮的残留)。
                        if "让出账号" in note:
                            self.phase = ("自动打怪占用连接"
                                          if self._hunter_active() else "已让出账号")
                            self.last_error = None
                        elif ("本轮跳过" in note
                              or "账号被其他工具占用" in note
                              or "账号正被占用" in note):
                            # ⚠️⚠️ **2026-11-24**: 账号被占用而「本轮跳过」也是让路,
                            #    **不是故障**。`_poll_once` 的 AccountBusy 分支已经
                            #    特意**不写** last_error(占用不是故障), 但这里的 else
                            #    又把它当「同步失败」焊进了 last_error ⇒ 顶灯常驻报
                            #    「连接异常 · 账号被其他工具占用, 本轮跳过(...; web-poll)」,
                            #    而真相只是"这一轮撞上了别人(常是本进程后台轮询线程),
                            #    跳过即可"。⇒ 和「让出账号」一视同仁: 只改 phase, 不写
                            #    last_error(顺手清掉上一轮残留), 占用一结束下一轮自然刷新。
                            self.phase = "账号被占用, 已跳过本轮(稍后自动刷新)"
                            self.last_error = None
                        else:
                            self.phase = "同步失败"
                            self.last_error = str(
                                result.get("note") or "读取游戏数据失败")[:200]
            finally:
                with self.lock:
                    self._sync_inflight = False

        threading.Thread(target=run, name="cok-initial-sync", daemon=True).start()

    def _poll_once(self, want_watch=True, due_specs=None):
        """跑一轮轮询: 连上 -> 拉全部 watcher -> 断开(ondemand 模式)。

        返回 (ok, note)。App 在线时让路, 不抢账号。

        `want_watch` / `due_specs` 是 Phase 2 的"独立时钟"参数(见 docs/SCHEDULER.md):
          * 默认 `want_watch=True, due_specs=None` ⇒ 拉全部 watcher + 跑全部任务,
            与改造前**逐字节一致**(手动刷新 refresh_now / 初始同步都走默认)。
          * 后台 _loop 按各自到期时刻传入: watcher 到期才 `want_watch=True`,
            并只把"本跳到期的任务"放进 `due_specs`。

        **锁的分工(不要合并)**:
          op_lock —— 串行化"对游戏服的操作", 网络 I/O 全程持有
          lock   —— 只保护内存状态, 持有时间必须毫秒级
        早先用同一把锁, 轮询/操作期间 /api/state 整个卡死(最长 60 秒),
        页面表现为"按钮点了没反应"。拆开后页面永远可读。

        另外还有**跨进程**的账号锁(cok_client.account_lock):
        游戏服同账号只允许一个连接, 网页控制台和命令扫描脚本同时用同一个账号
        会被服务端互踢(表现为"连接被服务端关闭")。拿不到锁就跳过本轮。
        """
        with self.op_lock:
            if self._hunter_active():
                # ⚠️ 必须带"让出账号"这个关键字: _loop 靠它判断"这轮别碰连接,
                #    睡到下轮"。少了它就会继续走「推送监听」分支, 戳一下连接 ->
                #    重连 -> 把 AutoHunter 的连接踢了(同账号只允许一个连接),
                #    表现就是"点打怪后 30 秒报连接被服务端关闭"。
                return False, "自动打怪占用连接, 已让出账号, 已跳过本轮"
            if not self.persistent and self.daemon.client is None and self.app_online():
                with self.lock:
                    self.app_yield = True
                    self.connected = False
                return False, "App 在线, 已让出账号"
            with self.lock:
                self.app_yield = False
            if not self._ensure_account():
                with self.lock:
                    self.connected = False
                    self.last_error = self.account_error
                return False, "设备未连接, 请检查 USB/无线调试"
            try:
                with cok_client.account_lock(timeout=0.0, purpose="web-poll",
                                             key=self._lock_key()):
                    return self._poll_locked(want_watch=want_watch,
                                             due_specs=due_specs)
            except cok_client.AccountBusy as e:
                # ⚠️ "账号正被占用" 不是故障(打怪时账号被独占是设计内的让路),
                # 别写进 last_error —— 否则顶灯会误报"连接异常"。
                with self.lock:
                    self.connected = False
                return False, "账号被其他工具占用, 本轮跳过(%s)" % str(e)[:60]
            except Exception as e:  # noqa: BLE001
                with self.lock:
                    self.connected = False
                    self.last_error = str(e)[:200]
                # 被服务端踢下线(手机/其它端登录, 同账号互踢)单独处理:
                # 按用户配置的策略退避/停止/立即重连, 而不是无脑下一轮又连回去。
                if "连接被服务端关闭" in str(e):
                    return False, self._handle_kick()
                return False, "刷新失败: %s" % str(self.last_error)[:120]

    def _handle_kick(self):
        """被服务端踢下线后按策略处理, 返回给 _loop 的 note。

        三种策略(账号级设置 kickReconnectPolicy):
          immediate —— 老行为, 什么都不做, 下一轮循环照常重连(会继续互踢);
          stop      —— 落盘 offlineHold, 停在离线, 等用户手动「重连」;
          backoff   —— 置退避截止时间, 循环到点前不重连(默认, 给手机稳定窗口)。
        """
        policy = str(self.settings.get("kickReconnectPolicy") or "backoff")
        if policy == "immediate":
            return "被服务端踢下线(同账号互踢), 将在下一轮重连"
        if policy == "stop":
            self._set_offline_hold(True)
            with self.lock:
                self.disconnected = True
            return "被服务端踢下线, 已停在离线(点「重连」恢复)"
        # backoff(默认)
        try:
            minutes = max(1, min(720, int(self.settings.get("kickReconnectMinutes") or 10)))
        except (TypeError, ValueError):
            minutes = 10
        with self.lock:
            self._kick_backoff_until = time.time() + minutes * 60
        return "被服务端踢下线, 退避 %d 分钟后再重试" % minutes

    def _connect_game_server(self):
        """连接游戏服，并在服务端指出角色迁服时修复已保存的区服信息。

        为什么需要: 手机上可能同时装了多个渠道包(国服/渠道服), 它们的
        SharedPreferences 里各有一套账号 —— 其中一套可能没登录/被风控
        (服务端回 `{"ep":["E002"],"ec":28}`), 而我们真正在玩的是**内置凭据**
        那个号。以前是"设备账号字段齐就用设备账号", 一旦那套号登不上,
        控制台就整个连不上(页面只显示"连接异常 E002")。

        内置凭据是从线上登录请求复原的(signCode 来自 APK 签名), 不依赖设备。
        """
        # 先清掉"猎人跑完但连接还挂着"的残留(否则会被登记表当成占用)
        self._close_stale_hunter_client()
        # ⚠️ 账号被自动打怪/扫描占用时**不要**建连接(会把占用者的那条踢掉)
        self._assert_account_free("本轮轮询")
        try:
            self.daemon.connect()
            return
        except Exception as e:  # noqa: BLE001
            first = str(e)[:120]
        if self._refresh_registered_account_zone(first):
            try:
                self.daemon.connect()
                return
            except Exception as e:  # noqa: BLE001
                first = str(e)[:120]
        if self.account_source != "设备":
            raise RuntimeError(first)
        # 设备账号不行 -> 换内置凭据
        builtin = dict(cok_client.ACCOUNT)
        builtin.setdefault("host", getattr(self.args, "game_host", None)
                           or cok_client.DEFAULT_HOST)
        builtin.setdefault("port", int(getattr(self.args, "game_port", None)
                                       or cok_client.DEFAULT_PORT))
        self.args.account = builtin
        self.account_source = "内置"
        self.account_note = ("设备账号登不上(%s), 已改用内置凭据" % first)
        self.daemon.connect()

    def _refresh_registered_account_zone(self, login_error):
        """修复已入库角色过期的区服、端口和登录字段。

        角色迁服后，旧的 ``zn`` 或 ``serverId`` 会让登录服返回
        ``E003_ZONE_<实际区服>``，该响应没有会话 ``id``。从 pfId 重查
        getserverlist.php 可得到角色当前的 zone/uuid/buildCode；只在返回的
        gameUid 与当前账号一致时才写回，避免把账号 A 的凭据套给账号 B。
        """
        match = re.search(r"E003_ZONE_(\d+)", str(login_error or ""))
        if not self.account_key:
            return False
        current = accounts.get_account(self.account_key)
        if not current:
            return False
        pf_id = str(current.get("pfId") or current.get("platformUid") or "").strip()
        if not pf_id:
            return False
        try:
            import cok_gamesvc
            pf = str(current.get("pf") or "")
            channel_name = str(current.get("channel") or "")
            if not channel_name:
                channel_name = pf[3:] if pf.startswith("cn_") else pf
            resolved = cok_gamesvc.resolve_character(
                pf_id,
                pf=pf or None,
                channel=channel_name or None,
                package=current.get("packageName") or None,
            )
        except Exception:  # noqa: BLE001
            return False
        if not resolved.get("ok") or str(resolved.get("gameUid")) != self.account_key:
            return False
        actual_zone = str(resolved.get("zn") or "")
        expected_zone = "COK%s" % match.group(1) if match else ""
        if expected_zone and actual_zone != expected_zone:
            return False
        updated = dict(current)
        for field in ("uuid", "buildCode", "zn", "serverId"):
            value = resolved.get(field)
            if value:
                updated[field] = str(value)
        game_port = cok_gamesvc.game_tcp_port(resolved.get("serverId"))
        if game_port:
            updated["port"] = game_port
        if updated == current:
            return False
        accounts.save_account(updated)
        self._apply_account_meta(updated, self.account_source)
        self.account_note = "已将账号区服更新为 %s，正在重新连接" % actual_zone
        return True

    def _publish_watcher_state(self, name, state):
        """Expose each successful watcher result without waiting for full poll."""
        with self.lock:
            self.states[name] = state
            self.connected = True
            self.last_error = None
            self.last_poll = time.time()
            self.last_ok_poll = self.last_poll
            if name == "buildQueue" and isinstance(state, dict):
                self.gold = state.get("金币")
        # 缓存落库（进程外可见）：管理页/别的进程要知道"这个号上次看到什么"，
        # 而且重启后网页不用等下一次轮询才把卡片填上。
        # ⚠️ 不持 self.lock 写库 —— 写库是磁盘 IO，持锁会把轮询线程全堵在后面。
        self._persist_state_kind(name, state)

    def _restore_states(self):
        """重启后从库里回填显示缓存。

        没有这一步，重启后所有卡片都要等下一次成功轮询才有内容 ——
        用户看到一片"未加载"，很容易以为功能坏了。
        """
        try:
            cached = _store.client_state_list(getattr(self, "owner", "") or "",
                                              self.account_key or "")
        except Exception:
            return
        for name, doc in (cached or {}).items():
            try:
                if name in self.states:
                    continue
                if isinstance(doc, dict):
                    d = dict(doc)
                    d.pop("at", None)
                    if d:
                        self.states[name] = d
                elif isinstance(doc, list) and doc:
                    self.states[name] = doc
            except Exception:
                continue

    def _persist_state_kind(self, name, state):
        """把一个 watcher 结果存进 client_state。

        只存**页面要显示的**那几项（overview/buildQueue 等）：states 里有些是
        大对象（全量任务列表、邮件），全存进去库会迅速膨胀。
        """
        try:
            if not isinstance(state, (dict, list)):
                return
            doc = {"at": int(time.time())}
            if isinstance(state, dict):
                # 只留标量/短列表：嵌套很深的（luaxml 之类）跳过
                for k, v in state.items():
                    if isinstance(v, (str, int, float, bool)) or v is None:
                        doc[k] = v
                    elif isinstance(v, list) and len(v) <= 200:
                        doc[k] = v
                if not any(k != "at" for k in doc):
                    return
            else:
                doc["items"] = state[:200]
            _store.client_state_set(getattr(self, "owner", "") or "",
                                    self.account_key or "", name, doc)
        except Exception as e:
            _quiet(e, "落库")

    def _poll_locked(self, want_watch=True, due_specs=None):
        """已持有 op_lock 和跨进程账号锁, 真正去连游戏服拉数据。

        Phase 2 独立时钟(见 docs/SCHEDULER.md):
          * `want_watch=True` ⇒ 拉全部 watcher + 衍生读取(签到/开罩/背包/罩/体力)。
          * `due_specs=None`  ⇒ 跑全部定时任务; 传列表则只跑那几个到期的。
          默认值 (True, None) ⇒ 行为与改造前**逐字节一致**(手动刷新/初始同步走默认)。
        """
        # ⚠️ 双保险: 账号已经被自动打怪/扫描占着就别碰连接。
        # (外层 _poll_once 已经判过一次, 这里再判一次是为了挡住
        #  "判完之后、真正连之前" 这段时间里猎人刚起来的竞态。)
        self._assert_account_free("本轮轮询")
        if not self.daemon.client:
            # Handshake success is meaningful on its own. Some optional watcher
            # commands take a long time (or time out and reconnect) on channel
            # accounts, so do not make the mobile UI look idle until every one
            # of those reads finishes.
            self.phase = "正在同步"
            self._connect_game_server()
            with self.lock:
                self.connected = True
                self.last_error = None
        self._last_work_at = time.time()
        if want_watch:
            self._poll_watchers()
        # 定时任务:改造前这里是一串手写的 `_safe_tick(self._xxx_tick)`,现在
        # 改成遍历声明式注册表(顺序一致:港口→天空→福利→积分→商城→联盟→
        # 领地→面板)。`run_task` 对非 managed 任务等价于老的 `_safe_tick(fn)`;
        # 商城(managed)多走一道统一闸门,顺手修掉 P2(暂停时仍购买)。
        # due_specs=None ⇒ 跑全部(与改造前一致); _loop 传入本跳到期的子集。
        self._run_registry_tasks(due_specs)
        self.phase = "空闲"
        return True, "已刷新"

    def _poll_watchers(self):
        """拉全部 watcher + 衍生读取(签到/开罩/webhook/背包/保护罩/打野怪)。

        已持有 op_lock + 跨进程账号锁 + 活连接。这段逻辑从旧 `_poll_locked`
        原样抽出, **一行未改**, 只是让它能和定时任务各走各的时钟。
        """
        # Publish each successful result as it arrives.  The watcher list has
        # overview first, so an optional task endpoint cannot keep a newly
        # imported account on an unusable blank screen.
        self.daemon.poll_once(on_state=self._publish_watcher_state)
        with self.lock:
            self.connected = True
            self.last_error = None
            self.last_poll = time.time()
            self.last_ok_poll = self.last_poll
            for name, st in self.daemon.last_state.items():
                self.states[name] = st
            bq = self.states.get("buildQueue") or {}
            if isinstance(bq, dict):
                self.gold = bq.get("金币")
            if not self.settings.get("autoShield", self.autoshield_enabled):
                self.autoshield_enabled = False
            self._update_task_stats(self.states, self.daemon.ctx().get("date"))
            self._restore_states()
        # 自动签到 / 自动开罩 / webhook —— 全部以网页保存的设置为准
        if self.settings.get("autoSign", False):
            allowed, reason = self._automation_allowed("autoSign")
            if not allowed:
                self._automation_record("autoSign", "skipped", "自动签到未执行", reason)
            else:
                try:
                    self.daemon.auto_sign(self.daemon.ctx())
                    self._automation_record("autoSign", "success", "已检查每日签到")
                except Exception as e:  # noqa: BLE001
                    msg = "自动签到失败: %s" % str(e)[:120]
                    self._automation_record("autoSign", "failed", msg, msg)
                    with self.lock:
                        self.last_error = msg
        if self.settings.get("autoShield", self.autoshield_enabled):
            allowed, reason = self._automation_allowed("autoShield")
            if not allowed:
                self._automation_record("autoShield", "skipped", "自动保护未执行", reason)
            else:
                self.autoshield_enabled = True
                try:
                    self.daemon.autoshield(self.daemon.ctx())
                    self._automation_record("autoShield", "success", "自动保护已检查")
                except Exception as e:  # noqa: BLE001
                    msg = "自动保护失败: %s" % str(e)[:120]
                    self._automation_record("autoShield", "failed", msg, msg)
        # 自动签到 / 自动开罩 / webhook —— 全部以网页保存的设置为准
        # (legacy marker: automation is handled above with policy enforcement)
        hook_url = self.settings.get("hookURL")
        if hook_url:
            self.daemon.alert.url = hook_url
        hook_kind = self.settings.get("hookType")
        if hook_kind:
            self.daemon.alert.kind = hook_kind
        # 背包快照定时自动拉取(login.init): 没拉过, 或距上次超过 TTL 就补一次。
        # 复用本轮已持有的 op_lock + account_lock 连接, 不额外占号、不互踢。
        # ⚠️ login.init 要 40~50 秒, 所以**严格 TTL 门控**(默认 4 小时):
        #    背包里保护罩/加速道具数量变化不频繁; 药水被猎人喝掉那条路径
        #    由猎人自己 fetch_bag 刷新, 不靠这里。
        try:
            self.phase = "背包"
            if self._bag_should_auto_refresh():
                self._refresh_bag_snapshot()
        except Exception as e:  # noqa: BLE001
            _quiet(e, "定时拉背包")
        # 保护罩状态(槽位 + 当前到期时间) —— 复用本轮连接, 不额外占号。
        # 服务端**只在有罩时**才给 shieldEndTime, 所以这一项天然"有罩才有值"。
        try:
            self.phase = "保护罩"
            sh = self._shield_slots()
            with self.lock:
                self.shield_state = sh
        except Exception as e:  # noqa: BLE001
            with self.lock:
                self.shield_state = {"error": str(e)[:120]}
        # 打野怪状态(体力/等级/自动打怪设置) —— 复用本轮连接, 不额外占号
        try:
            self.phase = "打野怪"
            hunt = self._hunt_state()
        except Exception as e:  # noqa: BLE001
            hunt = {"error": str(e)[:160]}
        with self.lock:
            self.hunt = hunt

    def _dock_tick(self, client=None):
        """港口定时检查: 读状态 -> 有可领的就一键领 -> 有空闲的就一键派。

        复用当前连接, 不额外占号。两步都是**真实写操作**:
          * oneKeyShipReward —— 领取奖励(本来就是该领的, 风险低)
          * oneKeySendShip   —— 派出船只(会消耗载货/资源)
        所以默认都**关**, 由用户在页面上显式打开。

        client 为空时用 daemon.client; 打怪运行时传打怪那条连接
        (见 _hunter_start 的 on_tick), 这样**不额外开连接**也不会互踢。
        """
        cli = client or self.daemon.client
        if cli is None:
            return
        # 功能未开启时(服务端 102192 = "功能未开启, 敬请期待")不要每轮都空转
        if self.dock_disabled and client is None:
            return
        auto_reward = bool(self.settings.get("dockAutoReward", False))
        auto_send = bool(self.settings.get("dockAutoSend", False))
        try:
            st = cok_dock.read_dock(cli)
        except Exception as e:  # noqa: BLE001
            with self.lock:
                self.dock_state = {"error": str(e)[:120]}
            return
        if _is_dock_disabled(st.get("errorCode")):
            with self.lock:
                self.dock_state = {"errorCode": DOCK_DISABLED_CODE,
                                   "disabled": True,
                                   "note": "港口功能未开启(服务端 %d = 功能未开启, 敬请期待)"
                                           % DOCK_DISABLED_CODE}
                self.dock_disabled = True
            return
        if not st.get("ok") and st.get("error"):
            with self.lock:
                self.dock_state = {"error": st.get("error"),
                                   "note": "港口读取失败: %s" % st.get("error")}
            return
        # 码头宝箱(港口活动奖励位): 数据在**登录时的 init 推送**里,
        # 不在 newBoat.data 里 —— 所以必须单独读, 否则第一格永远"空载"。
        try:
            st["cargo"] = cok_dock.read_cargo(cli)
        except Exception:  # noqa: BLE001
            st["cargo"] = {"ok": False}
        acted = []
        reward_result = None
        explore_result = None
        reward_allowed, reward_reason = self._automation_allowed("dockAutoReward")
        send_allowed, send_reason = self._automation_allowed("dockAutoSend")
        if auto_reward and not reward_allowed:
            self._automation_record("dockAutoReward", "skipped", "港口自动领取未执行", reward_reason)
        if auto_send and not send_allowed:
            self._automation_record("dockAutoSend", "skipped", "港口自动分派未执行", send_reason)
        if auto_reward and reward_allowed and st.get("rewardable"):
            try:
                rewardable_count = len(st.get("rewardable") or [])
                rr = cok_dock.one_key_reward(cli)
                acted.append("自动领取 %d 船的奖励%s" % (
                    rewardable_count,
                    "" if rr.get("ok") else "(失败 %s)" % rr.get("errorCode")))
                if rr.get("ok"):
                    self._record_task_completion("dock_reward", rewardable_count,
                                                 "港口船只奖励", source="auto")
                st = cok_dock.read_dock(cli)
            except Exception as e:  # noqa: BLE001
                acted.append("自动领取失败: %s" % str(e)[:80])
        # 码头宝箱(第一格)也要自动领 —— 不然"可领时自动领"对第一格完全不生效,
        # 页面显示"可领取"却永远领不到。
        if auto_reward and reward_allowed:
            try:
                cg = st.get("cargo") or {}
                if cok_dock.cargo_claimable(cg, self._server_now_ms()):
                    cr = cok_dock.claim_cargo(cli)
                    if cr.get("ok"):
                        self._record_task_completion(
                            "dock_cargo_reward", 1,
                            "码头宝箱 " + (", ".join(self._reward_text(cr.get("rewards") or [])) or "奖励"),
                            source="auto")
                        acted.append("自动领取码头宝箱 %s" % (
                            ", ".join(self._reward_text(cr.get("rewards") or [])) or "奖励"))
                    elif cr.get("errorCode") != cok_dock.CARGO_NOT_READY:
                        # E100148 = 还没到时间/次数用完, 正常状态, 不算失败
                        acted.append("码头宝箱领取失败(%s)" % (cr.get("errorCode") or "未知"))
                    # 领取后状态变了(成功或被拒都会回新状态), 重读
                    st["cargo"] = cok_dock.read_cargo(cli)
            except Exception as e:  # noqa: BLE001
                acted.append("码头宝箱领取失败: %s" % str(e)[:80])
        if auto_send and send_allowed and st.get("idle"):
            try:
                rs = cok_dock.one_key_send(cli)
                acted.append("自动分派 %d 条空闲船%s" % (
                    len(st.get("idle") or []),
                    "" if rs.get("ok") else "(失败 %s)" % rs.get("errorCode")))
                st = cok_dock.read_dock(cli)
            except Exception as e:  # noqa: BLE001
                acted.append("自动分派失败: %s" % str(e)[:80])
        if acted:
            self.daemon.emit("dock_auto", {"note": "; ".join(acted)})
            with self.lock:
                st["last_auto"] = "; ".join(acted)
            statuses = ("failed" if "失败" in "; ".join(acted) else "success")
            if auto_reward:
                self._automation_record("dockAutoReward", statuses, "; ".join(acted))
            if auto_send:
                self._automation_record("dockAutoSend", statuses, "; ".join(acted))
        elif auto_reward and reward_allowed:
            self._automation_record("dockAutoReward", "waiting", "暂无可领取的港口奖励")
        elif auto_send and send_allowed:
            self._automation_record("dockAutoSend", "waiting", "暂无空闲船位")
        self._set_dock_state(st)

    def _record_sky_reward(self, rr, source="auto"):
        """天空之境领奖记账(自动/手动共用)。

        独立成一个方法, 是为了让"记账失败"和"领奖失败"彻底分开:
        **领奖成功就一定要在日/周/月统计里留一条**, 记账出错只记日志,
        不能反过来把领奖说成失败, 也不能整轮刷新一起崩。
        """
        rewards = rr.get("rewards") or []
        count = int(rr.get("count") or len(rewards) or 1)
        detail = "天空之境 " + (", ".join(self._reward_text(rewards)) or "探索奖励")
        try:
            self._record_task_completion("sky_reward", count, detail, source=source)
        except Exception as e:  # noqa: BLE001
            print("[!] 天空之境奖励记账失败(%s): %s" % (source, str(e)[:160]))

    def _safe_tick(self, fn, *args, **kw):
        """跑一个"顺风车"子任务(港口/天空之境/福利/积分/联盟/领地)。

        这些子任务以前是裸调的: 任何一个抛异常, 后面所有子任务和
        `_update_task_stats` 都不会执行 —— 天空之境里一个 UnboundLocalError
        就能让"每日签到"不再入账、让福利自动领取整个停摆(2026-11-01 实测)。

        现在失败只记日志, 不许把整轮刷新带崩。
        """
        name = getattr(fn, "__name__", "tick")
        try:
            return fn(*args, **kw)
        except Exception as e:  # noqa: BLE001
            print("[!] %s 失败: %s" % (name, str(e)[:160]))
            return None

    def _run_registry_tasks(self, specs=None):
        """按声明式注册表顺序跑一轮定时任务(轮询尾部调用)。

        改造前这里是一串手写的 `_safe_tick(self._xxx_tick)`。现在顺序、异常
        隔离都与改造前一致;唯一的新增语义是 managed 任务(商城)会先过
        `cok_tasks.gate()`,于是"暂停全部自动化 / 仅提醒模式"对它终于生效(修 P2)。

        `specs=None` 表示跑**全部**任务(手动刷新 / 初始同步走这条,行为与改造
        前一致)。后台 _loop 传入"本跳到期的那几个任务",实现 per-task 独立时钟。
        """
        for spec in (specs if specs is not None else _tasks.REGISTRY.values()):
            self.phase = spec.label
            try:
                _tasks.run_task(self, spec)
            except Exception as e:  # noqa: BLE001
                # run_task 内部已尽量兜异常;这里再兜一层,确保任一任务都不会
                # 把整轮刷新带崩(不变量 I4)。
                print("[!] 任务 %s 异常: %s" % (spec.key, str(e)[:160]))

    def _sky_tick(self, client=None):
        """天空之境定时检查: 读状态 -> 完成未领就领 -> 空闲且开自动探索就探索。

        复用当前连接, 不额外占号。两步都是**真实写操作**:
          * get_reward —— 领取探索奖励(本来就该领, 风险低)
          * explore    —— 开始探索(按服务端规则消耗战力/部队, 风险高)
        所以默认都**关**, 由用户在页面上显式打开。自动探索尤其危险, 独立开关。
        """
        cli = client or self.daemon.client
        if cli is None:
            return
        # 功能未开启(或读不出)时不要每轮空转
        if self.sky_disabled and client is None:
            return
        auto_reward = bool(self.settings.get("skyAutoReward", False))
        auto_explore = bool(self.settings.get("skyAutoExplore", False))
        # 两个自动都没开就只读一次状态给页面看, 不做写操作
        try:
            st = cok_sky.read_sky(cli)
        except Exception as e:  # noqa: BLE001
            with self.lock:
                self.sky_state = {"error": str(e)[:120]}
            return
        if not st.get("ok"):
            # 读不到(功能未开启/命令族不对): 标记后不再每轮空转
            with self.lock:
                self.sky_state = {"error": st.get("error"),
                                  "errorCode": st.get("errorCode"),
                                  "disabled": True,
                                  "note": "天空之境读取失败(%s)"
                                          % (st.get("errorCode") or st.get("error") or "未知")}
                if client is None:
                    self.sky_disabled = True
            return
        fam = st.get("family")
        acted = []
        # ⚠ 必须先初始化: 下面两个变量只在"对应分支真的跑过"时才有值。
        #    以前没初始化, 于是"只开自动领奖不开自动探索"(探索默认关)时,
        #    领完奖走到 `if explore_result:` 直接 UnboundLocalError,
        #    **整轮刷新被带崩**(后面的福利/积分/联盟/领地自动全都跑不到)。
        #    2026-11-01 用真实服务端复现: 领奖成功 -> UnboundLocalError。
        reward_result = None
        explore_result = None
        reward_allowed, reward_reason = self._automation_allowed("skyAutoReward")
        explore_allowed, explore_reason = self._automation_allowed("skyAutoExplore")
        if auto_reward and not reward_allowed:
            self._automation_record("skyAutoReward", "skipped", "天空自动领奖未执行", reward_reason)
        if auto_explore and not explore_allowed:
            self._automation_record("skyAutoExplore", "skipped", "天空自动探索未执行", explore_reason)
        if auto_reward and reward_allowed and st.get("can_reward"):
            rr = None
            try:
                rr = cok_sky.get_reward(cli, family=fam)
            except Exception as e:  # noqa: BLE001
                note = "领取失败: %s" % str(e)[:80]
                acted.append(note)
                reward_result = ("failed", note, note)
            if rr is not None:
                if rr.get("ok"):
                    note = "自动领取探索奖励 %s" % (
                        ", ".join(self._reward_text(rr.get("rewards") or [])) or "已领取")
                    reward_result = ("success", note, "")
                    # 领奖成功**立刻记账**。记账单独 try, 不许它的异常改写
                    # "领奖成功"这个结论 —— 之前记账和领奖挤在同一个 try 里,
                    # 记账一旦抛错就会被当成"领取失败", 天空之境的奖励就悄悄
                    # 不进日/周/月统计(2026-11-01 实测踩到)。
                    self._record_sky_reward(rr, source="auto")
                else:
                    note = "领取失败(%s)" % (rr.get("errorCode") or rr.get("error") or "未知")
                    reward_result = ("failed", note, note)
                acted.append(note)
                try:
                    st = cok_sky.read_sky(cli, family=fam)
                except Exception as e:
                    # 领奖后重读失败：保留旧状态继续(下一轮会再读), 但要留痕
                    _quiet(e, "天空之境重读状态")
        # 只用客观事实"空闲"当闸门(state==0), 其余前提交给服务端裁定 ——
        # 反编译猜测的 can_explore 可能误伤已配置好的账号。
        min_power = max(0, int(self.settings.get("skyMinPower") or 0))
        enough_power = int(st.get("curPower") or 0) >= min_power
        # 探索固定一次: 天空之境纯靠定时检查, 空闲就开始探索一次(最省且安全),
        # 不再有"探索次数"这个设置。
        if auto_explore and explore_allowed and min_power and not enough_power:
            self._automation_record("skyAutoExplore", "skipped", "天空自动探索未执行",
                                    "当前战力低于保留阈值 %d" % min_power)
        elif auto_explore and explore_allowed and st.get("ok") and st.get("state") == cok_sky.STATE_IDLE:
            try:
                ex = cok_sky.explore(cli, num=1, family=fam)
                if ex.get("ok"):
                    note = "自动探索一次"
                    explore_result = ("success", note, "")
                    self._record_task_completion(
                        "sky_explore", 1, "天空之境探索", source="auto")
                else:
                    note = "探索失败(%s)" % (ex.get("errorCode") or ex.get("error") or "未知")
                    explore_result = ("failed", note, note)
                acted.append(note)
                st = cok_sky.read_sky(cli, family=fam)
            except Exception as e:  # noqa: BLE001
                note = "探索失败: %s" % str(e)[:80]
                acted.append(note)
                explore_result = ("failed", note, note)
        if acted:
            self.daemon.emit("sky_auto", {"note": "; ".join(acted)})
            if isinstance(st, dict):
                st["last_auto"] = "; ".join(acted)
            if reward_result:
                self._automation_record("skyAutoReward", *reward_result)
            if explore_result:
                self._automation_record("skyAutoExplore", *explore_result)
        elif auto_reward and reward_allowed:
            self._automation_record("skyAutoReward", "waiting", "暂无可领取的天空奖励")
        elif auto_explore and explore_allowed:
            self._automation_record("skyAutoExplore", "waiting", "天空探索暂不满足条件")
        with self.lock:
            self.sky_state = st if isinstance(st, dict) else {}

    # ---------------- 积分商城(ScoreMall, 积分任务奖励) ----------------

    def _score_tick(self, client=None):
        """积分商城: 读积分任务 -> (按设置)把可领的逐个领了。复用当前连接。"""
        cli = client or self.daemon.client
        if cli is None:
            return
        try:
            st = cok_scoremall.read_score_mall(cli)
        except Exception as e:  # noqa: BLE001
            with self.lock:
                self.score_state = {"ok": False, "error": str(e)[:160]}
            return
        acted = []
        allowed, reason = self._automation_allowed("scoreAutoClaim")
        if self.settings.get("scoreAutoClaim") and not allowed:
            self._automation_record("scoreAutoClaim", "skipped", "积分任务自动领取未执行", reason)
        if st.get("ok") and self.settings.get("scoreAutoClaim") and allowed and st.get("claimable"):
            r = cok_scoremall.claim_all(cli, state=st)
            acted = self._score_acted(r)
            try:
                st = cok_scoremall.read_score_mall(cli)
            except Exception as e:
                _quiet(e, "积分商城重读状态")
            if acted:
                self.daemon.emit("score_auto", {"note": "; ".join(acted)})
                self._automation_record("scoreAutoClaim",
                                        "failed" if "失败" in "; ".join(acted) else "success",
                                        "; ".join(acted))
        elif self.settings.get("scoreAutoClaim") and allowed:
            self._automation_record("scoreAutoClaim", "waiting", "暂无可领取的积分任务奖励")
        if isinstance(st, dict):
            st["last_auto"] = "; ".join(acted) if acted else (self.score_state or {}).get("last_auto", "")
        with self.lock:
            self.score_state = st if isinstance(st, dict) else {}

    def _score_acted(self, r):
        """claim_all 结果 -> 动作说明列表。"""
        out = []
        for x in (r or {}).get("results") or []:
            if x.get("ok"):
                out.append("积分任务 %s: %s" % (
                    x.get("taskId"), ", ".join(self._reward_text(x.get("rewards") or [])) or "已领取"))
            else:
                out.append("积分任务 %s 领取失败(%s)" % (
                    x.get("taskId"), x.get("errorCode") or x.get("error") or "未知"))
        return out

    def _score_view(self):
        st = self.score_state or {}
        tasks = st.get("tasks") or []
        return {
            "ok": bool(st.get("ok")),
            "monthIntegral": st.get("monthIntegral"),
            "curStar": st.get("curStar"),
            "tasks": [dict(t, name=(t.get("name") or ("任务 " + t.get("taskId", ""))))
                      for t in tasks],
            "claimable": len(st.get("claimable") or []),
            "claimed": sum(1 for t in tasks if t.get("claimed")),
            "total": len(tasks),
            "has_taskArr": bool(st.get("has_taskArr")),
            "keys": st.get("keys") or [],
            "error": st.get("error"),
            "errorCode": st.get("errorCode"),
            "last_auto": st.get("last_auto") or "",
            "last_claim": st.get("last_claim"),
            "autoClaim": bool(self.settings.get("scoreAutoClaim", False)),
        }

    def _mall_tick(self, client=None):
        """商城自动购买定时 tick: 遍历所有已配置自动购买的商城/商品,
        按日/周/月周期去重，只在未达上限且价格未超 maxPrice 时购买。

        复用当前连接，不额外占号。
        """
        cli = client or self.daemon.client
        if cli is None:
            return {"silent": True}
        # 商城状态初始化: 第一次轮询时把所有已知商城读一遍, 供页面展示(只读, 不买)。
        # 之后靠用户手动「刷新所有商城」或购买后重读更新。
        if not self.mall_states:
            results = {}
            for mid in cok_mall.MALLS:
                try:
                    st = cok_mall.list_mall(cli, mid)
                except Exception as e:  # noqa: BLE001
                    st = {"ok": False, "error": str(e)[:160]}
                results[mid] = st
                with self.lock:
                    self.mall_states[mid] = st if isinstance(st, dict) else {}
        if not self.mall_auto_buy:
            return {"silent": True}
        # 购买时段约束(not_before): 游戏服商城限购每天北京时间 08:00 才重置
        # (线上实测 refreshTime, 见 docs/SCHEDULER.md §8.2)。08:00 之前服务端
        # 仍报"已达上限" —— 此时**绝不能**去记 satisfied, 否则新一天的周期键会被
        # 提前标成"已满足", 把 08:00 之后真正该买的那一单挡掉。所以 08:00 前
        # 只做上面的只读初始化, 购买逻辑整段跳过。
        spec = _tasks.REGISTRY.get("mall_auto_buy")
        not_before = getattr(spec, "not_before", "") if spec else "08:00"
        if not_before and not self._game_time_reached(not_before):
            return {"status": "waiting",
                    "note": "未到购买时段(游戏服 %s 刷新限购)" % not_before}
        # 周期键来自服务器日期归一后的 day / week(ISO) / month ——
        # daily/weekly/monthly 用同一本账本表达(P3 真周期)。
        try:
            periods = self._task_periods(self.daemon.ctx().get("date"))
        except Exception:  # noqa: BLE001
            periods = self._task_periods(None)
        acct = getattr(self, "account_key", "") or ""
        now = int(time.time())
        acted = []
        for mall_id, items in (self.mall_auto_buy or {}).items():
            enabled_items = [it for it in items if it.get("enabled")]
            if not enabled_items:
                continue
            # 先读一次该商城商品
            try:
                st = cok_mall.list_mall(cli, mall_id)
            except Exception as e:  # noqa: BLE001
                with self.lock:
                    self.mall_states[mall_id] = {"ok": False, "error": str(e)[:160]}
                continue
            if not st.get("ok"):
                with self.lock:
                    self.mall_states[mall_id] = st
                continue
            with self.lock:
                self.mall_states[mall_id] = st
            for it in enabled_items:
                target_id = str(it.get("targetId") or "")
                if not target_id:
                    continue
                period = str(it.get("period") or "daily")
                max_price = it.get("maxPrice")
                # 去重: 同一商城+商品+周期内若账本已记 done/satisfied 就不再买。
                # 账本落库(task_ledger), 进程重启也不会重复购买(P3)。
                item_key = "%s_%s" % (mall_id, target_id)
                pkey = _tasks.ledger_key(period, periods)
                led = self._mall_ledger_get(acct, item_key, pkey)
                if led and led.get("status") in ("done", "satisfied"):
                    continue
                # 找商品
                goods = None
                for g in st.get("goods") or []:
                    if str(g.get("targetId")) == target_id:
                        goods = g
                        break
                if not goods:
                    # 读不到商品(列表缺项/临时问题): 不写账本 ⇒ 下一轮再试。
                    acted.append("商城 %s 商品 %s 未找到" % (mall_id, target_id))
                    continue
                # 服务端上限
                already = int(goods.get("alreadyBuyTimes") or 0)
                limit = int(goods.get("buyTimes") or 0)
                if limit and already >= limit:
                    # 外部已满足(服务端说买够了): 记 satisfied ⇒ 本周期不再重试、
                    # 不再每轮刷屏(P4: 消掉线上 24h 的 142 条"已达上限"噪音)。
                    acted.append("商城 %s 商品 %s 已达上限(%d/%d)" % (mall_id, target_id, already, limit))
                    self._mall_ledger_set(acct, item_key, pkey, "satisfied",
                                          "已达上限(%d/%d)" % (already, limit))
                    continue
                # 价格上限
                price = goods.get("price")
                if max_price is not None and price is not None:
                    try:
                        if float(price) > float(max_price):
                            # 价格暂时超上限: 不写账本 ⇒ 降价后仍可买。
                            acted.append("商城 %s 商品 %s 价格%s超过上限%s，跳过" % (mall_id, target_id, price, max_price))
                            continue
                    except (TypeError, ValueError):
                        pass
                # 执行购买
                r = cok_mall.buy_mall_item(cli, mall_id, target_id,
                                           num=int(it.get("num") or 1),
                                           force_buy=int(it.get("forceBuy") or 0))
                if r.get("ok"):
                    acted.append("商城 %s 已购买 %s(%s) ×%d，花费%s" % (
                        mall_id, goods.get("name") or target_id, target_id,
                        int(it.get("num") or 1), r.get("costNum") or "?"))
                    # 真买到了才记 done(不变量 I5: 失败绝不标完成)。
                    self._mall_ledger_set(acct, item_key, pkey, "done",
                                          "已购买 ×%d" % int(it.get("num") or 1))
                elif str(r.get("errorCode") or "") == "350173":
                    # ⚠️⚠️ **2026-11-25**: 350173 = 游戏文案「已达购买次数上限」——
                    #    这不是故障, 是"这个周期已经买满了"。粉尘商店(124)的 mall.data
                    #    **既不下发 buyTimes 也不下发 alreadyBuyTimes**, 于是上面
                    #    `already(0) >= limit(1)` 的预检查永远 False, 拦不住 ⇒ 每轮都去买、
                    #    每轮都被服务端用 350173 拒掉, 而失败分支又不写账本 ⇒ 下一轮接着
                    #    试 ⇒ 页面「自动购买全是失败: ...350173」刷个不停。
                    #    ⇒ 和「已达上限」一视同仁: 记 satisfied(本周期不再重试、不刷屏),
                    #    不报失败。周期键一翻(次日 08:00 限购重置)自然会再买。
                    acted.append("商城 %s 商品 %s 已达购买上限(本周期买满)" % (
                        mall_id, target_id))
                    self._mall_ledger_set(acct, item_key, pkey, "satisfied",
                                          "已达购买次数上限(350173)")
                else:
                    # 购买失败: 不写账本 ⇒ 下一轮再试(可能已部分生效, 下一轮会
                    # 重新读 alreadyBuyTimes 决定)。
                    acted.append("商城 %s 购买 %s 失败: %s" % (
                        mall_id, target_id, r.get("errorCode") or r.get("error") or "未知"))
        if acted:
            note = "; ".join(acted)
            self.daemon.emit("mall_auto_buy", {"note": note})
            with self.lock:
                self.mall_auto_buy_last_note = note
                self.mall_auto_buy_last_at = now
            return {"ok": True, "note": note}
        return {"silent": True}

    def _mall_ledger_get(self, acct, item_key, period_key):
        """查商城购买账本(容错: 库不可用时返回 None ⇒ 退化成"每轮都试")。"""
        try:
            return _store.task_ledger_get(acct, "mall_auto_buy", item_key, period_key)
        except Exception as e:  # noqa: BLE001
            _quiet(e, "商城账本读取")
            return None

    def _mall_ledger_set(self, acct, item_key, period_key, status, detail=""):
        """落商城购买账本(容错: 库不可用时静默, 不影响购买主流程)。"""
        try:
            _store.task_ledger_set(acct, "mall_auto_buy", item_key, period_key,
                                   status, detail)
        except Exception as e:  # noqa: BLE001
            _quiet(e, "商城账本落库")

    def _mall_view(self):
        """商城给页面用的视图: 所有商城状态 + 自动购买配置。"""
        states = {}
        for mid, st in (self.mall_states or {}).items():
            states[mid] = dict(st or {})
        auto = {}
        for mid, items in (self.mall_auto_buy or {}).items():
            auto[mid] = [dict(it) for it in items]
        return {
            "states": states,
            "auto": auto,
            "last_note": getattr(self, "mall_auto_buy_last_note", "") or "",
            "last_at": getattr(self, "mall_auto_buy_last_at", 0) or 0,
            "malls": {mid: meta for mid, meta in cok_mall.MALLS.items()},
        }

    def _today_str(self):
        """按服务器日期(北京时间)返回今天字符串，用于日/周/月去重。"""
        # ⚠️ 用 gmtime 不是 localtime(2026-11-25 根因): 服务器时区若是 CST,
        #   localtime 会再叠一次 +8 ⇒ 日期整整快一截。gmtime 不受时区影响。
        lt = time.gmtime(time.time() + 8 * 3600)
        return time.strftime("%Y-%m-%d", lt)

    def _game_time_reached(self, hhmm):
        """游戏服(国服北京时间)当前时刻是否已过 "HH:MM"。

        用于 TaskSpec.not_before: 商城限购每天 08:00 才在游戏服重置,
        08:00 前去买只会被服务端判"已达上限"。时间取**服务器时钟**
        (daemon.server_now, 落到北京时间), 不用本机时间 —— 服务器时区/漂移
        会让本机时间失准(见 docs/SCHEDULER.md Q2)。
        """
        try:
            hh, mm = str(hhmm).split(":")
            need = int(hh) * 60 + int(mm)
        except (TypeError, ValueError):
            return True
        try:
            ms = self.daemon.server_now or int(time.time() * 1000)
        except Exception:  # noqa: BLE001
            ms = int(time.time() * 1000)
        # ⚠️⚠️ 用 gmtime 不是 localtime(2026-11-25 线上根因): 服务器时区是
        #   Asia/Shanghai(+0800)时, localtime(epoch+8h) 会**再叠一次 +8** ⇒
        #   引擎时钟快 8 小时 ⇒ 真实下午被当成次日凌晨 ⇒ 这个 08:00 闸门把
        #   下午到午夜全判成"未到购买时段", 自动购买整段瘫痪。gmtime 不受服务器
        #   时区影响, epoch+8h 恒为北京时间, UTC/CST 服务器上都对。
        lt = time.gmtime(ms / 1000 + 8 * 3600)
        return (lt.tm_hour * 60 + lt.tm_min) >= need

    # ---------------- 联盟(科技/任务板/捐献/使命/商店) ----------------

    #: 联盟状态最少隔多久重读一次(秒)。联盟一次要读 8 条命令,
    #: 每轮轮询都读会拖慢刷新, 所以按这个间隔节流。
    ALLIANCE_MIN_INTERVAL = 60.0

    def _alliance_tick(self, client=None, force=False):
        """读一次联盟面板(只读), 结果缓存起来给页面用。

        复用当前连接, 不额外占号。**默认不做任何写操作** —— 捐献/接任务/领奖
        都必须由用户在页面上显式点(那是真副作用); 只有用户**显式打开**
        「联盟自动捐献」开关时, 才会走自动捐献(见 _alliance_auto_donate)。
        """
        cli = client or self.daemon.client
        if cli is None:
            return
        now = time.time()
        if not force and (now - self.alliance_at) < self.ALLIANCE_MIN_INTERVAL:
            return
        self.alliance_at = now
        self.phase = "联盟"
        try:
            st = cok_alliance.read_all(cli)
        except Exception as e:  # noqa: BLE001
            with self.lock:
                self.alliance_error = str(e)[:160]
            return
        with self.lock:
            self.alliance_state = st if isinstance(st, dict) else {}
            self.alliance_error = ""
        # 自动捐献是写操作, 只在开关打开时跑
        self._alliance_auto_donate(cli)
        # 联盟自动签到: 读到的 alliance_sign_in.signInReward_state == 0 就领
        self._alliance_auto_signin(cli)

    def _alliance_auto_signin(self, cli):
        """联盟自动签到: 没签就领(`alliance.signIn.reward`, 无参)。

        ⚠ 真副作用: 每天一次。已签则直接跳过, 不会重复领。
        """
        if not bool(self.settings.get("allianceSignIn", False)):
            return
        allowed, reason = self._automation_allowed("allianceSignIn")
        if not allowed:
            self._automation_record("allianceSignIn", "skipped",
                                    "联盟自动签到未执行", reason)
            return
        st = cok_alliance.read_sign_in(cli)
        if not st.get("ok"):
            self._automation_record("allianceSignIn", "failed",
                                    "联盟签到状态读取失败", str(st.get("error") or ""))
            return
        if st.get("signed"):
            self._automation_record("allianceSignIn", "waiting",
                                    "联盟签到今日已签(连续 %s 天)" % st.get("days"))
            return
        try:
            r = cok_alliance.claim_sign_in(cli)
        except Exception as e:  # noqa: BLE001
            self._automation_record("allianceSignIn", "failed",
                                    "联盟签到失败: %s" % str(e)[:80])
            return
        if r.get("ok"):
            self._automation_record("allianceSignIn", "success",
                                    "联盟签到成功, 领到 %s 项奖励" % r.get("count"))
            self.daemon.emit("alliance_signin",
                             {"note": "联盟签到成功, 领到 %s 项奖励" % r.get("count")})
        else:
            self._automation_record("allianceSignIn", "failed",
                                    "联盟签到失败(%s)" % (r.get("errorCode") or r.get("error")))

    def _assist_panel_tick(self, client=None, force=False):
        """刷新「一键完成」面板清单(只读)。"""
        now = time.time()
        if not force and (now - self.assist_panel_at) < 300:
            return
        cli = client or self.daemon.client
        if cli is None:
            return
        self.assist_panel_at = now
        try:
            st = cok_assist.summary(cli)
        except Exception:  # noqa: BLE001
            return
        items = st.get("items") or []
        if items:
            with self.lock:
                self.assist_panel = items

    def _assist_auto_tick(self, client=None, force=False):
        """领地辅助「一键完成」: **每服务器日自动跑一次**。

        等同游戏里「领地辅助 → 一键完成」, 由 cok_assist.run_all() 照客户端
        编排逐项执行。收取是无损幂等的, 但按用户设置每天只跑一次就够:
        用持久化的 `assistAutoLastDay`(服务器日期)判重, 重启当天也不会重跑。
        """
        if not bool(self.settings.get("assistAuto", False)):
            return
        today = self._task_periods(self.daemon.ctx().get("date"))["day"]
        if not force and self.settings.get("assistAutoLastDay") == today:
            return
        allowed, reason = self._automation_allowed("assistAuto")
        if not allowed:
            self._automation_record("assistAuto", "skipped",
                                    "一键完成未执行", reason)
            return
        cli = client or self.daemon.client
        if cli is None:
            return
        costly = bool(self.settings.get("assistAutoCostly", False))
        try:
            r = self._assist_onekey(costly=costly)
        except Exception as e:  # noqa: BLE001
            self._automation_record("assistAuto", "failed",
                                    "一键完成失败: %s" % str(e)[:80])
            return
        if not r.get("ok"):
            # 连不上/读不到时不写"今天已执行", 下一轮还会再试
            self._automation_record("assistAuto", "failed",
                                    "一键完成失败: %s" % str(r.get("error") or "未知")[:80])
            return
        # 真跑过一遍了: 记下今天已执行(持久化, 重启不重跑)
        with self.lock:
            self.assist_at = time.time()
            self.settings["assistAutoLastDay"] = today
            self._save_settings()
        steps = r.get("steps") or []
        done = [s for s in steps if s.get("结果") == "完成"]
        bad = [s for s in steps if s.get("结果") not in ("完成", "无可收取")]
        # 一键完成后，顺手领取每日任务活跃宝箱（不消耗道具，安全）。
        try:
            box_res = cok_daily_quest.claim_all_boxes(cli)
            if box_res.get("ok"):
                claimed = box_res.get("claimed") or []
                if claimed:
                    box_ids = ",".join(b.get("id", "") for b in claimed)
                    note = "每日一键完成 · 已执行 %d 项 · 已领活跃宝箱 [%s]" % (len(done), box_ids)
                else:
                    note = "每日一键完成 · 已执行 %d 项 · 活跃宝箱无可领" % len(done)
            else:
                note = "每日一键完成 · 已执行 %d 项 · 活跃宝箱: %s" % (
                    len(done), box_res.get("error") or "未领取")
        except Exception as e:  # noqa: BLE001
            note = "每日一键完成 · 已执行 %d 项 · 活跃宝箱: 异常 %s" % (len(done), str(e)[:80])
        if costly:
            note += "(含消耗项)"
        if bad:
            note += "; " + ", ".join("%s(%s)" % (s.get("项"), s.get("详情") or s.get("结果"))
                                     for s in bad[:3])
        self._automation_record("assistAuto", "failed" if bad and not done else "success",
                                note)
        if done:
            self.daemon.emit("assist_auto", {"note": note})

    def _alliance_auto_donate(self, cli):
        """联盟自动捐献: 轮流给**所有没攒满**的联盟科技捐。

        ⚠ **绝不**碰 `al.science.research`(花金币开启/重置研究)和
        `al.targetscience.set`(改捐献目标) —— 那两个会动金币/权限。
        """
        if not bool(self.settings.get("allianceDonate", False)):
            return
        allowed, reason = self._automation_allowed("allianceDonate")
        if not allowed:
            self._automation_record("allianceDonate", "skipped",
                                    "联盟自动捐献未执行", reason)
            return
        # ⚠ 上一轮**一个都没捐成** => 半小时后再试, 别每分钟白烧一堆命令。
        #    (2026-11-30: 以前这里只针对 E000000, 当时误以为"E000000 = 账号被拒";
        #     现在 E000000 已经是"参数无效"的硬信号, 所以改成通用退避。)
        last = self.alliance_auto or {}
        if (last.get("at") and not last.get("cooldown")
                and int(last.get("accepted") or 0) == 0
                and int(last.get("rejected") or 0) > 0
                and (time.time() - float(last.get("at") or 0)) < 1800):
            self._automation_record(
                "allianceDonate", "waiting",
                "上一轮没有捐成任何一次, 30 分钟后再试")
            return
        tier_mode = str(self.settings.get("allianceDonateTier") or "random")
        max_iter = int(self.settings.get("allianceDonateMax") or 20)
        try:
            r = cok_alliance.auto_donate(cli, tier_mode=tier_mode,
                                         max_iter=max_iter)
        except Exception as e:  # noqa: BLE001
            self._automation_record("allianceDonate", "failed",
                                    "联盟自动捐献异常: %s" % str(e)[:80])
            return
        acted = r.get("acted") or []
        results = r.get("results") or []
        note = r.get("stop") or ""
        if acted:
            sids = []
            for a in acted:
                if a.get("scienceId") not in sids:
                    sids.append(a.get("scienceId"))
            note = ("捐了 %d 次(覆盖 %d 个科技: %s); %s" % (
                len(acted), len(sids),
                "、".join(str(x) for x in sids[:6]),
                note)).strip("; ")
        # 报告被拒的科技(让用户看得见"到底哪个科技捐不了、为什么")
        rejected = [x for x in results if not x.get("ok")]
        if rejected:
            why = []
            for x in rejected[:3]:
                why.append("%s %s" % (x.get("scienceId"),
                                      x.get("reason") or x.get("errorCode") or ""))
            note = (note + "; 被拒 %d 个(%s)" % (len(rejected), "、".join(why))).strip("; ")
        if r.get("cooldown"):
            status = "waiting"
        elif acted:
            status = "success"
        else:
            # ⚠ `E000000` = **参数无效**(服务端不认这个请求的结构), 不是"冷却/
            #    账号被拒"(那是 2026-11-30 之前的误判)。既然它是"我们这头坏了"
            #    的硬信号, 必须报失败让人看见, 不能记成 waiting 把它糊过去。
            codes = set(str(x.get("errorCode") or "") for x in rejected)
            if rejected and codes <= {"E000000", ""}:
                status = "failed"
                note = (note + "; 服务端判参数无效(E000000) —— 请求结构有问题").strip("; ")
            else:
                status = "failed" if (rejected or r.get("stop")) else "waiting"
        self._automation_record("allianceDonate", status, note or "暂无可捐献的档位")
        with self.lock:
            self.alliance_auto = {
                "at": time.time(),
                "acted": acted,
                "results": results,
                "skipped": r.get("skipped") or [],
                "stop": r.get("stop") or "",
                "done": bool(r.get("done")),
                "capReached": bool(r.get("capReached")),
                "cooldown": bool(r.get("cooldown")),
                "iterations": r.get("iterations") or 0,
                "targets": r.get("targets") or 0,
                "targetsLeft": r.get("targetsLeft") or 0,
                "accepted": r.get("accepted") or 0,
                "rejected": r.get("rejected") or 0,
                "scienceId": r.get("scienceId") or "",
                "tier": r.get("tier") or "",
                "progress": r.get("progress") or "",
            }
        if acted:
            self.daemon.emit("alliance_auto", {"note": note})

    def _alliance_view(self):
        """联盟面板给页面用的视图。"""
        st = self.alliance_state or {}
        if not st:
            return {"loaded": False, "error": self.alliance_error or "",
                    "summary": {}, "science": [], "tiers": [],
                    "task": {}, "mission": {}, "donateRank": [],
                    "res": {}, "shop": {}, "help": []}
        summ = cok_alliance.summary(st)
        sci = st.get("science") or {}
        task = st.get("task") or {}
        mission = st.get("mission") or {}
        shop = st.get("shop") or {}
        res = st.get("res") or {}
        return {
            "loaded": True,
            "error": self.alliance_error or "",
            "summary": summ,
            # 科技树: 只回正在研究的 + 进度最高的若干项, 全量 65 项太占版面
            "researching": summ.get("researchingScience"),
            "science": [s for s in (sci.get("list") or [])
                        if s.get("researching") or s.get("percent") > 0][:12],
            "scienceCount": sci.get("count") or 0,
            "tiers": summ.get("donateTiers") or [],
            "donateReady": summ.get("donateReady"),
            "donateReason": summ.get("donateReason"),
            # 可捐目标(所有没攒满的科技, 在研的排最前)
            "donateTargets": summ.get("donateTargets") or 0,
            "donateTargetsList": summ.get("donateTargetsList") or [],
            "task": {
                "record": task.get("record") or {},
                "available": task.get("available") or [],
                "published": task.get("published") or [],
                "leftRequestCount": task.get("leftRequestCount") or 0,
                "acceptLeft": summ.get("taskAcceptLeft") or 0,
                "publishLeft": summ.get("taskPublishedLeft") or 0,
            },
            "mission": {
                "common": mission.get("common") or [],
                "random": mission.get("random") or [],
                "signIn": mission.get("signIn") or {},
            },
            "donateRank": (st.get("donateRank") or {}).get("list") or [],
            "res": res.get("res") or {},
            "resItem": res.get("item") or [],
            "shop": {"alliancePoint": shop.get("alliancePoint") or 0,
                     "goods": shop.get("goods") or []},
            "help": (st.get("help") or {}).get("helps") or [],
            # 自动捐献: 上次结果 + 当前设置(档位模式 / 单轮上限)
            "auto": dict(self.alliance_auto or {}),
            "autoEnabled": bool(self.settings.get("allianceDonate", False)),
            "autoTier": str(self.settings.get("allianceDonateTier") or "random"),
            "autoMax": int(self.settings.get("allianceDonateMax") or 20),
            # 联盟签到: 已签 / 连续天数 / 自动开关
            "signIn": (mission.get("signIn") or {}),
            "signInDone": int((mission.get("signIn") or {}).get("signInReward_state") or 0) == 1,
            "autoSignIn": bool(self.settings.get("allianceSignIn", False)),
            "assistAuto": bool(self.settings.get("assistAuto", False)),
        }

    # ---------------- 福利中心(每日好礼 / 龙之馈赠) ----------------

    def _welfare_tick(self, client=None):
        """福利中心: 读状态 -> (按设置)把能领的领了。

        复用当前连接, 不额外占号。领取是**真实写操作**(每天一次),
        所以只在服务端明确说"可领"时才发命令。
        """
        cli = client or self.daemon.client
        if cli is None:
            return
        auto = bool(self.settings.get("autoWelfare", False))
        try:
            st = cok_welfare.read_all(cli)
        except Exception as e:  # noqa: BLE001
            with self.lock:
                self.welfare_state = {"error": str(e)[:160]}
            return
        acted = []
        allowed, reason = self._automation_allowed("autoWelfare")
        if auto and not allowed:
            self._automation_record("autoWelfare", "skipped", "自动领取福利未执行", reason)
        if auto and allowed:
            acted = self._welfare_claim(cli, st)
            if acted:
                # 领完状态变了, 重读一次
                try:
                    st = cok_welfare.read_all(cli)
                except Exception as e:
                    _quiet(e, "福利重读状态")
        if auto and allowed:
            self._automation_record("autoWelfare",
                                    "failed" if "失败" in "; ".join(acted) else "success" if acted else "waiting",
                                    "; ".join(acted) if acted else "暂无可领取的福利")
        st["last_auto"] = "; ".join(acted) if acted else ""
        with self.lock:
            self.welfare_state = st

    def _welfare_claim(self, cli, st, tag="welfare_auto"):
        """把当前能领的福利领了。返回动作说明列表(给日志/页面)。"""
        acted = []

        # 1) 每日好礼的**免费**奖励(充值奖励不碰, 要花钱)
        dg = st.get("daily_gift") or {}
        if dg.get("ok") and not dg.get("freeRewarded"):
            try:
                r = cok_welfare.claim_daily_gift(cli)
                if r.get("ok"):
                    self._record_task_completion(
                        "welfare_daily", 1,
                        "每日好礼 " + (", ".join(self._reward_text(r.get("rewards") or [])) or "奖励"),
                        source="auto" if tag == "welfare_auto" else "manual")
                    acted.append("自动领取每日好礼 %s" % (
                        ", ".join(self._reward_text(r.get("rewards") or [])) or "奖励"))
                else:
                    acted.append("每日好礼领取失败(%s)" % (r.get("errorCode") or "未知"))
            except Exception as e:  # noqa: BLE001
                acted.append("每日好礼领取失败: %s" % str(e)[:80])

        # 2) 龙之馈赠(黑龙 / 蓝龙)
        dragons = ((st.get("dragon_gift") or {}).get("dragons") or {})
        for eid, d in dragons.items():
            if d.get("claimable"):
                try:
                    r = cok_welfare.claim_dragon_gift(cli, eid, False)
                    if r.get("ok"):
                        self._record_task_completion(
                            "welfare_dragon", 1,
                            "龙之馈赠(%s) %s" % (eid, ", ".join(
                                self._reward_text(r.get("rewards") or [])) or "奖励"),
                            source="auto" if tag == "welfare_auto" else "manual")
                        acted.append("自动领取龙之馈赠(%s) %s" % (
                            eid, ", ".join(self._reward_text(r.get("rewards") or [])) or "奖励"))
                    else:
                        acted.append("龙之馈赠(%s)领取失败(%s)" % (eid, r.get("errorCode") or "未知"))
                except Exception as e:  # noqa: BLE001
                    acted.append("龙之馈赠(%s)领取失败: %s" % (eid, str(e)[:80]))
            if d.get("special_claimable"):
                try:
                    r = cok_welfare.claim_dragon_gift(cli, eid, True)
                    if r.get("ok"):
                        self._record_task_completion(
                            "welfare_dragon", 1,
                            "龙之馈赠尊享(%s) %s" % (eid, ", ".join(
                                self._reward_text(r.get("rewards") or [])) or "奖励"),
                            source="auto" if tag == "welfare_auto" else "manual")
                        acted.append("自动领取龙之馈赠尊享(%s) %s" % (
                            eid, ", ".join(self._reward_text(r.get("rewards") or [])) or "奖励"))
                except Exception as e:  # noqa: BLE001
                    acted.append("龙之馈赠尊享(%s)领取失败: %s" % (eid, str(e)[:80]))
        if acted:
            self.daemon.emit(tag, {"note": "; ".join(acted)})
        return acted

    def _reward_view(self, rewards):
        """奖励明细 -> 带中文名的列表(页面显示用)。"""
        out = []
        for g in rewards or []:
            iid = str(g.get("itemId") or "")
            out.append({
                "itemId": iid,
                "name": self._tr_item(iid) or ("道具 " + iid if iid else "奖励"),
                "num": g.get("num"),
            })
        return out

    def _welfare_view(self):
        """福利中心给页面用的视图: 两行 + 可领计数。"""
        st = self.welfare_state or {}
        dg = st.get("daily_gift") or {}
        dr = (st.get("dragon_gift") or {})
        dragons = dr.get("dragons") or {}
        today = dr.get("today") or []
        rows = []
        # 每日好礼
        rows.append({
            "key": "daily_gift",
            "name": "每日好礼",
            "cmd": "everydayexchange.reward",
            "state": ("已领" if dg.get("freeRewarded") else "可领") if dg.get("ok") else "读取失败",
            "claimable": bool(dg.get("ok") and not dg.get("freeRewarded")),
            "rewards": [],
            "note": ("免费奖励每天一次" if dg.get("ok") else (dg.get("error") or "")),
        })
        # 龙之馈赠: 黑龙(默认) + 蓝龙
        for eid, d in sorted(dragons.items()):
            today_cfg = None
            for t in today:
                if t.get("exchangeId") == eid:
                    today_cfg = t
                    break
            name = "龙之馈赠·黑龙" if eid == dr.get("blackId") else ("龙之馈赠·蓝龙" if eid == "764116"
                                                                   else "龙之馈赠·%s" % eid)
            if d.get("claimable"):
                dstate = "可领"
            elif d.get("claimed_today"):
                dstate = "今日已领"
            else:
                dstate = "不可领"
            rows.append({
                "key": "dragon_%s" % eid,
                "name": name,
                "cmd": "userpayreward.newaccept",
                "state": dstate,
                "claimable": bool(d.get("claimable")),
                "rewards": self._reward_view(today_cfg.get("rewards") or []),
                "note": ("已购买" if d.get("isBuy") else "未购买")
                        + (" · 尊享可领" if d.get("special_claimable") else ""),
                "exchangeId": eid,
            })
        return {
            "loaded": bool(st),
            "rows": rows,
            "claimable": cok_welfare.claimable_count(st),
            "last_auto": st.get("last_auto") or "",
            "error": self._welfare_error(st),
        }

    @staticmethod
    def _welfare_error(st):
        """两个功能**都**失败时才报整体错误(单个失败不影响另一个)。"""
        if not st:
            return ""
        if st.get("error"):
            return str(st.get("error"))
        items = [st.get("daily_gift") or {}, st.get("dragon_gift") or {}]
        if items and all((not i.get("ok")) for i in items):
            for i in items:
                if i.get("error") or i.get("errorCode"):
                    return str(i.get("error") or i.get("errorCode"))
            return "福利中心读取失败"
        return ""

    def _set_dock_state(self, st):
        """写入港口状态, 但**保留**"上次领取"明细。

        轮询/自动检查/刷新都会重读港口, 直接覆盖会把用户刚看到的
        "领了多少 / 哪些没领到"冲掉, 所以这里统一保留。
        """
        with self.lock:
            prev = (self.dock_state or {}).get("last_reward")
            if prev and not (st or {}).get("last_reward"):
                st = dict(st)
                st["last_reward"] = prev
            self.dock_state = st

    def refresh_now(self):
        """立即刷新一次(不等轮询间隔)。"""
        # ⚠️ 被用户显式按住离线的号: **一次都不连**。
        #    哪怕只连一轮"看一眼", 那一下也会在游戏服开连接, 把手机顶下线
        #    (同账号只允许一条连接)。而 refresh_now 是单一收口 ——「立即刷新」
        #    和「全部刷新」(refresh-all 对每个号调 refresh-now)都走它, 所以在
        #    这里挡住, 两条路径就一起安全了。真要恢复在线只有「重连」(清 offlineHold)。
        if self.offline_held():
            with self.lock:
                self.disconnected = True
                self.connected = False
            return {"ok": False, "held": True,
                    "note": "该账号已断开(手动), 点「重连」再恢复在线"}
        # 手动刷新 = 明确要连 -> 解除一次性内存闸门, 跑一轮快照。
        self.disconnected = False
        ok, note = self._poll_once()
        # ★ 体力阈值自动开启: 手动刷新也是一次"读到体力"的时机 —— 用户点了刷新
        #   看到体力够了却还要再等一个轮询周期才开打怪, 体验很别扭。
        #   同样放在 `_poll_once()` 之后(锁已释放)。
        try:
            self._maybe_auto_start_hunt()
        except Exception as e:  # noqa: BLE001
            _quiet(e, "体力阈值自动开启打怪")
        if not self.persistent:
            with self.op_lock:
                try:
                    if self.daemon.client:
                        self.daemon.client.close()
                except Exception:
                    pass
                self.daemon.client = None
                with self.lock:
                    self.connected = False
        return {"ok": ok, "note": note}

    def disconnect(self):
        """主动断开与游戏服的连接, 并停在离线态(不自动重连)。

        做四件事:
          1. 若在自动打怪(常驻连接), 先停掉它并还回账号锁;
          2. 关掉后台轮询/操作用的连接;
          3. 置位 disconnected 闸门 —— 轮询循环看到它就停在离线,
             直到用户点「重连」/「立即刷新」。
          4. **落盘** offlineHold=True —— 让"断开"成为跨重启有效的账号级意图。
        这样账号被彻底让出来(手机 App 可以上线), 不占连接也不占账号锁。

        ⚠️ 为什么第 4 件事是关键(修手机被顶下线):
        只置内存闸门 `disconnected` 挡不住几条"反向重连"路径 ——
          · 服务器重启/重新部署后内存闸门归零, 而 autoPoll 默认持久为真,
            加上服务器没 adb(app_online 恒 False)→ 引擎起来就无条件连游戏服;
          · 一次「全部刷新」(refresh-all)会对每个托管号调 refresh-now, 把闸门清掉。
        把断开意图落盘, 循环和 refresh-all 都据此跳过, 才真正"断得住"。

        ⚠️⚠️ 顺序很重要(2026-11-20 修「点断开没反应」):
        原实现第一件事就是 `with self.op_lock:` —— 而 op_lock 是**整轮同步**
        的总闸(里面 login.init 实测要 45~60 秒, 页面显示"正在同步/背包/联盟")。
        用户点「断开」时若正赶上一轮同步, 就得排在整轮后面, HTTP 早就
        超时了(实测 90 秒不返回, 而日志里"用户主动断开连接"却出现了 ——
        说明函数体其实跑完了, 只是响应发不出去)。
        现在改成: **先置标志**(disconnected / offlineHold 先落), 再去拿锁
        关连接, 且拿锁带 5 秒超时 —— 拿不到就不再等, 连接交给正在跑的那轮
        自己收尾(它会看到 offlineHold 并停在离线)。用户点一下, 页面立刻进入
        "已断开", 不再有"点了没反应"。
        """
        notes = []
        # 0) 先落标志 —— 必须在拿 op_lock 之前。
        #    正在跑的那轮同步/轮询看到 offlineHold 就会停在离线, 不会再拉起连接。
        self._set_offline_hold(True)
        with self.lock:
            self.disconnected = True
            self.connected = False
            self.app_yield = False
        # 1) 打怪常驻连接(停打怪本身不依赖 op_lock, 原实现就放在锁外)
        if self._hunter_active():
            try:
                self._hunter_stop()
                notes.append("已停自动打怪")
            except Exception:  # noqa: BLE001
                pass
        # 2) 关后台连接 —— **带超时**地拿 op_lock, 不再无限等整轮同步。
        if self.op_lock.acquire(timeout=5.0):
            try:
                try:
                    if self.daemon.client:
                        self.daemon.client.close()
                except Exception:  # noqa: BLE001
                    pass
                self.daemon.client = None
            finally:
                self.op_lock.release()
        else:
            # 拿不到 = 有别的线程正在跑一整轮同步。不阻塞用户: 连接会被
            # 那一轮收尾(它接下来就会看到 offlineHold), 或下一轮轮询的让路分支关掉。
            notes.append("有同步正在进行, 连接会在本轮结束后关闭")
            # 兜底: 开一个短延时线程, 等那一轮同步自己放锁后把连接关掉。
            # 用户已经看到"已断开"了, 这里只是让"真的不再连着"也成立。
            def _close_when_free():
                for _ in range(60):            # 最多等 60 秒
                    time.sleep(1.0)
                    if not self.op_lock.acquire(timeout=0.2):
                        continue
                    try:
                        if self.daemon.client is not None:
                            try:
                                self.daemon.client.close()
                            except Exception:  # noqa: BLE001
                                pass
                            self.daemon.client = None
                        return
                    finally:
                        self.op_lock.release()
            try:
                threading.Thread(target=_close_when_free, daemon=True,
                                 name="disc-close-later").start()
            except Exception:  # noqa: BLE001
                pass
        # 2b) 清掉**这个账号**遗留的连接登记 —— 否则"断开"只关掉了
        #     自己手里那个 client 对象, 登记表里若还挂着别的对象
        #     (并行引擎/上一轮同步残留/猎人残留), 之后点「重连」会被自己
        #     挡成「同账号已有另一条活跃连接」。
        n = 0
        try:
            n = cok_client.drop_identity(self._conn_identity_now())
            if n:
                notes.append("清掉 %d 条该账号的残留连接" % n)
        except Exception as e:  # noqa: BLE001
            _quiet(e, "断开时清理连接登记")
        # 2c) 上面按"身份"收的是登记在册的; 再补一刀**按 socket 实测**:
        #     同一进程里若还有连着该区服游戏端的 socket(登记表漏登记的那种),
        #     一并关掉。断开的语义是"这个号彻底下线", 不能只关掉"我以为的那条"。
        try:
            k = self._close_leftover_clients()
            if k:
                notes.append("关掉 %d 条到游戏服的残留 socket" % k)
        except Exception as e:  # noqa: BLE001
            _quiet(e, "断开时按 socket 清理")
        # 3) 再落一次(兜住中途被别的线程改掉的极端情况)。
        self._set_offline_hold(True)
        self.daemon.emit("disconnected", {"note": "用户主动断开连接"})
        tail = ("(" + " · ".join(notes) + ")") if notes else ""
        return {"ok": True, "note": "已断开连接, 账号已让出" + tail}


    def _set_offline_hold(self, held):
        """写入并落盘账号级"离线按住"意图(offlineHold)。

        和 self.disconnected(一次性内存闸门)分工见 DEFAULT_SETTINGS 的注释。
        落盘失败不致命: 内存闸门这一轮仍然挡得住, 只是重启后兜不住 ——
        所以记一笔, 不静默吞掉。
        """
        held = bool(held)
        with self.lock:
            self.settings["offlineHold"] = held
        try:
            self._save_settings()
        except Exception as e:  # noqa: BLE001
            _quiet(e, "离线意图落盘")

    def offline_held(self):
        """当前账号是否被用户显式按住离线(持久意图)。"""
        return bool(self.settings.get("offlineHold"))

    def _due_work(self, now):
        """本跳(≤_loop_tick 秒)该做什么:返回 (want_watch, due_specs)。

        纯内存判断,不碰网络。各自看自己的"下次到期时刻":
          * watchers 按 self.args.interval(默认 300s)到期;
          * 每个任务按 `cok_tasks.task_interval`(every + 用户覆盖)到期,
            且还要 `wants_run`(设置层允许,不含账号占用)才算"值得为它连一次"。
        返回的 due_specs 顺序 = 注册表顺序,保持与改造前一致。
        """
        want_watch = now >= float(self._watch_next or 0)
        due = []
        for spec in _tasks.REGISTRY.values():
            if now < float(self._task_next.get(spec.key, 0) or 0):
                continue
            if not _tasks.wants_run(self, spec):
                # 设置层就否了(暂停/停用/开关关):推进到期时刻,避免每 10s 重判。
                self._task_next[spec.key] = now + _tasks.task_interval(self, spec)
                continue
            due.append(spec)
        return want_watch, due

    def _advance_schedule(self, now, did_watch, ran_specs):
        """真正连上并做完后,推进对应项的下次到期时刻。

        ⚠️ 只推进"这一跳真的做了"的项。被占用/让路而没做的,到期时刻**不前移**,
        占用一解除下一跳(≤_loop_tick)就补跑 —— 这正是 Phase 2 的核心收益。
        """
        if did_watch:
            self._watch_next = now + float(max(1, self.args.interval))
        for spec in ran_specs:
            self._task_next[spec.key] = now + _tasks.task_interval(self, spec)

    def _sleep_tick(self):
        """睡一个调度跳(_loop_tick 秒),可被 _stop 立即打断。"""
        end = time.time() + float(self._loop_tick)
        while not self._stop.is_set() and time.time() < end:
            time.sleep(min(0.5, max(0.05, end - time.time())))

    def _loop(self):
        # ⚠️ 线程名里带上账号 key(2026-11-22 线上排障):
        #    三个号各跑一个 "cok-web-engine" 线程, 线程名一样 ⇒ 诊断端点
        #    根本没法判断"是哪个号的轮询线程卡住了"。改成
        #    "cok-web-engine-<gameUid>", 栈一打出来就知道是谁。
        try:
            threading.current_thread().name = "cok-web-engine-%s" % (
                getattr(self, "account_key", "") or getattr(self, "key", "") or "?")
        except Exception:  # noqa: BLE001
            pass
        while not self._stop.is_set():
            try:
                # 全图扫描在跑时, 主动把账号让给扫描器(否则两边互抢锁)
                if getattr(self, "_suspend_poll", False):
                    scanning = self._scan_status().get("running")
                    if scanning or time.time() < getattr(self, "_poll_suspend_until", 0):
                        with self.lock:
                            self.connected = False
                        for _ in range(3):
                            if self._stop.is_set():
                                break
                            time.sleep(1.0)
                        continue
                    self._suspend_poll = False
                if self.disconnected:
                    # 用户主动断开: 确保连接已关, 停在离线态, 不自动重连
                    if self.daemon.client is not None:
                        with self.op_lock:
                            try:
                                if self.daemon.client:
                                    self.daemon.client.close()
                            except Exception:  # noqa: BLE001
                                pass
                            self.daemon.client = None
                    with self.lock:
                        self.connected = False
                    for _ in range(3):
                        if self._stop.is_set():
                            break
                        time.sleep(1.0)
                    continue
                # ⚠️ **autoPoll 必须在账号定下来之后再判**。
                #    以前这里读的是 `__init__` 里加载的 self.settings —— 那时候
                #    `account_key` 还是空的, 于是 `account_isolated` 为假,
                #    读到的是**全局** web-settings.json; 账号专属配置在
                #    `_ensure_account()` 里才生效。结果:
                #      · 用户在 A 号关掉"后台轮询" -> 全局配置被改成 False ->
                #        所有**其它账号**(它们的独立配置里其实是 True)的引擎
                #        一起静默停摆(后台运行不生效);
                #      · 反之新账号若没自己的配置, 也会被全局值带着走。
                #    ⇒ 每一轮循环先确保账号已解析(幂等, 解析过就直接返回),
                #      再用**该账号自己的** settings 判定。
                #    ⚠️ 顺序: **先** `_ensure_account()`(它会按账号重载 settings),
                #       **再** `refresh_settings()`。反了的话本账号的配置刚加载
                #       就被旧的全局值盖回去 —— 等于没修。
                if not getattr(self.args, "account", None):
                    try:
                        self._ensure_account()
                    except Exception:  # noqa: BLE001
                        pass
                # 持久离线意图(offlineHold): 必须在 _ensure_account() 重载**账号
                # 专属**配置之后才读得准(__init__ 时 account_key 还空着, 读的是
                # 全局配置)。它和 disconnected 行为相同(停在离线), 区别是它来自
                # 落盘配置 —— **进程重启后照样生效**, 这正是"断开后手机不再被服务器
                # 顶下线"的根。回填 disconnected, 让前端顶灯显示成"已断开"而非"空闲"。
                if self.offline_held():
                    if self.daemon.client is not None:
                        with self.op_lock:
                            try:
                                if self.daemon.client:
                                    self.daemon.client.close()
                            except Exception:  # noqa: BLE001
                                pass
                            self.daemon.client = None
                    with self.lock:
                        self.connected = False
                        self.disconnected = True
                    for _ in range(3):
                        if self._stop.is_set():
                            break
                        time.sleep(1.0)
                    continue
                if not self.settings.get("autoPoll", True):
                    # 用户关掉了自动轮询: 不连游戏服, 只等用户手动点「立即刷新」
                    with self.lock:
                        self.connected = False
                        # ⚠️ 2026-11-22: 之前这里什么都不说, 页面上只剩「读取失败」——
                        #    用户根本看不出是自己把开关关了(线上真有一个号是这样
                        #    静默停摆 11 个半小时的)。⇒ 把状态摆出来。
                        self.phase = "后台轮询已关闭"
                    for _ in range(3):
                        if self._stop.is_set():
                            break
                        time.sleep(1.0)
                    continue
                # 被服务端踢下线后的退避窗口(backoff 策略): 到点前不重连,
                # 让手机稳定在线, 不再互踢。到点自动清零, 循环恢复正常轮询。
                if time.time() < getattr(self, "_kick_backoff_until", 0):
                    with self.lock:
                        self.connected = False
                    for _ in range(3):
                        if self._stop.is_set():
                            break
                        time.sleep(1.0)
                    continue
                # ── Phase 2 独立时钟 ──────────────────────────────────────
                # 每 _loop_tick 秒醒一次, 只做"本跳到期"的事:
                #   * 到期项都没有 ⇒ 不连游戏服, 睡一跳再看(避免每 10s 连一次
                #     的连接抖动 / 互踢);
                #   * 被占用(打怪/扫描/App 在线)而让路 ⇒ 到期时刻**不前移**,
                #     占用一解除, 下一跳(≤_loop_tick 秒)就补跑;
                #   * 真做完了 ⇒ 推进对应项的下次到期时刻。
                now = time.time()
                want_watch, due = self._due_work(now)
                if not want_watch and not due:
                    self._sleep_tick()
                    continue
                ok, note = self._poll_once(want_watch=want_watch, due_specs=due)
                if not ok and "让出账号" in note:
                    # 让路不算故障, 也不推进到期时刻; 睡一跳, 占用解除即补。
                    self._sleep_tick()
                    continue
                if ok:
                    self._advance_schedule(now, want_watch, due)
                    # ★ 体力阈值自动开启(2026-11-25 新功能)。
                    #   必须放在 `_poll_once()` **返回之后**: 那时 op_lock /
                    #   账号锁都已释放, 自动开启的后台线程才能顺利过闸;
                    #   放在轮询内部 ⇒ 后台线程排队等锁 ⇒ 20 秒超时 ⇒
                    #   "点了没反应"的老毛病又回来了。
                    #   轮询成功 = 体力是这一轮刚读到的(不是缓存)。
                    try:
                        self._maybe_auto_start_hunt()
                    except Exception as e:  # noqa: BLE001
                        _quiet(e, "体力阈值自动开启打怪")
            except Exception as e:  # noqa: BLE001
                with self.lock:
                    self.connected = False
                    self.last_error = str(e)[:200]
            if not self.persistent:
                # 按需短连接: 轮完立刻断开, 把账号还给 App(同账号只允许一个连接)
                with self.op_lock:
                    try:
                        if self.daemon.client:
                            self.daemon.client.close()
                    except Exception:
                        pass
                    self.daemon.client = None
                    with self.lock:
                        self.connected = False
            if self.persistent and self.settings.get("autoShield"):
                # 常驻 + 自动开罩: 睡眠期间定时戳一下连接, 把"被攻击"的推送读出来。
                # 否则推送要等到下一轮轮询(默认 5 分钟)才被发现, 兵早被打完了。
                # 这条路径自带 20s ping + 占用让路, 节奏不变; 它结束后循环回到
                # 顶部会用 _due_work 重新评估任务到期, 不受影响。
                self._sleep_with_push_watch()
            else:
                # Phase 2: 睡一个调度跳(不再睡满整轮), 好让到期任务 ≤_loop_tick
                # 秒内就被重新评估、及时补跑。
                self._sleep_tick()

    def _sleep_with_push_watch(self):
        """睡眠期间定时"戳一下"连接, 及时收到"被攻击"推送。

        推送帧是在**等命令响应**时从 socket 读出来的, 不发命令就收不到 ——
        也就是说常驻连接下, 被攻击了也要等到**下一轮轮询**(默认 5 分钟)
        才会被发现, 兵早被打完了。这里每隔 N 秒发一条 `cmd.ping`
        (只读、便宜)把 socket 里的推送读出来, 立刻交给自动开罩处理。
        """
        step = max(5, int(getattr(self.args, "shield_watch_interval", 20) or 20))
        end = time.time() + int(max(1, self.args.interval))
        while not self._stop.is_set() and time.time() < end:
            time.sleep(min(step, max(0.2, end - time.time())))
            if self._stop.is_set():
                break
            # ⚠️ 自动打怪(网页自建循环)占着账号连接时, 这里**绝对不能**碰连接 ——
            #    戳一下/重连都会把打怪那条连接踢掉(同账号只允许一个连接),
            #    表现就是"点打怪后 30 秒报连接被服务端关闭"。
            if self._hunter_active():
                with self.lock:
                    self.connected = False
                return
            # ⚠️ 扫描器占着账号时, 这里**绝对不能**碰连接 ——
            #    戳一下/重连都会把扫描那条连接踢掉(同账号只允许一个连接),
            #    表现是"扫描启动了却一直卡在第一个请求"(2026-11-15 服务器实测)。
            if self._scan_holds_account():
                with self.lock:
                    self.connected = False
                return
            try:
                # 与其它对游戏服的操作互斥(页面上的手动操作也走这把锁)
                with self.op_lock:
                    cli = self.daemon.client
                    if cli is None:
                        continue
                    self.phase = "推送监听"
                    cli.call("cmd.ping")
                    allowed, reason = self._automation_allowed("autoShield")
                    if allowed:
                        self.daemon.autoshield(self.daemon.ctx())
                    # 心跳只负责接收 push；无事发生时不写执行历史，避免每 20 秒
                    # 的检查覆盖真正的自动处理结果。
                    with self.lock:
                        self.shield_watch_ticks += 1
            except Exception as e:  # noqa: BLE001
                # 心跳失败(断连等)不影响主循环, 下一轮轮询会重连
                # ⚠ 这里**必须**留个痕迹: 否则"心跳没生效"会变成静默失败
                # (上一轮就是踩了这个坑: 异常被吞, 页面看着一切正常)
                self.daemon.emit("shield_watch_error", {
                    "note": "推送监听失败: %s" % str(e)[:160],
                })
                # 连接可能已经半死/错位 -> 直接丢掉, 下一轮轮询会重连一条干净的
                # ⚠️ 但**自动打怪在跑时不能重连** —— 重连会把打怪那条连接踢掉
                if self._hunter_active():
                    return
                # ⚠️ 同上: 扫描期间**不重连** —— 重连会把扫描那条连接踢掉,
                # 两边互踢, 扫描永远卡在第一个请求上。
                if self._scan_holds_account():
                    return
                # ⚠️⚠️ **2026-11-25 线上根因**: 这里原来是"ping 失败就**立刻原地重连**"。
                #    它绕过了主循环被踢后的退避(_handle_kick/backoff) —— 一旦这个号的
                #    连接因为"同账号只允许一个连接"被反复踢(实测 COK2223 每 24 秒一次),
                #    这里就每 20 秒无退避重建一条, 连上又被踢 → churn。整整一轮轮询都耗在
                #    push-watch 的重连空转里, 排在后段的福利/港口/天空/积分**永远轮不到**
                #    (服务器实测: welfare/dock 事件 10 分钟 0 条)。
                #    ⇒ 改为: 失败就**只丢连接、退出 push-watch**, 把重连交回主循环 ——
                #    主循环会走 `连接被服务端关闭` → `_handle_kick` 的退避策略, 不再 churn,
                #    一轮轮询得以走完整、日常任务才跑得到。
                #    ⚠️ **不在这里强压退避**(2026-11-25 复盘): push-watch 只是心跳旁路,
                #    一次 ping 失败就压 10 分钟退避会把"churn 空转"换成"长时间静默",
                #    福利/港口照样轮不到。退避该不该上, 交给主循环 `_poll_once` 按它
                #    读到的真实结果决定 —— 该退避时它自己会退避, 不该退就下一跳正常重连。
                try:
                    with self.op_lock:
                        if self.daemon.client:
                            self.daemon.client.close()
                        self.daemon.client = None
                except Exception:  # noqa: BLE001
                    pass
                with self.lock:
                    self.connected = False
                return

    # ---------- API ----------
    def snapshot(self, lean=False):
        # lean=True: 省掉只在「功能/商城」Tab 用的几块(alliance/mall/sky/score/
        # assist) —— 看板/背包页根本不显示它们。主轮询(dash/bag)走精简版省带宽,
        # 切到对应 Tab 时前端再拉整份。dock/welfare 看板的概览/待办要用, 必须留。
        with self.lock:
            queues = []
            for q in (getattr(self.daemon, "queues", None) or []):
                if not isinstance(q, dict):
                    continue
                total = q.get("totalTime") or 0
                start = q.get("startTime") or 0
                bld = (q.get("itemObj") or {}).get("building") \
                    if isinstance(q.get("itemObj"), dict) else None
                queues.append({
                    "uuid": q.get("uuid"),
                    "qid": q.get("qid"),
                    "type": q.get("type"),
                    "type_name": self._tr_queue_type(q.get("type")),
                    "building": bld,
                    "building_name": self._tr_building(bld),
                    "totalTime": total,
                    "startTime": start,
                    "endTime": q.get("endTime") or 0,
                    "running": bool(total > 0 and start > 0),
                })
            out = {
                "connected": self.connected,
                "phase": self.phase,
                # 用户主动断开: 前端据此把顶灯显示成"已断开"而非"连接异常"
                "disconnected": self.disconnected,
                # 持久的"按住离线"意图(落盘): 重启后 disconnected 内存闸门归零,
                # 但这个仍为真 —— 前端据此显示"已断开"并给出「重连」入口。
                "offline_hold": bool(self.settings.get("offlineHold")),
                # 被踢后的退避截止(秒); 0 = 不在退避中。前端据此显示倒计时。
                "kick_backoff_until": float(getattr(self, "_kick_backoff_until", 0) or 0),
                # ⚠️ 2026-11-22: 这个号**为什么不动**(后台轮询关掉 / 手动断开 /
                #    按住离线 / 被踢退避 / 扫描占号)。以前这些都不显示, 页面上
                #    只剩一句「读取失败」—— 用户看不出是自己关了开关还是坏了。
                "auto_poll": bool(self.settings.get("autoPoll", True)),
                "poll_paused": self._poll_paused_reason(),
                # ondemand 模式轮完就断开, connected 永远是 False ——
                # 顶栏灯要用"有没有拿到数据"来判断, 否则一直显示"空闲"
                "has_data": bool(self.last_poll and not self.last_error),
                "persistent": self.persistent,
                "app_yield": self.app_yield,
                "app_online": self._app_cached,
                "last_poll": self.last_poll,
                "last_ok_poll": self.last_ok_poll,
                "error": self.last_error,
                "server_date": self.daemon.ctx().get("date"),
                "gold": self.gold,
                "states": self._translate_states(self.states),
                "task_stats": self._task_stats_view(),
                "hunt": self._hunt_view(),
                "hunter": self._hunter_state(),
                # 打怪启动遮罩(网页按它显示"启动中/正在哪一步")
                "hunter_starting": self._busy_overlay(),
                # 体力药水实例(纯本地读缓存, 不占号)
                "stamina_items": cok_stamina.status(self.account_key),
                # 背包快照拉取时间(秒): 前端据此显示"数据是刚拉的/还没拉"
                "bag_at": (self.bag_snapshot or {}).get("at") or 0,
                # 背包分类视图(保护罩/体力药水 + 总数): 前端背包卡片直接渲染
                # ⚠️ 体积: state 里**不带** items 全量(~155KB), 只给元数据 +
                # shields/potions 小子集。背包 Tab 需要完整列表时按需拉 /api/bag。
                "bag": self._bag_view(full=False),
                # 编队预设(11 个, 对齐游戏) + 当前选中的
                "squad_presets": self._squad_preset_list(),
                "squad_preset": self.settings.get("squadPreset") or "",
                "queues": queues,
                "shield": {
                    "end_ms": getattr(self.daemon, "shield_end_ms", 0),
                    "autoshield": self.autoshield_enabled,
                    "slots": (self.shield_state or {}).get("slots") or [],
                    "specs": (self.shield_state or {}).get("specs") or [],
                    "backpack_items": (self.shield_state or {}).get("backpack_items") or [],
                    # 背包快照状态: at=0 表示还没拉过(login.init 才能拿到真实背包)
                    "bag_at": (self.bag_snapshot or {}).get("at") or 0,
                    "persistent": self.persistent,
                    # 自动开罩的推送监听心跳(证明它确实在跑)
                    "watch_ticks": self.shield_watch_ticks,
                    "watch_interval": self.shield_watch_interval,
                    # ★ 保护罩「快到期自动续时」的可观测状态(2026-11-25)
                    "auto_refresh": self._shield_refresh_state(),
                },
                "autoSign": bool(self.settings.get("autoSign", False)),
                "autoPoll": bool(self.settings.get("autoPoll", True)),
                "welfare": self._welfare_view(),
                # 联盟(科技树/任务板/捐献面板/使命/商店)
                "alliance": self._alliance_view(),
                # 「一键完成」面板(13 项清单 + 状态)
                "assist": self._assist_view(),
                # 积分商城(积分任务奖励)
                "score": self._score_view(),
                # 商城(每个商城一个卡片, 含积分商城 mallId=125)
                "mall": self._mall_view(),
                "autoWelfare": bool(self.settings.get("autoWelfare", False)),
                "dock": {
                    "ships": self._dock_ships_view(),
                    "rewardable": len((self.dock_state or {}).get("rewardable") or []),
                    "idle": len((self.dock_state or {}).get("idle") or []),
                    "trading": len((self.dock_state or {}).get("trading") or []),
                    "family": (self.dock_state or {}).get("family"),
                    "shipLimit": (self.dock_state or {}).get("shipLimit"),
                    "error": (self.dock_state or {}).get("error"),
                    "disabled": bool((self.dock_state or {}).get("disabled")),
                    "errorCode": (self.dock_state or {}).get("errorCode"),
                    "note": (self.dock_state or {}).get("note"),
                    "last_reward": (self.dock_state or {}).get("last_reward"),
                    # 最近一次自动领取/分派，供原生操作页确认规则确实执行过。
                    "last_auto": (self.dock_state or {}).get("last_auto"),
                    "cargo": (self.dock_state or {}).get("cargo"),
                    # 码头宝箱现在能不能领(按钮高亮/计数用)
                    "cargo_claimable": cok_dock.cargo_claimable(
                        (self.dock_state or {}).get("cargo") or {}, self._server_now_ms()),
                    "autoReward": bool(self.settings.get("dockAutoReward", False)),
                    "autoSend": bool(self.settings.get("dockAutoSend", False)),
                },
                "sky": {
                    "ok": bool((self.sky_state or {}).get("ok")),
                    "state": (self.sky_state or {}).get("state"),
                    "state_text": (self.sky_state or {}).get("state_text"),
                    "family": (self.sky_state or {}).get("family"),
                    "new": bool((self.sky_state or {}).get("new")),
                    "endTime": (self.sky_state or {}).get("endTime"),
                    "exploreLv": (self.sky_state or {}).get("exploreLv"),
                    "exploreNum": (self.sky_state or {}).get("exploreNum"),
                    "allowedExploreCounts": (self.sky_state or {}).get("allowedExploreCounts")
                    or list(cok_sky.DEFAULT_ALLOWED_EXPLORE_COUNTS),
                    "maxExploreCount": (self.sky_state or {}).get("maxExploreCount"),
                    "can_reward": bool((self.sky_state or {}).get("can_reward")),
                    "can_explore": bool((self.sky_state or {}).get("can_explore")),
                    "explore_reason": (self.sky_state or {}).get("explore_reason"),
                    "has_general": bool((self.sky_state or {}).get("has_general")),
                    "has_reward": bool((self.sky_state or {}).get("has_reward")),
                    "curPower": (self.sky_state or {}).get("curPower"),
                    "needPower": (self.sky_state or {}).get("needPower"),
                    "remain": cok_sky.remain_seconds(self.sky_state or {}, self._server_now_ms()),
                    "error": (self.sky_state or {}).get("error"),
                    "disabled": bool((self.sky_state or {}).get("disabled")),
                    "errorCode": (self.sky_state or {}).get("errorCode"),
                    "note": (self.sky_state or {}).get("note"),
                    "last_auto": (self.sky_state or {}).get("last_auto"),
                    "autoReward": bool(self.settings.get("skyAutoReward", False)),
                    "autoExplore": bool(self.settings.get("skyAutoExplore", False)),
                },
                "map_index": self._map_index_summary(),
                "account_error": self.account_error,
                "account_source": self.account_source,
                "account_note": self.account_note,
                # ⚠️ 只有「别人」占着账号才算 busy —— 本进程自己在跑 daemon 时
                # flock 探测必然失败, 那是自指, 不是外部占用。
                "account_busy": self._account_busy(),
                "account_holder": cok_client.account_holder(self._lock_key()),
                "account_holder_self": self._account_holder_self(),
                # 多账号: 账号库列表 + 当前选中(给页面下拉框)
                "accounts": self._accounts_summary(),
                "items": self._owned_items(),
                "bag_source": self._bag_source(),
                "events": self.events[-120:],
                "automation": self._automation_snapshot(),
                "interval": self.args.interval,
                "webhook": bool(self.args.webhook),
                "webhook_type": self.args.webhook_type,
                "alert_rules": sorted(self.daemon.alert.rules),
                "alert_rule_names": [D.rule_name(r)
                                     for r in sorted(self.daemon.alert.rules)],
                # 前端兜底用的少量枚举(道具/奖励全表太大, 已在后端翻译好)
                "names": {
                    "queue_types": self.names.get("queue_types") or {},
                    "overview_types": self.names.get("overview_types") or {},
                    # 兵种名(107xxx 系列 121 条, 4KB) —— 游戏预设编成里可能出现
                    # 玩家没有的兵种, 前端要能显示它的名字, 否则只能显示 id
                    "army": self._army_names(),
                },
                "settings": dict(self.settings),
            }
            if lean:
                # 只在「功能/商城」Tab 显示的几块, 看板/背包页不渲染它们 ——
                # 精简轮询里删掉即可, 切过去时前端拉整份补上(见 /api/state?lean=)。
                for _k in ("alliance", "mall", "sky", "score", "assist"):
                    out.pop(_k, None)
            return out

    def _army_names(self):
        """兵种中文名(107xxx 系列)。缓存 —— 每次快照重算太浪费。"""
        if getattr(self, "_army_names_cache", None) is None:
            out = {}
            for k, v in (self.names.get("items") or {}).items():
                if str(k).startswith("107"):
                    out[str(k)] = v
            self._army_names_cache = out
        return self._army_names_cache

    def _owned_items(self):
        """背包里**有库存**的加速道具实例。

        数据源(按优先级):
          1. bag-items.json     —— dump_bag.py 用 frida 注入读 ToolController 得到的**实时**背包
          2. speedup-owned.json —— 旧的静态快照(没有实时数据时的兜底)
        元数据(seconds / type2 / label)来自 speedup-meta.json。
        """
        owned = {}
        try:
            with open(_res("bag-items.json"), encoding="utf-8") as f:
                doc = json.load(f)
            for it in (doc.get("items") or []):
                iid = str(it.get("itemId"))
                if iid and (it.get("count") or 0) > 0:
                    owned[iid] = it
        except Exception:
            owned = {}
        if not owned:
            try:
                with open(_res("speedup-owned.json"), encoding="utf-8") as f:
                    owned = json.load(f).get("items") or {}
            except Exception:
                owned = {}
        meta = {}
        try:
            with open(_res("speedup-meta.json"), encoding="utf-8") as f:
                meta = json.load(f).get("items") or {}
        except Exception:
            meta = {}
        out = []
        for iid, v in owned.items():
            m = meta.get(iid) or {}
            sec = v.get("seconds", m.get("seconds"))
            label = v.get("label", m.get("label"))
            cn = (self.names.get("items") or {}).get(iid)
            if cn:
                cn = cn.replace("{0}", self._dur_text(sec))
            out.append({
                "itemId": iid, "uuid": v.get("uuid"), "count": v.get("count"),
                "type2": v.get("type2", m.get("type2")), "seconds": sec,
                "label": label, "name": cn,
            })
        out.sort(key=lambda x: int(x["itemId"]))
        return out

    def _bag_source(self):
        """背包数据的来源与时间 —— 页面要能看出这是实时还是快照。"""
        for name, label in (("bag-items.json", "frida 实时读 ToolController"),
                            ("speedup-owned.json", "旧静态快照")):
            p = _res(name)
            try:
                with open(p, encoding="utf-8") as f:
                    doc = json.load(f)
            except Exception:
                continue
            src = doc.get("source")
            if src:
                return {"file": name, "label": label, "detail": str(src)[:80]}
            try:
                import datetime
                mt = datetime.datetime.fromtimestamp(os.path.getmtime(p))
                return {"file": name, "label": label,
                        "detail": "文件时间 " + mt.strftime("%Y-%m-%d %H:%M")}
            except Exception:
                return {"file": name, "label": label, "detail": ""}
        return {"file": "", "label": "无", "detail": "背包数据不可用"}

    @staticmethod
    def _dur_text(sec):
        if not sec:
            return ""
        if sec < 60:
            return "%d秒" % sec
        if sec < 3600:
            return "%d分钟" % round(sec / 60)
        if sec < 86400:
            return "%d小时" % round(sec / 3600, 1)
        return "%d天" % round(sec / 86400, 1)

    @staticmethod
    def _clean(s):
        """占位符不要直接删 —— 删掉会拼出"城堡升到级"这种读不通的句子。

        没有可填充值时用 ? 保留占位语义(如 "攻打?次联盟BOSS")。
        """
        return re.sub(r"\{\d+\}", "?", s).strip() if s else None

    def _tr_item(self, iid):
        n = (self.names.get("items") or {}).get(str(iid))
        return self._clean(n) if n else None

    def _server_now_ms(self):
        """服务端当前时间(ms)。优先用 cmd.ping 回的 serverNowTime, 退回本地时间。"""
        try:
            sn = int(getattr(self.daemon, "server_now", 0) or 0)
        except (TypeError, ValueError):
            sn = 0
        return sn or int(time.time() * 1000)

    def _reward_text(self, rewards):
        """奖励明细 -> "5,000钢 ×100" 这样的中文串。

        数量字段两种都有: 福利中心用 num, 码头宝箱用 count。
        """
        out = []
        for g in rewards or []:
            iid = str(g.get("itemId") or "")
            name = self._tr_item(iid) or ("道具 " + iid if iid else "奖励")
            n = g.get("num")
            if n is None:
                n = g.get("count")
            out.append("%s ×%s" % (name, n) if n is not None else name)
        return out

    def _dock_ships_view(self):
        """港口船表: 把载货道具 id 换成中文名, 附带可派遣/可领奖标记。

        第一格(type=0)是**码头宝箱**(港口活动奖励位), 不是船:
        显示"当前奖励物品 + 下次刷新时间", 绝不显示"空载"。
        """
        out = []
        cargo = (self.dock_state or {}).get("cargo") or {}
        cargo_name = self._tr_item(cargo.get("itemId") or "") or ""
        for s in ((self.dock_state or {}).get("ships") or []):
            v = dict(s)
            iid = str(s.get("itemId") or "")
            v["item_name"] = self._tr_item(iid) if iid else ""
            if s.get("kind") == "activity":
                v["item_name"] = cargo_name
                v["cargo_text"] = ("%s ×%s" % (cargo_name, cargo.get("count"))
                                   if cargo_name and cargo.get("count") is not None
                                   else (cargo_name or cok_dock.ACTIVITY_NAME))
                v["rewardTime"] = cargo.get("rewardTime")
                v["times"] = cargo.get("times")
                v["is_activity"] = True
            else:
                v["cargo_text"] = ("%s ×%s" % (v["item_name"], s.get("count"))
                                   if v["item_name"] and s.get("count") is not None
                                   else (v["item_name"] or ("道具 " + iid if iid else "空载")))
            out.append(v)
        return out

    def _tr_reward(self, rid):
        n = (self.names.get("rewards") or {}).get(str(rid))
        return self._clean(n) if n else None

    def _tr_queue_type(self, v):
        return (self.names.get("queue_types") or {}).get(str(v))

    def _tr_overview_type(self, v):
        """概览页(overview_new.data)用的是 OverviewTypeDefine.Type, 与 QueueType 不是一套。"""
        return (self.names.get("overview_types") or {}).get(str(v))

    def _tr_task(self, tid):
        """任务名: 优先 luaxml 表(领主任务), 再退到道具表(主线/日常任务是 ItemSpec)。"""
        t = str(tid)
        n = (self.names.get("tasks") or {}).get(t)
        if n:
            return self._clean(n)
        n = (self.names.get("items") or {}).get(t)
        if n:
            return self._clean(n)
        n = (self.names.get("luaxml") or {}).get(t)
        return self._clean(n) if n else None

    def _tr_story_task(self, tid, target=None):
        """主线任务名: 模板里的 {0} 用 target(目标次数/等级) 填充。"""
        t = str(tid)
        tmpl = (self.names.get("story_tasks") or {}).get(t)
        if tmpl:
            if target is not None:
                tmpl = tmpl.replace("{0}", str(target))
            return self._clean(tmpl)
        return self._tr_task(tid)

    def _tr_chapter(self, section):
        return (self.names.get("story_chapters") or {}).get(str(section))

    def _tr_building(self, b):
        """'410000;26' -> '行军帐篷 位置26'"""
        if not b:
            return None
        parts = str(b).split(";")
        n = self._tr_item(parts[0])
        base = n or parts[0]
        return (base + " 位置" + parts[1]) if len(parts) > 1 else base

    def _tr_id_list(self, lst):
        """id 列表 -> [{'id':..,'name':..}]"""
        out = []
        for i in (lst or []):
            out.append({"id": i, "name": self._tr_item(i) or self._tr_reward(i)})
        return out

    def _translate_states(self, states):
        """把各监控项里的 id 列表翻译成人话"""
        st = json.loads(json.dumps(states, ensure_ascii=False, default=str))
        try:
            dq = st.get("dailyQuest")
            if dq and dq.get("周任务可领奖励") is not None:
                dq["周任务可领奖励"] = self._tr_id_list(dq["周任务可领奖励"])
            if dq and isinstance(dq.get("可领日常任务"), list):
                for t in dq["可领日常任务"]:
                    if isinstance(t, dict):
                        t["名称"] = self._tr_task(t.get("id"))
            lt = st.get("lordTask")
            if lt and lt.get("可领奖励") is not None:
                lt["可领奖励"] = self._tr_id_list(lt["可领奖励"])
            if lt and isinstance(lt.get("未完成"), list):
                for t in lt["未完成"]:
                    if isinstance(t, dict):
                        t["名称"] = self._tr_task(t.get("id"))
            sk = st.get("storyTask")
            if sk and sk.get("已完成任务奖励") is not None:
                sk["已完成任务奖励"] = self._tr_id_list(sk["已完成任务奖励"])
            if sk and isinstance(sk.get("任务"), list):
                for t in sk["任务"]:
                    if isinstance(t, dict):
                        t["名称"] = self._tr_story_task(t.get("id"), t.get("目标"))
            if sk and sk.get("章节") is not None:
                sk["章节名"] = self._tr_chapter(sk.get("章节"))
            ov = st.get("overview")
            if ov and isinstance(ov.get("队列"), list):
                for t in ov["队列"]:
                    if isinstance(t, dict):
                        t["类型"] = self._tr_overview_type(t.get("type"))
            bq = st.get("buildQueue")
            if bq and isinstance(bq.get("建造队列"), list):
                for t in bq["建造队列"]:
                    if isinstance(t, dict):
                        t["类型"] = self._tr_queue_type(t.get("type"))
        except Exception:
            pass
        return st

    # ---------------- 领地辅助: 一键完成 ----------------
    @staticmethod
    def _assist_step(cli, cmd, params, title):
        """跑一条领地辅助命令, 返回 {"项","结果","详情"}。任何异常都吞掉, 不影响其它步骤。"""
        try:
            r = cli.call(cmd, params)
        except Exception as e:  # noqa: BLE001
            return {"项": title, "结果": "失败", "详情": str(e)[:120]}
        p = (r or {}).get("__params__") or {}
        if not isinstance(p, dict):
            p = {}
        err = p.get("errorCode") or p.get("errCode") or ""
        if err:
            return {"项": title, "结果": "服务端拒绝", "详情": str(err)}
        gain = []
        for k, label in (("food", "粮食"), ("wood", "木材"), ("iron", "铁矿"),
                         ("stone", "石头"), ("scienceStone", "科研石"),
                         ("silver", "银币")):
            v = p.get(k)
            try:
                iv = int(v) if v not in (None, "") else 0
            except (TypeError, ValueError):
                iv = 0
            if iv:
                gain.append("%s+%s" % (label, iv))
        rw = p.get("reward") or p.get("rewards") or ""
        detail = " ".join(gain)
        if not detail and rw:
            detail = str(rw)[:80]
        return {"项": title, "结果": "完成", "详情": detail, "_params": p}

    def _assist_onekey(self, costly=False):
        """游戏内「一键完成」—— 照客户端 CityAssistController:doTask 的逻辑逐项跑。

        对应游戏内「领地辅助(CityAssist)」面板里的批量操作
        (静态分析: apk-extract/assets/lua_static/game/city/CityAssistController.lua):

          1) 收取资源   → build.collect      {uuid: "u1;u2;..."}  秘银矿场/伐木场/铁矿场/农田
          2) 收取科研石 → sagatower.collect  {uuid: "u1;u2"}       科研工坊
          3) 文明要塞一键采集 → civilizationCastle.oneKeyCollect   (无参)

        实现要点(2026-10-29 实测):
          * 建筑类型来自 build.info 的 `building` 数组: `building` 字段是 "<类型id>;<等级>",
            新城市系统的建筑 `building` 为空, 类型藏在 `star_building_new`("<类型id*10+星级>,数量")。
          * **uuid 用建筑实例 uuid**(实测 `sagatower.collect` 传建筑 uuid 成功返回 refreshTime)。
          * build.collect 对未知 uuid 是宽容的(只回资源快照, 不报错), 所以多发不会误伤。
          * 收取是"把已积累的结算入库", 不消耗道具, 未产完的不会被提前结算。
        """
        cli = getattr(self.daemon, "client", None)
        if cli is None:
            return {"ok": False, "error": "尚未连接游戏服"}
        # 一键完成的实现搬到 cok_assist.py(面板 13 项的清单 + 无损档执行);
        # 这里只保留壳, 保持前端/安卓端已有的 {ok, steps, note, changed} 结构。
        try:
            r = cok_assist.run_all(cli, include_costly=bool(costly))
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": "一键完成失败: %s" % str(e)[:140]}
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error") or "一键完成失败"}
        with self.lock:
            self.assist_panel = r.get("panel") or []
        # 一键完成后，顺手领取每日任务活跃宝箱（不消耗道具，安全）。
        # 失败不影响一键完成本身，只写进 note 提示。
        try:
            box_res = cok_daily_quest.claim_all_boxes(cli)
            if box_res.get("ok"):
                claimed = box_res.get("claimed") or []
                if claimed:
                    box_ids = ",".join(b.get("id", "") for b in claimed)
                    r["note"] = (r.get("note") or "一键完成") + " · 已领活跃宝箱 [%s]" % box_ids
            else:
                r["note"] = (r.get("note") or "一键完成") + " · 活跃宝箱: %s" % (
                    box_res.get("error") or "未领取")
        except Exception as e:  # noqa: BLE001
            r["note"] = (r.get("note") or "一键完成") + " · 活跃宝箱: 异常 %s" % str(e)[:80]
        return {"ok": True, "steps": r.get("steps") or [],
                "panel": r.get("panel") or [],
                "note": r.get("note") or "一键完成",
                "changed": bool(r.get("changed"))}

    def _assist_view(self):
        """「一键完成」面板给页面用的视图(清单 + 各项状态)。

        只读缓存 —— 面板清单由轮询里的 `_assist_panel_tick` 刷新,
        免得每次生成快照都同步发命令拖慢页面。
        """
        items = list(self.assist_panel or [])
        return {"items": items,
                "auto": bool(self.settings.get("assistAuto", False)),
                "costly": bool(self.settings.get("assistAutoCostly", False)),
                # 自动执行改为每服务器日一次; lastDay 为已执行过的那个日期
                "schedule": "daily",
                "lastDay": self.settings.get("assistAutoLastDay") or ""}

    def _assist_onekey_old(self):
        """(旧实现, 保留参考; 新实现见 cok_assist.run_free)"""
        cli = getattr(self.daemon, "client", None)
        if cli is None:
            return {"ok": False, "error": "尚未连接游戏服"}
        try:
            p = cli.call("build.info").get("__params__") or {}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": "读建造队列失败: %s" % str(e)[:140]}
        before = dict(p.get("resource") or {})

        def _btype(b):
            """建筑类型 id: building 字段优先, 否则从 star_building_new 推(类型id*10+星级)。"""
            raw = str(b.get("building") or "").split(";")[0]
            if raw.isdigit():
                return int(raw)
            star = str(b.get("star_building_new") or "").split(",")[0]
            if star.isdigit():
                return (int(star) // 10) * 10
            return 0

        res_ids, sci_ids = [], []
        for b in (p.get("building") or []):
            if not isinstance(b, dict):
                continue
            uid = b.get("uuid")
            if not uid:
                continue
            t = _btype(b)
            if t in ASSIST_RES_TYPES:
                res_ids.append(uid)
            elif t == ASSIST_SCIENCE_TYPE:
                sci_ids.append(uid)

        steps = []
        if res_ids:
            st = self._assist_step(cli, "build.collect",
                                   {"uuid": ";".join(res_ids)},
                                   "收取资源(%d 座)" % len(res_ids))
            after = st.pop("_params", {}) or {}
            gain = []
            for k, label in (("food", "粮食"), ("wood", "木材"), ("iron", "铁矿"),
                             ("stone", "石头"), ("silver", "银币")):
                try:
                    d = int(after.get(k) or 0) - int(before.get(k) or 0)
                except (TypeError, ValueError):
                    d = 0
                if d > 0:
                    gain.append("%s+%s" % (label, d))
            if gain:
                st["详情"] = (" ".join(gain) + (" " + st["详情"] if st.get("详情") else ""))
            steps.append(st)
        else:
            steps.append({"项": "收取资源", "结果": "无可收取", "详情": ""})
        if sci_ids:
            steps.append(self._assist_step(cli, "sagatower.collect",
                                           {"uuid": ";".join(sci_ids)},
                                           "收取科研石(%d 座)" % len(sci_ids)))
        else:
            steps.append({"项": "收取科研石", "结果": "无可收取", "详情": ""})
        steps.append(self._assist_step(cli, "civilizationCastle.oneKeyCollect", {},
                                       "文明要塞一键采集"))
        ok = any(s.get("结果") == "完成" for s in steps)
        for s in steps:                      # 内部字段不要外泄
            s.pop("_params", None)
        return {"ok": True, "steps": steps, "note": "领地辅助一键完成",
                "changed": ok}

    def _err_text(self, code):
        """服务端错误码 -> 中文(用 id-names.json 的 reward_names 文本表)。"""
        if code in (None, "", 0, "0"):
            return ""
        try:
            c = int(code)
        except (TypeError, ValueError):
            c = str(code)
        t = (self.names.get("rewards") or {}).get(str(c))
        if t:
            return "%s(%s)" % (t, c)
        return "错误码 %s" % c

    def _shield_specs(self):
        """保护罩规格表(id -> 名称/时长秒)。由 gen_shield_specs.py 生成。"""
        if getattr(self, "_shield_specs_cache", None) is None:
            self._shield_specs_cache = {}
            try:
                with open(_res("shield-specs.json"), encoding="utf-8") as f:
                    d = json.load(f)
                for s in (d.get("specs") or []):
                    self._shield_specs_cache[str(s.get("id"))] = s
            except Exception as e:
                # 保护罩规格缓存读不到 → 用内置的默认档位(不影响发指令)
                _quiet(e, "读保护罩规格")
        return self._shield_specs_cache

    def _shield_backpack_items(self):
        """读取背包中实际持有的保护罩道具(批量条目)。

        数据来源(按优先级):
          1. **实时背包快照**(login.init 拉取, 见 `_refresh_bag_snapshot`)——
             服务器部署唯一可靠来源;
          2. 账号缓存(items.json, 由药水/道具学习落盘);
          3. frida 时代的 bag-items.json 静态快照(桌面端遗留, 基本是旧数据)。
        返回按数量降序的条目列表, 每条包含:
        {itemId, name, duration, seconds, count, uuid}。
        count<=0 的条目直接过滤 —— 槽位里配了但背包没有的道具,
        开罩会静默失败(服务端不报错也不生效)。
        """
        specs = self._shield_specs()
        raw = []
        # 1) 实时背包快照(login.init, 最权威)
        snap = self.bag_snapshot or {}
        for it in (snap.get("items") or []):
            if not isinstance(it, dict):
                continue
            iid = str(it.get("itemId") or "")
            try:
                cnt = int(it.get("count") or 0)
            except (TypeError, ValueError):
                cnt = 0
            if iid in specs and cnt > 0:
                raw.append({"itemId": iid, "count": cnt,
                            "uuid": it.get("uuid", "")})
        # 2) 账号级缓存(items.json, learn/fetch_bag 落盘)
        if not raw:
            try:
                uid = getattr(self, "account_key", None) or getattr(self.daemon.args, "account", "")
                cache = cok_stamina.load_items(uid)
                for iid, ent in cache.items():
                    if isinstance(ent, dict):
                        cnt = int(ent.get("count") or 0)
                        uuid = ent.get("uuid", "")
                    else:
                        cnt = 0
                        uuid = ""
                    if str(iid) in specs and cnt > 0:
                        raw.append({"itemId": str(iid), "count": cnt,
                                    "uuid": uuid})
            except Exception:
                pass
        # 3) 旧静态快照(桌端 frida 遗留, 聊胜于无)
        if not raw:
            try:
                with open(_res("bag-items.json"), encoding="utf-8") as f:
                    doc = json.load(f)
                for it in (doc.get("items") or []):
                    iid = str(it.get("itemId") or "")
                    cnt = int(it.get("count") or 0)
                    if iid in specs and cnt > 0:
                        raw.append({"itemId": iid, "count": cnt,
                                    "uuid": it.get("uuid", "")})
            except Exception:
                pass
        # 合并同名条目(取最大 count, 保留首个非空 uuid)
        by_id = {}
        for e in raw:
            iid = e["itemId"]
            if iid not in by_id:
                sp = specs.get(iid) or {}
                by_id[iid] = {
                    "itemId": iid,
                    "name": sp.get("name") or self._tr_item(iid) or ("道具 " + iid),
                    "duration": sp.get("duration"),
                    "seconds": sp.get("seconds"),
                    "count": e["count"],
                    "uuid": e.get("uuid", ""),
                }
            else:
                by_id[iid]["count"] = max(by_id[iid]["count"], e["count"])
                if not by_id[iid].get("uuid") and e.get("uuid"):
                    by_id[iid]["uuid"] = e["uuid"]
        return sorted(by_id.values(), key=lambda x: x["count"], reverse=True)

    def _shield_slots(self):
        """读保护罩: 槽位内容 + 当前罩到期时间 + 可选规格。

        * 槽位配置来自 `onekeybuff.get` 的 `backList`
        * **当前罩到期时间来自 `show.status.item`**(statusItems 里 type2=1 的
          endTime) —— `onekeybuff.get` 只回槽位, **不回** shieldEndTime,
          所以重启后想显示"还剩多久"必须查 show.status.item。
        * **槽位内道具的库存数量也来自 onekeybuff.get 的 statusList[].num**
          (2026-11-17 实测: save 写 "200411" 后, num=背包实际数量) ——
          槽位配了但背包为 0 的道具, 开罩会静默失败, 页面必须能看出来。
        """
        out = {"slots": [], "shield_end_ms": 0, "specs": []}
        specs = self._shield_specs()
        # 当前罩状态
        try:
            r0 = self.daemon.client.call("show.status.item")
            p0 = r0.get("__params__") or {}
            for it in (p0.get("statusItems") or []):
                if not isinstance(it, dict) or int(it.get("type2") or 0) != 1:
                    continue
                e = int(it.get("endTime") or 0)
                if e and e < (1 << 62):
                    out["shield_end_ms"] = e
                    self.daemon.shield_end_ms = e
                break
        except Exception as e:  # noqa: BLE001
            out["state_error"] = str(e)[:120]
        # 槽位
        try:
            r = self.daemon.client.call("onekeybuff.get")
            p = r.get("__params__") or {}
        except Exception as e:  # noqa: BLE001
            out["error"] = str(e)[:120]
            out["specs"] = [dict(s) for s in specs.values()]
            return out
        for b in (p.get("backList") or []):
            if not isinstance(b, dict):
                continue
            items = []
            for d in (b.get("statusList") or []):
                if not isinstance(d, dict) or not d.get("itemId"):
                    continue
                iid = str(d.get("itemId"))
                sp = specs.get(iid) or {}
                try:
                    num = int(d.get("num") or 0)
                except (TypeError, ValueError):
                    num = 0
                items.append({
                    "id": iid,
                    "name": sp.get("name") or self._tr_item(iid) or ("道具 " + iid),
                    "duration": sp.get("duration"),
                    "seconds": sp.get("seconds"),
                    "num": d.get("num"),
                    # 槽位里的道具背包没库存 -> 开罩静默失败, 标出来
                    "no_stock": num <= 0,
                })
            out["slots"].append({
                "type": b.get("type"),
                "name": b.get("name"),
                "items": items,
                # 槽位为空 -> 没法用 onekeybuff.use 开罩(服务端会静默失败)
                "empty": not items,
            })
        out["backpack_items"] = self._shield_backpack_items()
        out["specs"] = [dict(s) for s in specs.values()]
        return out

    def _shield_set_slot(self, slot, spec_id):
        """把槽位写成指定道具(onekeybuff.save)。

        客户端的 statusList 格式是 "itemId1;itemId2"(分号分隔, **不带数量**),
        见 assets/lua_static/game/OneKeyBuff/OneKeyBuffSelectView.lua。
        """
        r = self.daemon.client.call("onekeybuff.save",
                                   {"type": int(slot), "statusList": str(spec_id)})
        p = r.get("__params__") or {}
        got = []
        for b in (p.get("backList") or []):
            if isinstance(b, dict) and str(b.get("type")) == str(slot):
                got = [str(d.get("itemId")) for d in (b.get("statusList") or [])
                       if isinstance(d, dict) and d.get("itemId")]
        return {"ok": str(spec_id) in got, "slot": slot, "itemIds": got,
                "errorCode": p.get("errorCode")}

    # ---------------- 保护罩「快到期自动续时」 ----------------
    def _shield_refresh_config(self):
        """归一后的自动续时配置: (开关, 阈值秒, 槽位, 规格 id)。

        * 阈值单位是**分钟**(用户填的是"还剩多少分钟就续"), 内部换成秒。
        * 槽位 0 = 跟随网页「开启保护罩」用的那个槽位(用户改槽位, 这里跟着变)。
        * 规格为空 = 用槽位里已经配好的道具(不改动用户的一键 buff 预设)。
        """
        on = bool(self.settings.get("shieldAutoRefresh"))
        try:
            before = int(self.settings.get("shieldAutoRefreshBefore") or 0)
        except (TypeError, ValueError):
            before = 0
        before = max(0, min(1440, before)) * 60
        try:
            slot = int(self.settings.get("shieldAutoRefreshSlot") or 0)
        except (TypeError, ValueError):
            slot = 0
        slot = max(0, min(3, slot))
        spec = str(self.settings.get("shieldAutoRefreshSpec") or "").strip()
        return on, before, slot, spec

    def _shield_slot_labels(self):
        """每个一键 buff 槽位的**人类可读**说明, 给页面/安卓端选择用。

        用户报"槽位 1 槽位 2 看不懂": 槽位号是游戏里的编队预设编号, 光看数字
        根本不知道里面配了什么道具。这里把每个槽位翻译成:
            "槽位 1 · 战争守护8小时 ×3"   (配了道具, 有库存)
            "槽位 2 · 战争守护24小时(库存0!)" (配了但没货, 开罩会静默失败)
            "槽位 3 · (空)"               (没配, 用它会白续一次)

        ⚠️ 必须用**缓存** `self.shield_state`, 不能调 `_shield_slots()`:
        后者会发 `show.status.item` + `onekeybuff.get` 两条命令, 而本方法被
        `_shield_refresh_state()` 调用, 后者又在 `snapshot()` 里被调用 ——
        snapshot 跑在 HTTP 线程, 此时后台轮询线程正持 op_lock 占着连接,
        HTTP 线程再发命令会**阻塞等 op_lock**, 表现就是 `/api/state` 一直 pending。
        (2026-12-02 线上事故根因)
        """
        out = []
        st = getattr(self, "shield_state", None) or {}
        if st.get("error"):
            return out
        for s in (st.get("slots") or []):
            try:
                idx = int(s.get("type") or 0)
            except (TypeError, ValueError):
                continue
            items = s.get("items") or []
            if not items:
                label = "槽位 %d · (空)" % idx
            else:
                parts = []
                for it in items:
                    nm = it.get("name") or ("道具 " + str(it.get("id")))
                    if it.get("no_stock"):
                        parts.append("%s(库存0!)" % nm)
                    else:
                        parts.append("%s ×%s" % (nm, it.get("num")))
                label = "槽位 %d · %s" % (idx, " / ".join(parts))
            out.append({"slot": idx, "label": label,
                        "empty": not items,
                        "no_stock": any(bool(it.get("no_stock")) for it in items)})
        return out

    def _shield_refresh_state(self):
        """自动续时的可观测状态(给页面/安卓端显示)。"""
        on, before, slot, spec = self._shield_refresh_config()
        now_ms = self._server_now_ms()
        end = int(getattr(self.daemon, "shield_end_ms", 0) or 0)
        left = max(0, end - now_ms) if end else 0
        with self.lock:
            st = dict(getattr(self, "shield_refresh_state", None) or {})
        st.update({
            "enabled": on,
            "before_seconds": before,
            "before_minutes": before // 60,
            "slot": slot,
            "spec": spec,
            "shield_end_ms": end,
            "left_seconds": int(left / 1000),
            "last_at": int(st.get("last_at") or 0),
            "last_note": str(st.get("last_note") or ""),
            "last_result": str(st.get("last_result") or ""),
            # 每个槽位里配了什么道具(人类可读), 给选择下拉用
            "slot_labels": self._shield_slot_labels(),
        })
        return st

    def _query_shield_end(self, cli):
        """问游戏服当前保护罩的到期时间(ms)。返回 `(ok, end_ms)`。

        * `ok=True`  —— 查询成功; `end_ms=0` 表示**确实没有罩**(不是查询失败)。
        * `ok=False` —— 查询失败(连不上/异常), 调用方要自己决定退路。

        ⚠️ 必须区分"没有罩"和"查失败": 两者都用 0 表示的话, 查失败时会被
        当成"罩没了"→ 白续一次(烧道具); 反过来"没有罩"被当成查失败时,
        会拿缓存里的旧值当真 → 该续的不续。
        """
        try:
            r = cli.call("show.status.item")
        except Exception:  # noqa: BLE001
            return False, 0
        p = r.get("__params__") or {}
        for it in (p.get("statusItems") or []):
            if not isinstance(it, dict):
                continue
            if int(it.get("type2") or 0) != 1:
                continue
            e = int(it.get("endTime") or 0)
            # 9223372036854775807 (Long.MAX) = "永久/未过期", 要排除
            if e and e < (1 << 62):
                return True, e
        return True, 0

    def _read_shield_end_ms(self, cli):
        """直接问游戏服当前保护罩的到期时间(ms)。0 = 没有罩 **或** 查失败。

        ⚠️ 不能用 `self.daemon.shield_end_ms`: 那是**缓存**, 读失败/无罩时不会
        清零(见 `Daemon.refresh_shield_state`), 拿它复核会把"没续上"误判成
        "续上了"。所以这里自己发一条 `show.status.item` 拿权威值。
        (需要区分"没有罩"和"查失败"请用 `_query_shield_end`。)
        """
        return self._query_shield_end(cli)[1]

    def _shield_refresh_tick(self, client=None):
        """定时检查保护罩剩余时间 —— 低于阈值就**自动用道具续上**。

        动作与网页「开启保护罩」按钮**完全一样**:
            onekeybuff.use {type: 槽位, coverOld: 1}
        (槽位里没配道具要先 `onekeybuff.save` 写进去, 否则服务端**静默不生效**。)

        三道保险(都是为了不白烧道具):
          1. **全局闸门**: 暂停全部自动化 / 仅提醒模式 ⇒ 不续。
          2. **最小间隔**: 距上次成功续���至少要过"道具时长" —— 否则用户把阈值配得
             比道具时长还大时, 会出现"续完还是低于阈值 → 再续"的烧道具循环。
          3. **失败冷却**: 槽位里没道具(服务端不报错)时, 半小时内不再重试。
        """
        cli = client or self.daemon.client
        if cli is None:
            return
        on, before, slot_cfg, spec = self._shield_refresh_config()
        if not on or before <= 0:
            return
        allowed, reason = self._automation_allowed("shieldAutoRefresh")
        if not allowed:
            self._automation_record("shieldAutoRefresh", "skipped",
                                    "保护罩自动续时未执行", reason)
            return
        now_ms = self._server_now_ms()
        # ── 失败冷却 ─────────────────────────────────────────────
        # ⚠️ 放在**读游戏服之前**: 冷却期内就是"别碰", 连一次只读查询都别发
        #    (否则每轮多一条 show.status.item, 白连)。
        fail_at = int(getattr(self, "_shield_refresh_fail_at", 0) or 0)
        if fail_at and (time.time() - fail_at) < 1800:
            with self.lock:
                self.shield_refresh_state = {
                    "last_at": fail_at,
                    "last_note": "上次续时失败, 30 分钟内不再重试",
                    "last_result": "failed",
                }
            return
        # 当前罩的到期时间 —— **以游戏服直查为准**(`show.status.item`)。
        # ⚠️ 不能只信 `daemon.shield_end_ms` 缓存, 两个原因:
        #    1) 缓存读失败时**不会清零**(见 Daemon.refresh_shield_state);
        #    2) 用户在手机上自己开罩时, 缓存要靠服务端推送才更新, 而推送监听
        #       经常连不上(线上日志里满是 "推送监听失败: 连接被服务端关闭")。
        #    ⇒ 缓存可能停在"旧罩还剩 10 分钟", 而实际用户刚开了 24 小时的新罩
        #      ⇒ 会误判成"快到期"去续时, 白烧一个道具, 还会用短道具把长罩覆盖。
        #    只有查询**失败**(连不上游戏服)时才退回缓存 —— 宁可信息不准也别乱续。
        q_ok, end = self._query_shield_end(cli)
        if not q_ok:
            end = int(getattr(self.daemon, "shield_end_ms", 0) or 0)
        left_ms = (end - now_ms) if end else 0
        # 还没到阈值 ⇒ 不动(这就是"定时检查"的全部意义)
        if left_ms >= before * 1000:
            with self.lock:
                self.shield_refresh_state = {
                    "last_at": int(getattr(self, "_shield_refresh_last_at", 0) or 0),
                    "last_note": ("罩还剩 %.1f 小时, 未到阈值(%.0f 分钟)"
                                  % (max(0, left_ms) / 3600000.0, before // 60)),
                    "last_result": "waiting",
                }
            return
        # ── 槽位 / 道具 ──────────────────────────────────────────
        slot = slot_cfg
        if not slot:
            try:
                slot = int(getattr(self.daemon.args, "shield_slot", 1) or 1)
            except Exception:  # noqa: BLE001
                slot = 1
        slot = max(1, min(3, slot))
        specs = self._shield_specs()
        item_seconds = 0
        if spec:
            sp = specs.get(spec) or {}
            item_seconds = int(sp.get("seconds") or 0)
            sr = self._shield_set_slot(slot, spec)
            if not sr.get("ok"):
                self._shield_refresh_fail("槽位 %d 写道具 %s 失败" % (slot, spec))
                return
        else:
            # 槽位里已配的道具 —— 取它的时长(拿不到就按 0, 不做最小间隔限制)
            try:
                st_slots = self._shield_slots()
            except Exception:  # noqa: BLE001
                st_slots = {}
            for s in (st_slots.get("slots") or []):
                if int(s.get("type") or 0) != slot:
                    continue
                for it in (s.get("items") or []):
                    item_seconds = max(item_seconds, int(it.get("seconds") or 0))
        # ── 最小间隔(防"续完还是低于阈值"的烧道具循环) ─────────────
        last_at = int(getattr(self, "_shield_refresh_last_at", 0) or 0)
        if last_at and item_seconds > 0:
            elapsed = time.time() - last_at
            if elapsed < item_seconds:
                with self.lock:
                    self.shield_refresh_state = {
                        "last_at": last_at,
                        "last_note": ("距上次续时才过 %.0f 分钟(道具时长 %.0f 分钟), "
                                      "暂不重复续" % (elapsed / 60.0, item_seconds / 60.0)),
                        "last_result": "waiting",
                    }
                return
        # ── 续了必须**更长**才划算 ────────────────────────────────
        # 道具时长比当前剩余还短时, 续完反而把罩**缩短**了(白烧一个道具还吃亏)。
        # 这条挡掉"阈值配得比道具时长还大"时的反复续时循环。
        if item_seconds > 0 and left_ms > item_seconds * 1000:
            with self.lock:
                self.shield_refresh_state = {
                    "last_at": last_at,
                    "last_note": ("道具时长(%.0f 分钟)比当前剩余(%.0f 分钟)还短, "
                                  "续了反而更短, 已跳过 —— 把阈值调小或换更长的道具"
                                  % (item_seconds / 60.0, max(0, left_ms) / 60000.0)),
                    "last_result": "waiting",
                }
            return
        # ── 真的开一次 ──────────────────────────────────────────
        old_end = int(end or 0)
        params = {"type": slot, "coverOld": 1}
        try:
            r = cli.call("onekeybuff.use", params)
        except Exception as e:  # noqa: BLE001
            self._shield_refresh_fail("开罩请求异常: %s" % str(e)[:100])
            return
        p = r.get("__params__") or {}
        new_end = int(p.get("shieldEndTime") or 0)
        if not new_end:
            # 服务端可能**静默不生效**(槽位里没有可用道具)⇒ 向游戏服复核一次。
            # ⚠️ 必须问游戏服, 不能信缓存(缓存不会清零, 会把"没续上"当成"续上了")。
            new_end = self._read_shield_end_ms(cli)
        if p.get("errorCode"):
            self._shield_refresh_fail("开罩被拒: %s" % p.get("errorCode"))
            return
        if not new_end or new_end <= old_end:
            # 续时必须让到期时间**变长**; 没变长 = 没续上。
            self._shield_refresh_fail("开罩没生效(槽位 %d 里没有可用的保护罩道具, "
                                      "或者续完并没有更久)"
                                      % slot)
            return
        self.daemon.shield_end_ms = new_end
        with self.lock:
            self._shield_refresh_last_at = int(time.time())
            self.shield_refresh_state = {
                "last_at": int(time.time()),
                "last_note": ("已自动续时: 槽位 %d%s, 到期 %s"
                              % (slot,
                                 ("(%s)" % spec) if spec else "",
                                 time.strftime("%m-%d %H:%M",
                                               time.localtime(new_end / 1000)))),
                "last_result": "success",
            }
        self._automation_record("shieldAutoRefresh", "success",
                                "保护罩已自动续时",
                                "槽位 %d, 到期 %s" % (slot, new_end))
        try:
            self.daemon.emit("shield_auto_refresh", {
                "ok": True, "slot": slot, "spec": spec,
                "shieldEndTime": new_end,
                "note": "保护罩快到期, 已自动用道具续上",
            })
        except Exception:  # noqa: BLE001
            pass

    def _shield_refresh_fail(self, why):
        """自动续时失败: 记失败 + 进冷却(半小时内不重试, 别每轮都白烧一次)。"""
        with self.lock:
            self._shield_refresh_fail_at = int(time.time())
            self.shield_refresh_state = {
                "last_at": int(time.time()),
                "last_note": str(why),
                "last_result": "failed",
            }
        self._automation_record("shieldAutoRefresh", "failed", "保护罩自动续时失败",
                                str(why))
        try:
            self.daemon.emit("shield_auto_refresh", {"ok": False, "note": str(why)})
        except Exception:  # noqa: BLE001
            pass

    def _refresh_bag_snapshot(self, timeout=60.0):
        """拉一次实时背包(login.init), 存进内存快照并落盘。返回 (ok, info)。

        ⚠️⚠️ **必须全程持 op_lock**(2026-11-17 根因): login.init 的响应是
        ~95 万字节的**裸 zlib 大流**, 要 40~50 秒才收完。期间如果 push 监听线程
        (自动开罩常驻连接每 20 秒戳一次 cmd.ping)往**同一条连接**插了一帧,
        就会把这条 zlib 流冲断 —— 解析报 `unknown type 0x40` / `buffer underrun`,
        表现就是"点刷新道具没反应、没拿到真实道具"(服务器实测日志)。
        op_lock 是**所有**碰游戏服操作的总闸(push-watch 也走它), 全程持有即可
        保证这 45 秒内没有别的帧混进来。页面 /api/state 读内存不走 op_lock,
        所以持锁不卡页面。

        服务端丢弃新连接首条业务请求, 所以 retries=1。

        info: {"total": 背包条目数, "shield": N 种保护罩道具, "at": ts}
        """
        t0 = time.time()
        print("[bag] 拉取开始(持 op_lock 前)", flush=True)
        with self.op_lock:
            cli = self.daemon.client
            if cli is None:
                return False, {"error": "还没有连接游戏服"}
            # 缩短单次等待: 旧值 60s × retries=1 重发 = 最长 120s+, 期间
            # op_lock 被占着, 切号后的 sync_in_background 排在后面干等。
            # 实测正常号 login.init 5~20s 就回; 25s 没回的基本是连接被顶掉/
            # 服务端丢弃, 与其耗 120s 不如早失败早退避(见 _bag_auto_at 退避)。
            try:
                r = cli.call("login.init", {}, retries=1,
                             timeout=min(timeout, 25.0))
            except Exception as e:  # noqa: BLE001
                _quiet(e, "拉背包 login.init")
                print("[bag] login.init 失败 %.1fs: %s"
                      % (time.time() - t0, str(e)[:100]), flush=True)
                # ⚠️ 失败也要记时间(2026-11-21 服务器实测): 旧代码失败时
                # `_bag_auto_at` 不更新 -> 下一轮 _bag_should_auto_refresh
                # 仍然 True -> 每轮轮询都再花 100+ 秒拉一次, 永远卡着,
                # 连切号后同步都被拖死。失败后退避 TTL 再试。
                with self.lock:
                    self._bag_auto_at = time.time()
                return False, {"error": "拉背包失败: %s" % str(e)[:120]}
            print("[bag] login.init 成功 %.1fs" % (time.time() - t0), flush=True)
        p = r.get("__params__") or {}
        items = p.get("items")
        if not isinstance(items, list):
            return False, {"error": "login.init 没有返回 items 字段(服务端版本不同?)"}
        now = int(time.time())
        with self.lock:
            self.bag_snapshot = {"at": now, "items": items}
            self._bag_auto_at = time.time()
        # 整背包落盘(按账号): 重启后无需重拉就能显示, 保护罩/加速/药水共享
        if self.account_key:
            try:
                cok_stamina.save_bag(self.account_key, items)
            except Exception:  # noqa: BLE001
                pass
        # 药水实例 uuid/数量顺手落盘(猎人喝药要用)
        try:
            potions = cok_stamina.scan_potions(items)
            if potions and self.account_key:
                cache = cok_stamina.load_items(self.account_key)
                for iid, ent in potions.items():
                    ent = dict(ent)
                    ent["at"] = now
                    cache[iid] = ent
                if cache:
                    cok_stamina.save_items(self.account_key, cache)
        except Exception:  # noqa: BLE001
            pass
        specs = self._shield_specs()
        n_shield = len([it for it in items
                        if isinstance(it, dict)
                        and str(it.get("itemId") or "") in specs
                        and int(it.get("count") or 0) > 0])
        return True, {"total": len(items), "shield": n_shield, "at": now}

    def _bag_view(self, full=True):
        """背包快照视图(给前端背包抽屉): **全量道具列表**。

        数据来自 login.init 快照(内存/落盘), 按账号隔离。每件带:
          itemId / name(中文表, 缺就"道具 <id>") / count / cat(分类)
        分类: shield=保护罩, stamina=体力药水, 其余按数量归 other。
        另外保留 shields/potions 两个子列表, 开罩下拉和喝药逻辑直接复用。

        ⚠️ 体积优化(2026-11-24): `items` 全量列表单账号可达 ~155KB, 是
        `/api/state` 最大的一块。但它**只在背包 Tab 用**, 而 shields/potions
        子集别处(开罩下拉/喝药)也要。所以:
          * `full=False`(给 `/api/state`): **不带 items**, 只留元数据 +
            shields/potions, 省掉每轮那 155KB;
          * `full=True`(给按需 `/api/bag`): 带完整 items。
        """
        snap = self.bag_snapshot or {}
        items = snap.get("items") or []
        at = int(snap.get("at") or 0)
        if not items:
            out = {"at": at, "total": 0, "shields": [], "potions": [],
                   "loaded": False, "refreshing": bool(self._bag_refreshing)}
            if full:
                out["items"] = []
            return out
        specs = self._shield_specs()
        bag_items, shields, potions = [], [], []
        for it in items:
            if not isinstance(it, dict):
                continue
            iid = str(it.get("itemId") or "")
            try:
                cnt = int(it.get("count") or 0)
            except (TypeError, ValueError):
                cnt = 0
            if cnt <= 0:
                continue
            name = self._tr_item(iid)
            if iid in specs:
                sp = specs.get(iid) or {}
                cat = "shield"
                name = sp.get("name") or name or ("道具 " + iid)
                shields.append({
                    "itemId": iid, "count": cnt, "name": name,
                    "duration": sp.get("duration")})
            elif iid in cok_stamina.STAMINA_ITEMS:
                cat = "stamina"
                name = name or ("体力药水 " + iid)
                potions.append({
                    "itemId": iid, "count": cnt, "name": name,
                    "gain": cok_stamina.STAMINA_ITEMS[iid]})
            else:
                cat = "other"
                name = name or ("道具 " + iid)
            bag_items.append({
                "itemId": iid, "name": name, "count": cnt, "cat": cat})
        # 保护罩/药水排前面, 其余按数量降序
        order = {"shield": 0, "stamina": 1, "other": 2}
        bag_items.sort(key=lambda x: (order.get(x["cat"], 9), -x["count"]))
        shields.sort(key=lambda x: x["count"], reverse=True)
        potions.sort(key=lambda x: -x.get("gain", 0))
        out = {"at": at, "total": len(bag_items),
               "shields": shields, "potions": potions, "loaded": True,
               "refreshing": bool(self._bag_refreshing)}
        if full:
            out["items"] = bag_items
        return out

    def _load_bag_from_disk(self):
        """启动/切账号后, 从磁盘加载上次拉到的背包快照到内存。

        没拉过(文件不存在)就保持 None —— 前端据此提示"点刷新拉一次"。
        """
        if self.bag_snapshot is not None or not self.account_key:
            return
        try:
            snap = cok_stamina.load_bag(self.account_key)
        except Exception:  # noqa: BLE001
            snap = None
        if snap:
            # settle 阶段单次赋值, 和 _apply_account_meta 的其它回填一样不持锁
            self.bag_snapshot = snap
            self._bag_auto_at = float(snap.get("at") or 0)

    def _bag_ttl(self):
        """背包自动拉取的 TTL 秒数(默认 4 小时)。

        背包里保护罩/加速道具的数量变化不频繁, 而 login.init 要 40~50 秒,
        所以拉得很省。药水被猎人喝掉那条由猎人 fetch_bag 自己刷新, 不靠这里。
        """
        try:
            return max(300, int(self.settings.get("bagRefreshTTL") or 14400))
        except (TypeError, ValueError):
            return 14400

    def _bag_should_auto_refresh(self):
        """轮询循环里判断: 这一轮要不要顺手拉一次背包。

        条件(全满足才拉):
          * 不在后台拉取中(避免和手动「刷新道具」撞车);
          * 从没拉过(含落盘也没有), 或距上次拉取已超过 TTL。
        """
        with self.lock:
            if self._bag_refreshing:
                return False
            last = float(self._bag_auto_at or 0)
        if last <= 0:
            return True
        return (time.time() - last) >= self._bag_ttl()

    @property
    def _app_cached(self):
        return getattr(self, "_app_online_flag", False)

    def _ensure_client(self):
        """ondemand 模式下, 操作前确保有连接。

        ⚠️ 账号已经被自动打怪/扫描占用时**不许**建第二条连接:
        游戏服只保留最新的一条, 新建的会把猎人那条踢掉
        (2026-11-16 服务器实测: 表现为「连接被服务端关闭(已收 0/3 字节)」。
        这里直接抛 AccountBusy, 让调用方跳过本轮。
        """
        if self.daemon.client is None:
            # 先把"猎人跑完但连接还挂着"的残留清掉(否则会被登记表当成占用)
            self._close_stale_hunter_client()
            self._assert_account_free("本次操作")
            if not self._ensure_account():
                raise RuntimeError(self.account_error)
            self.daemon.connect()
            with self.lock:
                self.connected = True

    def _poll_paused_reason(self):
        """这个号为什么现在不轮询(空 = 正常在轮询)。

        ⚠️⚠️ **2026-11-22 线上根因**: 有一个号的「后台轮询」开关是关的
        (`autoPoll=false`), 引擎的循环就**永远不连游戏服** —— 页面上只剩
        一句「读取失败」, 看上去像坏了; 实际只是开关关了(还是被别的号串写关的)。
        ⇒ 把"为什么不动"算出来, 让页面/诊断都能说清楚。
        """
        with self.lock:
            disconnected = bool(self.disconnected)
        if disconnected:
            return "已手动断开(点「重连」恢复在线)"
        if bool(self.settings.get("offlineHold")):
            return "已按住离线(点「重连」恢复在线)"
        if not self.settings.get("autoPoll", True):
            return "后台轮询已关闭(在「设置」里打开「后台轮询」即可恢复)"
        if getattr(self, "_suspend_poll", False):
            return "全图扫描占用账号, 已让出连接"
        until = float(getattr(self, "_kick_backoff_until", 0) or 0)
        if until > time.time():
            return ("被服务端踢下线, 退避中(还有 %d 分钟)"
                    % max(1, int((until - time.time()) // 60)))
        return ""

    def _hunt_view(self):
        """给前端看的体力快照(**纯内存**, 不碰网络, 不占号)。

        ⚠️ `self.hunt` 是"上一轮轮询"的快照, 刚起来/刚切号时是**空 dict**。
        空 dict 传到前端 -> `h.error` / `h.connected` 都是 undefined ->
        前端既不显示"读取失败"也不显示"未连接", 只能显示**假的 "0 / 100"**
        (看着像"体力为 0", 其实是"根本没数据")。

        ⇒ 这里在没有数据时补一个**结构化**的"未连接", 让前端说人话;
        账号被用户按住离线时, 直接说清楚"已断开(手动), 点「重连」"。
        """
        with self.lock:
            hunt = dict(self.hunt or {})
        if hunt:
            return hunt
        out = {"connected": False, "stamina": None, "stamina_max": None}
        if self.offline_held():
            out["note"] = "该账号已断开(手动), 点「重连」恢复在线"
        else:
            out["note"] = "未连接游戏服"
        return out


    def _hunt_state(self):
        """打野怪状态: 体力 / 野怪等级 / 自动打怪设置(只读)。"""
        # AutoHunter 独占这条 socket 时，不能从 HTTP 线程再发 read_data/status：
        # CokClient 不是多路复用协议，并发 call 会读走彼此的响应。此时页面需要的
        # 体力和进度都已由猎人每轮维护在 state 里，合并到最后一次完整快照即可。
        if self.daemon.client is None and self._hunter_active():
            with self.lock:
                state = self._hunter_state()
                cached = dict(self.hunt or {})
            # 猎人刚起来、还没读到第一帧体力时, 显示上一次已知的体力(通常 0/100
            # 是"没数据"的默认值), 不要让页面把"启动中"误判成"读取失败"
            if state.get("starting") and cached.get("stamina") is None:
                cached["stamina"] = 0
                cached["stamina_max"] = cached.get("stamina_max") or 100
                cached["starting"] = True
            for key in ("stamina", "stamina_max", "last_stamina_time", "status"):
                if state.get(key) is not None:
                    cached[key] = state[key]
            # ⚠️⚠️ **必须清掉上一轮遗留的 error**(2026-11-21 线上根因):
            # `self.hunt` 是上一轮轮询的快照, 那一轮如果因为"没有连接"失败过,
            # 里面就会留下 {"error": "'NoneType' object has no attribute 'call'"}。
            # 上面把猎人的体力覆盖进来了, 但 error 还在 ⇒
            # 前端 `h.error && !au.running` 判定成立 ⇒ 页面显示**"读取失败"**,
            # 而实际上体力是好的 —— 这正是用户看到的「不展示体力, 提示读取失败」。
            # ⇒ 拿到有效体力就说明这次读到了, 旧的 error 过期了。
            if cached.get("stamina") is not None and cached.get("error"):
                cached.pop("error", None)
            return cached
        if self.daemon.client is None:
            # ⚠️ 没有连接时**不要**去调 `cok_hunt.snapshot(None)` ——
            # 那会抛 AttributeError('NoneType' object has no attribute 'call'),
            # 被 catch 成 {"error": ...} ⇒ 前端显示"读取失败"。
            # 这里明确告诉前端"还没连上", 让它显示"未连接"而不是"读取失败"。
            with self.lock:
                cached = dict(self.hunt or {})
            cached.pop("error", None)
            cached["connected"] = False
            cached.setdefault("note", "未连接游戏服")
            cached.setdefault("stamina", None)
            cached.setdefault("stamina_max", None)
            return cached
        try:
            return cok_hunt.snapshot(self.daemon.client)
        except Exception as e:  # noqa: BLE001
            # ⚠️⚠️ 2026-11-22 终验补漏(线上 44056610002223 两轮稳定复现):
            # snapshot 在**轮询中途** socket 被关掉时会抛
            # `OSError: [Errno 9] Bad file descriptor`。这条路径以前只返回裸
            # {"error": ...} ⇒ 丢掉上一轮已知体力、也没有结构化字段 ⇒
            # 前端 `h.error && !running` 命中 ⇒ 页面显示「读取失败」,
            # 一直挂到下一轮成功轮询才被覆盖。但这**不是"读失败"**, 是连接
            # 瞬断(下一轮会自动重连), 和 RC-4/RC-10 的「没连上」是同一类
            # "别甩裸错误给用户"的坑, 之前只补了 client is None 这一半。
            # ⇒ socket 没了就按"重连中"兜底: 保留上一轮已知体力, 不留裸 error。
            try:
                gone = cok_hunt._is_socket_gone_error(e)
            except Exception:  # noqa: BLE001
                gone = False
            if gone:
                with self.lock:
                    cached = dict(self.hunt or {})
                cached.pop("error", None)
                if cached.get("stamina") is None:
                    cached["connected"] = False
                    cached.setdefault("note", "连接已断开, 正在重连…")
                    cached.setdefault("stamina_max", None)
                return cached
            return {"error": str(e)[:160]}

    # ---------------- 自动打怪(常驻连接) ----------------
    def _hunter_host_port(self):
        """猎人连接的 (host, port) —— **必须以账号库为准**, 不能只看 args。

        为什么: 不同区服的 SmartFox 端口不同(COK2218=32181 / COK2223=32231)。
        `args.game_host/game_port` 是**启动时**的全局参数(默认 42.192.152.154:32231),
        账号入库后并不会回写 args —— 于是 COK2218 的号会连到 32231 这个**错误节点**,
        服务端表现为登录后立刻断开。`Daemon.connect` 早就这么做了, 猎人这条路径
        之前漏了。
        """
        gh = gp = None
        acc = getattr(self.args, "account", None)
        if isinstance(acc, dict):
            gh = acc.get("host") or None
            gp = acc.get("port") or None
        if not (gh and gp):
            # 账号库里查一次(平台模式/多账号模式下 args.account 可能还没 settle)
            key = self.account_key or None
            if not key:
                try:
                    key = accounts.account_key(acc) if acc else None
                except Exception:  # noqa: BLE001
                    key = None
            reg = accounts.get_account(key) if key else None
            if reg:
                gh = gh or reg.get("host") or None
                gp = gp or reg.get("port") or None
        gh = gh or getattr(self.args, "game_host", None) or cok_client.DEFAULT_HOST
        try:
            gp = int(gp or getattr(self.args, "game_port", None)
                     or cok_client.DEFAULT_PORT)
        except (TypeError, ValueError):
            gp = cok_client.DEFAULT_PORT
        return gh, gp

    def _hunter_open_client(self):
        """建一条**新的**猎人专用连接(TCP + bin 握手 + 登录)。

        单独抽出来是为了重连时能原样重建 —— 建连顺序和 `login()` 里的
        序列号要求绑在一起, 不能随便少一步。

        ⚠️ `force=True`: 猎人是这个账号的** rightful owner** —— 它会先把
        网页自己那条连接彻底放掉(_drop_daemon_client), 再建自己的。
        不加 force 的话, 进程内互斥(cok_client)会以为"还有别人占着这个
        账号"而拒绝建连 —— 那是给**网页自己**的连接用的规矩。
        """
        from cok_client import CokClient
        gh, gp = self._hunter_host_port()
        cl = CokClient(gh, gp, 30.0, self.args.account)   # args.account 已是 dict
        # 标记这条连接是谁建的: 同账号多引擎/多运行时的问题要能一眼看出占用者
        cl.owner_tag = "hunter:%s" % (self.account_key or "-")
        cl.connect(force=True)
        cl.bin_handshake()
        cl.login()
        # ⚠️⚠️ **服务端会丢弃新连接的首条业务请求**(2026-11-21 线上实测):
        #    猎人连接建好后第一条命令(world.user.march)必然无响应,
        #    要白等满 30 秒超时才重发成功 ⇒ 「点开始打怪」多等半分钟,
        #    页面看着像"卡住"。
        # ⇒ 先发一条**便宜的探测命令**把这一次"被丢弃"消耗掉(最多等 3 秒),
        #    后面所有命令就都是正常速度。
        #    探测命令的 `_cok_` 序号会被占用 ⇒ 它的(迟到的)响应不会被
        #    后面真正那条命令认领(序号不同)⇒ 不会串帧。
        try:
            cl.call("cmd.ping", {}, retries=0, timeout=3.0)
        except Exception:  # noqa: BLE001
            pass
        # 被动学习"服务端下发的道具实例 uuid"(玩家背包没有只读接口,
        # 只能从领奖/掉落/获得道具的响应里学到 uuid)。
        self._attach_item_learner(cl)
        return cl

    def _attach_item_learner(self, cl):
        """给一条连接挂上"道具实例 uuid 学习器"。"""
        uid = self.account_key or None
        if not uid or cl is None:
            return
        def _hook(cmd, decoded):
            try:
                params = decoded.get("__params__") if isinstance(decoded, dict) else None
                if not isinstance(params, dict):
                    return
                found = cok_stamina.merge_learned(uid, params)
                if found:
                    self.daemon.emit("stamina_items", cok_stamina.status(uid))
            except Exception:  # noqa: BLE001
                pass
        try:
            cl.on_response = _hook
        except Exception:  # noqa: BLE001
            pass

    def _drop_daemon_client(self):
        """彻底放弃网页自己的那条常驻连接(socket 真关掉 + 指针清空)。

        重连猎人时必须先走这一步: 只 `close()` 不清指针, 或者反过来只清指针
        不 close, 都会留下**半死连接** —— socket 还在, 服务端那边的会话也还在,
        于是新连接一登录就把旧会话顶掉, 旧会话的关闭又反过来影响新连接。
        实测(2026-11-14): 服务进程对一个游戏服同时挂着 CLOSE-WAIT + ESTAB
        两条 socket, 日志里多条 `seq=1` 的连接交错出现, 猎人重连 2 次用尽后停止。
        """
        cli = self.daemon.client
        self.daemon.client = None
        if cli is not None:
            try:
                cli.close()
            except Exception:  # noqa: BLE001
                pass
        with self.lock:
            self.connected = False

    def _hunter_reconnect(self, old_client):
        """猎人连接被服务端踢掉之后重建连接。

        绝大多数情况是**同账号双连接**: 游戏 App 还在线, 游戏服只留一条,
        服务端会把后进来的那条直接关掉(表现为"连接被服务端关闭(已收 0/3 字节)")。
        所以这里先把**本进程内所有同账号连接**都放掉, 再重连。

        ⚠️ 这里最容易漏的是 `daemon.client`(网页轮询/推送监听那条常驻连接)。
        只关 `old_client` 的话, daemon 那条还在, 重连出来的猎人连接一登录
        就会和它互踢 —— 正是 2026-11-14 排查到的"猎人重连必失败"根因。
        返回新的 client(失败抛异常, 由调用方按失败处理)。
        """
        # 1) 先放掉旧猎人连接
        if old_client is not None:
            try:
                old_client.close()
            except Exception:  # noqa: BLE001
                pass
        with self.lock:
            if self.hunter_client is old_client:
                self.hunter_client = None
        # 2) 再放掉网页自己那条(否则同账号两条连接, 服务端必互踢)
        self._drop_daemon_client()
        # 3) 再让一次路(停游戏 App), 等一下, 再重新连
        try:
            self.stop_app()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.5)
        cl = self._hunter_open_client()
        with self.lock:
            self.hunter_client = cl
        return cl

    def _auto_squad_spec(self, num, squads, mix=1, client=None):
        """按**当前库存**自动搭配编成: 每队可含**多个兵种**(混编),
        同一种兵可以拆多队、也可以一支队回来后连续出征。

        返回 plan: {"spec": [{"troops": [{army_id, num}]}], "num": 实际每队人数,
                    "squads": 实际队数, "total": 总兵力, "short": 是否被摊薄,
                    "note": 说明}

        * 兵种池 = 所有**有空闲兵**的兵种(含活动限定兵种 8 位 id)。
        * `mix` = 每队最多用几种兵:
          - 1 = 每队一种兵(旧行为);
          - 2+ = **一次出征带多个兵种**(混编)。服务端接受**同类**混编
            (标准+标准 ✅ / 活动+活动 ✅, 实测 2026-11-09),
            但**跨类混编会被拒**(活动 57580718 + 普通 107012 -> E000000),
            所以混编只在同类里做(见 `cok_hunt._army_class`)。
        * 数量 = `min(每队兵数, 该兵可用量)`; 库存不够分满 N 队时**按库存摊薄**
          每队人数(见 `cok_hunt.plan_squads`), 让"设 5 队"真的开得出 5 队。
        * 同一兵种库存多时可以**拆成多队**(协议实测同兵种多支部队可同时在外,
          且 2026-11-09 用行军 uuid 精确确认了可同时在外)。
        * 按战力从高到低挑(先派强的)。
        """
        # ⚠️⚠️ **2026-11-21 修: 读库存失败不能一律当成"没有空闲兵"**。
        # 以前这里 `except: army = []` 把所有异常都吞了, 于是
        # "还没连上游戏服"(client 是 None)和"兵确实都在治疗中"返回**同一个**
        # 结果, 报错永远是"没有有空闲兵的兵种(全在治疗中?), 或库存不足" ——
        # 指向一个根本不存在的方向。`why` 字段保留真实原因给调用方。
        why = ""
        cli = client if client is not None else self.daemon.client
        if cli is None:
            why = ("还没连上游戏服, 读不到兵种库存"
                   "(点「重连」恢复在线, 或等一轮轮询连上后再开打怪)")
            army = []
        else:
            try:
                # ⚠️ 2026-11-22: 短 timeout(12 秒)+ 自动重发一次 ——
                #    服务端会丢弃新连接的首条业务请求(线上实测), 重发就好;
                #    但别用默认的 30 秒干等(这条命令正常 0.1 秒就回)。
                army = cok_hunt.read_march(cli, timeout=12.0)["army"]
            except Exception as e:  # noqa: BLE001
                why = "读兵种库存失败: %s" % str(e)[:120]
                # ⚠️⚠️ **2026-11-22 (RC-19 收尾)**: 读库存**过程中**用户点了
                #    「停止打怪」⇒ 连接被关 ⇒ 读库存抛 EBADF。
                #    这**不是故障**, 是用户主动取消 ⇒ 必须走「取消」路径,
                #    不能把 `[Errno 9] Bad file descriptor` 甩到页面上。
                #    线上实录: 2026-11-22 09:58:50
                #      「[hunt] 启动流程结束 ok=False res={'ok': False,
                #        'error': '读兵种库存失败: 连接已被关闭([Errno 9]
                #        Bad file descriptor) —— 多半是同时点了「停止打怪」…'}」
                #    ⇒ 先看取消标志: 有 ⇒ 直接报「已取消」。
                try:
                    with self.lock:
                        cancelled = self._hunter_cancel_note
                except Exception:  # noqa: BLE001
                    cancelled = ""
                if cancelled:
                    return {"spec": [], "num": 0, "squads": 0, "total": 0,
                            "short": False, "note": cancelled,
                            "why": cancelled, "cancelled": True}
                # ⚠️ 2026-11-22: 连接被人关掉时, 原始异常是
                #    `[Errno 9] Bad file descriptor` —— 一看就不知道是啥。
                #    说清楚是"连接被关闭(多半是同时点了停止打怪/断开)"。
                try:
                    gone = cok_hunt._is_socket_gone_error(e)
                except Exception:  # noqa: BLE001
                    gone = False
                if gone:
                    why = ("读兵种库存失败: 连接已被关闭(%s) —— "
                           "多半是同时点了「停止打怪」或「断开连接」" % str(e)[:60])
                army = []
        plan = cok_hunt.plan_squads(army, num, squads, mix)
        plan["spec"] = [{"troops": [{"army_id": str(t["army_id"]),
                                     "num": int(t["num"])}
                                    for t in (s.get("troops") or [])]}
                        for s in plan["slots"]]
        if why:
            plan["why"] = why
        return plan

    # ---------------- 体力阈值自动启停 ----------------
    def _hunt_auto_threshold(self):
        """归一后的体力阈值: 返回 (总开关, 开启阈值, 停止阈值)。

        * 总开关没开 ⇒ (False, 0, 0), 整个功能不参与任何判断。
        * 开启阈值 = 0 ⇒ 不自动开(只保留"自动停")。
        * 停止阈值 = 0 ⇒ 不自动停(只保留"自动开")。
        * **停止阈值必须小于开启阈值**: 否则体力刚够开启阈值就被判"低于停止
          阈值"⇒ 开了立刻停 ⇒ 下一轮又开 ⇒ 死循环(每轮都要建连, 白烧流量)。
          这里直接把停止阈值压到 开启阈值-1, 保证不会自激。
        """
        if not bool(self.settings.get("huntStaminaAuto")):
            return False, 0, 0
        try:
            start = max(0, int(self.settings.get("huntStaminaAutoStart") or 0))
        except (TypeError, ValueError):
            start = 0
        try:
            stop = max(0, int(self.settings.get("huntStaminaAutoStop") or 0))
        except (TypeError, ValueError):
            stop = 0
        if start > 0 and stop > 0 and stop >= start:
            stop = max(0, start - 1)
        return True, start, stop

    def _hunt_auto_stop_threshold(self, min_stamina=None):
        """当前生效的「体力自动停止阈值」。0 = 不自动停止。

        给 `AutoHunter` 当实时回调用(用户中途改阈值, 下一轮就生效)。
        阈值不会低于安全下限(`huntMinStamina` / 单次出征消耗 9 点)——
        低于那条线的阈值永远够不到, 只会让猎人无限期"等体力恢复"。
        """
        enabled, _start, stop = self._hunt_auto_threshold()
        if not enabled or stop <= 0:
            return 0
        if min_stamina is None:
            try:
                min_stamina = int(self.settings.get("huntMinStamina") or 0)
            except (TypeError, ValueError):
                min_stamina = 0
        try:
            floor = max(int(min_stamina or 0), int(cok_hunt.STAMINA_COST))
        except (TypeError, ValueError):
            floor = int(cok_hunt.STAMINA_COST)
        return max(stop, floor)

    def _auto_hunt_body(self):
        """自动开启打怪时用的参数 —— **复用已保存的默认打怪方案**。

        网页「开始打怪」按钮发的是 {level,num,squads,maxKills,mix,autoStamina},
        自动开启必须发同一组参数, 否则"自动"和"手动"会跑出两套配置。
        对应网页端的 inpLvLow / inpPerType / inpSquads / inpHuntMax /
        inpHuntMix / chkHuntAutoStamina(=settings 里的同名键)。
        """
        s = self.settings or {}

        def _i(key, dflt, lo=0, hi=10 ** 9):
            try:
                v = int(s.get(key))
            except (TypeError, ValueError):
                v = dflt
            return max(lo, min(hi, v if v is not None else dflt))

        return {
            "level": _i("lvLow", 1, 1, 30),
            "num": _i("perType", 50, 1),
            "squads": _i("squads", 4, 1, 8),
            "maxKills": _i("huntMax", 0, 0),
            "mix": _i("huntMix", 1, 1, 4),
            "autoStamina": bool(s.get("huntAutoStamina")),
        }

    def _maybe_auto_start_hunt(self):
        """体力达标 ⇒ 自动开启打怪。

        调度层调用(轮询成功之后), **不持任何锁** —— 必须在 `_poll_once()`
        返回之后调用: 那时 op_lock / 账号锁都已经释放, 否则自动开启的后台线程
        会卡在闸门上(20 秒超时 ⇒ "点了没反应"的老毛病)。

        为什么只能在这一层判"要不要开":
          * 猎人运行期**独占账号连接**, 引擎的轮询整轮跳过 ⇒ 引擎读不到体力;
          * 所以"体力够不够开"只能在**没有猎人**的时候判 —— 正好就是这一层。
          * 而"体力够不够停"只有猎人自己知道 ⇒ 那一半放在 `AutoHunter` 里。

        返回 True = 这次真的发起了自动开启。
        """
        enabled, start, _stop = self._hunt_auto_threshold()
        if not enabled or start <= 0:
            return False
        # ⚠️ 自动开启打怪是**写操作**(真消耗士兵和体力) ⇒ 必须受全局闸门约束:
        #   "暂停全部自动化" / "仅提醒模式"下不许自己开打怪。
        #   (以前所有自动规则都走 `_automation_allowed`, 这里同样不能漏。)
        if self.settings.get("automationPaused"):
            return False
        if self.settings.get("automationMode") == "notify":
            return False
        try:
            if self._hunter_active():
                return False
        except Exception:  # noqa: BLE001
            return False
        with self.lock:
            if getattr(self, "_hunter_starting", False):
                return False
            # ★ 用户手动点过「停止打怪」⇒ 不许自动逻辑把它抢回来
            #   (手动停止是显式意图; 自动循环只在"没人管"的时候自己接上)
            if getattr(self, "_hunt_manual_stop", False):
                return False
            stamina = (self.hunt or {}).get("stamina")
        if stamina is None:
            return False
        try:
            stamina = int(stamina)
        except (TypeError, ValueError):
            return False
        if stamina < start:
            return False
        body = self._auto_hunt_body()
        print("[hunt] 体力 %d >= 自动开启阈值 %d, 自动开启打怪(%s)"
              % (stamina, start, body), flush=True)
        try:
            self._hunter_start(body)
        except Exception as e:  # noqa: BLE001
            _quiet(e, "自动开启打怪")
            return False
        return True

    def _hunter_start(self, body):
        """开启自动打怪(网页/安卓入口): 后台线程做，立刻返回"已受理"。

        ⚠️ **不能在 HTTP 请求线程里跑完整的启动流程**(2026-11-19):
        启动要建连 + 停 App + 抢账号锁 + 按库存编组, 以前整段跑在请求线程里 ——
        前端按钮转到 HTTP 超时, 页面看到的就是"一直启动中", 而实际上后台还在
        慢慢启动(甚至早就失败了, 但页面永远转圈)。
        现在: 启动态(`_hunter_starting`)先亮起来 → 立即返回 → 真正的启动在
        daemon 线程里做; 页面靠 `hunter_starting` 显示"启动中/哪一步"。

        ⚠️⚠️ 必须在**两道闸(op_lock + 账号锁)之前**就把启动态亮起来
        (2026-11-20 线上「点开始打怪没反应」):
        以前 `_hunter_start` 挂在 `action()` 里, 而 `action()` 要先过
        `with self.op_lock:` —— 后台一轮同步(login.init 40~60 秒 + 十几条
        watcher)会把它整段挡在后面; 拿到 op_lock 之后还要抢账号锁
        (`account_lock_retry(timeout=12)`, 而轮询线程自己也持有它)。
        实测: 点打怪后 **70 秒没有任何响应**, `hunter_starting` 一直是 False,
        页面看着就是"点了没反应/一直启动中"。
        ⇒ 现在先把启动态置起来 + 起后台线程, **立刻返回**; 排队过闸的事交给
        后台线程(它自己可以等)。
        """
        with self.lock:
            already = getattr(self, "_hunter_starting", False)
        if already:
            with self.lock:
                stage = getattr(self, "_hunter_stage", "") or "准备中"
            return {"ok": True, "starting": True, "stage": stage,
                    "note": "打怪正在启动中(%s)，请稍候" % stage}
        # ★ 用户手动「开始打怪」⇒ 解除"手动停止"的抑制:
        #   之前用户点过停止时, 自动逻辑不会把它抢回来; 现在用户自己又开了,
        #   说明他要重新进入自动循环 ⇒ 抑制解除。
        with self.lock:
            self._hunt_manual_stop = False
        self._set_hunter_starting(True)
        with self.lock:
            self._hunter_starting_at = time.time()
            self._hunter_bg_started = True      # 后台线程真的起来了
        self._set_hunter_stage("准备中")
        threading.Thread(target=self._hunter_start_bg, args=(dict(body or {}),),
                         name="cok-hunter-start", daemon=True).start()
        return {"ok": True, "starting": True, "stage": "准备中",
                "note": "已开始启动打怪，启动完成后会自动开始"}

    def _hunter_start_impl_gate(self):
        """启动打怪前的两道闸(op_lock → 账号锁), **带超时、不无限等**。

        这是 `_hunter_start` 原来在 `action()` 里排队过的那两道闸, 现在挪到
        后台线程里, 并改成有界等待:

          * `op_lock`: 后台一轮同步(login.init 40~60 秒 + 十几条 watcher)会占着它。
            无超时地等 = 用户点完打怪 70 秒没反应(线上实测)。
          * 账号锁: 轮询线程自己也持有它, 无超时 = 等到它整轮结束。

        返回 (ok, note):
          ok=False 时调用方直接把原因写到启动态/日志里 —— **不能静默失败**,
          否则用户看到的就是"点了没反应"。
          ok=True 时账号锁**已经被本线程持有**, 要在整个打怪生命周期里一直
          握着(由 `_release_hunter_lock()` 归还)。
        """
        # 1) op_lock: 最多等 20 秒
        if not self.op_lock.acquire(timeout=20.0):
            return False, ("后台正在同步游戏数据, 20 秒内没能开始启动打怪。"
                           "等它同步完再点一次「开始打怪」即可(账号数据正常)")
        # 2) 账号锁: 最多等 20 秒。
        #    ⚠️ 用 `account_lock` + 手写超时(不能 `account_lock_retry`):
        #    它是 `@contextlib.contextmanager`, 调用 `account_lock_retry(...)` 只拿到
        #    一个 **generator 上下文对象** —— 真正的取锁发生在第一次 `__enter__`,
        #    超时/异常在那里才抛。老写法 `try: ctx = account_lock_retry(...)` 根本
        #    没取锁(except 分支永远是死代码), 随后 `ctx.__enter__()` 又把
        #    AccountBusy 抛在 try 之外 ⇒ 后台线程静默死掉, 页面只剩"启动中"闪一下。
        #    (2026-11-20 线上实测: 打怪就是这样"点了没反应"的。)
        lk = self._lock_key()
        ctx = cok_client.account_lock(timeout=20.0, purpose="auto-hunt", key=lk)
        try:
            ctx.__enter__()
        except cok_client.AccountBusy as e:
            self.op_lock.release()
            holder = cok_client.account_holder(lk)
            if "auto-hunt" in holder or "hunter" in holder:
                return False, ("自动打怪正在运行(账号被占用), 请先点「停止打怪」"
                               "再重新开始")
            return False, ("账号正被别的任务占用(%s), 等它结束后再开打怪"
                           % (holder or str(e)[:80]))
        except Exception:  # noqa: BLE001
            self.op_lock.release()
            raise
        # 拿到了: 放掉 op_lock(后续启动流程靠账号锁, 不需要它)
        self.op_lock.release()
        # 把 ctx 挂到引擎上, 供 _hunter_start_impl 取走并存进 self._hunter_lock
        self._gate_lock_ctx = ctx
        # ⚠️⚠️ **当场就登记到 `self._hunter_lock`**(2026-11-21 线上根因):
        # 拿锁的是这个 gate, 所以登记也必须在这里 —— 后面从 gate 到
        # "猎人线程真的起来"之间有 5 条提前 return(体力不足 / 没有空闲兵 /
        # 账号解析失败 / 游戏 App 还在线 …), 任何一条命中都会
        # "拿了锁却既没登记也没归还" ⇒ 账号被永久锁死。
        # 登记之后, `_hunter_start_impl` 的 finally 就能统一归还。
        self._hunter_lock = ctx
        return True, lk

    def _hunter_start_bg(self, body):
        """真正的打怪启动(后台线程)。任何异常都要把启动态收掉。

        返回 {"ok": False, ...} 的提前退出(体力不够/没有空闲兵/拿不到锁等)
        也必须收掉"启动中", 否则页面会一直转圈 —— 这正是用户看到的
        「点了开始打怪, 一直显示启动中」。
        """
        res = None
        try:
            res = self._hunter_start_impl(body)
        except Exception as e:  # noqa: BLE001
            import traceback
            _quiet(e, "启动自动打怪")
            try:
                print("[hunt] 启动打怪异常: %r\n%s"
                      % (e, traceback.format_exc()), flush=True)
            except Exception:  # noqa: BLE001
                pass
            self._set_hunter_stage("启动失败: %s" % str(e)[:120])
            self._set_hunter_starting(False)
            with self.lock:
                self.last_error = "启动打怪失败: %s" % str(e)[:160]
            return
        ok = bool(isinstance(res, dict) and res.get("ok"))
        try:
            print("[hunt] 启动流程结束 ok=%s res=%s" % (ok, res), flush=True)
        except Exception:  # noqa: BLE001
            pass
        # 把失败原因留下来: 页面除了"启动中"消失, 还要看到**为什么没起来**
        if not ok:
            why = ""
            if isinstance(res, dict):
                why = str(res.get("error") or res.get("note") or "").strip()
            self._set_hunter_stage("")
            # ⚠️⚠️ **2026-11-22 (RC-25)**: **用户主动取消**不是失败。
            #    旧代码把 "打怪已被停止(启动还没完成)" 也写成
            #    「启动打怪失败: ...」⇒ 用户自己点的停止, 页面却挂一条红色
            #    报错, 而且**永久不消失**(直到下次成功启动才被清掉) ⇒
            #    线上终验 `switch/切后体力可读` 直接判 FAIL。
            #    ⇒ 取消: 不写 last_error, 清掉 hunt 上残留的 error,
            #      只留一句中性的"已停止"。
            if isinstance(res, dict) and res.get("cancelled"):
                with self.lock:
                    # ⚠️ `last_error` 的初值是 **None**(不是 "") ⇒ 必须 str() 兜住,
                    #    否则 `None.startswith` 直接 AttributeError(线上实测:
                    #    2026-11-22 09:35:40 / 09:42:34 各一次 Traceback)。
                    if str(self.last_error or "").startswith("启动打怪失败"):
                        self.last_error = ""
                    h = dict(getattr(self, "hunt", None) or {})
                    if h.get("error"):
                        h.pop("error", None)
                        self.hunt = h
                    if not getattr(self, "hunter", None):
                        self.hunter = {"running": False, "note": "已停止"}
                self._set_hunter_starting(False)
                return
            with self.lock:
                self.last_error = ("启动打怪失败: " + why) if why else "启动打怪失败"
                # 顺便把这条原因挂到 hunt 上, 页面原地就能看见
                h = dict(getattr(self, "hunt", None) or {})
                h["error"] = self.last_error
                self.hunt = h
                # hunter 上没有 running 时, 启动态一收页面就只剩"未开启",
                # 用户根本看不到失败原因 —— 直接写进 hunter, 页面原地显示。
                if not getattr(self, "hunter", None):
                    self.hunter = {"running": False,
                                   "note": "启动失败",
                                   "error": self.last_error}
            self._set_hunter_starting(False)
            return
        self._set_hunter_stage("")
        self._set_hunter_starting(False)

    def _hunter_start_impl(self, body):
        """开打怪(外层): **保证账号锁一定会归还**。

        ⚠️⚠️ 2026-11-21 线上根因修复: 原来 `_hunter_start_impl_gate()` 先拿到
        跨进程账号锁, 再往下走到 `self._hunter_lock = gate_lock` 才登记到引擎
        名下 —— 中间夹着 **5 条提前 return**(体力不足 / 没有空闲兵 / 账号解析
        失败 / 游戏 App 还在线 …)。任何一条命中, 结果就是
        **"锁拿到了, 既没登记也没归还"** ⇒ 账号被永久标记成
        `auto-hunt 占用` ⇒

            * 网页轮询每轮都被跳过(`账号正被占用(同账号只允许一个连接)`)
              ⇒ 该号 `last_ok_poll` 永远是 0
            * 体力读不到(页面显示"读取失败")
            * 保护罩剩余时间/槽位全空
            * 拉背包被拒("账号正被任务占用(auto-hunt)")
            * 点"开始打怪"报"自动打怪正在运行(账号被占用)" —— 其实根本没人在跑

        而"开始打怪"失败最常见的触发条件恰恰就是**体力不足**(第 1 条 return),
        于是用户越点越坏, 账号再也回不来。

        ⇒ 现在: 锁在拿到手的**当场**就登记到引擎名下(见内层函数), 外层用
        finally 保证"猎人没真正跑起来"时一定归还。
        """
        try:
            return self._hunter_start_impl_inner(body)
        finally:
            with self.lock:
                started = bool(getattr(self, "_hunter_thread_started", False))
                # ⚠️ 2026-11-22: 启动窗口关掉 —— 之后别人才可以动猎人连接
                self._hunter_starting_active = False
            if not started:
                self._release_hunter_lock()

    def _hunter_start_impl_inner(self, body):
        """开启自动打怪循环(真正的实现, 由 _hunter_start_bg 调用)。"""
        # ⚠️ 2026-11-22: 标记"启动流程进行中" —— 这条窗口内**别人不许关猎人连接**
        #    (轮询线程的 _close_stale_hunter_client / 断开连接的 _close_leftover_clients
        #    都会检查这个标志)。线上实录: 2026-11-21 20:36:14、
        #    2026-11-22 08:26:33 两次「读兵种库存失败: [Errno 9] Bad file descriptor」。
        with self.lock:
            self._hunter_starting_active = True
            self._hunter_cancel_note = ""
            # ⚠️⚠️ **2026-11-22 (RC-19 收尾·第二轮)**: 清掉**上一轮失败留下的
            #    dict 形态**(`{"running": False, "note": "启动失败", ...}`)。
            #    它是「上一轮」的残留, 会让"启动中"被误判成「本来就没在跑」
            #    (见 `_hunter_stop`) ⇒ 用户点停止时启动照跑 ⇒ 连接被别的
            #    连接抢走 ⇒ 读库存时 socket 已死 ⇒ sendall/EBADF。
            if isinstance(getattr(self, "hunter", None), dict):
                self.hunter = None
        # ⚠️ 先过两道闸(op_lock → 账号锁), **带超时**:
        # 这两道闸以前在 `action()` 里(HTTP 请求线程)排, 后台一轮同步
        # (login.init 40~60s + 十几条 watcher)会把打怪请求挡上 70 秒,
        # 页面看着就是"点开始打怪没反应"(2026-11-20 线上实测)。
        # 现在启动态已经先亮起来了, 这里慢慢等也不影响页面反馈。
        self._set_hunter_stage("排队等后台同步结束")
        gate_lock = None
        gate_ok, gate_note = self._hunter_start_impl_gate()
        if not gate_ok:
            self._set_hunter_starting(False)
            return {"ok": False, "error": gate_note}
        # gate 成功后已经 __enter__ 了账号锁: 这里拿到的是那个 ctx 对象,
        # 交给 _release_hunter_lock() 在打怪结束时归还。
        try:
            gate_lock = self._gate_lock_ctx
            self._gate_lock_ctx = None
        except AttributeError:  # noqa: BLE001
            gate_lock = None
        # "猎人线程有没有真的起来" —— 外层 finally 靠它决定要不要归还账号锁
        self._hunter_thread_started = False
        # ⚠️ 锁已在 `_hunter_start_impl_gate()` 里当场登记到 `self._hunter_lock`
        # (见那里 2026-11-21 的根因注释), 这里不再重复赋值。
        self._set_hunter_stage("准备中")
        # ⚠️⚠️ 这两行必须是 `_hunter_start_impl` 的**第一句**:
        #   1) 启动态由本线程自己接管(它是"启动中"的唯一归属), 后面任何
        #      成功/失败分支都自己负责收掉 —— 老写法让 bg 外层收, 结果
        #      别的路径(重复点击/探测)把启动态误清了, 这里就显示成"排队中"
        #      永远转圈(2026-11-20 线上: 一次点完 30 秒都停在"排队等后台同步")。
        #   2) 后台线程确认自己跑起来了 —— 外层不能"刚返回就收启动态"。
        self._hunter_bg_started = False
        print("[hunt] impl 开始 body=%s" % (dict(body or {}),), flush=True)
        # ⚠️ **必须先收掉本次的启动态**, 再判断"是不是已经有猎人在跑" ——
        # 启动态本身就是 `_hunter_active()` 的第一个判据, 不减掉的话
        # 自己把自己认成"已有猎人", 于是第一次点打怪就必然失败:
        # `self.hunter` 还是 None ⇒ AttributeError(2026-11-20 线上实测)。
        # 收掉之后下面该报错照样报(真在跑的猎人走 state.running 那条)。
        self._set_hunter_starting(False)
        if self._hunter_active():
            # ⚠️ 已经有猎人在跑时**先把它停掉**(而不是直接报错)——
            #    旧猎人线程如果还活着, 会出现**两个猎人同时打怪**,
            #    体力几分钟能掉几百点(实测烧掉 574 点 = 57 只怪)。
            old = self.hunter
            try:
                old.stop("被新的打怪请求替换")
            except Exception:  # noqa: BLE001
                pass
            for _ in range(20):          # 等它真正退出(最多 4 秒)
                try:
                    if not old.state.get("running"):
                        break
                except Exception:  # noqa: BLE001
                    break
                time.sleep(0.2)
            try:
                self._release_hunter_lock()
            except Exception:  # noqa: BLE001
                pass
            with self.lock:
                self.hunter = None
                if self.hunter_client is not None:
                    try:
                        self.hunter_client.close()
                    except Exception:  # noqa: BLE001
                        pass
                self.hunter_client = None
            # 旧猎人可能留下一条半死的常驻连接, 一起放掉
            self._drop_daemon_client()
        level = int(body.get("level") or 1)
        num = int(body.get("num") or 50)
        troop = body.get("troop") or None
        max_kills = int(body.get("maxKills") or 0)
        squads = int(body.get("squads") or 4)
        min_stamina = max(0, int(self.settings.get("huntMinStamina") or 0))
        known_stamina = (self.hunt or {}).get("stamina")
        # ⚠️ 「体力不足自动喝药水」这个开关必须在**所有**用体力拦人的地方之前算好
        # (2026-11-17): 以前顺序是反的 —— 体力低于阈值直接拒启, 于是"开着自动喝药水
        # 也起不来", 用户看到的就是"开了自动喝药水却一直没喝"(猎人根本没启动)。
        # 现在: 开关开 + 背包里有药水 ⇒ 放行(猎人自己会在体力见底时喝药, 见
        # cok_hunt._use_stamina_if_needed); 背包里一瓶都没有时放行只是空转,
        # 仍然拦住并给出能照做的提示。
        auto_stamina = bool(body.get("autoStamina")
                            if body.get("autoStamina") is not None
                            else self.settings.get("huntAutoStamina"))
        # 背包里到底有没有可用的体力药水(决定"体力不足时"该放行还是该拦)
        auto_ok = bool(auto_stamina and cok_stamina.pick_stamina(
            dict(cok_stamina.load_items(self.account_key)))[1])
        if (known_stamina is not None and int(known_stamina) < min_stamina
                and not auto_ok):
            if auto_stamina:
                # ⚠️ 2026-11-17 服务器实测: 缓存是空的≠背包里没有 —— 之前只信
                # 本地缓存, 于是"包里明明有药水、开着开关也起不来, 猎人根本没启动"。
                # 现在: 本地缓存没药水时**放行**, 让猎人启动后自己拉一次背包
                # (见 cok_hunt._use_stamina_if_needed 的 fetch_bag)找药水喝。
                return {"ok": False,
                        "error": ("当前体力 %d 低于安全阈值 %d，且本地没有缓存到体力药水"
                                  "（启动后猎人会自动拉一次背包找药水；"
                                  "如果背包里确实没有，请先在游戏里领/攒一瓶）"
                                  % (int(known_stamina), min_stamina))}
            return {"ok": False, "error": "当前体力低于安全阈值 %d，暂不启动自动打怪" % min_stamina}
        # 开关开 + 本地也没缓存时也要放行: 猎人启动后自己拉背包
        # (上面那个分支只在"已知体力低于阈值"时才走, 体力充足时本来就不拦;
        # 走到这里说明没被拦, 无需额外处理)。
        # 每队兵种分配: [{troops: [{army_id, num}]}] 或旧的 [{army_id, num}]。
        # 不给就按可用兵种自动挑。
        squad_spec = body.get("squadSpec") or None
        if isinstance(squad_spec, list):
            spec = []
            for s in squad_spec:
                if not isinstance(s, dict):
                    continue
                # 新格式: 一支队多个兵种(混编)
                raw = s.get("troops")
                if isinstance(raw, list) and raw:
                    troops = []
                    for t in raw:
                        if not isinstance(t, dict):
                            continue
                        aid = str(t.get("army_id") or t.get("id") or "").strip()
                        if not aid:
                            continue
                        try:
                            n = int(t.get("num") or num)
                        except (TypeError, ValueError):
                            n = num
                        troops.append({"army_id": aid, "num": n})
                    if troops:
                        spec.append({"troops": troops})
                    continue
                # 旧格式: 一支队一个兵种
                aid = str(s.get("army_id") or s.get("id") or "").strip()
                if not aid:
                    continue
                try:
                    n = int(s.get("num") or num)
                except (TypeError, ValueError):
                    n = num
                spec.append({"troops": [{"army_id": aid, "num": n}]})
            squad_spec = spec or None
        # 每队最多用几种兵(1=每队一种兵; 2+=一次出征带多个兵种=混编)
        # ⚠️ body 里给了非法值(比如 "abc")时退回**当前设置**, 别一律当 1 ——
        #    否则前端一次脏输入就把用户存的混编档位冲掉。
        mix = body.get("mix")
        if mix is None:
            mix = self.settings.get("huntMix")
        try:
            mix = max(1, min(4, int(mix)))
        except (TypeError, ValueError):
            mix = 1
        # 体力不足时自动喝背包里的体力药水(auto_stamina 已在上面算好)
        # ⚠️ 这里必须**用 body 的值回写设置**(2026-11-17 修)。
        # 以前 hunter() 只读不写, 于是"启动打怪时勾了自动喝药水"这件事
        # 从来没进 settings —— 重启 / 下一次启动 / 安卓端读状态全都看不到它,
        # 表现就是"开着开关但猎人 auto_stamina 恒为 False, 从不喝药"。
        # mix 同理(兵种覆盖面板的值也要能存下来)。
        _dirty = False
        _hv = self.settings.get("huntMix")
        if _hv != int(mix):
            self.settings["huntMix"] = int(mix)
            _dirty = True
        if self.settings.get("huntAutoStamina") is not bool(auto_stamina):
            self.settings["huntAutoStamina"] = bool(auto_stamina)
            _dirty = True
        if _dirty:
            try:
                self._save_settings()
            except Exception as e:                              # noqa: BLE001
                _quiet(e, "保存打怪开关")
        # 道具实例 uuid(不是模板 id): 优先用账号缓存, 再用账号配置里手填的
        stamina_items = dict(cok_stamina.load_items(self.account_key))
        acc_cfg = (accounts.get_account(self.account_key)
                   if self.account_key else None) or {}
        manual = acc_cfg.get("staminaItems")
        if isinstance(manual, dict):
            for k, v in manual.items():
                stamina_items.setdefault(str(k), v)
        # 没给编成 -> **按库存自动搭配**: 每队可含多个兵种(同类),
        # 数量 = min(每队兵数, 该兵当前可用量); 库存不够就按库存摊薄每队人数。
        plan = None
        # ⚠️⚠️ **编成必须在连接建好之后再算**(2026-11-21 修):
        # 读兵种库存要走游戏服连接, 而这一段原来跑在**建连之前** ——
        # 那时 `self.daemon.client` 常常是 None(刚重启/刚切号/轮询还没跑起来/
        # 账号被按住离线) ⇒ read_march 抛异常被吞成 army=[] ⇒
        # 报"没有有空闲兵的兵种(全在治疗中?), 或库存不足" ⇒
        # **点「开始打怪」必然失败**, 而且报错完全指错方向。
        # 现在: 先把猎人连接建好, 再用它读库存、算编成(见 hunter_client=cl 之后)。
        # 先声明账号交接，再停止 App/关闭网页连接。此时猎人尚未置 running，
        # 但后台轮询和推送监听必须已开始让路。
        # (启动态已在 _hunter_start 入口置好; 这里不重复置, 只补时间戳)
        self._set_hunter_stage("停掉游戏 App、让出连接")
        # 先把 App 停掉: 同账号只允许一个连接, 不停会被服务端互踢
        stopped = self.stop_app()
        # ⚠️ 这里**必须等 App 真的让出连接**(2026-11-17)。
        # 以前是死等 1.5 秒: 手机上 stop_app 慢一点(或云端根本没有 adb, 压根停不掉),
        # 1.5 秒后就去建猎人那条连接 —— 而 App 还活着 ⇒ 同账号两条连接并存,
        # 服务端保留最新那条 ⇒ 猎人这条起来后立刻被踢, 表现为
        # "开了打怪/开了自动喝药水, 但一两分钟就自己停了、药水也没喝上"。
        # 现在: 开自动喝药水时等到 App 真的下线(最多 ~12 秒), 其它情况保持原节奏。
        # 拿到连接后真正建连之前还会再复查一次(见下面"建连前最后一道复查"),
        # 所以这里等超时也不代表必然互踢。
        _wait = 12.0 if auto_ok else 1.5
        _t0 = time.time()
        while True:
            try:
                if not self.app_online():
                    break
            except Exception:                                  # noqa: BLE001
                break
            if time.time() - _t0 >= _wait:
                break
            time.sleep(0.5)
        # 刚 force-stop 完, 缓存里多半还是旧的 True —— 丢掉, 让下一轮真的去探测。
        if _wait > 1.5:
            clear_app_online_cache()
        if not self._ensure_account():
            self._set_hunter_starting(False)
            return {"ok": False, "error": self.account_error}
        # 建连前**最后一道复查**(2026-11-17): 只要游戏 App 还占着这个号,
        # 猎人这条连接建上去也会被服务端踢(同账号只保留最新一条)。
        # 特别是云端: 那里没有 adb, `stop_app()` 必然失败, 只能把原因说清楚,
        # 而不是让它"起来两分钟又自己停"。
        try:
            app_still_online = bool(self.app_online())
        except Exception:                                      # noqa: BLE001
            app_still_online = False
        if app_still_online and not auto_ok:
            self._set_hunter_starting(False)
            return {"ok": False,
                    "error": ("游戏 App 还在线, 已停掉自动打怪 —— 同账号只允许一条连接"
                              "(游戏服只保留最新那条)。请在手机上**完全退出**游戏 App"
                              "再开打怪")}
        # 跨进程账号锁: 自动打怪是**长连接**, 必须整段持锁,
        # 否则别的进程(命令扫描/采集)一连就把这条常驻连接踢掉
        #
        # ⚠️ 用 `account_lock_retry`(2026-11-16): 后台轮询线程可能正好拿着锁,
        # 那是**本进程**的短时占用, 退避等一下就能拿到; 直接失败的话用户
        # 会看到「账号正被占用」而实际上一秒后就空闲了。
        # 真的被自动打怪/全图扫描占着(长时独占)时, retry 会立刻失败并说明原因。
        #
        # ⚠️ 更进一步(2026-11-17): **开着「体力不足自动喝药水」时, 拿不到锁
        # 也该让它启动** —— 否则体力见底 → 想靠药水回起来 → 被锁挡住起不来,
        # 用户看到的就是"开了自动喝药水但一直没喝"。锁是"防并发烧号"的护栏,
        # 不应该把唯一那条能自救的路堵死; 真被别的任务占着时猎人跑不起来,
        # 也会自己退出(建连会被服务端踢), 有兜底。
        # ⚠️ 账号锁**已经在 `_hunter_start_impl_gate()` 里拿到了**(带 20 秒超时),
        #    这里不再重复抢 —— 重复抢会"自己等自己"(账号锁不可重入),
        #    表现就是打怪永远起不来。
        #    拿不到的情形由 gate 自己处理(直接返回可读原因, 不静默)。
        # 账号锁已在 `_hunter_start_impl` 里当场登记到 `self._hunter_lock`
        # (见那里 2026-11-21 的根因注释), 这里不再重复赋值。
        self._set_hunter_stage("已连上，正在编组")
        lock_note = ""
        # ⚠️ **先把网页自己的连接断掉**再连猎人的那条。
        # 同账号只允许一个连接, 两个并存时服务端会随机踢掉一个 ->
        # 表现为"点打怪后十几分钟没有任何动作, 最后报连接被服务端关闭"。
        # 先断再连 = 任何时刻这个账号只有一条连接。
        try:
            with self.op_lock:
                self._drop_daemon_client()
        except Exception:  # noqa: BLE001
            pass
        self._set_hunter_stage("连接游戏服并编组出征")
        try:
            cl = self._hunter_open_client()
        except Exception as e:  # noqa: BLE001
            self._release_hunter_lock()
            self._set_hunter_starting(False)
            # ⚠️ 2026-11-22 (RC-19 收尾): 建连途中被用户取消 ⇒ 连接被关 ⇒
            #    建连抛 EBADF ⇒ 那**不是故障**, 是取消。
            #    线上实录 2026-11-22 10:19:16:
            #      「[hunt] 启动流程结束 ok=False
            #        {'ok': False, 'error': '连接游戏服失败: [Errno 9] Bad file descriptor'}」
            with self.lock:
                cancelled = self._hunter_cancel_note
            if cancelled:
                return {"ok": False, "error": cancelled, "cancelled": True}
            return {"ok": False, "error": "连接游戏服失败: %s" % str(e)[:160]}
        with self.lock:
            self.hunter_client = cl

        # ⚠️⚠️ 现在连接已经在手, 才开始读库存算编成(见上面那段注释)。
        if not squad_spec:
            # 启动途中被用户取消(停止打怪 / 断开连接) ⇒ 直接收摊, 别再往下走
            with self.lock:
                cancelled = self._hunter_cancel_note
            if cancelled:
                self._release_hunter_lock()
                self._close_hunter_client()
                self._set_hunter_starting(False)
                # ⚠️⚠️ **2026-11-22 (RC-25)**: `cancelled: True` 是给上层的
                #    **"这是用户主动取消, 不是失败"**的标记。
                #    旧代码只回 {"error": cancelled}, `_hunter_start_bg` 把它
                #    当成"启动失败" ⇒ 页面永久挂着
                #    「启动打怪失败: 打怪已被停止(启动还没完成)」——
                #    用户明明是自己点的停止, 却看到一条红色报错(线上终验
                #    `switch/切后体力可读` 因此判 FAIL)。
                return {"ok": False, "error": cancelled, "cancelled": True}
            plan = self._auto_squad_spec(num, squads, mix, client=cl)
            squad_spec = plan.get("spec")
            if not squad_spec:
                with self.lock:
                    cancelled = self._hunter_cancel_note
                # ⚠️ 2026-11-22 (RC-19 收尾): `_auto_squad_spec` 在**读库存
                #    途中**被取消时, 会自己带上 `cancelled` 标记 ⇒ 这里也要认。
                if not cancelled and plan.get("cancelled"):
                    cancelled = str(plan.get("why") or "打怪已被停止(启动还没完成)")
                # 失败要把锁和连接都还回去 —— 否则又是一次"锁泄漏"。
                self._release_hunter_lock()
                self._close_hunter_client()
                self._set_hunter_starting(False)
                return {"ok": False,
                        "error": (cancelled or plan.get("why")
                                  or "没有有空闲兵的兵种(全在治疗中?), 或库存不足"),
                        # 取消 ⇒ 标记一下(见上面 RC-25 的说明)
                        **({"cancelled": True} if cancelled else {})}

        # 打怪击杀数记进"任务达成明细"(只记累计击杀数, 不记明细)。
        # 用 state["kills"] 的**增量**记账: 每次事件都比上一次多出来的才算新击杀,
        # 避免把累计值反复累加。
        with self.lock:
            self._hunt_kills_seen = 0

        def emit(kind, payload):
            if kind == "stopped":
                # 被服务端踢掉几乎等于"同账号双连接"。给一条**能照做**的提示,
                # 别只丢一句"连接被服务端关闭"(安卓端用户看不出该做什么)。
                #
                # ⚠️ 服务器/云端部署上根本没有 adb, `stop_app()` 是**必然失败**的
                #    (ADB_CANDIDATES 指向 Mac 上的 platform-tools)。旧文案在这种情况下
                #    会说"游戏 App 可能仍在线, 请先完全退出游戏 App" —— 用户照着做
                #    也没用, 因为踢人的其实是**本进程自己的另一条连接**。
                #    现在: 只有当 App 真被停掉过, 才提 App; 否则给出真实原因排查方向。
                note = str(payload.get("note") or "")
                if "连接" in note:
                    acc = self.account_key or "?"
                    if self._app_stopped:
                        payload["note"] = (note + "｜已尝试停止游戏 App 仍被断开, "
                                           "请检查是否有别的设备登录了同一账号")
                    else:
                        payload["note"] = (
                            note + "｜账号 %s 同账号只允许一条连接(游戏服只保留"
                                   "最新的那条): 请确认**手机上的游戏 App 已完全退出**"
                                   "(不是切后台/不是锁屏), 也没有别的控制台在登录"
                                   "同一个号(云端部署无法自动停止手机上的游戏 App)"
                                   % acc)
            # 击杀增量记账(明细为空 = 只显示累计数)
            self._record_hunt_kills(payload.get("kills"))
            self.daemon.emit("hunt_" + kind, payload)
            # 打怪线程结束(正常停/致命断连)都要**把账号锁还回去**
            if kind in ("done", "stopped"):
                self._release_hunter_lock()
                self._set_hunter_starting(False)
                # ⚠️ **顺手把猎人那条连接关掉**(2026-11-16 线上反馈后修):
                #   猎人**自己跑完**(达到目标次数/自然结束)时, 它的 socket
                #   还开着、还登记在进程内的「同账号一条连接」登记表里 ->
                #   网页点「重连」会被自己的登记表拦下 -> 报「账号正被占用」,
                #   而实际上"所有连接都已经断开了"。手动停止走 _hunter_stop()
                #   (本来就关连接), 这里补上"自己跑完"这条漏掉的路。
                self._close_hunter_client()

        hunter = cok_hunt.AutoHunter(cl, level=level, num=num, troop_id=troop,
                                     max_kills=max_kills, on_event=emit,
                                     squads=squads, squad_spec=squad_spec,
                                     min_stamina=min_stamina,
                                     # 每队最多几种兵(1=每队一种兵; 2+=一次出征带多兵种)
                                     mix=mix,
                                     # 体力不足时自动喝背包里的体力药水
                                     auto_stamina=auto_stamina,
                                     stamina_items=stamina_items,
                                     # 账号 id: 体力不足时会拉一次背包(login.init)
                                     # 找药水的道具实例 uuid, 并落盘缓存
                                     uid=self.account_key,
                                     # ★ 体力阈值自动停止: 体力掉到阈值以下就自己停。
                                     #   阈值走**实时回调**(用户在打怪途中改设置也生效),
                                     #   启动时的快照只作兜底。
                                     stop_stamina=self._hunt_auto_stop_threshold(min_stamina),
                                     stop_stamina_fn=self._hunt_auto_stop_threshold,
                                     # 连接被服务端踢掉时自己重连(多半是同账号双连接)
                                     on_reconnect=self._hunter_reconnect,
                                     # 港口定时检查**搭打怪的顺风车**:
                                     # 用打怪这条连接, 不额外开连接(也不会互踢)
                                     on_tick=self._dock_tick)
        with self.lock:
            self.hunter = hunter
            self.hunter_thread = threading.Thread(target=hunter.run, daemon=True)
            self.hunter_thread.start()
            # 猎人线程真的起来了 ⇒ 账号锁**由它**负责归还(见上面的 emit 回调)
            self._hunter_thread_started = True
            # ⚠️⚠️ **2026-11-22**: **上一次启动失败**留下的 error 必须在这里清掉。
            #    否则: 之前那次因为「兵都在治疗中」启动失败 → `self.hunt["error"]`
            #    一直挂着; 后来兵回来了、打怪跑得好好的, 页面体力条旁边却还显示
            #    「启动打怪失败: 没有有空闲兵的兵种」⇒ 看着像坏了。
            #    (线上实测: 切号平移打怪后, 另一个号一直挂着上一轮的失败原因。)
            h = dict(getattr(self, "hunt", None) or {})
            if h.get("error"):
                h.pop("error", None)
                self.hunt = h
        # 猎人已经在跑 => 启动流程结束, 收掉"启动中"遮罩
        self._set_hunter_starting(False)
        with self.lock:
            self._hunter_stage = ""
        real_squads = len(squad_spec or [])
        # 每队人数 = 该队**所有兵种**人数之和(混编队是多种兵, 不能只看一个 "num")
        real_per = 0
        for s in (squad_spec or []):
            troops = (s or {}).get("troops") or []
            if troops:
                real_per = max(real_per, sum(int(t.get("num") or 0)
                                             for t in troops))
            else:
                real_per = max(real_per, int(s.get("num") or 0))
        note = "已开启自动打怪(等级 %d, %d 队 × 每队 %d 人)" % (
            level, real_squads, real_per)
        if mix > 1:
            note += "｜每队最多 %d 种兵(混编)" % mix
        if auto_stamina:
            _iid, _uuid = cok_stamina.pick_stamina(stamina_items)
            if _uuid:
                note += "｜体力不足自动喝药水(%s)" % _iid
            else:
                note += "｜体力不足自动喝药水(体力不够时会自动拉背包找药水)"
        if plan and plan.get("short"):
            note += "｜库存只够这么多, 每队人数已按库存摊薄(你填的 %d 是上限)" % num
        if lock_note:
            note += lock_note
        if not stopped:
            note += " [未能停止 App, 可能被互踢]"
        return {"ok": True, "note": note,
                "squads": real_squads, "perSquad": real_per,
                "plan": {"squads": real_squads, "num": real_per,
                         "short": bool(plan and plan.get("short")),
                         "note": (plan or {}).get("note") or ""}}

    def _release_hunter_lock(self):
        """释放自动打怪持有的跨进程账号锁。

        ⚠️ 两个来源都要看(2026-11-21): `_hunter_lock` 是"已登记到引擎名下"的
        那把; `_gate_lock_ctx` 是"gate 刚拿到、还没被内层取走"的那把。
        任何一条路径漏掉 ⇒ 账号被永久锁死(线上 2026-11-21 的故障根因)。
        """
        lock = getattr(self, "_hunter_lock", None)
        self._hunter_lock = None
        if lock is None:
            lock = getattr(self, "_gate_lock_ctx", None)
            self._gate_lock_ctx = None
        if lock is None:
            return
        try:
            lock.__exit__(None, None, None)
        except Exception:
            pass

    def _hunter_stop(self, refresh=True):
        """停止自动打怪。

        ⚠️⚠️ **本方法必须能在"没有账号锁"的情况下调用**(2026-11-12 修):
        打怪线程正持有那把**跨进程账号锁**, 如果"停止"这个请求也先去抢锁,
        就变成**自己等自己** —— 永远拿不到, 页面报
        「账号正被占用(同账号只允许一个连接)」, **停止按钮完全失灵**。

        所以这里的顺序必须是:
            停线程 → 关猎人连接 → **先把锁还回去** → 再(可选)回读体力。
        回读体力(`_hunt_state`)要连游戏服, 所以**放在释放锁之后**,
        否则又会卡在同一把锁上。
        """
        with self.lock:
            hunter = self.hunter
            # ⚠️ 2026-11-22: **启动流程进行中**时 `self.hunter` 还是 None,
            #    但连接已经建好、启动线程正拿着它读兵种库存。
            #    以前这里直接早退「本来就没在跑」⇒ 用户点了停止, 启动照跑;
            #    而别处(轮询线程的 `_close_stale_hunter_client`、断开连接的
            #    `_close_leftover_clients`)会把这条连接掀掉 ⇒ 启动线程读库存时
            #    `[Errno 9] Bad file descriptor` ⇒ 「点开始打怪失败」(线上实录)。
            #    ⇒ 现在: 明确取消启动 + 关掉那条连接, 让它干净退出。
            starting = bool(getattr(self, "_hunter_starting_active", False))
            hc = self.hunter_client
        # ⚠️⚠️⚠️ **2026-11-22 (RC-19 收尾·第二轮): 「启动中」优先于一切形态判断**。
        #    `self.hunter` 有三种形态(None / AutoHunter 对象 / **上一轮失败留下的
        #    dict**), 而**上一轮的 dict 残留**会让"启动中"这个状态被误判成
        #    「本来就没在跑」⇒ 走下面的 dict 分支 ⇒
        #      * **不设** `_hunter_cancel_note` ⇒ 启动线程不知道被取消了;
        #      * **释放了启动流程正在用的账号锁** ⇒ 别的连接抢到锁 ⇒
        #        服务端把猎人那条踢掉(同账号只留最新一条) ⇒ 启动线程读库存时
        #        socket 已经死了 ⇒ `'NoneType' object has no attribute 'sendall'`
        #        或 `[Errno 9] Bad file descriptor`。
        #    线上实录(2026-11-22 10:15:01/10:15:08/10:15:15 连续三次):
        #      「[hunt] 启动流程结束 ok=False res={'ok': False,
        #        'error': "读兵种库存失败: 'NoneType' object has no attribute 'sendall'"}」
        #    ⇒ 启动中 ⇒ **一律走取消分支**: 设取消标志 + 关连接 + 归还锁。
        hunting = False
        if hunter is not None and not isinstance(hunter, dict):
            st = getattr(hunter, "state", None) or {}
            hunting = bool(st.get("running"))
        if starting and not hunting:
            with self.lock:
                # ★ 用户手动取消启动 ⇒ 也不许自动逻辑马上又把它开起来
                self._hunt_manual_stop = True
                self._hunter_cancel_note = "打怪已被停止(启动还没完成)"
                self.hunter_client = None
                # ⚠️ 2026-11-22 (RC-25): 用户主动停止 ⇒ 顺手把**上一轮**
                #    残留的 "启动打怪失败: ..." 清掉, 别让用户看到一条
                #    和当前操作无关的历史报错。
                h = dict(getattr(self, "hunt", None) or {})
                if h.get("error"):
                    h.pop("error", None)
                    self.hunt = h
                # 上一轮失败留下的 dict 形态 ⇒ 顺手清掉, 免得下一轮又误判
                if isinstance(self.hunter, dict):
                    self.hunter = None
            if hc is not None:
                try:
                    hc.close()
                except Exception:  # noqa: BLE001
                    pass
            self._release_hunter_lock()
            self._set_hunter_starting(False)
            return {"ok": True, "note": "已停止(启动还没完成)"}
        if not hunter:
            self._release_hunter_lock()
            return {"ok": True, "note": "本来就没在跑"}
        if isinstance(hunter, dict):
            # ⚠️⚠️ **2026-11-21 线上根因**: 启动失败时 `self.hunter` 会被写成
            # **状态字典**(见 `_hunter_start_bg`: {"running": False, "note": "启动失败"}),
            # 它没有 `.stop()` 方法 —— 旧代码直接 `hunter.stop(...)` ⇒
            # AttributeError ⇒ `/api/action` 整个 500 ⇒
            # **「停止打怪」按钮完全失灵**, 用户的号从此停不下来。
            # ⇒ 这种"猎人"本来就没在跑, 直接清掉并归还锁。
            with self.lock:
                self.hunter = None
            self._release_hunter_lock()
            self._set_hunter_starting(False)
            return {"ok": True, "note": "本来就没在跑"}
        hunter.stop("用户停止")
        try:
            with self.lock:
                if self.hunter_client:
                    self.hunter_client.close()
        except Exception:
            pass
        with self.lock:
            self.hunter_client = None
        # 猎人连接一断, 网页这边要能**自己接管**: 把残留的常驻连接也清干净,
        # 下一轮轮询/操作会重新建一条(而不是复用一个已被服务端关掉的 socket)。
        self._drop_daemon_client()
        self._release_hunter_lock()      # ← 先把跨进程账号锁还回去
        self._set_hunter_starting(False)
        if refresh:
            try:
                hunt = self._hunt_state()   # 锁已释放, 这里才连得上
            except Exception:
                hunt = None
            if hunt is not None:
                with self.lock:
                    self.hunt = hunt
        return {"ok": True, "note": "已停止"}

    def _hunter_state(self):
        with self.lock:
            hunter = self.hunter
            starting = bool(getattr(self, "_hunter_starting", False))
            stage = getattr(self, "_hunter_stage", "") or ""
            started_at = getattr(self, "_hunter_starting_at", 0) or 0
            manual_stop = bool(getattr(self, "_hunt_manual_stop", False))
        if not hunter:
            base = {"running": False, "note": "未开启"}
        elif isinstance(hunter, dict):
            # 预览/测试用: 直接给状态字典
            base = dict(hunter)
        else:
            base = dict(hunter.state)
        # 启动态要能透出去: 网页的"启动中"遮罩/阶段文字全靠这两个字段
        if starting:
            base["starting"] = True
            base["stage"] = stage or "准备中"
            base["starting_for"] = int(time.time() - started_at) if started_at else 0
        # ★ 用户手动点过「停止打怪」⇒ 页面要告诉用户"自动开启已被你手动停掉了"
        base["manual_stop"] = manual_stop
        return base

    def _overview_summary(self):
        """给多账号总览用的紧凑摘要: 一屏看清每个号的关键态。

        只读内存里已有的状态, 不额外连网/占号 —— 总览是"看一眼",
        不应该触发任何游戏服操作。
        """
        now_ms = self._server_now_ms()
        with self.lock:
            shield_end = int(getattr(self.daemon, "shield_end_ms", 0) or 0)
            dock = dict(self.dock_state or {})
            welfare = dict(self.welfare_state or {})
            last_error = self.last_error
            last_ok = self.last_ok_poll
            disconnected = self.disconnected
            account_error = self.account_error
            app_yield = self.app_yield
            offline_hold = bool(self.settings.get("offlineHold"))
        hunter = self._hunter_state()
        shield_left = max(0, shield_end - now_ms)
        dock_rewardable = len((dock.get("rewardable") or []))
        welfare_claimable = bool(welfare.get("daily_gift")
                                 and (welfare.get("daily_gift") or {}).get("ok")
                                 and not (welfare.get("daily_gift") or {}).get("freeRewarded"))
        # 健康: 近 10 分钟内有过成功轮询才算"新鲜"
        # ⚠️ `last_ok == 0`(从来没成功轮询过)**也是异常** —— 以前写成
        #    `bool(last_ok) and ...`, 于是"从没跑起来"被显示成"正常",
        #    后台开着但一次没轮询的账号在总览上跟健康号长得一模一样。
        # 按住离线的号不该算"卡住": 它是用户有意停的, 不是故障。
        stale = (not offline_hold) and ((not last_ok) or (time.time() - last_ok) > 600)
        return {
            "shield_ms": shield_left,
            "has_shield": shield_left > 0,
            "dock_rewardable": dock_rewardable,
            "welfare_claimable": welfare_claimable,
            "hunting": bool(hunter.get("running")),
            "hunt_kills": int(hunter.get("kills") or 0),
            # 断开/按住离线时不显示错误(离线是有意的, 不是连接异常)
            "error": account_error or (last_error
                                       if not (disconnected or offline_hold) else ""),
            "disconnected": bool(disconnected or offline_hold),
            "offline_hold": offline_hold,
            "app_yield": bool(app_yield),
            "last_ok_poll": last_ok,
            "stale": stale,
            # ⚠️ 2026-11-22: 这个号为什么不动(后台轮询关掉/手动断开/被踢退避/扫描占号)
            #    —— 总览卡片直接显示它, 别让用户在总览上看到一堆"异常"却不知道原因。
            "poll_paused": self._poll_paused_reason(),
            "auto_poll": bool(self.settings.get("autoPoll", True)),
        }

    def _hunt_action_raw(self, body):
        """打野怪写操作: 等级范围 / 部队编成 / 开 / 停。"""
        op = body.get("op")
        cl = self.daemon.client
        # 被动学习"服务端下发的道具实例 uuid"(网页这条连接也要挂)
        self._attach_item_learner(cl)
        if op == "stamina-status":
            # 体力药水实例的当前状态(有没有抓到 uuid / 是哪一瓶)
            return {"ok": True, "stamina": cok_stamina.status(self.account_key)}
        if op == "stamina-sync":
            # 拉一次完整背包(`login.init`): 走统一入口 _refresh_bag_snapshot ——
            # 它全程持 op_lock(挡住 push-watch 的帧), 落盘整背包 + 药水缓存,
            # 保护罩下拉列表读的也是这份快照, 两个功能一次拉取都刷新。
            # 这里已经在 _action_locked 里(op_lock 可重入 + 账号锁已持), 安全。
            if cl is None:
                return {"ok": False, "error": "还没连上游戏服"}
            ok, info = self._refresh_bag_snapshot()
            st = cok_stamina.status(self.account_key)
            if not ok:
                return {"ok": False, "error": info.get("error") or "同步失败",
                        "stamina": st}
            # 快照里挑出体力药水, 报给用户看
            potions = {}
            try:
                potions = cok_stamina.scan_potions(
                    (self.bag_snapshot or {}).get("items") or [])
            except Exception:  # noqa: BLE001
                pass
            if potions:
                names = ", ".join("%s x%s" % (k, v.get("count"))
                                  for k, v in sorted(potions.items()))
                return {"ok": True, "note": "已同步背包(%d 种道具), 体力药水: %s"
                        % (info.get("total", 0), names), "stamina": st}
            return {"ok": True,
                    "note": "已同步背包(%d 种道具), 未发现体力药水" % info.get("total", 0),
                    "stamina": st}
        if op == "set-level":
            lo = int(body.get("low") or 1)
            hi = int(body.get("high") or lo)
            p = cok_hunt.save_level(cl, lo, hi)
            return {"ok": not p.get("errorCode"), "lv": p.get("lv") or "%d;%d" % (lo, hi)}
        if op == "set-format":
            # ⚠️ 游戏里存的是**编队槽位索引**, 不是编成串!
            #    客户端 `AutoQueueController:updateFormat()` ->
            #    `autoQueueInfo.format = atoi(formats[index])`,
            #    服务端**原样存储**(实测: 写 "1" 读回来还是 "1")。
            #    写编成串("107110,50|…")会把游戏面板的设置写坏 ——
            #    客户端读回后 atoi("107110,50|…") = 107110, 超过编队数(11)
            #    -> 直接被丢弃, 游戏里「自动打怪」的编队显示成空。
            fmt = str(body.get("format") or "").strip()
            if not fmt:
                return {"ok": False,
                        "error": "请给编队槽位索引(如 1 或 1;2;3), 不要写编成串"}
            if not re.fullmatch(r"\d+(;\d+)*", fmt):
                return {"ok": False,
                        "error": "只能写编队槽位索引(如 1 或 1;2;3), 不能写编成串 —— "
                                 "写编成串会把游戏「自动打怪」面板的设置写坏"}
            p = cok_hunt.save_format(cl, fmt)
            return {"ok": not p.get("errorCode"), "format": p.get("format") or fmt,
                    "note": "已把游戏「自动打怪」的编队设成槽位 %s" % fmt}
        if op == "on":
            r = cok_hunt.set_status(cl, True)
            self.daemon.emit("hunt_status", r)
            return r
        if op == "off":
            r = cok_hunt.set_status(cl, False)
            self.daemon.emit("hunt_status", r)
            return r
        if op == "army":
            # 带中文名的可选兵种(给页面的下拉用)
            return {"ok": True, "army": cok_hunt.army_choices(cl)}
        if op == "autoqueue":
            # 读**游戏里**「自动打怪」面板当前用的编成(不是"部队"界面的预设编队)
            r = cok_hunt.read_autoqueue(cl)
            if isinstance(r, dict):
                # ⚠️ 多账号时一定要标明是**谁的**设置, 否则很容易串号
                # (用户在手机上给 A 号设的编队, 网页连着 B 号, 读出来自然是 B 的)
                r["account"] = self.account_label or self.account_key
                r["accountKey"] = self.account_key
                r["source"] = "游戏「自动打怪」面板当前用的编成"
                kind = r.get("kind")
                if kind == "index":
                    idxs = r.get("indices") or []
                    names = "、".join("编队%d" % i for i in idxs)
                    r["note"] = ("游戏里用的是**槽位索引**(%s) —— 这是游戏客户端的正常形式, "
                                 "意思就是「用游戏里的这几个编队」。"
                                 "但**编队槽位里的具体兵种服务端不下发**, 网页读不到, "
                                 "所以读不到「编队1 是哪几个兵」。" % names)
                elif kind == "army":
                    r["note"] = ("⚠️ 游戏里存的是**编成串**而不是槽位索引 —— "
                                 "这是被本工具的旧版写坏的格式(游戏客户端读回后会当成 "
                                 "107110 这种越界索引直接丢弃, 面板会显示空)。"
                                 "要恢复, 把它改回索引即可。")
                else:
                    r["note"] = ("该账号在游戏里没设过「自动打怪」的编成。"
                                 "游戏「部队」界面里的 11 个预设编队服务端不下发, 网页读不到; "
                                 "要在游戏里用编队1 打怪, 得先在「自动打怪」面板里选中编队1 并保存")
            return r
        if op == "autoqueue-store":
            # 把编成存进**当前账号**的编队桶(游戏里每个号的编成各不相同)
            idx = body.get("index")
            if idx in (None, ""):
                idx = self.settings.get("squadPreset")
            spec = body.get("spec") or []
            # fromGame: 这份编成是不是**从游戏里读来的**。
            # 网页自己按可用兵自动编排的不算 —— 不能顶着"读自游戏"的标签。
            from_game = body.get("fromGame")
            if from_game is None:
                from_game = True
            src = self.account_label or self.account_key
            if not from_game:
                src = ""
            ok, key = self._squad_preset_save(
                idx, spec, name=("编队%s" % idx),
                from_game=bool(from_game), from_game_account=src)
            return {"ok": bool(ok), "index": str(idx or ""), "account": key}
        if op == "game-hunt-start":
            # 用**游戏里的编队**打怪: 把选中的编队号写回游戏(槽位索引),
            # 再开游戏自己的自动打怪队列 —— 出征由游戏来做, 用的是玩家
            # 在游戏里设好的编队1/编队2..., 网页不参与兵种和数量。
            return self._game_hunt_start(body)
        if op == "game-hunt-stop":
            return self._game_hunt_stop()
        if op == "auto-start":
            return self._hunter_start(body)
        if op == "auto-stop":
            return self._hunter_stop()
        if op == "find":
            lv = int(body.get("level") or 1)
            r = cok_hunt.find_monster(cl, lv)
            if r.get("ok"):
                levels = cok_hunt.load_levels()
                r["name"] = cok_hunt.level_name(levels, lv)
            return r
        if op == "rally-state":
            # 巨型狮鹫(活动怪首领) + 集结状态: 4 档集结时长 / 地图上的 boss / 我的集结
            return self._rally_state(force=bool(body.get("force")))
        if op == "rally-start":
            # 向巨型狮鹫发起集结(真实消耗体力+兵)
            return self._rally_start(body)
        return {"ok": False, "error": "未知打野怪操作 %r" % op}

    # ---------------- 巨型狮鹫 + 集结 ----------------

    def _rally_reconnect(self, old_client):
        """扫描途中连接被服务端掐断时重建连接。

        ⚠️ 实测(2026-11-02): 连续 world.get 约 70 次后游戏服会**主动断开连接**
        ("连接被服务端关闭(已收 0/3 字节)")。扫描是长任务, 必须能自己接上,
        否则每次扫到一半就前功尽弃。
        """
        try:
            old_client.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.daemon.connect()
        except Exception:  # noqa: BLE001
            raise
        cl = self.daemon.client
        if cl is None:
            raise RuntimeError("重连失败")
        with self.lock:
            self.connected = True
        return cl

    def _rally_server_id(self):
        """本账号的区服 id(集结时长档位/扫描都要按区服走)。

        多账号可能在不同区服(2223 / 2218 ...), 写死一个会让另一个区服的账号
        拿错配置。取不到就退回 2223(改造前的默认值)。
        """
        try:
            reg = accounts.get_account(self.account_key) or {}
            sid = int(reg.get("serverId") or 0)
            if sid > 0:
                return sid
        except Exception:  # noqa: BLE001
            pass
        return 2223

    def _rally_state(self, force=False):
        """巨型狮鹫 + 集结的只读快照。

        读:
          * 4 档集结时长(服务端 dataConfig.world_rally, 每次都读, 不同区服不同)
          * 已知的巨型狮鹫目标(含血量; 轮转扫描 + 注册表慢慢补全)
          * 联盟里当前的集结(尤其是我自己那条 —— 同一目标只能有一支)
        """
        cl = self.daemon.client
        try:
            snap = cok_rally.snapshot(
                cl, force=force, slice_size=6,
                on_reconnect=self._rally_reconnect,
                game_uid=self.account_key,
                uid=self.account_key,
                server_id=self._rally_server_id())
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)[:160]}
        snap["ok"] = True
        # 体力: 集结首领怪要 20 点, 不够就别让用户点
        try:
            st = cok_hunt.read_stamina(cl) or {}
            snap["stamina"] = st.get("stamina")
            snap["stamina_max"] = st.get("max")
        except Exception:  # noqa: BLE001
            pass
        snap["account"] = self.account_label or self.account_key
        return snap

    def _rally_start(self, body):
        """向巨型狮鹫发起**集结**(真实副作用: 扣体力 + 兵, 联盟里建集结)。

        协议: world.march {point, type:4(MethodRally), soldiers, marchKey,
        wtIndex:<时长档位 1..4>} —— 真服实测通过。
        """
        body = body or {}
        cl = self.daemon.client
        slot = int(body.get("slot") or 1)
        level = body.get("level")
        level = int(level) if level not in (None, "") else None
        index = body.get("index")
        index = int(index) if index not in (None, "") else None
        if index is None:
            # 自动挑: 排除已经有集结的目标(同一目标只能一支, 会回 115212)
            try:
                busy = cok_rally.busy_targets(cl, game_uid=self.account_key)
            except Exception:  # noqa: BLE001
                busy = set()
            tile = cok_rally.pick_boss_tile(cl, level=level, exclude=busy,
                                            uid=self.account_key,
                                            server_id=self._rally_server_id())
            if not tile:
                return {"ok": False,
                        "error": "地图上没找到巨型狮鹫(可能已刷新掉, 或这个等级没刷)"}
        else:
            tile = {"index": index}
        army = cok_hunt.list_army(cl)
        std = cok_hunt.standard_army(army)
        if not std:
            return {"ok": False, "error": "没有可用的标准兵种"}
        # 兵数: 页面给的, 库存不够就按库存
        try:
            want = int(body.get("num") or 0)
        except (TypeError, ValueError):
            want = 0
        a = std[0]
        num = min(want, a["free"]) if want > 0 else min(1000, a["free"])
        if num <= 0:
            return {"ok": False, "error": "没有空闲兵"}
        try:
            r = cok_rally.rally_march(
                cl, tile["index"], a["id"], a.get("speed"), a.get("load"), num,
                slot=slot, monster_id=tile.get("monsterId") or "")
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)[:160]}
        r["index"] = tile["index"]
        r["level"] = tile.get("level")
        r["army_id"] = a["id"]
        r["num"] = num
        if r.get("ok"):
            mins = ""
            try:
                for s in cok_rally.read_rally_slots(cl,
                                                    server_id=self._rally_server_id()):
                    if int(s.get("slot")) == slot:
                        mins = " / 集结 %s 分钟" % s.get("minutes")
                        break
            except Exception:  # noqa: BLE001
                pass
            r["note"] = ("已发起集结(档位 %d%s): 派 %d 个 %s 去打巨型狮鹫"
                         % (slot, mins, num,
                            cok_hunt.army_name(a["id"]) or a["id"]))
        self.daemon.emit("hunt_rally", r)
        return r

    def _game_hunt_start(self, body):
        """用**游戏里的编队**开打: 写回编队索引 + 开游戏自己的自动打怪。

        出征由游戏做(用玩家在游戏里设好的编队), 网页只管开关和监控。
        开游戏队列需要「自动打怪周卡」; 没有周卡就**自动降级**为网页自己
        按可用兵打(用户不用在页面上指定兵种/数量)。
        """
        body = body or {}
        idx = str(body.get("index") or self.settings.get("squadPreset") or "1")
        # ⚠️ 「体力不足自动喝药水」这个开关**也要在这里落盘**(2026-11-17)。
        # 页面点「用游戏编队开打」时并不走 _hunter_start, 以前这个值只存在
        # 前端内存里; 一旦走下面的"没有周卡 → 降级成网页自己打"这条路,
        # _hunter_start 收不到 body 里的 autoStamina, 只能读 settings ——
        # 而 settings 里从来没存过 ⇒ 静默变成 False。
        if body.get("autoStamina") is not None:
            self.settings["huntAutoStamina"] = bool(body.get("autoStamina"))
            try:
                self._save_settings()
            except Exception as e:                              # noqa: BLE001
                _quiet(e, "保存打怪开关")
        cl = self.daemon.client
        try:
            self._ensure_client()
            cl = self.daemon.client
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": "连不上游戏服: %s" % str(e)[:140]}
        # 1) 把编队号写回游戏(槽位索引, 客户端要的就是这个)
        try:
            pf = cok_hunt.save_format(cl, idx)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": "写回编队失败: %s" % str(e)[:140]}
        if pf.get("errorCode"):
            return {"ok": False, "error": "写回编队失败: %s" % pf.get("errorCode")}
        # 2) 开游戏自己的自动打怪
        try:
            r = cok_hunt.set_status(cl, True)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": "开启失败: %s" % str(e)[:140]}
        if r.get("errorCode"):
            # 没有周卡 -> 降级: 网页自己打(按可用兵自动编排)
            return self._fallback_web_hunt(body, idx, r.get("errorCode"))
        return {"ok": True, "index": idx, "mode": "game",
                "note": "已开启游戏里的自动打怪, 用 编队%s" % idx}

    def _fallback_web_hunt(self, body, idx, code):
        """没有「自动打怪周卡」时的降级: 网页自己出征(按可用兵自动编排)。

        页面**不暴露**兵种/数量的输入 —— 兵种由网页按可用量自动挑,
        数量 = min(每兵种派出上限, 该兵可用量)。
        """
        per = int(body.get("num") or self.settings.get("perType") or 5000)
        squads = max(1, min(8, int(body.get("squads") or self.settings.get("squads") or 4)))
        # ⚠️ 同 _hunter_start: body 里给了非法的 mix 就退回设置, 别当 1。
        mix = body.get("mix")
        if mix is None:
            mix = self.settings.get("huntMix")
        try:
            mix = max(1, min(4, int(mix)))
        except (TypeError, ValueError):
            mix = 1
        try:
            cl = self.daemon.client
            army = cok_hunt.read_march(cl)["army"]
        except Exception:  # noqa: BLE001
            army = []
        # 兵种池: 所有有空闲兵的兵种(含活动限定兵种, 单兵种出征实测可行),
        # 同一种兵可以拆成多队 —— 按库存切, 队数上限 = 用户设的并行队伍数。
        # mix>=2 时每队可由**多个同类兵种**混编(标准+标准 ✅ / 活动+活动 ✅,
        # 跨类会被服务端拒, 见 cok_hunt._army_class)。
        plan = cok_hunt.plan_squads(army, per, squads, mix)
        spec = [{"troops": [{"army_id": str(t["army_id"]), "num": int(t["num"])}
                           for t in (s.get("troops") or [])]}
                for s in plan["slots"]]
        spec = [s for s in spec if s.get("troops")]
        if not spec:
            return {"ok": False,
                    "error": "没有可用兵种(全在治疗中?), 也开不了游戏队列(%s)" % code}
        level = int(body.get("level") or self.settings.get("lvLow") or 1)
        r = self._hunter_start({"level": level,
                                "num": per,
                                "maxKills": int(body.get("maxKills") or 0),
                                "squads": squads,
                                "mix": mix,
                                # ⚠️ 把开关透传下去(2026-11-17): 以前这里不带
                                # autoStamina, 降级路径上用户开的"自动喝药水"就丢了。
                                "autoStamina": bool(body.get("autoStamina")
                                                    if body.get("autoStamina") is not None
                                                    else self.settings.get("huntAutoStamina")),
                                "squadSpec": spec})
        if r.get("ok"):
            r["mode"] = "web"
            r["fallback"] = True
            r["note"] = ("没有「自动打怪周卡」(%s), 已改为网页自己打(按可用兵自动编排 %d 队)"
                         % (code, len(spec)))
            if plan.get("short"):
                r["note"] += "｜库存只够这么多, 每队人数已按库存摊薄(你填的 %d 是上限)" % per
        return r

    def _game_hunt_stop(self):
        """停: 关掉游戏里的自动打怪; 网页自建循环在跑的话也一起停。"""
        out = {}
        # ⚠️ **顺序很重要**(2026-11-16 修): 先停网页自建的猎人循环, 再连游戏服
        # 关掉游戏里的队列。
        # 原来先 `_ensure_client()` —— 猎人还在跑, 于是**建了第二条连接**,
        # 服务端立刻把猎人那条踢掉(同账号只保留最新的一条),
        # 表现是"点停止打怪 → 猎人报连接被服务端关闭"。
        try:
            if self._hunter_active():
                out["web"] = self._hunter_stop()
        except Exception as e:  # noqa: BLE001
            out["web"] = {"ok": False, "error": str(e)[:120]}
        try:
            self._ensure_client()
            r = cok_hunt.set_status(self.daemon.client, False)
            out["game"] = {"ok": not r.get("errorCode"),
                           "error": r.get("errorCode") or ""}
        except Exception as e:  # noqa: BLE001
            out["game"] = {"ok": False, "error": str(e)[:120]}
        out["ok"] = True
        out["note"] = "已停止"
        return out

    def _hunt_action(self, body):
        """打野怪写操作: 等级范围 / 部队编成 / 开 / 停。"""
        r = self._hunt_action_raw(body)
        # 写完立刻回读一次, 让页面上的体力/编成/状态立刻生效
        try:
            hunt = self._hunt_state()
        except Exception:
            hunt = None
        if hunt is not None:
            with self.lock:
                self.hunt = hunt
        return r

    # ---------------- 编队预设(对齐游戏的 11 个预设编队) ----------------
    # 客户端 CommonLib/commonBaseFunc.lua GgetFormationCount():
    # 基础 5 个 + SVIP/特效加成, 上限 12; 本工具按 11 个槽位做。
    SQUAD_PRESET_COUNT = 11

    def _squad_presets(self, account_key=None):
        """编队预设(名字 + 编成)。**按账号分桶**存。

        为什么分桶: 游戏里的编成是**每个账号各自**的(服务端按账号存编成),
        A 号读来的编成不能给 B 号用 —— 否则多账号下"读游戏设置"读到的
        和当前号对不上, 正是"数据不对"的另一个来源。

        取值顺序: 当前账号的桶 -> 全局 squadPresets(老数据/未分桶时的回退)。
        """
        key = account_key if account_key is not None else getattr(self, "account_key", "")
        acc = self._squad_preset_store_all()
        if acc:
            # 已经有分桶数据 -> **只**按账号取, 绝不能回退全局
            # (回退会让 A 号的编成出现在 B 号名下, 正是"数据不对"的来源)
            return acc.get(str(key)) or {}
        # 还没有任何分桶(第一次用) -> 回退旧的全局设置
        g = self.settings.get("squadPresets")
        if isinstance(g, str):
            try:
                g = json.loads(g)
            except Exception:  # noqa: BLE001
                g = {}
        raw = g if isinstance(g, dict) else {}
        return raw

    def _squad_preset_store_all(self):
        """整个 squadPresetsAcc 映射(账号id -> 该账号的编队桶)。"""
        acc = self.settings.get("squadPresetsAcc")
        if isinstance(acc, str):
            try:
                acc = json.loads(acc)
            except Exception:  # noqa: BLE001
                acc = {}
        return acc if isinstance(acc, dict) else {}

    def _squad_preset_store(self, account_key=None):
        """当前账号的编队桶(可写)。"""
        key = account_key if account_key is not None else getattr(self, "account_key", "")
        if not key:
            return None
        acc = self._squad_preset_store_all()
        return acc.setdefault(str(key), {})
    def _squad_preset_save(self, idx, spec, name=None, from_game=False,
                           from_game_account=""):
        """把一份编成存进**当前账号**的编队桶。返回 (是否成功, 账号id)。"""
        key = getattr(self, "account_key", "") or ""
        if not key:
            return False, ""
        try:
            i = int(idx)
        except (TypeError, ValueError):
            return False, key
        acc = self._squad_preset_store_all()
        bucket = acc.setdefault(str(key), {})
        bucket[str(i)] = {
            "name": name or ("编队%d" % i),
            "spec": spec,
            "fromGame": bool(from_game),
            "fromGameAccount": from_game_account or "",
        }
        self.settings["squadPresetsAcc"] = json.dumps(acc, ensure_ascii=False)
        self._save_settings()
        return True, key

    def _squad_preset(self, idx):
        """取某个编队预设: {index, name, spec:[{army_id,num}]}"""
        try:
            i = int(idx)
        except (TypeError, ValueError):
            return None
        raw = self._squad_presets().get(str(i))
        if not isinstance(raw, dict):
            return None
        spec = []
        for s in (raw.get("spec") or []):
            if not isinstance(s, dict):
                continue
            aid = str(s.get("army_id") or "").strip()
            if not aid:
                continue
            try:
                n = int(s.get("num") or 0)
            except (TypeError, ValueError):
                n = 0
            if n > 0:
                spec.append({"army_id": aid, "num": n})
        return {"index": i, "name": raw.get("name") or ("编队%d" % i),
                "spec": spec,
                # fromGame: 这份编成是从游戏「自动打怪」面板读来的(而不是手填的)
                "fromGame": bool(raw.get("fromGame")),
                "fromGameAccount": raw.get("fromGameAccount") or ""}

    def _squad_preset_list(self):
        """给页面的编队下拉用。"""
        out = []
        for i in range(1, self.SQUAD_PRESET_COUNT + 1):
            p = self._squad_preset(i) or {}
            out.append({
                "index": i,
                "name": p.get("name") or ("编队%d" % i),
                "spec": p.get("spec") or [],
                "empty": not p.get("spec"),
                # 来源标记: 读自游戏的编成要能跟手填的区分开
                "fromGame": bool(p.get("fromGame")),
                "fromGameAccount": p.get("fromGameAccount") or "",
            })
        return out

    def _norm_levels(self, key, val):
        """把野怪等级范围归一化成一对合法值, 返回 (lvLow, lvHigh)。

        野怪等级范围在协议里是"下限;上限", 下限大于上限是**非法区间**。
        用户把下限调到 4 而上限还是 1 时, 这里自动把上限一起抬到 4 ——
        而不是把下限压回 1, 免得用户刚输入的值被"吃掉"(页面曾出现 [4]-[1])。
        """
        try:
            lo = int(self.settings.get("lvLow", 1))
            hi = int(self.settings.get("lvHigh", 1))
        except (TypeError, ValueError):
            lo, hi = 1, 1
        try:
            v = int(val)
        except (TypeError, ValueError):
            return lo, hi
        v = max(1, min(30, v))
        if key == "lvLow":
            lo = v
            if hi < lo:
                hi = lo
        else:
            hi = v
            if lo > hi:
                lo = hi
        return lo, hi

    def _set_setting(self, body):
        """保存一项设置(纯本地, 不碰游戏服, 不进操作锁)。"""
        key = str(body.get("key") or "")
        val = body.get("value")
        if not key:
            return {"ok": False, "error": "缺少 key"}
        if key == "automationMode":
            val = str(val or "execute")
            if val not in ("execute", "notify"):
                return {"ok": False, "error": "自动化模式仅支持 execute 或 notify"}
        if key == "automationAlertLevel":
            val = str(val or "failures")
            if val not in ("all", "failures", "off"):
                return {"ok": False, "error": "提醒级别仅支持 all、failures 或 off"}
        if key == "kickReconnectPolicy":
            val = str(val or "backoff")
            if val not in ("backoff", "stop", "immediate"):
                return {"ok": False, "error": "被踢策略仅支持 backoff、stop 或 immediate"}
        if key == "kickReconnectMinutes":
            try:
                val = max(1, min(720, int(val)))
            except (TypeError, ValueError):
                return {"ok": False, "error": "退避分钟数需要 1~720 的整数"}
        if key in ("automationMaxFailures", "automationBackoffMinutes"):
            try:
                val = max(1, min(120, int(val)))
            except (TypeError, ValueError):
                return {"ok": False, "error": "该策略需要有效的数字"}
        if key in ("huntMinStamina", "skyMinPower", "dockMinResourceReserve"):
            try:
                val = max(0, int(val))
            except (TypeError, ValueError):
                return {"ok": False, "error": "该策略需要有效的数字"}
        if key in ("huntStaminaAutoStart", "huntStaminaAutoStop"):
            # 体力阈值: 0 = 那一侧不启用; 上限 = 体力上限(1000)。
            try:
                val = max(0, min(int(cok_hunt.STAMINA_MAX), int(val)))
            except (TypeError, ValueError):
                return {"ok": False,
                        "error": "体力阈值需要 0~%d 的整数" % int(cok_hunt.STAMINA_MAX)}
        if key == "huntAutoStamina":
            # 开关必须落成真正的 bool —— 传字符串 "false"/数字 0 时若原样存,
            # 读的一侧 `bool("false")` 会是 True, 正好反了。
            val = str(val).strip().lower() in ("1", "true", "yes", "on")
        elif key == "huntStaminaAuto":
            # 同上: 体力阈值自动启停的总开关也必须落成真正的 bool。
            val = str(val).strip().lower() in ("1", "true", "yes", "on")
        elif key == "shieldAutoRefresh":
            # 保护罩自动续时总开关: 同样必须落成真正的 bool。
            val = str(val).strip().lower() in ("1", "true", "yes", "on")
        elif key == "shieldAutoRefreshBefore":
            # 阈值: 剩余多少**分钟**就自动续。0 = 不启用那一侧。
            try:
                val = max(0, min(1440, int(val)))
            except (TypeError, ValueError):
                return {"ok": False, "error": "续时阈值需要 0~1440 的整数(分钟)"}
        elif key == "shieldAutoRefreshSlot":
            # 槽位: 0 = 跟随网页开罩用的槽位; 1/2/3 = 指定一键 buff 预设。
            try:
                val = max(0, min(3, int(val)))
            except (TypeError, ValueError):
                return {"ok": False, "error": "槽位需要 0~3 的整数(0=跟随网页开罩槽位)"}
        elif key == "shieldAutoRefreshSpec":
            # 保护罩道具(规格 id): 空 = 用槽位里已配好的道具。
            val = str(val or "").strip()
        elif key == "huntMix":
            # 网页/安卓的兵种覆盖面板写的是**每队几种兵**(1~4 的整数),
            # 不是 {"T4": n} 这种映射 —— 别乱猜, 按整数收。
            try:
                val = max(1, min(4, int(val)))
            except (TypeError, ValueError):
                return {"ok": False, "error": "兵种配比需要 1~4 的整数"}
        # 序号守卫: 前端连续输入会并发 POST, 迟到的旧值不能覆盖新值
        seq = body.get("seq")
        if isinstance(seq, int):
            last = self.settings_seq.get(key, 0)
            if seq < last:
                return {"ok": True, "key": key, "value": self.settings.get(key),
                        "note": "忽略过期写入(seq %d < %d)" % (seq, last)}
            self.settings_seq[key] = seq
        if key in ("lvLow", "lvHigh"):
            lo, hi = self._norm_levels(key, val)
            self.settings["lvLow"] = lo
            self.settings["lvHigh"] = hi
            val = lo if key == "lvLow" else hi
        else:
            self.settings[key] = val
        # ★ 体力阈值互斥调整(2026-11-25): **停止阈值必须小于开启阈值**。
        #   否则会出现"体力刚够开启阈值 ⇒ 开打 ⇒ 同一秒被判低于停止阈值 ⇒
        #   立刻停 ⇒ 下一轮又开"的死循环(每轮都要建连, 白烧流量还互相踢)。
        #   写哪一个就把另一边拉回合法区间, 并在返回值里告诉前端同步输入框。
        _adjusted = {}
        if key in ("huntStaminaAutoStart", "huntStaminaAutoStop"):
            try:
                cur_start = max(0, int(self.settings.get("huntStaminaAutoStart") or 0))
            except (TypeError, ValueError):
                cur_start = 0
            try:
                cur_stop = max(0, int(self.settings.get("huntStaminaAutoStop") or 0))
            except (TypeError, ValueError):
                cur_stop = 0
            if key == "huntStaminaAutoStart":
                if cur_stop > 0 and cur_stop >= cur_start:
                    cur_stop = max(0, cur_start - 1)
                    self.settings["huntStaminaAutoStop"] = cur_stop
                    _adjusted["huntStaminaAutoStop"] = cur_stop
            elif cur_start > 0 and cur_start <= cur_stop:
                cur_start = min(int(cok_hunt.STAMINA_MAX), cur_stop + 1)
                self.settings["huntStaminaAutoStart"] = cur_start
                _adjusted["huntStaminaAutoStart"] = cur_start
        self._save_settings()
        with self.lock:
            if key == "autoShield":
                self.autoshield_enabled = bool(val)
                # ⚠️ 自动开罩靠**服务端推送**(push.world.injured 等),
                # 而推送只在"等待命令响应"期间才会被收到。
                # 按需短连接模式下轮完就断开 → 永远收不到被攻击 → 自动开罩形同虚设。
                # 所以开启自动开罩时自动切到**常驻连接**。
                self.persistent = bool(val) or self.persistent_arg
            if key == "huntStaminaAuto" and val:
                # 用户把「体力阈值自动启停」打开 ⇒ 解除"手动停止"的抑制。
                # (之前手动点过停止 ⇒ 自动逻辑不抢; 现在用户自己开了开关,
                #  说明他要的就是自动循环。)
                self._hunt_manual_stop = False
        if key == "hookURL" and val:
            self.daemon.alert.url = str(val)
        elif key == "hookType" and val:
            self.daemon.alert.kind = str(val)
        return {"ok": True, "key": key, "value": val,
                "settings": {"lvLow": self.settings.get("lvLow"),
                             "lvHigh": self.settings.get("lvHigh"),
                             "huntStaminaAutoStart": self.settings.get("huntStaminaAutoStart"),
                             "huntStaminaAutoStop": self.settings.get("huntStaminaAutoStop")},
                # 有被联动的另一个阈值时告诉前端(输入框要跟着改)
                **({"adjusted": _adjusted} if _adjusted else {}),
                **({"note": ("体力阈值已联动调整: 停止阈值必须小于开启阈值(%s)"
                             % ", ".join("%s=%s" % (k, v)
                                         for k, v in sorted(_adjusted.items())))}
                   if _adjusted else {})}

    def _set_task_config(self, body):
        """运维定时任务:停用/启用 + 覆盖间隔(纯本地, 不碰游戏服, 不进操作锁)。

        只认注册表里真实存在的任务 key,写回 settings 的 taskDisabled /
        taskIntervalOverrides,下一次调度跳(≤_loop_tick)就按新配置评估。
        body: {key, disabled?(bool), every?(int 秒, 0/空=清除覆盖用默认)}
        """
        key = str(body.get("key") or "")
        if key not in _tasks.REGISTRY:
            return {"ok": False, "error": "未知定时任务 %r" % key}
        disabled = self.settings.get("taskDisabled") or []
        if not isinstance(disabled, list):
            disabled = list(disabled) if isinstance(disabled, (tuple, set)) else []
        overrides = self.settings.get("taskIntervalOverrides") or {}
        if not isinstance(overrides, dict):
            overrides = {}
        else:
            overrides = dict(overrides)
        changed = False
        if "disabled" in body:
            want_off = str(body.get("disabled")).strip().lower() in (
                "1", "true", "yes", "on") or body.get("disabled") is True
            if want_off and key not in disabled:
                disabled.append(key)
                changed = True
            elif not want_off and key in disabled:
                disabled = [k for k in disabled if k != key]
                changed = True
        if "every" in body:
            raw = body.get("every")
            if raw in (None, "", 0, "0"):
                if key in overrides:
                    overrides.pop(key, None)
                    changed = True
            else:
                try:
                    sec = int(raw)
                except (TypeError, ValueError):
                    return {"ok": False, "error": "间隔需要正整数秒"}
                # 10s ~ 24h: 下限对齐调度跳(低于一跳没意义), 上限防手滑写成毫秒。
                sec = max(10, min(86400, sec))
                if overrides.get(key) != sec:
                    overrides[key] = sec
                    changed = True
        if changed:
            self.settings["taskDisabled"] = disabled
            self.settings["taskIntervalOverrides"] = overrides
            self._save_settings()
        return {"ok": True, "key": key, "disabled": key in disabled,
                "every": overrides.get(key, int(_tasks.REGISTRY[key].every)),
                "tasks": self._scheduler_tasks()}

    def _hook_test(self, body):
        """发一条测试 webhook(纯本地, 不碰游戏服)。"""
        url = str(body.get("url") or "").strip()
        kind = str(body.get("type") or "generic")
        if not url:
            return {"ok": False, "error": "先填 Webhook URL"}
        # 用独立实例, 不改 daemon 正在用的那个 —— 否则并发轮询时
        # 真实告警会被发到测试地址上
        al = D.Alert(url, kind, ["test"])
        al.push("test", "COK 控制台测试",
                ["这是一条来自 COK 直连控制台的测试消息",
                 "时间 " + time.strftime("%Y-%m-%d %H:%M:%S")])
        if al.last_error:
            return {"ok": False, "error": al.last_error}
        return {"ok": True, "note": "测试已发送到 " + kind}

    def action(self, body):
        act = (body or {}).get("action")
        # 纯本地动作: 不碰游戏服, **不进操作锁**。
        # 否则一轮慢轮询(最长 60 秒)会把"保存设置"也一起堵住。
        if act == "set-setting":
            return self._set_setting(body)
        if act == "set-task-config":
            return self._set_task_config(body)
        if act == "hook-test":
            return self._hook_test(body)
        if act == "automation-recheck":
            # 重新检查只解除某规则的失败退避。下一轮巡检仍会经由全部
            # 安全策略决定是否发起游戏写操作，不能把“重试”变成隐式消耗。
            key = str((body or {}).get("key") or "")
            labels = dict(self.AUTOMATION_RULES)
            if key not in labels:
                return {"ok": False, "error": "未知自动化规则"}
            # 此处只清除本地失败计数和退避，绝不立即执行规则。真正执行仍须
            # 等下一次巡检并经过全部服务端安全策略。
            self._automation_rule(key)["failures"] = 0
            self._automation_record(
                key, "waiting", "已请求重新检查",
                "将在下一次巡检按安全策略重新判断", source="manual", force=True)
            return {"ok": True, "key": key,
                    "note": "已解除失败退避，将在下一次巡检重新检查"}
        # 主动断开: 本地动作(只关连接 / 置离线闸门), **绝不能**走 _action_locked,
        # 否则里面的 _ensure_client 会立刻把连接又建回来。
        if act == "disconnect":
            return self.disconnect()
        # ⚠️⚠️ **打怪的开启/停止必须在两道闸(op_lock + 账号锁)之前处理**
        # (2026-11-20 线上「点开始打怪没反应 / 停止打怪也没反应」):
        # 后台一轮同步(login.init 40~60 秒 + 十几条 watcher)会占着 op_lock,
        # 而轮询线程自己也持有账号锁 —— 这两个按钮排在后面就是 70 秒无响应,
        # HTTP 早就超时了, 页面看着"点了没反应"。
        # 它们本质上都是"立刻受理、后台干活"(启动态/停线程都在锁外), 不该排队。
        if act == "hunt" and str((body or {}).get("op") or "") in (
                "auto-start", "auto-stop"):
            op = str(body.get("op"))
            if op == "auto-start":
                return self._hunter_start(body)
            res = self._hunter_stop(refresh=False)
            # 停止后顺手把网页自己的连接接回来 + 回读体力(后台做, 不阻塞响应)
            def _stop_tail():
                try:
                    lk = self._lock_key()
                    with cok_client.account_lock_retry(timeout=12.0,
                                                       purpose="web-action",
                                                       key=lk):
                        self._ensure_client()
                        hunt = self._hunt_state()
                        if hunt and not hunt.get("error"):
                            with self.lock:
                                self.hunt = hunt
                except Exception:  # noqa: BLE001
                    pass
            try:
                threading.Thread(target=_stop_tail, daemon=True,
                                 name="cok-hunt-stop-tail").start()
            except Exception:  # noqa: BLE001
                pass
            return res
        # 拉背包(login.init, ~45 秒): 放后台线程跑, 请求线程立即返回。
        if act == "bag-refresh":
            if self._hunter_active():
                return {"ok": False,
                        "error": "自动打怪正在占用连接, 先停止打怪再拉背包"}
            with self.lock:
                if self._bag_refreshing:
                    return {"ok": True, "note": "背包正在拉取中(约 45 秒), 请稍候"}
            lk = self._lock_key()
            holder = cok_client.account_holder(lk)
            if holder and ("scan-world" in holder or "auto-hunt" in holder
                           or "hunter" in holder):
                return {"ok": False,
                        "error": "账号正被任务占用(%s), 等它结束后再拉背包"
                                 % holder.split()[-1][:40]}
            with self.lock:
                self._bag_refreshing = True

            # ⚠️ 锁顺序必须和轮询一致: **op_lock → account_lock**。
            # 轮询是 op_lock 外、account_lock 内; 若这里反过来(account 外、op 内)
            # 两者并发就会死锁。_refresh_bag_snapshot 里的 op_lock 是 RLock,
            # 同线程重入, 不会自锁。
            def run():
                try:
                    self._ensure_account()
                    with self.op_lock:
                        with cok_client.account_lock_retry(
                                timeout=12.0, purpose="bag-refresh", key=lk):
                            # ⚠️⚠️ **拉背包前必须重建连接**(2026-11-21 线上根因):
                            #    服务端**只在登录后主动下发一次 init**(整包数据);
                            #    在已经跑了很久的老连接上显式发 login.init,
                            #    服务端**根本不理** ⇒ 白等满超时才失败
                            #    (线上实测 122 秒后 "拉背包失败: 命令 login.init 无响应"),
                            #    而且每轮自动拉背包都会再白等一次, 把整轮同步拖死。
                            # ⇒ 先把老连接丢掉重新登录, 让服务端再发一次 init。
                            try:
                                self._drop_daemon_client()
                            except Exception:  # noqa: BLE001
                                pass
                            self._ensure_client()
                            if self.daemon.client is None:
                                self.daemon.emit("bag_refreshed",
                                                 {"ok": False,
                                                  "error": "连不上游戏服"})
                                return
                            ok, info = self._refresh_bag_snapshot()
                            self.daemon.emit("bag_refreshed", dict(info, ok=ok))
                            # 按需模式: 拉完把连接还给 App
                            if not self.persistent:
                                try:
                                    if self.daemon.client:
                                        self.daemon.client.close()
                                except Exception:
                                    pass
                                self.daemon.client = None
                                with self.lock:
                                    self.connected = False
                except cok_client.AccountBusy as e:
                    self.daemon.emit("bag_refreshed",
                                     {"ok": False, "error": str(e)[:120]})
                except Exception as e:  # noqa: BLE001
                    # ⚠️ 任何失败都必须留下痕迹: 之前这里 emit 完就完了,
                    # 线程静默死掉 -> 页面永远"拉取中…", 日志里连一条都没有
                    # (2026-11-18 服务器实测: 40 分钟 0 条 bag 日志)。
                    _quiet(e, "拉背包线程")
                    self.daemon.emit("bag_refreshed",
                                     {"ok": False, "error": str(e)[:120]})
                finally:
                    with self.lock:
                        self._bag_refreshing = False
            threading.Thread(target=run, name="cok-bag-refresh",
                             daemon=True).start()
            return {"ok": True, "note": "正在拉背包(login.init 约需 45 秒), "
                                        "完成后自动刷新保护罩/药水列表"}
        # 多账号管理: 也都是本地动作(只读写账号库文件 / 清内存态), 不连游戏服。
        if act == "account-switch":
            return self._account_switch(body)
        if act == "account-add-device":
            return self._account_add_device(body)
        if act == "account-remove":
            return self._account_remove(body)
        if act == "account-relabel":
            return self._account_relabel(body)
        # 渠道账号密码登录(多渠道): 纯本地动作, 只对渠道服务器发 HTTP, 不连游戏服。
        if act == "channel-login":
            return self._channel_login(body)
        # 渠道列表(给 UI 的下拉框)
        if act == "channel-list":
            return self._channel_list()
        # 渠道登录第二步: 把用户勾选的小号加入账号库
        if act == "channel-add":
            return self._channel_add(body)
        if act not in GAME_SERVER_ACTIONS:
            # 先判未知操作, 别让"设备没连上"把真正的问题盖住
            return {"ok": False, "error": "未知操作 %r" % act}
        if act == "reconnect" and self.daemon.client is not None:
            # 首轮同步持有 op_lock 时，连接已经完成、只是可选状态仍在读取。
            # 不能让用户的“重新连接”排队等整轮同步，否则移动端会误报超时。
            self.disconnected = False
            # 重连 = 明确要恢复后台在线 -> 清掉**持久**离线意图并落盘,
            # 否则下一轮循环看到 offlineHold 又会把连接关掉, "重连"白点。
            self._set_offline_hold(False)
            # 手动重连 = 立刻就要连 -> 清掉被踢退避窗口, 不必等退避到点。
            with self.lock:
                self._kick_backoff_until = 0.0
            with self.lock:
                self.connected = True
            return {"ok": True, "note": "已连接，正在同步游戏状态"}
        # 操作锁: 串行化对游戏服的写操作; 状态锁只用来改内存字段。
        # 两者分开, 页面在操作进行中照样能读 /api/state。
        with self.op_lock:
            try:
                # 离线预览(假 daemon)不连游戏服, 不该抢真账号的锁
                if getattr(self, "offline_preview", False):
                    result = self._action_locked(act, body)
                    self._record_manual_action(act, result)
                    return result
                # 先把账号确定下来(多账号: 这步才知道该锁哪把账号锁)。
                # _action_locked 里还会再确保连接, 这里只为拿到 account_key。
                self._ensure_account()
                lk = self._lock_key()
                # ⚠️⚠️ **「停止打怪」必须先于账号锁执行**(2026-11-12 修):
                # 打怪线程正持有那把跨进程账号锁, 而"停止"请求如果也去抢锁,
                # 就是**自己等自己** —— 永远拿不到, 页面报
                # 「账号正被占用(同账号只允许一个连接)」, 停止按钮完全失灵。
                # 这里先把猎人停掉(它自己会把锁还回去), 再走正常流程。
                if act == "hunt" and str(body.get("op") or "") == "auto-stop":
                    result = self._hunter_stop(refresh=False)
                    self._record_manual_action(act, result)
                    # 猎人锁**已经还回去了**, 现在可以正常拿锁 ->
                    # 把网页的常驻连接接回来, 并回读一次体力/设置
                    # (失败不影响"已停止"这个结果本身)。
                    try:
                        with cok_client.account_lock_retry(timeout=12.0,
                                                           purpose="web-action",
                                                           key=lk):
                            self._ensure_client()
                            hunt = self._hunt_state()
                            if hunt and not hunt.get("error"):
                                with self.lock:
                                    self.hunt = hunt
                    except Exception:
                        pass
                    return result
                # 跨进程账号锁: 别的进程(命令扫描/采集)正在用这个账号就跳过
                #
                # ⚠️ 用 `account_lock_retry` 而不是 `account_lock`(2026-11-16):
                # 后台轮询线程是**本进程**的另一个线程, 它拿着锁做一轮同步时,
                # 用户点「重连」会被自己人挡下 -> 报「账号正被占用」,
                # 而用户明明看到所有连接都已断开(线上反馈)。
                # retry 版会先看持有者: 是自己人(短时占用)就退避重试,
                # 是自动打怪/全图扫描(长时独占)才立刻失败并给明确提示。
                with cok_client.account_lock_retry(timeout=12.0,
                                                   purpose="web-action", key=lk):
                    result = self._action_locked(act, body)
                    self._record_manual_action(act, result)
                    return result
            except cok_client.AccountBusy as e:
                holder = cok_client.account_holder(self._lock_key())
                if "scan-world" in holder:
                    return {"ok": False,
                            "error": "全图扫描正在占用账号, 请先在「玩家坐标」卡点「停止扫描」"}
                if "auto-hunt" in holder or "hunter" in holder:
                    return {"ok": False,
                            "error": "自动打怪正在占用账号, 请先「停止自动打怪」再操作"}
                return {"ok": False, "error": str(e)}
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "error": str(e)[:200]}
            finally:
                if not self.persistent:
                    # 按需模式: 操作完立刻把账号还给 App
                    try:
                        if self.daemon.client:
                            self.daemon.client.close()
                    except Exception:
                        pass
                    self.daemon.client = None
                    with self.lock:
                        self.connected = False
        return {"ok": False, "error": "未知操作 %r" % act}

    def _action_locked(self, act, body):
        """已持有 op_lock 和跨进程账号锁, 真正去连游戏服执行操作。"""
        self._ensure_client()
        if act == "sign":
            self.daemon.auto_sign(self.daemon.ctx())
            return {"ok": True, "note": "已触发签到"}
        if act == "claim":
            self.daemon.claim(self.daemon.ctx())
            return {"ok": True, "note": "已触发领奖"}
        if act == "assist-onekey":
            # costly=True = 和游戏里点按钮一样, 连要烧金币道具的项一起跑
            return self._assist_onekey(costly=bool(body.get("costly")))
        if act == "reconnect":
            # 重连 = 明确要连 -> 解除"主动断开"闸门, 否则循环会立刻又把它关掉
            self.disconnected = False
            # 同时清掉**持久**离线意图并落盘 —— 这是唯一"恢复后台在线"的入口。
            self._set_offline_hold(False)
            # 手动重连 = 立刻就要连 -> 清掉被踢退避窗口, 不必等退避到点。
            with self.lock:
                self._kick_backoff_until = 0.0
            # 必须经由当前引擎的账号解析路径连接。渠道账号入库后不能绕开
            # _ensure_account，否则会错误回退到设备账号或启动时的默认账号。
            self._ensure_account()
            self._connect_game_server()
            with self.lock:
                self.connected = True
            return {"ok": True, "note": "已重连"}
        if act == "autoshield":
            with self.lock:
                self.autoshield_enabled = bool(body.get("enabled"))
            return {"ok": True, "enabled": self.autoshield_enabled}
        if act == "shield":
            if body.get("op") == "test-trigger":
                # 调试: 伪造一条"被攻击"推送, 走一遍自动开罩的完整链路
                # (推送 → 判定 → onekeybuff.use → 复核 → 事件)。
                # 不用真被打就能验证; 罩不在的时候**会真的消耗一个保护罩道具**。
                cli = self.daemon.client
                if cli is None:
                    return {"ok": False, "error": "还没有连接游戏服"}
                cli.pushes.append({"__cmd__": "push.world.injured", "__params__": {}})
                self.daemon.autoshield(self.daemon.ctx())
                return {"ok": True, "shield_end_ms": self.daemon.shield_end_ms,
                        "note": "已注入 push.world.injured 并跑完自动开罩逻辑"}
            slot = int(body.get("slot") or 1)
            cover = int(body.get("coverOld", 1))
            spec = str(body.get("spec") or "").strip()
            # 自动开罩沿用**你手动开罩用的槽位**
            # (否则自动路径永远用 CLI 默认的 1 号槽, 你在页面换槽位它不知道)
            try:
                self.daemon.args.shield_slot = slot
            except Exception:  # noqa: BLE001
                pass
            notes = []
            # 指定了规格 -> 先把槽位写成该道具, 再 use
            # (槽位为空时 onekeybuff.use 会**静默失败**: 不报错也不生效)
            if spec:
                sr = self._shield_set_slot(slot, spec)
                if not sr.get("ok"):
                    return {"ok": False,
                            "error": "写保护罩槽位失败(道具 %s)" % spec}
                notes.append("槽位 %d 已设为 %s" % (slot, spec))
            r = self.daemon.client.call("onekeybuff.use",
                                        {"type": slot, "coverOld": cover})
            p = r.get("__params__") or {}
            end = p.get("shieldEndTime")
            if end:
                self.daemon.shield_end_ms = int(end)
            elif not self.daemon.shield_end_ms:
                # 既没有新的到期时间, 也没有旧状态 -> 说明根本没开成
                return {"ok": False,
                        "error": ("开罩失败: 槽位 %d 没有可用的保护罩道具"
                                  "(服务端不报错, 只是不生效)") % slot,
                        "slot": slot, "notes": notes}
            self.daemon.emit("shield_manual", {"slot": slot, "spec": spec,
                                              "result": p})
            return {"ok": True, "slot": slot,
                    "shieldEndTime": self.daemon.shield_end_ms,
                    "coverOld": cover, "notes": notes,
                    "result": p}
        if act == "speedup":
            return self._speedup(body)
        if act == "queues":
            return {"ok": True, "queues": self.snapshot()["queues"]}
        if act == "shieldslots":
            return dict(self._shield_slots(), ok=True)
        if act == "dock":
            # 港口(码头航海贸易)
            sub = body.get("op") or "read"
            if sub == "read":
                st = cok_dock.read_dock(self.daemon.client)
                # 码头宝箱: 数据在 init 推送里, 一起读出来(否则第一格还是"空载")
                try:
                    st["cargo"] = cok_dock.read_cargo(self.daemon.client)
                except Exception:  # noqa: BLE001
                    st["cargo"] = {"ok": False}
                self._set_dock_state(st)
                if _is_dock_disabled(st.get("errorCode")):
                    self.dock_disabled = True
                return dict(st, ok=st.get("ok", True))
            if sub == "reward":
                # 领取前先记下"哪些船本来可领", 领取后对比出"哪些没领到"
                try:
                    before = cok_dock.read_dock(self.daemon.client)
                except Exception:
                    before = {}
                pending = [s.get("uuid") for s in (before.get("rewardable") or [])]
                r = cok_dock.one_key_reward(self.daemon.client)
                st = cok_dock.read_dock(self.daemon.client)
                self._set_dock_state(st)
                self.daemon.emit("dock_reward", r)
                # 领到的明细(带中文名)
                rewards = []
                for g in (r.get("rewards") or []):
                    iid = g.get("itemId") or ""
                    rewards.append({
                        "itemId": iid,
                        "name": self._tr_item(iid) or ("道具 " + iid),
                        "addNum": g.get("addNum"),
                        "uuid": g.get("uuid"),
                    })
                if r.get("ok"):
                    self._record_task_completion(
                        "dock_reward", len(pending),
                        "港口船只奖励 " + (", ".join(self._reward_text(r.get("rewards") or [])) or "奖励"))
                # 码头宝箱(第一格)也要领 —— 它是"可领取的奖励"里最容易漏掉的一项
                cargo_res = None
                cargo_note = ""
                try:
                    cg = cok_dock.read_cargo(self.daemon.client)
                    if cok_dock.cargo_claimable(cg, self._server_now_ms()):
                        cargo_res = cok_dock.claim_cargo(self.daemon.client)
                        if cargo_res.get("ok"):
                            for g in (cargo_res.get("rewards") or []):
                                iid = str(g.get("itemId") or "")
                                rewards.append({
                                    "itemId": iid,
                                    "name": self._tr_item(iid) or ("道具 " + iid),
                                    "addNum": g.get("count"),
                                    "uuid": g.get("uuid"),
                                    "from": "码头宝箱",
                                })
                            cargo_note = "码头宝箱 " + (", ".join(
                                self._reward_text(cargo_res.get("rewards") or [])) or "已领取")
                            self._record_task_completion("dock_cargo_reward", 1, cargo_note)
                            self.daemon.emit("dock_cargo_reward", cargo_res)
                        else:
                            cargo_note = ("码头宝箱还没到时间"
                                          if cargo_res.get("errorCode") == cok_dock.CARGO_NOT_READY
                                          else "码头宝箱领取失败(%s)" % (
                                              cargo_res.get("errorCode") or cargo_res.get("error") or "未知"))
                    else:
                        cargo_note = "码头宝箱还在倒计时"
                except Exception as e:  # noqa: BLE001
                    cargo_note = "码头宝箱领取失败: %s" % str(e)[:80]
                try:
                    st["cargo"] = cok_dock.read_cargo(self.daemon.client)
                except Exception:  # noqa: BLE001
                    pass
                # 没领到的: 领取后仍然是"可领奖"的船
                still = [s for s in (st.get("rewardable") or [])
                         if not pending or s.get("uuid") in pending]
                unclaimed = [{"uuid": s.get("uuid"),
                              "state_text": s.get("state_text"),
                              "itemId": s.get("itemId")} for s in still]
                # 记住这次领取结果, 刷新页面后仍能看到"领了多少 / 哪些没领到"
                st = dict(self.dock_state or st)
                st["last_reward"] = {
                    "at": int(time.time()),
                    "count": r.get("count"),
                    "pending": len(pending),
                    "rewards": rewards,
                    "unclaimed": unclaimed,
                    "cargo": cargo_note,
                }
                self._set_dock_state(st)
                return {
                    "ok": r.get("ok") or bool(cargo_res and cargo_res.get("ok")),
                    "errorCode": r.get("errorCode"),
                    "errorText": self._err_text(r.get("errorCode")),
                    "error": r.get("error"),
                    "family": r.get("family") or st.get("family"),
                    "count": r.get("count"),
                    "rewards": rewards,
                    "pending": len(pending),
                    "unclaimed": unclaimed,
                    "cargo": cargo_note,
                    "ships": st.get("ships"),
                }
            if sub == "send":
                r = cok_dock.one_key_send(self.daemon.client)
                st = cok_dock.read_dock(self.daemon.client)
                self._set_dock_state(st)
                self.daemon.emit("dock_send", r)
                return {"ok": r.get("ok"), "errorCode": r.get("errorCode"),
                        "error": r.get("error"),
                        "family": r.get("family") or st.get("family"),
                        "count": r.get("count"),
                        "ships": st.get("ships")}
            return {"ok": False, "error": "未知港口操作 %r" % sub}
        if act == "sky":
            # 天空之境(TheHeavens): 一键探索 / 一键领取
            sub = body.get("op") or "read"
            fam = (self.sky_state or {}).get("family")
            if sub == "read":
                st = cok_sky.read_sky(self.daemon.client)
                with self.lock:
                    self.sky_state = st if isinstance(st, dict) else {}
                    if not st.get("ok"):
                        self.sky_disabled = True
                return dict(st, ok=st.get("ok", False))
            if sub == "reward":
                r = cok_sky.get_reward(self.daemon.client, family=fam)
                st = cok_sky.read_sky(self.daemon.client, family=fam)
                with self.lock:
                    self.sky_state = st if isinstance(st, dict) else {}
                self.daemon.emit("sky_reward", r)
                if r.get("ok"):
                    self._record_sky_reward(r, source="manual")
                rewards = []
                for g in (r.get("rewards") or []):
                    iid = str(g.get("itemId") or "")
                    rewards.append({
                        "itemId": iid,
                        "name": self._tr_item(iid) or ("道具 " + iid),
                        "count": g.get("count"),
                        "uuid": g.get("uuid"),
                    })
                return {
                    "ok": r.get("ok"),
                    "errorCode": r.get("errorCode"),
                    "errorText": self._err_text(r.get("errorCode")),
                    "error": r.get("error"),
                    "family": r.get("family") or fam,
                    "count": r.get("count"),
                    "rewards": rewards,
                }
            if sub == "explore":
                # 探索固定一次: 不再有"次数"设置, 点一下就探索一次。
                r = cok_sky.explore(self.daemon.client, num=1, family=fam)
                st = cok_sky.read_sky(self.daemon.client, family=fam)
                with self.lock:
                    self.sky_state = st if isinstance(st, dict) else {}
                self.daemon.emit("sky_explore", r)
                if r.get("ok"):
                    self._record_task_completion(
                        "sky_explore", 1, "天空之境探索")
                # 被拒时, 用刚读到的状态补充一条可能的原因(仅提示, 不是拦截)
                hint = ""
                if not r.get("ok") and isinstance(st, dict) and st.get("explore_reason"):
                    hint = st.get("explore_reason")
                return {
                    "ok": r.get("ok"),
                    "errorCode": r.get("errorCode"),
                    "errorText": self._err_text(r.get("errorCode")),
                    "error": r.get("error"),
                    "hint": hint,
                    "family": r.get("family") or fam,
                    "num": r.get("num"),
                    "state": (st or {}).get("state"),
                    "state_text": (st or {}).get("state_text"),
                }
            return {"ok": False, "error": "未知天空之境操作 %r" % sub}
        if act == "alliance":
            # 联盟: 科技树/任务板/捐献/使命/商店
            # 读是只读; 写(接任务/领奖/求助/捐献)都是**真副作用**,
            # 必须由用户在页面上显式点, 不做自动。
            cli = self.daemon.client
            if cli is None:
                return {"ok": False, "error": "还没有连接游戏服"}
            sub = body.get("op") or "read"
            try:
                if sub == "read":
                    self._alliance_tick(cli, force=True)
                    return {"ok": True, "view": self._alliance_view()}
                if sub == "accept":
                    r = cok_alliance.accept_task(cli, body.get("taskUid"))
                elif sub == "accept-all":
                    r = cok_alliance.accept_tasks(cli, body.get("limit"))
                elif sub == "award":
                    r = cok_alliance.award_task(cli, body.get("taskUid"))
                elif sub == "help":
                    r = cok_alliance.call_help(cli, body.get("queueId"),
                                               body.get("qType") or 0)
                elif sub == "help-all":
                    r = cok_alliance.help_all(cli)
                elif sub == "donate":
                    sid = body.get("scienceId")
                    sci = (self.alliance_state or {}).get("science") or {}
                    if not sid:
                        # ⚠ 2026-11-26: 不再只认"在研"那一个科技 ——
                        #   科技树里每个科技都有独立进度条, 按优先级挑一个没攒满的。
                        targets = cok_alliance.donate_targets(sci)
                        sid = (targets[0].get("scienceId") if targets else "") or ""
                    # 前置条件自己先判一遍: 目标科技已攒满进度时,
                    # 服务端只会回 E100126(该科技已进入可研究状态),
                    # 不如直接说清楚原因。
                    reason = ""
                    for s in (sci.get("list") or []):
                        if str(s.get("scienceId")) == str(sid):
                            if s.get("full"):
                                reason = "该科技进度已攒满(已是可研究状态), 无法继续捐献"
                            break
                    if not sid:
                        reason = "当前没有可捐献的联盟科技(都已攒满进度)"
                    if reason:
                        return {"ok": False, "error": reason,
                                "errorText": reason,
                                "view": self._alliance_view()}
                    tier = body.get("tier") or \
                        str(self.settings.get("allianceDonateTier") or "random")
                    if tier == "random":
                        # 随机挑一个当前开放的档位(和自动捐献同一套规则)
                        panel = cok_alliance.read_donate_panel(cli, sid)
                        tiers = cok_alliance.available_tiers(panel)
                        pick = cok_alliance.pick_tier(tiers, "random")
                        tier = (pick or {}).get("key") or "low"
                    r = cok_alliance.donate(cli, sid, tier)
                elif sub == "sign-in":
                    # 联盟签到(alliance.signIn.reward, 无参)
                    st = cok_alliance.read_sign_in(cli)
                    if st.get("signed"):
                        return {"ok": True, "error": "",
                                "result": {"count": 0, "already": True},
                                "note": "今天已经签过了(连续 %s 天)" % st.get("days"),
                                "view": self._alliance_view()}
                    r = cok_alliance.claim_sign_in(cli)
                elif sub == "donate-auto":
                    # 手动跑一轮"自动捐献": 轮流给所有未满的联盟科技捐
                    r = cok_alliance.auto_donate(
                        cli,
                        tier_mode=str(body.get("tier")
                                      or self.settings.get("allianceDonateTier")
                                      or "random"),
                        max_iter=int(body.get("limit")
                                     or self.settings.get("allianceDonateMax") or 20))
                    r = {"ok": bool(r.get("acted")) or bool(r.get("ok")),
                         "errorCode": None,
                         "error": r.get("stop") or "",
                         "acted": r.get("acted") or [],
                         "results": r.get("results") or [],
                         "skipped": r.get("skipped") or [],
                         "targets": r.get("targets") or 0,
                         "accepted": r.get("accepted") or 0,
                         "rejected": r.get("rejected") or 0,
                         "cooldown": bool(r.get("cooldown")),
                         "done": r.get("done"),
                         "capReached": r.get("capReached")}
                else:
                    return {"ok": False, "error": "未知联盟操作 %r" % sub}
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "error": str(e)[:200]}
            # 写完立刻回读一次, 让页面显示最新状态
            self._alliance_tick(cli, force=True)
            view = self._alliance_view()
            code = r.get("errorCode")
            return {
                "ok": bool(r.get("ok")),
                "errorCode": code,
                "errorText": cok_alliance.ERROR_TEXT.get(str(code or ""), ""),
                "error": r.get("error") or "",
                "result": {k: v for k, v in r.items()
                           if k not in ("ok", "errorCode", "error")},
                "view": view,
            }
        if act == "welfare":
            # 福利中心(每日好礼 / 龙之馈赠)
            sub = body.get("op") or "read"
            if sub == "claim":
                cli = self.daemon.client
                if cli is None:
                    return {"ok": False, "error": "还没有连接游戏服"}
                try:
                    st = cok_welfare.read_all(cli)
                    acted = self._welfare_claim(cli, st, tag="welfare_claim")
                    try:
                        st = cok_welfare.read_all(cli)
                    except Exception as e:
                        _quiet(e, "福利重读状态")
                    with self.lock:
                        self.welfare_state = st
                    return {"ok": True, "acted": acted, "view": self._welfare_view()}
                except Exception as e:  # noqa: BLE001
                    return {"ok": False, "error": str(e)[:200]}
            # read: 只读状态, 不领
            self._welfare_tick()
            return {"ok": True, "view": self._welfare_view()}
        if act == "hunt":
            return self._hunt_action(body)
        if act == "score":
            # 积分商城(右键菜单 -> 积分商城 -> 积分好礼): 积分任务奖励
            cli = self.daemon.client
            if cli is None:
                return {"ok": False, "error": "还没有连接游戏服"}
            sub = body.get("op") or "read"
            if sub == "read":
                st = cok_scoremall.read_score_mall(cli)
                if isinstance(st, dict) and self.score_state.get("last_claim"):
                    st["last_claim"] = self.score_state.get("last_claim")
                with self.lock:
                    self.score_state = st if isinstance(st, dict) else {}
                return dict(self._score_view(), ok=bool(st.get("ok")),
                            errorText=self._err_text(st.get("errorCode")))
            if sub in ("claim", "claim-all"):
                pre = cok_scoremall.read_score_mall(cli)
                if not pre.get("ok"):
                    with self.lock:
                        self.score_state = pre
                    return {"ok": False, "error": pre.get("error") or "积分商城读取失败",
                            "errorCode": pre.get("errorCode"),
                            "errorText": self._err_text(pre.get("errorCode")),
                            "keys": pre.get("keys")}
                if sub == "claim" and body.get("taskId"):
                    results = [cok_scoremall.claim_task(cli, body.get("taskId"))]
                    r = {"ok": True, "results": results,
                         "claimed": sum(1 for x in results if x.get("ok")),
                         "failed": sum(1 for x in results if not x.get("ok")),
                         "pending": 1}
                else:
                    r = cok_scoremall.claim_all(cli, state=pre)
                acted = self._score_acted(r)
                if acted:
                    self.daemon.emit("score_claim", {"note": "; ".join(acted)})
                st = cok_scoremall.read_score_mall(cli)
                rewards = []
                for x in r.get("results") or []:
                    for g in x.get("rewards") or []:
                        iid = str(g.get("itemId") or "")
                        rewards.append({"itemId": iid, "num": g.get("num"),
                                        "name": self._tr_item(iid) or ("道具 " + iid if iid else "奖励"),
                                        "taskId": x.get("taskId")})
                fails = [{"taskId": x.get("taskId"),
                          "errorCode": x.get("errorCode"),
                          "errorText": self._err_text(x.get("errorCode")),
                          "error": x.get("error")}
                         for x in r.get("results") or [] if not x.get("ok")]
                if isinstance(st, dict):
                    st["last_claim"] = {"at": int(time.time()), "pending": r.get("pending", 0),
                                        "claimed": r.get("claimed", 0), "rewards": rewards,
                                        "fails": fails}
                with self.lock:
                    self.score_state = st if isinstance(st, dict) else {}
                return {"ok": True, "pending": r.get("pending", 0),
                        "claimed": r.get("claimed", 0), "failed": r.get("failed", 0),
                        "rewards": rewards, "fails": fails, "acted": acted,
                        "view": self._score_view()}
            if sub == "list-malls":
                # 读取所有商城商品(供页面配置自动购买)
                results = {}
                for mid in cok_mall.MALLS:
                    st = cok_mall.list_mall(cli, mid)
                    results[mid] = st
                    with self.lock:
                        self.mall_states[mid] = st if isinstance(st, dict) else {}
                return {"ok": True, "malls": results, "view": self._mall_view()}
            if sub == "buy-mall":
                # 手动购买单个商城商品
                mall_id = body.get("mallId")
                target_id = body.get("targetId")
                if not mall_id or not target_id:
                    return {"ok": False, "error": "缺少 mallId 或 targetId"}
                num = int(body.get("num") or 1)
                r = cok_mall.buy_mall_item(cli, mall_id, target_id, num=num,
                                           force_buy=int(body.get("forceBuy") or 0))
                if r.get("ok"):
                    self.daemon.emit("mall_buy", {"note": "手动购买 mall %s target %s" % (mall_id, target_id)})
                # 重读该商城状态
                try:
                    st = cok_mall.list_mall(cli, mall_id)
                    with self.lock:
                        self.mall_states[mall_id] = st if isinstance(st, dict) else {}
                except Exception as e:
                    _quiet(e, "商城购买后重读")
                return {"ok": bool(r.get("ok")),
                        "errorCode": r.get("errorCode"),
                        "error": r.get("error"),
                        "errorText": self._err_text(r.get("errorCode")),
                        "goodsObj": r.get("goodsObj"),
                        "currObj": r.get("currObj"),
                        "view": self._mall_view()}
            if sub == "set-mall-auto-buy":
                # 保存自动购买配置: {mallId: [{targetId,name,period,maxPrice,num,enabled}]}
                cfg = body.get("config") or {}
                if not isinstance(cfg, dict):
                    return {"ok": False, "error": "config 必须是对象 {mallId: [items]}"}
                clean = self._clean_mall_auto_buy(cfg)
                self.mall_auto_buy = clean
                # 落盘, 与 act=="mall" 那条路径保持一致(写的是同一份内存)。
                self.settings["mallAutoBuy"] = clean
                self._save_settings()
                return {"ok": True, "config": clean, "view": self._mall_view()}
            return {"ok": False, "error": "未知积分商城操作 %r" % sub}
        if act == "mall":
            # 商城统一接口: 读取/购买/配置自动购买
            # ⚠️ 强制重建连接: daemon 轮询结束后会 close daemon.client（ondemand 模式）,
            # 留下死连接。不重建的话 mall.data 全部 Broken pipe。
            self._drop_daemon_client()
            self._ensure_client()
            cli = self.daemon.client
            if cli is None:
                return {"ok": False, "error": "还没有连接游戏服"}
            sub = body.get("op") or "read"
            if sub == "list-malls":
                results = {}
                for mid in cok_mall.MALLS:
                    st = cok_mall.list_mall(cli, mid)
                    results[mid] = st
                    with self.lock:
                        self.mall_states[mid] = st if isinstance(st, dict) else {}
                    # 连接断了就停止后续商城读取, 把 daemon.client 置 None 让下次重连
                    err = (st or {}).get("error") or ""
                    if any(s in err for s in ("连接被服务端关闭", "Broken pipe", "已收 0/3", "timed out", "timeout")):
                        try:
                            if cli is not None:
                                cli.close()
                        except Exception:
                            pass
                        if self.daemon.client is cli:
                            self.daemon.client = None
                        break
                return {"ok": True, "malls": results, "view": self._mall_view()}
            if sub == "buy-mall":
                mall_id = body.get("mallId")
                target_id = body.get("targetId")
                if not mall_id or not target_id:
                    return {"ok": False, "error": "缺少 mallId 或 targetId"}
                num = int(body.get("num") or 1)
                r = cok_mall.buy_mall_item(cli, mall_id, target_id, num=num,
                                           force_buy=int(body.get("forceBuy") or 0))
                if r.get("ok"):
                    self.daemon.emit("mall_buy", {"note": "手动购买 mall %s target %s" % (mall_id, target_id)})
                else:
                    # 购买失败时, 服务端可能已断开连接(某些错误码如 350173 已下架/已达上限)
                    # 把 daemon.client 置 None, 强制下次 _ensure_client 重连
                    try:
                        cli.close()
                    except Exception:
                        pass
                    if self.daemon.client is cli:
                        self.daemon.client = None
                try:
                    if cli is not None and self.daemon.client is cli:
                        st = cok_mall.list_mall(cli, mall_id)
                        with self.lock:
                            self.mall_states[mall_id] = st if isinstance(st, dict) else {}
                except Exception as e:
                    _quiet(e, "商城购买后重读")
                return {"ok": bool(r.get("ok")),
                        "errorCode": r.get("errorCode"),
                        "error": r.get("error"),
                        "errorText": self._err_text(r.get("errorCode")),
                        "goodsObj": r.get("goodsObj"),
                        "currObj": r.get("currObj"),
                        "view": self._mall_view()}
            if sub == "set-mall-auto-buy":
                cfg = body.get("config") or {}
                if not isinstance(cfg, dict):
                    return {"ok": False, "error": "config 必须是对象 {mallId: [items]}"}
                clean = self._clean_mall_auto_buy(cfg)
                self.mall_auto_buy = clean
                # 落盘: 写进 settings(DB 权威 + 文件兜底, 按账号隔离), 跨重启保留。
                # 以前只改内存, 服务一重启(部署/回收)就丢 —— 正是"勾选后刷新又
                # 变未勾选"的根因。
                self.settings["mallAutoBuy"] = clean
                self._save_settings()
                return {"ok": True, "config": clean, "view": self._mall_view()}
            return {"ok": False, "error": "未知商城操作 %r" % sub}
        if act == "locate":
            return self._locate_action(body)
        if act == "refresh-now":
            return self.refresh_now()
        return {"ok": False, "error": "未知操作 %r" % act}

    def _locate_action(self, body):
        """按玩家名字查地图坐标。

        两条路径:
          1. **本地索引**(map-index.json) —— 全图扫描建好的, 零消耗零连接。
             「查询坐标」(op=query)**只走这一条**: 命中后可选用一次 world.get
             做实时校验(0.17 秒、不消耗道具), 校验通过就用服务端最新坐标
             (source=index+verified); 校验不通过说明服务端重排过地图、原位置
             已换人, 仍返回索引里的坐标但标记 stale=True 提示可能已迁移。
             索引里没有该玩家时直接返回空结果, 不再消耗「坐标侦查」道具兜底。
          2. **现场扫描**(「扫描附近」, op=scan) —— 用 world.get 扫自己周边一片
             区域建索引(也不消耗道具)。
        """
        name = str(body.get("name") or "").strip()
        uid = body.get("uid")
        sub = body.get("op") or "query"

        # 现场扫描: 用 world.get 扫一片区域建索引(不消耗任何道具)
        if sub == "scan":
            radius = int(body.get("radius") or 60)
            cx = int(body.get("cx") or 0)
            cy = int(body.get("cy") or 0)
            if not cx or not cy:
                # 以**自己**的位置为中心(从队列/概览数据拿不到就认坐标)
                own = self._own_point()
                cx, cy = own
            st = cok_map.scan_area(self.daemon.client,
                                   cx - radius, cy - radius, cx + radius, cy + radius,
                                   step=cok_map.STEP, path=self._index_path(),
                                   own_uid=(getattr(self.args, "account", None) or {}).get("gameUid"))
            self._last_scan_center = (cx, cy)
            idx = cok_map.load_index(self._index_path())
            hits = cok_map.find_players(idx, name, limit=20) if name else []
            return {"ok": True, "source": "scan",
                    "players": hits, "scan": st,
                    "center": {"x": cx, "y": cy},
                    "index_total": len(idx.get("players") or {})}

        # 查询坐标: 仅以全图扫描建立的本地索引为准
        if not name:
            return {"ok": False, "error": "请输入玩家名字"}

        idx = cok_map.load_index(self._index_path())
        hits = cok_map.find_players(idx, name, limit=20)
        if uid:
            hits = [h for h in hits if h.get("uid") == str(uid)] or hits
        index_total = len(idx.get("players") or {})
        index_updated = (idx.get("meta") or {}).get("updated_at")

        if not hits:
            # 索引里没有 -> 让用户先全图扫描, 不再消耗道具兜底
            msg = ("索引为空, 请先执行全图扫描" if index_total == 0
                   else "索引中没有匹配该名字的玩家(可先全图扫描或扫描附近)")
            return {"ok": True, "source": "index", "count": 0, "players": [],
                    "index_total": index_total, "index_updated": index_updated,
                    "message": msg}

        # 命中索引 -> 用一次 world.get 做实时校验(免费, 拿最新坐标)
        cand = hits[0]
        verified = None
        attempted = False
        cx, cy = cand.get("x"), cand.get("y")
        if cx is not None and cy is not None and self.daemon.client:
            attempted = True
            try:
                res = cok_map.fetch_area(self.daemon.client, cx, cy)
                still = [p for p in (res.get("players") or [])
                         if str(p.get("uid")) == str(cand.get("uid"))]
                if still:
                    verified = still[0]
            except Exception:  # noqa: BLE001
                verified = None
                attempted = False  # 网络异常, 没能真正校验

        if verified is not None:
            # 坐标还有效 -> 用服务端给的最新值(比索引新)
            out = [verified] + [h for h in hits[1:] if h.get("uid") != verified.get("uid")]
            return {"ok": True, "source": "index+verified", "count": len(out),
                    "players": out, "stale": False,
                    "index_total": index_total, "index_updated": index_updated}

        # 校验不通过(原位置已换人)或未校验 -> 仍返回索引坐标, 标记可能过期
        msg = ("坐标来自上次扫描, 原位置已换人, 该玩家可能已迁移" if attempted
               else "坐标来自上次扫描(未实时校验)")
        return {"ok": True, "source": "index", "count": len(hits),
                "players": hits, "stale": attempted,
                "index_total": index_total, "index_updated": index_updated,
                "message": msg}


    def _account_holder_self(self):
        """当前账号锁是不是本进程自己拿着。"""
        try:
            return bool(cok_client.account_holder_info(self._lock_key()).get("self"))
        except Exception:
            return False

    # ---------------- 多账号管理 ----------------
    def _accounts_summary(self):
        """账号库概况: 列表 + 当前选中 id(给页面下拉框用)。

        平台模式下(self.owner 非空)**只列自己名下的账号** —— 这是隔离的
        第一道闸: 前端根本拿不到别人的 key, 也就无从越权。
        """
        owner = getattr(self, "owner", "") or None
        try:
            lst = accounts.list_accounts(owner=owner)
        except Exception:  # noqa: BLE001
            lst = []
        try:
            active = accounts.get_active_key(owner=owner)
        except Exception:  # noqa: BLE001
            active = ""
        return {
            "list": lst,
            "active": active,
            # 当前引擎实际在用的账号(可能还没被 active 覆盖, 比如首轮用的设备号)
            "current": self.account_key,
            "current_label": self.account_label,
        }

    def _account_switch(self, body):
        """切换当前账号: 写 active 指针, 清掉旧连接/账号态, 下一轮按新账号重连。"""
        key = str((body or {}).get("key") or "").strip()
        if not key:
            return {"ok": False, "error": "缺少账号 key"}
        # 平台层: 别人的号在这里等于不存在(不报"存在但无权限", 不泄露信息)。
        if getattr(self, "owner", "") and accounts.owner_of(key) != self.owner:
            return {"ok": False, "error": "账号库里没有这个账号: %s" % key}
        if accounts.get_account(key) is None:
            return {"ok": False, "error": "账号库里没有这个账号: %s" % key}
        # 打怪是常驻连接且独占旧账号的锁, 切号会把它晾在半路 —— 先拦住。
        if self._hunter_active():
            return {"ok": False, "error": "自动打怪进行中, 请先停掉打怪再切换账号"}
        if key == accounts.get_active_key(owner=getattr(self, "owner", "") or None) \
                and key == self.account_key:
            return {"ok": True, "note": "已经是当前账号", "active": key}
        try:
            accounts.set_active_key(key, owner=getattr(self, "owner", "") or None)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": "切换失败: %s" % str(e)[:120]}
        # 清空当前连接与账号态, 让下一轮轮询(或下一次操作)按新账号重新解析。
        with self.op_lock:
            try:
                if self.daemon.client:
                    self.daemon.client.close()
            except Exception:  # noqa: BLE001
                pass
            self.daemon.client = None
            with self.lock:
                self.connected = False
                self.args.account = None
                self.account_key = ""
                self.account_label = ""
                self.account_source = ""
                self.account_error = ""
                self.account_note = ""
                # 换号后旧账号的内存快照要清掉, 不然页面会串台显示上一个号的数据
                self.states = {}
                self.hunt = {}
                self.gold = None
                self.dock_state = {}
                self.shield_state = {}
                # ⚠️ 面板级状态也必须清(2026-11-21 服务器实测): 不清的话
                # 切到新号后 60~120 秒内, 页面显示的还是**上一个号**的联盟/
                # 天空/福利/商城数据 —— 因为它们都有分钟级节流, 新号的第一轮
                # 轮询往往落在节流窗口里, 于是旧数据一直挂着。
                self.sky_state = {}
                self.welfare_state = {}
                self.score_state = {}
                self.mall_states = {}
                self.alliance_state = {}
                self.alliance_error = ""
                self.alliance_at = 0.0      # 节流清零 = 新号必拉
                self.alliance_auto = {}
                self.assist_panel = []
                self.assist_panel_at = 0.0
                self.assist_at = 0.0
                self.task_stats = self._load_task_stats()
                self.bag_snapshot = None
                self._bag_auto_at = 0.0
            # 重新解析账号(切数据目录 + 定 key); 失败也不致命, 下一轮还会再试
            try:
                self._ensure_account()
            except Exception:  # noqa: BLE001
                pass
        return {"ok": True, "active": key,
                "label": self.account_label or key,
                "note": "已切换账号, 正在用新账号重新连接"}

    def _account_add_device(self, body):
        """把**设备上的账号**读进账号库(需要 root 的 adb)。

        手机上可能装了**多个渠道包**(海尔果盘 / 果盘国服 ...), 每个包一个号。
        默认把设备上**所有** COK 包的账号都加进来; 也可以用 body.package 指定单个包。

        每个包会读**两个**角色:
          * 当前号(platformUid / game_uid)
          * **上一个号**(游戏切号时留在 prefs 的 original_account_* 里) ——
            它的平台 token 从渠道 SDK 的角色信息取, 所以**登过的号都能捞回来, 不用密码**。
        pf 是**每账号**字段且服务端会校验, 这里用**登录实测**确定(可 body.noProbe 关闭)。
        """
        body = body or {}
        want = str(body.get("package") or "").strip()
        pkgs = []
        if want:
            pkgs = [want]
        else:
            try:
                import cok_account as _ca
                pkgs = _ca.list_packages()
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "error": "读设备包列表失败: %s" % str(e)[:140]}
            if not pkgs:
                pkgs = [cok_account.PKG]
        added, skipped = [], []
        for pkg in pkgs:
            cands = []
            try:
                cands.append(("当前号", load_account(pkg)))
            except Exception as e:  # noqa: BLE001
                skipped.append("%s: 读取失败(%s)" % (pkg, str(e)[:60]))
            try:
                import cok_account as _ca2
                prev = _ca2.load_previous_account(pkg)
                if prev:
                    cands.append(("上一个号", prev))
            except Exception:  # noqa: BLE001
                pass
            for tag, acc in cands:
                missing = account_missing_fields(acc)
                if missing:
                    skipped.append("%s[%s]: 账号不完整(缺 %s)"
                                   % (pkg, tag, ",".join(missing)))
                    continue
                pf_ok = False
                if not body.get("noProbe"):
                    try:
                        pf_ok, pf = accounts.probe_pf(acc)
                    except Exception as e:  # noqa: BLE001
                        pf_ok, pf = False, None
                        skipped.append("%s[%s]: pf 实测跳过(%s)"
                                       % (pkg, tag, str(e)[:60]))
                    if pf_ok:
                        acc["pf"] = pf
                        acc["pfVerified"] = True
                    else:
                        acc["pfVerified"] = False
                        skipped.append("%s[%s]: pf 实测失败(保留候选 %s)"
                                       % (pkg, tag, acc.get("pf")))
                try:
                    key = accounts.save_account(acc, owner=getattr(self, "owner", "") or None)
                except Exception as e:  # noqa: BLE001
                    skipped.append("%s[%s]: 入库失败(%s)" % (pkg, tag, str(e)[:60]))
                    continue
                added.append({"key": key,
                              "label": accounts.account_label(accounts.get_account(key)),
                              "package": pkg, "role": tag,
                              "pf": acc.get("pf"), "pfVerified": pf_ok})
        if not added:
            return {"ok": False,
                    "error": "设备上没读到可用账号",
                    "detail": skipped}
        label = str(body.get("label") or "").strip()
        if label and len(added) == 1:
            accounts.set_label(added[0]["key"], label)
        if not accounts.get_active_key(owner=getattr(self, "owner", "") or None):
            accounts.set_active_key(added[0]["key"], owner=getattr(self, "owner", "") or None)
        return {"ok": True, "key": added[0]["key"],
                "added": added, "skipped": skipped,
                "label": accounts.account_label(accounts.get_account(added[0]["key"])),
                "note": "已加入账号库: %s" % ", ".join(a["label"] or a["key"]
                                                    for a in added)}

    def _account_remove(self, body):
        """从账号库删除一个账号(不动它已扫到的数据目录)。"""
        key = str((body or {}).get("key") or "").strip()
        if not key:
            return {"ok": False, "error": "缺少账号 key"}
        if key == self.account_key and self._hunter_active():
            return {"ok": False, "error": "该账号正在打怪, 请先停掉再删除"}
        ok = accounts.remove_account(key, owner=getattr(self, "owner", "") or None)
        # 删的是当前 active, 把指针让给剩下的任意一个
        if ok and key == accounts.get_active_key(owner=getattr(self, "owner", "") or None):
            rest = accounts.list_accounts(owner=getattr(self, "owner", "") or None)
            if rest:
                accounts.set_active_key(rest[0]["key"], owner=getattr(self, "owner", "") or None)
        return {"ok": bool(ok),
                "error": "" if ok else "账号库里没有这个账号",
                "active": accounts.get_active_key(owner=getattr(self, "owner", "") or None)}

    def _account_relabel(self, body):
        """给账号改个显示名。"""
        key = str((body or {}).get("key") or "").strip()
        label = str((body or {}).get("label") or "").strip()
        if not key or not label:
            return {"ok": False, "error": "缺少 key 或 label"}
        if getattr(self, "owner", "") and accounts.owner_of(key) != self.owner:
            return {"ok": False, "error": "账号库里没有这个账号"}
        ok = accounts.set_label(key, label)
        if ok and key == self.account_key:
            self.account_label = label
        return {"ok": bool(ok),
                "error": "" if ok else "账号库里没有这个账号"}

    def _channel_login(self, body):
        """渠道账号密码登录 —— **多渠道分派**。

        body 里带 ``channel``(渠道 id, 如 "guopan" / "x7sy"), 缺省仍是果盘。
        果盘走 :meth:`_channel_login_guopan`(原逻辑一行没改, 零回归);
        其它渠道走档案 -> 协议模块的通用路径。
        """
        body = body or {}
        channel_id = str(body.get("channel") or "guopan").strip() or "guopan"
        if channel_id == "guopan":
            return self._channel_login_guopan(body)
        return self._channel_login_generic(body, channel_id)

    def _channel_list(self):
        """列出所有渠道档案(给网页/安卓的下拉框)。"""
        if cok_channels is None:
            return {"ok": False, "error": "渠道配置模块未加载",
                    "detail": CHANNEL_IMPORT_ERROR}
        out = []
        for p in cok_channels.list_profiles():
            out.append({
                "id": p.id,
                "name": p.name,
                "enabled": bool(p.enabled),
                "note": p.note or "",
                "ready": cok_channels.resolve_protocol(p) is not None,
            })
        return {"ok": True, "channels": out}

    def _channel_proto(self, channel_id):
        """取渠道的协议实现模块; 取不到返回 None。"""
        if cok_channels is None:
            return None
        profile = cok_channels.get_profile(channel_id or "guopan")
        if profile is None:
            return None
        return cok_channels.resolve_protocol(profile)

    def _channel_login_generic(self, body, channel_id):
        """非果盘渠道的登录(档案 -> 协议模块 -> 统一结果)。"""
        if cok_channels is None:
            return {"ok": False, "error": "渠道配置模块未加载(cok_channels.py)",
                    "detail": CHANNEL_IMPORT_ERROR}
        profile = cok_channels.get_profile(channel_id)
        if profile is None:
            return {"ok": False, "error": "未知渠道: %s" % channel_id}
        proto = self._channel_proto(channel_id)
        if proto is None:
            return {"ok": False,
                    "error": "渠道 %s(%s) 的协议模块还没就绪"
                             % (profile.name, profile.id)}
        account = str(body.get("account") or "").strip()
        password = str(body.get("password") or "")
        if not account or not password:
            return {"ok": False, "error": "请填写渠道账号和密码"}
        try:
            res = proto.login(account, password, channel=channel_id,
                              verbose=False)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": "渠道登录请求失败: %s" % str(e)[:160]}
        res = dict(res or {})
        if not res.get("ok"):
            return {"ok": False, "succeeded": False, "channel": channel_id,
                    "error": res.get("errmsg") or "登录失败",
                    "stage": res.get("stage")}
        if not res.get("succeeded"):
            return {"ok": True, "succeeded": False, "channel": channel_id,
                    "channelName": profile.name, "account": account,
                    "note": res.get("errmsg") or "账号或密码不正确"}

        # 身份列表 -> 与果盘一致的结构, 前端那套"勾选加入"直接复用
        lib = {}
        try:
            for a in accounts.list_accounts(owner=getattr(self, "owner", "") or None):
                full = accounts.get_account(a.get("key")) or {}
                if full.get("pfId"):
                    lib[full["pfId"]] = {"key": a.get("key"),
                                         "label": a.get("label") or full.get("label"),
                                         "gameUid": full.get("gameUid")}
        except Exception:  # noqa: BLE001
            lib = {}
        items = []
        for it in (res.get("identities") or []):
            pf_id = str(it.get("pfId") or "")
            m = lib.get(pf_id)
            items.append({
                "perGameId": str(it.get("perGameId") or pf_id),
                "pfId": pf_id,
                "name": it.get("name") or (it.get("perGameId") or pf_id)[:12],
                "hasCharacter": bool(it.get("hasCharacter", True)),
                "serverId": it.get("serverId") or "",
                "inLibrary": bool(m),
                "libraryKey": (m or {}).get("key"),
                "libraryLabel": (m or {}).get("label"),
            })
        # 缓存本次会话(凭据不经过前端)
        sid = secrets.token_urlsafe(9)
        self._chan_sessions[sid] = {
            "at": time.time(),
            "channel": channel_id,
            "account": account,
            "items": {it.get("perGameId"): it for it in items},
        }
        self._chan_sessions_prune()
        note = ("%s登录成功, 列出 %d 个游戏身份。"
                % (profile.name, len(items)))
        if not items:
            note = ("%s登录成功, 但没列出任何游戏身份(%s)。"
                    % (profile.name, res.get("note") or ""))
        return {"ok": True, "succeeded": True, "channel": channel_id,
                "channelName": profile.name, "account": account,
                "pfId": res.get("pfId"), "pf": res.get("pf"),
                "platformToken": res.get("platformToken"),
                "smallAccounts": items, "sessionId": sid, "note": note}

    def _channel_login_guopan(self, body):
        """渠道(果盘)账号密码登录: **纯 PC**, 不依赖设备/模拟器/root。

        三跳(2026-10-29 全部实测通过):
          1. 果盘 HTTP(XXTEA+protobuf): 取 salt -> MD5(salt+密码) -> 登录
             -> 响应带 per-game id(f18.f5) -> 派生 **pfId**(游戏服认的平台身份);
          2. 游戏服 HTTP `gameservice/getserverlist.php`(**按 pfId 解析角色**, 与设备 uuid 无关)
             -> **gameUid / 账号 uuid / 区服 / buildCode**;
          3. 组装凭据 -> 入账号库 -> 网页里切过去直接用。

        所以"用账号密码登录别人在别的设备玩过的号"是**可行的**:
        只要有 pfId, 剩下的凭据游戏服会自己发。
        """
        if channel is None:
            return {"ok": False,
                    "error": "渠道登录模块未加载(cok_channel_login.py 缺失或导入失败): %s"
                             % (CHANNEL_IMPORT_REASON or "未知原因"),
                    "detail": CHANNEL_IMPORT_ERROR}
        account = str((body or {}).get("account") or "").strip()
        password = str((body or {}).get("password") or "")
        if not account or not password:
            return {"ok": False, "error": "请填写渠道账号和密码"}
        try:
            res = channel.channel_login_list_small(account, password, verbose=False)
        except Exception as e:  # noqa: BLE001  网络/协议异常都兜住, 不要让网页 500
            return {"ok": False, "error": "渠道登录请求失败: %s" % str(e)[:160]}
        if not res.get("ok"):
            stage = res.get("stage", "salt")
            if stage == "salt":
                # 取 salt 就失败: 多半是渠道服务器不可达或账号格式不对
                return {"ok": False, "stage": stage,
                        "error": "取 salt 失败(渠道服务器不可达或账号异常)",
                        "resp": res.get("resp")}
            # stage == "login": **业务错**(账号/密码不对), 协议本身是通的 ->
            # 走下面的"协议正常但未通过"分支, 不要误报成"取 salt 失败"
            return {"ok": True, "succeeded": False, "account": account,
                    "stage": stage,
                    "bizCodes": ([res.get("retcode")] if res.get("retcode") is not None
                                 else []),
                    "errmsg": res.get("errmsg"),
                    "note": ("协议走通了(取 salt + 提交登录都成功发出), 但果盘判定登录未通过"
                             " —— %s" % (res.get("errmsg") or "多半是账号或密码不对"))}
        fields = res.get("login_fields") or {}
        retcodes = res.get("login_retcodes") or []
        # 果盘登录是否成功: 顶层业务码 f3.f1==0 为成功。
        # (retcodes 里字段号 1 的那个值就是主返回码; retcode 是它的快捷方式)
        biz_codes = [c for (f, c) in retcodes if f == 1]
        if res.get("retcode") is not None:
            biz_codes = [res.get("retcode")]
        succeeded = (0 in biz_codes)
        if not succeeded:
            return {"ok": True, "succeeded": False,
                    "account": account, "salt": res.get("salt"),
                    "bizCodes": biz_codes,
                    "note": ("协议走通了(取 salt + 提交登录都成功发出), 但果盘判定登录未通过"
                             "——多半是账号或密码不对。业务码: %s" % (biz_codes or "未知"))}
        ident = channel.derive_platform_identity(fields)
        # 小号列表(每个小号 = 一个游戏身份)。已入库的标记出来, 页面默认不勾选。
        items = res.get("smallAccounts") or []
        lib = {}
        try:
            for a in accounts.list_accounts(owner=getattr(self, "owner", "") or None):
                full = accounts.get_account(a.get("key")) or {}
                if full.get("pfId"):
                    lib[full["pfId"]] = {"key": a.get("key"),
                                         "label": a.get("label") or full.get("label"),
                                         "gameUid": full.get("gameUid")}
        except Exception:  # noqa: BLE001
            lib = {}
        for it in items:
            m = lib.get(it.get("pfId"))
            it["inLibrary"] = bool(m)
            it["libraryKey"] = (m or {}).get("key")
            it["libraryLabel"] = (m or {}).get("label")
        # 缓存本次会话(信封 + 小号清单), 供"添加选中"那一步用(凭据不经过前端)
        sid = secrets.token_urlsafe(9)
        self._chan_sessions[sid] = {
            "at": time.time(),
            "account": account,
            "authEnvelope": res.get("authEnvelope"),
            "guopanUid": res.get("guopanUid"),
            "items": {it.get("perGameId"): it for it in items},
        }
        self._chan_sessions_prune()
        note = ("果盘登录成功, 该账号下有 %d 个游戏小号。勾选想加入控制台的, 点「添加选中」。"
                % len(items))
        if not items:
            note = ("果盘登录成功, 但**没列出任何小号**(%s)。"
                    "可能是这个果盘号还没在游戏里开过号。"
                    % (res.get("note") or ""))
        return {"ok": True, "succeeded": True,
                "account": account, "salt": res.get("salt"),
                "bizCodes": biz_codes,
                "pfId": ident.get("pfId"), "pf": ident.get("pf"),
                "platformToken": ident.get("platformToken"),
                "perGameId": ident.get("perGameId"),
                "guopanUid": res.get("guopanUid"),
                "smallAccounts": items, "sessionId": sid,
                "note": note}

    def _chan_sessions_prune(self):
        """清掉过期的渠道登录会话(信封不该长期留在内存里)。"""
        now = time.time()
        for k in [k for k, v in self._chan_sessions.items()
                  if now - v.get("at", 0) > 1800]:
            self._chan_sessions.pop(k, None)

    def _channel_add(self, body):
        """把选中的小号加入账号库(用户挑过之后才写)。"""
        if channel is None:
            return {"ok": False,
                    "error": "渠道登录模块未加载: %s"
                             % (CHANNEL_IMPORT_REASON or "未知原因"),
                    "detail": CHANNEL_IMPORT_ERROR}
        body = body or {}
        sid = str(body.get("sessionId") or "").strip()
        want = [str(x) for x in (body.get("perGameIds") or []) if str(x).strip()]
        label = str(body.get("label") or "").strip()
        sess = self._chan_sessions.get(sid)
        if not sess:
            self._chan_sessions_prune()
            sess = self._chan_sessions.get(sid)
        if not sess:
            return {"ok": False, "error": "会话已过期, 请重新登录"}
        if not want:
            return {"ok": False, "error": "请先勾选要添加的游戏号"}
        added, skipped = [], []
        for per in want:
            it = (sess.get("items") or {}).get(per)
            if not it:
                skipped.append("%s: 不在本次登录列出的小号里" % per)
                continue
            if not it.get("hasCharacter"):
                skipped.append("%s(%s): 游戏服还没有角色, 先在游戏里开号"
                               % (it.get("name") or per, per))
                continue
            try:
                pf_id = str(it.get("pfId") or "")
                # Each selected Guopan game role has its own platform identity.
                # Rebuilding the account without this token produced a login
                # which passed the handshake but whose feature requests were
                # silently ignored by the game server.
                platform_token = pf_id.partition(":")[2]
                # 按会话里的渠道挑协议模块(果盘 -> cok_channel_login,
                # 小七 -> cok_channel_x7sy), 两个模块的 build_account 签名一致。
                proto = self._channel_proto(sess.get("channel") or "guopan")
                if proto is None:
                    skipped.append("%s: 渠道协议模块不可用" % per)
                    continue
                # 测试/嵌入式宿主可能只注入 `cok_web.channel`(老接口, 只提供
                # build_account_from_pf_id)。它优先 —— 否则测试会去调真模块,
                # 真去连游戏服, 结果变成"游戏服没解析出角色"。
                shim = channel if channel is not None else None
                if shim is not None and hasattr(shim, "build_account_from_pf_id"):
                    acc, _gs = shim.build_account_from_pf_id(
                        pf_id, platform_token=platform_token)
                else:
                    acc, _gs = proto.build_account(
                        pf_id, platform_token=platform_token)
            except Exception as e:  # noqa: BLE001
                skipped.append("%s: 解析游戏服凭据失败(%s)" % (per, str(e)[:60]))
                continue
            if acc is None:
                skipped.append("%s: 游戏服没解析出角色" % per)
                continue
            acc["channelAccount"] = sess.get("account")
            # 入库前先看凭据齐不齐: 缺字段的号切过去时只会报
            # "凭据不完整(缺 xxx)" —— 那时用户根本不知道是哪一步缺的。
            # 这里提前记下来, 随添加结果一起回给界面。
            missing = account_missing_fields(acc)
            if missing:
                acc["incompleteFields"] = ",".join(missing)
            try:
                key = accounts.save_account(acc, label=label or None,
                                            owner=getattr(self, "owner", "") or None)
            except Exception as e:  # noqa: BLE001
                skipped.append("%s: 入库失败(%s)" % (per, str(e)[:60]))
                continue
            added.append({"key": key,
                          "label": accounts.account_label(accounts.get_account(key)),
                          "gameUid": acc.get("gameUid"),
                          "roleName": acc.get("roleName") or it.get("name"),
                          "zone": acc.get("zn"),
                          "missing": missing,
                          "signCodeSource": acc.get("signCodeSource") or ""})
        if not added:
            return {"ok": False, "error": "没有可添加的游戏号", "detail": skipped}
        if label and len(added) == 1:
            accounts.set_label(added[0]["key"], label)
        note = "已加入账号库: %s" % ", ".join(a["label"] or a["key"]
                                            for a in added)
        bad = [a for a in added if a.get("missing")]
        if bad:
            note += ("; 但 %s 的凭据不完整(缺 %s) —— 切到它会连不上, "
                     "请检查 signCode 是否取到" % (
                         ", ".join(a["label"] or a["key"] for a in bad),
                         ", ".join(sorted({m for a in bad for m in a["missing"]}))))
        return {"ok": True, "added": added, "skipped": skipped, "note": note}

    # ---------------- 全图扫描(独立进程) ----------------

    def _scan_status(self, idx=None):
        """全图扫描的状态: 在不在跑、进度、健康指标。

        扫描是**独立进程**, 网页重启也不影响它 —— 所以状态靠 pid 文件判断,
        不能只看索引里的 meta.scanning(进程被强杀时那个标志会一直挂着)。
        """
        pid = cok_map.read_scan_pid(self._pid_path())
        alive = False
        if pid:
            try:
                os.kill(pid, 0)
                alive = True
            except OSError:
                alive = False
        if idx is None:
            idx = cok_map.load_index(self._index_path())
        meta = idx.get("meta") or {}
        # ⚠️ **不要在这里写索引**: 扫描器可能正在写同一个文件, 抢 .tmp 会让它崩。
        # "进程没了但 scanning 标志还挂着" 只影响显示(running 用 alive 判断),
        # 真正的清理由扫描器自己的 finally 负责。
        done = int(meta.get("requests_done") or 0)
        total = int(meta.get("requests_total") or 0)
        # ⚠️⚠️ 2026-11-22 交互修复: `meta.scanning` 要等扫描器**第一次进度落盘**
        #   才写(见 `_scan_holds_account` 处注释)—— 扫描刚起来的几十秒里它一直是
        #   False。只认它 ⇒ 页面点完扫描后几十秒内, "扫描中"按钮不置灰、"停止"
        #   不高亮, 用户以为"点了没反应"。
        #   pid 和账号锁却是**启动即拿**: 扫描器一起来就持 `scan-world` 账号锁。
        #   ⇒ 用"锁持有者"这个不滞后的权威信号兜底, 让 running 立刻为真。
        #   ⚠️ 只在进程**还活着**时才探锁: running 本就要求 alive, 进程没了就不必
        #     每轮给锁文件做一次 flock 系统调用(常规轮询里绝大多数时候没在扫)。
        #   启动宽限窗口内直接按"运行中"显示(见 __init__ 处说明), 这段连锁都不用探。
        starting = time.time() < getattr(self, "_scan_starting_until", 0)
        holds = False
        if alive and not meta.get("scanning") and not starting:
            try:
                holds = self._scan_holds_account()
            except Exception:  # noqa: BLE001
                holds = False
        return {
            "running": bool(alive and (meta.get("scanning") or holds or starting)),
            "pid": pid if alive else None,
            "requests_done": done,
            "requests_total": total,
            "percent": round(100.0 * done / total, 1) if total else 0.0,
            "players": len(idx.get("players") or {}),
            "partial": bool(meta.get("partial")),
            "updated_at": meta.get("updated_at"),
            "self_point": meta.get("self_point") or {},
            "mismatched": int(meta.get("mismatched_responses") or 0),
            "dropped": int(meta.get("dropped_out_of_range") or 0),
            "errors": int(meta.get("errors") or 0),
        }

    def _scan_start(self, body):
        """一键启动全图扫描(独立进程, 支持断点续扫)。"""
        # 先把账号定下来: set_data_dir 会把 cok_map.DEFAULT_INDEX 切到该账号目录,
        # 下面的 --out / 备份 / 续扫判断才会落在正确的账号数据目录里。
        self._ensure_account()
        # ⚠️⚠️ **账号 key 和锁 key 是两回事, 不能混用**(2026-11-15 修):
        #   ak = 账号库里的 key(纯 gameUid)   —— 扫描器用它**取凭据 + 定数据目录**
        #   lk = 锁 key(平台模式是 `owner/gameUid`) —— 跨进程**互斥**用
        # 之前这里把 lk 当账号 key 传给了扫描器。平台模式下扫描器会拿
        # "u-xxx/351542128002216" 去账号库找文件(库里存的是 351542128002216.json)
        # -> 找不到 -> 扫描进程**秒退**(日志: "账号库里没有 u-xxx/xxx")
        # -> 页面看着"点了没反应"(其实后端回了"扫描已启动")。
        ak = self.account_key
        lk = self._lock_key()
        st = self._scan_status()
        if st.get("running"):
            return {"ok": False, "error": "扫描已经在跑了 (pid %s)" % st.get("pid")}
        # 自动打怪是常驻连接, 会一直占着账号 —— 扫描起不来
        if self._hunter_active():
            return {"ok": False,
                    "error": "自动打怪正在占用账号连接, 请先停掉打怪再扫描"}
        body = body or {}
        index_path = self._index_path()
        meta = (cok_map.load_index(index_path).get("meta") or {})
        # ⚠️ 先让网页**自己**把账号交出来: 扫描器和后台轮询会互相抢锁
        # (轮询每 5 秒一轮、每轮持锁 2~3 秒), 扫描器用 LOCK_NB 轮询
        # 可能整整 120 秒都抢不到空隙。暂停轮询后扫描器就能稳定拿到锁。
        self._suspend_poll = True
        self._poll_suspend_until = time.time() + 120.0
        # ⚠️ 必须**让出账号连接**: 网页若还挂着常驻连接(自动开罩会自动切常驻),
        # 扫描器再连一次就是同账号双连接 -> 服务端互踢 -> 扫描卡在第一个请求,
        # 页面看着像"点了没反应"(2026-11-15 服务器实测)。
        self._release_account_connection()
        # ⚠️ 只有「上次是**全图**扫描且被中断」才续扫 —— 小范围扫描的断点
        # 落在地图一角, 全图扫描接着它扫会把那一大片漏掉。
        runs = (cok_map.load_history(self._history_path()).get("runs") or [])
        last_full = None
        for r in runs:
            if not int(r.get("radius") or 0):
                last_full = r
                break
        step = int(body.get("step") or 12)
        radius = int(body.get("radius") or 0)
        # ⚠️ fresh / resume / radius **三选一且互斥**:
        #   fresh  = 清空索引从头扫(全图重扫; 旧坐标属于上一次地图布局)
        #   resume = 接着上次的断点继续(索引里已有数据, 不能清)
        #   radius = 只扫自己周围 N 格
        # fresh+resume 一起用 = 清空后又从旧断点开始, 断点之前的区域永远漏掉。
        # 特例: 勾了续扫但断点不可用 -> 三个都不加, 即「不清空、扫全图」(沿用历史行为)。
        want_resume = bool(body.get("resume"))
        do_resume = False
        do_fresh = False
        use_radius = 0
        if want_resume:
            if (radius <= 0 and last_full
                    and last_full.get("status") == "interrupted"
                    and meta.get("partial") and meta.get("next_x") is not None):
                do_resume = True
        elif radius > 0:
            use_radius = radius
        else:
            do_fresh = True
        maxreq = int(body.get("maxRequests") or 0)
        # 限速: 服务端在请求过快时会降速, 匀速反而更快跑完
        dly = float(body.get("delay", 0.25))
        # 扫描前备份现有索引 —— 扫描中途失败不至于毁掉已有数据。
        # 多账号: 备份与日志也落在各自账号目录, 并行时不互相覆盖/穿插。
        data_dir = self._data_dir()
        bak = ""
        try:
            if (os.path.exists(index_path)
                    and os.path.getsize(index_path) > 1024):
                bak = os.path.join(
                    data_dir, "map-index.backup-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
                with open(index_path, "rb") as fi, open(bak, "wb") as fo:
                    fo.write(fi.read())
                self._trim_scan_backups(data_dir)
        except OSError:
            bak = ""
        # 归一化的扫描参数; 桌面端拼成 scan_world.py 的命令行, 安卓端直接喂给 run_scan。
        params = {
            "out": index_path, "account_key": ak, "lock_key": lk, "step": step,
            "resume": do_resume, "fresh": do_fresh, "radius": use_radius,
            "max_requests": maxreq, "delay": dly, "data_dir": data_dir,
            # ⚠️⚠️ 2026-11-22 真因修复: 不传 serverId ⇒ 扫描器用默认 2223。
            #   账号在 2218 区(如 351542128002216)时, world.get 全按 2223 查 ⇒
            #   扫满整图(10201 次)却 0 玩家、连自坐标都记不到(self_point=None)⇒
            #   导出报"索引里还没有玩家"。多账号多区服必须按**本账号**的区服扫。
            "server_id": self._rally_server_id(),
        }
        # ⚠️ 启动方式是**可替换的接缝**: 桌面端 = 独立子进程(_spawn_scanner 默认实现);
        # 安卓端没有可执行的 python, 由 android_entry.py 注入"进程内线程"版本。
        res = self._spawn_scanner(params, bak)
        if (res or {}).get("ok"):
            # 扫描器已 spawn(pid 已写), 但它要**等着拿账号锁**才真正开扫 ——
            # 这几秒 `meta.scanning` 还没写、锁也还没持。撑开启动宽限窗口,
            # 让页面这段时间就按"运行中"���示(按钮立刻置灰/停止高亮),
            # 窗口内 + 进程还活着才算数(见 `_scan_status`)。
            self._scan_starting_until = time.time() + 25.0
        else:
            # 启动失败 -> 把刚才让出去的账号连接**还回去**,
            # 别让控制台为了一个没起来的扫描一直离线(下一轮轮询要等好几分钟)。
            self._scan_starting_until = 0.0
            self._reconnect_account()
        return res

    def _reconnect_account(self):
        """把账号连接接回来(扫描没起来 / 扫描结束后由轮询恢复)。"""
        try:
            with self.op_lock:
                if self.daemon.client is None:
                    self.daemon.connect()
        except Exception:  # noqa: BLE001
            pass

    def _spawn_scanner(self, params, bak):
        """默认(桌面)启动器: 用独立子进程跑 scan_world.py。

        安卓端在 android_entry.py 里覆盖本方法, 改成进程内后台线程 ——
        Chaquopy 没有可执行的 python 解释器, subprocess 那条路在手机上必然失败。
        """
        cmd = [sys.executable, os.path.join(HERE, "..", "tools", "scan_world.py"),
               "--out", params["out"]]
        if params.get("account_key"):
            cmd += ["--account-key", params["account_key"]]
        # ⚠️ 锁 key 单独传: 平台模式是 `owner/gameUid`, 扫描器必须拿**同一把**锁,
        # 否则它和网页控制台各锁各的 -> 同账号两条连接 -> 服务端互踢。
        # (账号 key 本身不能带 owner 前缀 —— 账号库里存的是纯 gameUid。)
        if params.get("lock_key") and params["lock_key"] != params.get("account_key"):
            cmd += ["--lock-key", params["lock_key"]]
        cmd += ["--step", str(params["step"])]
        # ⚠️ 区服 id 必须显式传: scan_world.py 的 --server 默认写死 2223,
        #   不传 ⇒ 2218 区的号被按 2223 扫 ⇒ 扫满整图却 0 玩家(见 _scan_start 注释)。
        if int(params.get("server_id") or 0) > 0:
            cmd += ["--server", str(int(params["server_id"]))]
        if params.get("resume"):
            cmd.append("--resume")
        elif int(params.get("radius") or 0) > 0:
            cmd += ["--radius", str(int(params["radius"]))]
        elif params.get("fresh"):
            cmd.append("--fresh")
        if int(params.get("max_requests") or 0) > 0:
            cmd += ["--max-requests", str(int(params["max_requests"]))]
        if float(params.get("delay") or 0) > 0:
            cmd += ["--delay", str(float(params["delay"]))]
        logp = os.path.join(params.get("data_dir") or HERE, "scan.log")
        try:
            f = open(logp, "ab")
        except OSError:
            f = subprocess.DEVNULL
        try:
            p = subprocess.Popen(
                cmd, stdout=f, stderr=f, cwd=HERE,
                env=dict(os.environ, PYTHONUNBUFFERED="1"),
                # 扫描是 CPU 密集的活(全图几万格), 不降优先级会把整台机器
                # 的响应拖慢 —— 尤其是 4 核 / 3.8G 的云主机上, 扫描 + 10 个
                # 用户的页面轮询 + 后台托管账号会互相抢 CPU。
                # 用 preexec_fn 在子进程里 setpriority: 比 `nice` 前缀稳
                # (路径不含空格时也行, 而且不用改 cmd 数组的语义)。
                preexec_fn=_scan_child_nice)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": "启动失败: %s" % str(e)[:140]}
        cok_map.write_scan_pid(p.pid, self._pid_path())
        return {"ok": True, "pid": p.pid,
                "note": "扫描已启动(独立进程, 关掉网页也继续) · 日志 scan.log",
                "cmd": " ".join(cmd[1:]),
                "resumed": "--resume" in cmd,
                "backup": os.path.basename(bak) if bak else ""}

    @staticmethod
    def _trim_scan_backups(data_dir=None, keep=3):
        """只保留最近 N 份索引备份(在 data_dir 里; 默认脚本根目录)。"""
        d = data_dir or HERE
        try:
            names = sorted(f for f in os.listdir(d)
                           if f.startswith("map-index.backup-")
                           and f.endswith(".json"))
            for f in names[:-keep] if len(names) > keep else []:
                try:
                    os.remove(os.path.join(d, f))
                except OSError as e:
                    _quiet(e, "清理扫描备份")
        except OSError as e:
            _quiet(e, "清理扫描备份")

    def _scan_holds_account(self):
        """扫描器是不是正占着这个账号的连接。

        判据用**跨进程锁的持有者**, 不用 `_scan_status()["running"]` ——
        后者依赖索引里的 meta.scanning, 而索引要等第一次进度落盘才写,
        扫描刚起来的几十秒里它一直是 False(2026-11-15 服务器实测踩过:
        明明在扫, 页面却说"没在跑")。
        """
        try:
            holder = cok_client.account_holder(self._lock_key())
        except Exception:  # noqa: BLE001
            return False
        return "scan-world" in (holder or "")

    def _release_account_connection(self):
        """把账号连接让出去(关掉常驻连接), 交给扫描器独占。

        ⚠️ 同账号只允许**一条**连接。网页这边若还挂着常驻连接(开了自动开罩
        就会自动切常驻), 扫描器再连一次就是双连接 -> 服务端互踢 ->
        被踢的那条连接永远等不到响应, 扫描卡在第一个请求上,
        页面表现为"一键扫全图点了没反应"。
        """
        try:
            with self.op_lock:
                cli = getattr(self.daemon, "client", None)
                if cli is not None:
                    try:
                        cli.close()
                    except Exception as e:  # noqa: BLE001
                        _quiet(e, "释放账号连接")
                self.daemon.client = None
            with self.lock:
                self.connected = False
        except Exception as e:  # noqa: BLE001
            _quiet(e, "释放账号连接")

    def _scan_stop(self):
        """停止扫描(扫描器会保存断点, 之后可续扫)。"""
        pid = cok_map.read_scan_pid(self._pid_path())
        if not pid:
            self._scan_starting_until = 0.0
            return {"ok": False, "error": "没有正在跑的扫描"}
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError as e:
            return {"ok": False, "error": "停止失败: %s" % str(e)[:100]}
        # 停了就立刻退出启动宽限窗口, 别让它把"已停止"的扫描再显示成"运行中"。
        self._scan_starting_until = 0.0
        return {"ok": True, "note": "已发停止信号, 断点已保存(之后可续扫)"}

    def _scan_history(self):
        """扫描历史(最近的在前)。"""
        # 两边合并: 库里的和文件里的, 取并集(按 id 去重, 新的在前)。
        # 之前"库优先"会漏掉只写进文件的记录; "文件优先"又会漏掉只进库的管理页操作。
        runs_by_id = {}
        # 文件那份先入(作为底)
        try:
            for r in cok_map.load_history(self._history_path()).get("runs") or []:
                runs_by_id[str(r.get("id") or "")] = r
        except Exception as e:
            _quiet(e, "读取扫描历史文件")
        # 库那份覆盖上来
        try:
            from_db = _store.account_state_get(self.account_key or "")
            if isinstance(from_db, dict):
                for r in from_db.get("scan_history") or []:
                    runs_by_id[str(r.get("id") or "")] = r
        except Exception as e:
            _quiet(e, "读取扫描历史库")
        runs = list(runs_by_id.values())
        runs.sort(key=lambda r: r.get("started_at") or 0, reverse=True)
        return runs
    def _account_busy(self):
        """账号是不是被**别人**占着(本进程自己用不算)。"""
        try:
            if self._account_holder_self():
                return False
            return bool(cok_client.account_is_busy(self._lock_key()))
        except Exception:
            return False

    def _map_index_summary(self):
        """地图索引的概况(页面概览条 + 导出按钮用)。

        **两条来源合并**，而不是"库里有就完全不读文件"：
          * 文件那份有完整的 meta（self_point / 健康指标），但可能是旧的；
          * 库那份有最新的进度（扫描器是另一个进程，写完文件再写库）。
        取"哪边新用哪边"，字段级合并 —— 否则切到一个只有库的号时，
        概览条会显示 0 人（库里的 players 有、但 meta 是空的时候尤其明显）。
        """
        from_file = None
        try:
            from_file = cok_map.load_index(self._index_path())
        except Exception:
            from_file = None
        from_db = None
        try:
            row = _store.scan_index_get(getattr(self, "owner", "") or "",
                                        self.account_key or "")
            if row:
                from_db = row
        except Exception:
            from_db = None

        if from_db is None:
            if from_file is None:
                return {"count": 0}
            idx = from_file
            src = "file"
            extra = {}
        else:
            idx = from_db["doc"] or {}
            src = "db"
            extra = {"progress": from_db["progress"], "step": from_db["step"],
                     "done": from_db["done"]}
            if from_file:
                # 文件更新（比如刚扫完一次）就用文件的正文，进度仍取库里那份
                fupd = ((from_file.get("meta") or {}).get("updated_at") or 0)
                dupd = ((idx.get("meta") or {}).get("updated_at") or 0)
                if fupd > dupd:
                    idx = from_file

        sc = self._scan_status(idx)
        out = {
            "count": sc["players"],
            "updated_at": sc["updated_at"],
            # 索引是**扫描时刻的快照**; 服务端会定时重排整张地图, 坐标会整体过期
            "age_h": round((time.time() - sc["updated_at"]) / 3600.0, 2)
            if sc["updated_at"] else None,
            "scanning": sc["running"],
            "partial": sc["partial"],
            "requests_done": sc["requests_done"],
            "requests_total": sc["requests_total"],
            "self_point": sc["self_point"],
            # 健康指标: 错位/越界大 = 数据不可信
            "mismatched": sc["mismatched"],
            "dropped": sc["dropped"],
            "errors": sc["errors"],
            "source": src,
        }
        if extra:
            out.update(extra)
            # 库里的进度可能比文件那份新（扫描器正在跑），页面进度条要看这个
            if extra.get("progress"):
                out["requests_done"] = max(out["requests_done"],
                                           int(extra["progress"]))
        return out

    def _own_point(self):
        """自己城市的地图坐标 (x, y)。

        来源优先级:
          1. 索引里**自己那条**(load_index 已按众数观测校正过, 比 meta 可靠)
          2. 索引 meta.self_point —— 扫描时顺带定位到自己(不写死坐标, 迁城也准)
          3. 都没有 -> (0, 0), 扫描器会全图步进找自己
        """
        idx = cok_map.load_index(self._index_path())
        meta = idx.get("meta") or {}
        own_uid = str((getattr(self.args, "account", None) or {}).get("gameUid") or "")
        if own_uid:
            me = (idx.get("players") or {}).get(own_uid)
            if me and me.get("x") is not None:
                return (int(me["x"]), int(me["y"]))
        sp = meta.get("self_point") or {}
        if sp.get("x") is not None and sp.get("y") is not None:
            return (int(sp["x"]), int(sp["y"]))
        last = getattr(self, "_last_scan_center", None)
        if last and last != (0, 0):
            return last
        return (0, 0)

    def _speedup(self, body):
        """用道具(或金币)加速指定队列。"""
        qu = str(body.get("uuid") or "")
        count = int(body.get("count") or 1)
        use_gold = bool(body.get("gold"))
        # The phone may hold an older snapshot. Validate everything that can
        # become stale before issuing a resource-consuming game command.
        running = [q for q in (getattr(self.daemon, "queues", None) or [])
                   if isinstance(q, dict)
                   and str(q.get("uuid") or "") == qu
                   and int(q.get("totalTime") or 0) > 0
                   and int(q.get("startTime") or 0) > 0]
        if not running:
            return {"ok": False, "error": "队列已完成、未找到或状态已过期，请刷新后重试"}
        queue = running[0]
        if use_gold:
            params = {"qUUID": qu, "itemUUID": "", "isGold": 1, "itemCount": 1,
                      "queueId": str(body.get("qid") or queue.get("qid") or 1),
                      "queueType": str(body.get("qtype") or 1), "goldcost": "0"}
        else:
            item_uuid = str(body.get("itemUuid") or "")
            if not item_uuid:
                return {"ok": False, "error": "缺少道具实例 uuid(itemUuid)"}
            owned = next((item for item in self._owned_items()
                          if str(item.get("uuid") or "") == item_uuid), None)
            if not owned or int(owned.get("type2") or 0) != 1:
                return {"ok": False, "error": "道具不可用或不是通用加速道具，请刷新背包后重试"}
            available = int(owned.get("count") or 0)
            if count < 1 or count > available:
                return {"ok": False, "error": "道具数量无效，当前库存为 %d" % available}
            params = {"qUUID": qu, "itemUUID": item_uuid, "isGold": 0,
                      "itemCount": count}
        r = self.daemon.client.call("queue.ccd", params)
        p = r.get("__params__") or {}
        self.daemon.emit("speedup_manual", {"params": params, "result": p})
        return {"ok": not p.get("errorCode"), "result": p}


class EngineManager(object):
    """多账号引擎管理器(并行模型)。

    不变量: **每个账号至多一个活跃引擎**。活跃引擎集合 =
        并行开启的账号(self.parallel) ∪ 当前查看账号(self.view_key)

    ⚠️ **切换查看账号必须同时接管后台集合**, 否则"每个账号的自动打怪/自动守护"
    只对新号生效, 旧号在切走后被 `_prune` 停掉 —— 用户看到的就是
    「切到新号后打怪不动 / 新号正常旧号停了」。(2026-11-19 服务器实测:
    view 从 A 切到 B 后 A 的引擎被停, A 上正在跑的打怪一起没了。)
    现在由 `_switch_view_locked()` 统一做: 切之前把旧号留在并行集里,
    于是旧号继续在**它自己的**账号上跑后台作业。

    ⚠️⚠️ **打怪严格按账号隔离(2026-11-23)**: 切号**不会**给新号开打怪。
    旧实现会把打怪"平移"到新号(对新号发 hunt/auto-start) ⇒ 用户在 A 号
    开了自动打怪, 切到 B 号后 **B 号也自己开始打怪** ⇒ 「没有按账号隔离」。
    ⇒ 切号只换 view 指针; 旧号的作业留在旧号上, 新号要打怪由用户自己开。
    用账号 key 索引, 从根上杜绝两个引擎抢同一个账号。

    - 查看引擎(view_engine): 页面当前正在看的那个账号的引擎, /api/state 等走它。
    - 并行引擎: 即使没在看, 也在后台轮询/守护/打怪的账号。
    - 账号库是空的(未登记)时退化为单引擎(pinned_key=None), 行为同 Phase 1。

    **平台模式(owner 非空)**: 每个用户一个 `EngineManager` 实例 ——
    见 `PlatformManager`。为什么要分实例: 并行集 / 查看指针 / 引擎表都是
    这份对象上的状态, 两个用户共用一个实例 = 谁的号在跑、谁在看哪个号、
    谁把谁从并行集里挤掉, 全都互相污染(表现是"我明明没开后台, 它却在跑")。
    10 个人就是 10 个独立的小世界, 互不可见、互不干扰。
    """

    #: 并行账号集合的持久化文件(重启后自动恢复后台运行的账号)
    PARALLEL_FILE = os.path.join(accounts.ACCOUNTS_DIR, ".parallel")
    SCHEDULE_FILE = os.path.join(accounts.ACCOUNTS_DIR, ".automation-priorities")

    def __init__(self, args, owner=None):
        self.args = args
        self.owner = str(owner or "")
        self.lock = threading.RLock()
        self.engines = {}            # key(str, "" 表示默认单引擎) -> Engine
        # 平台模式: 并行集/优先级按用户分开存(单用户模式仍用原来的全局文件,
        # 老部署升级上来不用手工迁数据)。
        self.parallel = self._load_parallel()
        self.priorities = self._load_priorities()
        # 初始查看账号: 库里的"上次在看谁" → 账号库 active 指针 → 默认引擎("")
        # 为什么库优先: active 指针是**全用户共用一份文件**（单用户时代的设计），
        # 平台模式下 A 切到 2 号会把 B 的默认视图也改了。
        try:
            remembered = ""
            if self.owner:
                # ⚠️ 只在**平台模式**下认库里的指针。
                #    单用户模式的 active 指针本来就是文件，引入另一份来源只会让
                #    "我切到 2 号"和"active 文件是 1 号"两个真相长期并存。
                remembered = _store.kv_get("owner:%s" % self.owner, "view_key", "")
            if remembered:
                self.view_key = str(remembered)
            else:
                self.view_key = accounts.get_active_key(owner=self.owner or None) or ""
        except Exception:  # noqa: BLE001
            self.view_key = ""

    # ---- 并行集合持久化 ----
    def _state_path(self, filename):
        """状态文件路径: 平台模式下落到**用户自己的目录**。

        单用户模式沿用原来的 `accounts/.parallel`(老部署升级不用迁数据);
        平台模式下每人一个文件 —— 否则 A 打开后台运行会把 B 的后台集也改了,
        表现为"我没开后台, 它却在跑"。
        """
        if self.owner:
            return os.path.join(accounts.DATA_ROOT, "u",
                                accounts.safe_key(self.owner), filename)
        return os.path.join(accounts.ACCOUNTS_DIR, filename)

    def _load_parallel(self):
        # 库优先（管理页要能列出"谁在后台跑"，那是跨进程的）
        try:
            got = _store.kv_json("owner:%s" % (self.owner or ""), "parallel", None)
            if isinstance(got, list):
                return set(str(k) for k in got if k)
        except Exception as e:
            _quiet(e, "读并行集")
        try:
            with open(self._state_path(".parallel"), encoding="utf-8") as fh:
                data = json.load(fh)
            return set(str(k) for k in data if k)
        except (OSError, ValueError):
            return set()

    def _save_parallel(self):
        # 先库后文件：库是权威（管理页/别的进程要读"谁在后台跑"）
        try:
            for k in sorted(self.parallel or []):
                _store.account_state_set(k, parallel=True)
            _store.kv_set_json("owner:%s" % (self.owner or ""), "parallel",
                               sorted(self.parallel or []))
        except Exception as e:
            _quiet(e, "并行集落盘")
        p = self._state_path(".parallel")
        try:
            os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(sorted(self.parallel), fh)
            os.replace(tmp, p)
        except OSError as e:
            _quiet(e, "并行集落盘")

    def _load_priorities(self):
        try:
            got = _store.kv_json("owner:%s" % (self.owner or ""), "priorities", None)
            if isinstance(got, dict) and got:
                return {str(k): max(1, min(3, int(v))) for k, v in got.items()}
        except Exception as e:
            _quiet(e, "读优先级")
        try:
            with open(self._state_path(".automation-priorities"),
                      encoding="utf-8") as fh:
                data = json.load(fh)
            return {str(k): max(1, min(3, int(v))) for k, v in data.items()}
        except (OSError, ValueError, TypeError):
            return {}

    def _save_priorities(self):
        try:
            _store.kv_set_json("owner:%s" % (self.owner or ""), "priorities",
                               dict(self.priorities or {}))
        except Exception as e:
            _quiet(e, "优先级落盘")
        p = self._state_path(".automation-priorities")
        try:
            os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.priorities, fh)
            os.replace(tmp, p)
        except (OSError, ValueError, TypeError) as e:
            _quiet(e, "优先级落盘")

    # ---- 引擎生命周期 ----
    def _make_engine(self, key):
        # 测试会注入"假引擎"(签名只有 args/pinned_key), 所以 owner 用 try 兜底 ——
        # 少一个参数不该让并行模型本身跑不起来。
        try:
            eng = Engine(self.args, pinned_key=(key or None),
                         owner=self.owner or None)
        except TypeError:
            eng = Engine(self.args, pinned_key=(key or None))
        eng.start()
        # 引擎一上线就在库里登记"这个号归谁、从什么时候开始跑"。
        # 平台模式下**网页控制台和扫描器是两个进程**，只有共享存储说得清
        # "谁在用这个号" —— 各自的内存字典会互相打脸。
        try:
            if key:
                _store.account_run_set(key, running=True,
                                       owner=self.owner or "", pid=os.getpid())
        except Exception as e:
            _quiet(e, "标记账号在跑")
        return eng

    def _ensure(self, key):
        """确保 key 的引擎在跑, 返回它。调用方须持 self.lock。"""
        eng = self.engines.get(key)
        if eng is None:
            eng = self._make_engine(key)
            self.engines[key] = eng
        return eng

    def _desired_keys(self):
        """当前应当活跃的账号集合。"""
        keys = set(self.parallel)
        keys.add(self.view_key)
        return {k for k in keys if k}

    def refresh_all(self, keys=None):
        """把所有(或指定的)托管账号各刷一次。

        返回每个账号的结果。**并行**发起(各自一把账号锁, 互不阻塞),
        单个失败不影响其它号 —— 这正是"多个账号能独立存活"的意义。

        ⚠️ 为什么要有这个方法: 页面/安卓后台守护以前只会对
        `view_engine()`(当前查看的那一个)发 `refresh-now`, 于是
        "后台运行"只覆盖 1 个号, 其余托管账号的数据永远是旧的。
        """
        with self.lock:
            want = [str(k) for k in (keys if keys is not None
                                     else self._desired_keys()) if k]
            targets = []
            for k in want:
                eng = self.engines.get(k)
                if eng is None:
                    try:
                        eng = self._ensure(k)
                    except Exception:  # noqa: BLE001
                        eng = None
                if eng is not None:
                    targets.append((k, eng))
        results = {}

        def run(k, eng):
            try:
                results[k] = eng.action({"action": "refresh-now"})
            except Exception as e:  # noqa: BLE001
                results[k] = {"ok": False, "error": str(e)[:160]}

        threads = [threading.Thread(target=run, args=(k, e), name="cok-refresh-%s" % k)
                   for k, e in targets]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=120)
        ok = sum(1 for r in results.values() if isinstance(r, dict) and r.get("ok"))
        # 被用户手动按住离线的号返回 held=True: 这是**有意跳过**, 不是失败。
        # 否则一个断开的号会让「全部刷新」永远报"部分失败", 用户以为出故障了。
        held = sum(1 for r in results.values()
                   if isinstance(r, dict) and r.get("held"))
        accountable = len(results) - held
        note = ("%d 个账号已各刷新一次(成功 %d 个)" % (accountable, ok)
                if accountable else "没有需要刷新的账号")
        if held:
            note += "; %d 个已手动断开, 已跳过" % held
        return {"ok": bool(results) and ok == accountable,
                "total": len(results), "succeeded": ok, "held": held,
                "results": results,
                "note": note if results else "没有正在托管的账号"}

    def _prune(self):
        """停掉不再需要的引擎(既不在并行集、也不是当前查看账号)。持 self.lock。"""
        want = self._desired_keys()
        for key in list(self.engines):
            if key not in want:
                eng = self.engines.pop(key)
                try:
                    eng.stop()
                except Exception:  # noqa: BLE001
                    pass

    def start(self):
        """启动: 把并行账号 + 查看账号的引擎都拉起来。"""
        with self.lock:
            # 优先级只影响启动/恢复的顺序；每个账号随后拥有独立引擎和锁，
            # 不会因为某个账号轮询较慢阻塞另一个账号。
            for key in sorted(self._desired_keys(), key=lambda k: self.priorities.get(k, 2)):
                self._ensure(key)

    def stop_all(self):
        with self.lock:
            for eng in self.engines.values():
                try:
                    eng.stop()
                except Exception:  # noqa: BLE001
                    pass
            self.engines.clear()

    def view_engine(self):
        """页面当前查看账号的引擎(没有就按需创建)。"""
        with self.lock:
            return self._ensure(self.view_key)

    def engine_for(self, key):
        """取某账号的引擎; key 为 None/"" 时回退到查看引擎。"""
        with self.lock:
            if key is None or key == "":
                return self._ensure(self.view_key)
            return self._ensure(key)

    # ---- 账号级操作(管理器层, 影响全局注册表 / 运行集) ----
    def _switch_view_locked(self, key):
        """把 view_key 切到 key, 并**让旧号继续在后台跑**(持 self.lock)。

        为什么不能在 set_view 里简单地只改 view_key:
          `_prune()` 停掉"既不在并行集、也不是查看账号"的引擎, 于是被切走的
          旧号连它上面的打怪/守护一起停 —— 这正是"切换账号后功能异常"的根因
          (2026-11-19 服务器实测)。切号是"换一台看", 不是"把前一台关掉"。

        返回: {"from": 旧号, "hunter": 旧号是否正在打怪}。
        ⚠️ 这个"hunter"**只用于告诉调用方"旧号还在后台打怪"**(前端提示),
        **绝不能**拿去给新号开打怪 —— 那就是跨账号串号(2026-11-23 修复)。
        """
        prev = self.view_key or ""
        if key and accounts.get_account(key) is None:
            return {}
        # 旧号上的打怪还在跑 -> 把它留在并行集, 否则 _prune 会连根拔掉
        try:
            prev_eng = self.engines.get(prev) if prev else None
            prev_hunter = getattr(prev_eng, "hunter", None) if prev_eng else None
            # ⚠️ `self.hunter` 有两种形态: AutoHunter 对象(有 .state) 或
            #    预览用的 dict(没有 .state)。旧代码直接 `.state.get(...)` ——
            #    遇到 dict 就 AttributeError, 被 except 吞掉 ⇒ prev_hunting=False
            #    ⇒ **旧号不会被留在并行集** ⇒ 它的打怪被 _prune 连根拔掉,
            #    而账号锁可能已经泄漏 ⇒ 切号后一堆功能异常(2026-11-21 线上)。
            if isinstance(prev_hunter, dict):
                prev_hunting = bool(prev_hunter.get("running"))
            else:
                prev_hunting = bool(prev_hunter
                                    and getattr(prev_hunter, "state", None)
                                    and prev_hunter.state.get("running"))
        except Exception:  # noqa: BLE001
            prev_hunting = False
        if prev and prev != key and prev_hunting:
            self.parallel.add(prev)
            try:
                self._save_parallel()
            except Exception as e:  # noqa: BLE001
                _quiet(e, "记住并行账号")
        self.view_key = key or ""
        try:
            if self.owner:
                _store.kv_set("owner:%s" % self.owner, "view_key", self.view_key)
        except Exception as e:  # noqa: BLE001
            _quiet(e, "记住当前查看的账号")
        self._ensure(self.view_key)
        self._prune()
        return {"from": prev, "hunter": prev_hunting}

    def set_view(self, key):
        """切换查看账号。key 必须已登记(或 "" 表示默认引擎)。"""
        if key and accounts.get_account(key) is None:
            return {"ok": False, "error": "账号库里没有这个账号: %s" % key}
        # 平台层: 别人的号等于不存在
        if self.owner and key and accounts.owner_of(key) != self.owner:
            return {"ok": False, "error": "账号库里没有这个账号: %s" % key}
        with self.lock:
            if key:
                try:
                    accounts.set_active_key(key, owner=getattr(self, "owner", "") or None)
                except Exception:  # noqa: BLE001
                    pass
            # 切号: 旧号留在后台并行集(若它正在打怪), 并记下"旧号还在打怪"这件事
            carry = self._switch_view_locked(key or "")
            eng = self._ensure(self.view_key)
        # 切过去的引擎多半正卡在上一轮的睡眠里(ondemand 轮完就断开, 默认睡
        # interval 秒), 顶灯会显示"离线"。这里立刻催它同步一次, 否则页面要
        # 等到下一轮轮询才看到"已连接", 来回切换就显得不连贯。
        try:
            eng.sync_in_background()
        except Exception:  # noqa: BLE001
            pass
        # 联盟面板强制重拉(2026-11-21 服务器实测): `_alliance_tick` 有 60 秒
        # 节流, 而切号后新号第一轮轮询经常落在窗口里 -> 页面 60 秒内显示的是
        # 上一个号的联盟数据(空的时候更明显: loaded=False 一直挂着)。
        # 切号是"换一台看", 拉一次本号的联盟数据属于同步查看视图, 不是额外
        # 写操作(只读 + 节流内部处理)。
        def _refresh_alliance():
            try:
                eng._alliance_tick(force=True)
            except Exception as e:  # noqa: BLE001
                _quiet(e, "切号后拉联盟")
        try:
            threading.Thread(target=_refresh_alliance,
                             name="cok-switch-alliance-%s" % (self.view_key or ""),
                             daemon=True).start()
        except Exception:  # noqa: BLE001
            pass
        # ⚠️⚠️ **2026-11-23 账号隔离修复: 切号**不再**给新号开打怪**。
        #
        # 旧行为(2026-11-19 引入): 切号时对**新号**发
        # `{"action": "hunt", "op": "auto-start"}`, 把旧号的打怪"平移"过去。
        # ⇒ 用户在 A 号开了自动打怪, 切到 B 号后 **B 号也自己开始打怪**
        #   (而且用的是 B 号的默认编成, 不是 A 号的那套设置)
        #   ⇒ 用户看到的正是「一个账号开启自动打怪后, 其他账号也开启了,
        #     没有按账号隔离」。
        #
        # 现在: 打怪**严格绑账号** ——
        #   * 旧号(A)如果正在打怪, 它已经被留在后台并行集里
        #     (见 `_switch_view_locked`), 继续在**它自己**的账号上打, 不受影响;
        #   * 新号(B)**不会**被自动开启打怪 —— 要打怪由用户自己点「开始打怪」。
        #
        # 返回里带上"仍在后台打怪的旧号 key"(background_hunt), 前端据此
        # 给一句明确说明, 免得用户以为"打怪丢了"或"它跑到新号上了"。
        bg_hunt = ""
        if carry.get("hunter") and carry.get("from"):
            bg_hunt = str(carry.get("from"))
        return {"ok": True, "view": self.view_key,
                "background_hunt": bg_hunt, "prev": carry.get("from") or ""}

    def set_parallel(self, key, on):
        """开/关某账号的后台并行运行。"""
        if not key:
            return {"ok": False, "error": "缺少账号 key"}
        if accounts.get_account(key) is None:
            return {"ok": False, "error": "账号库里没有这个账号: %s" % key}
        if getattr(self, "owner", "") and accounts.owner_of(key) != self.owner:
            return {"ok": False, "error": "账号库里没有这个账号: %s" % key}
        with self.lock:
            if on:
                self.parallel.add(key)
                self._ensure(key)
            else:
                self.parallel.discard(key)
                self._prune()
            self._save_parallel()
        return {"ok": True, "parallel": sorted(self.parallel)}

    def set_priority(self, key, priority):
        if not key or accounts.get_account(key) is None:
            return {"ok": False, "error": "账号库里没有这个账号"}
        if getattr(self, "owner", "") and accounts.owner_of(key) != self.owner:
            return {"ok": False, "error": "账号库里没有这个账号"}
        try:
            priority = max(1, min(3, int(priority)))
        except (TypeError, ValueError):
            return {"ok": False, "error": "优先级必须是 1 到 3"}
        with self.lock:
            self.priorities[key] = priority
            self._save_priorities()
        return {"ok": True, "key": key, "priority": priority}

    def set_parallel_batch(self, keys, on):
        """批量开关后台托管；无效账号不会影响本批其它账号。"""
        valid = []
        for raw in keys if isinstance(keys, list) else []:
            key = str(raw or "").strip()
            if key and key not in valid and accounts.get_account(key) is not None \
                    and (not self.owner or accounts.owner_of(key) == self.owner):
                valid.append(key)
        if not valid:
            return {"ok": False, "error": "没有可管理的账号"}
        with self.lock:
            if on:
                self.parallel.update(valid)
                for key in sorted(valid, key=lambda k: self.priorities.get(k, 2)):
                    self._ensure(key)
            else:
                self.parallel.difference_update(valid)
                self._prune()
            self._save_parallel()
        return {"ok": True, "keys": valid, "on": bool(on),
                "parallel": sorted(self.parallel)}

    def remove_account(self, key):
        """删账号: 先停它的引擎、撤出并行集, 再从注册表删。"""
        if not key:
            return {"ok": False, "error": "缺少账号 key"}
        with self.lock:
            eng = self.engines.get(key)
            if _eng_hunting(eng):
                return {"ok": False, "error": "该账号正在打怪, 请先停掉再删除"}
            self.parallel.discard(key)
            self.priorities.pop(key, None)
            self._save_parallel()
            self._save_priorities()
            if key in self.engines:
                try:
                    self.engines.pop(key).stop()
                except Exception:  # noqa: BLE001
                    pass
            try:
                _store.account_run_set(key, running=False, owner=self.owner or "",
                                       reason="已删除账号")
            except Exception as e:
                _quiet(e, "标记账号已删")
            ok = accounts.remove_account(key, owner=getattr(self, "owner", "") or None)
            if ok and key == accounts.get_active_key(owner=getattr(self, "owner", "") or None):
                rest = accounts.list_accounts(owner=getattr(self, "owner", "") or None)
                accounts.set_active_key(rest[0]["key"] if rest else "",
                                        owner=self.owner or None)
            # 查看账号被删掉 -> 把视图挪到剩下的 active
            if key == self.view_key:
                self.view_key = accounts.get_active_key(owner=self.owner or None) or ""
                self._ensure(self.view_key)
                self._prune()
        return {"ok": bool(ok),
                "error": "" if ok else "账号库里没有这个账号",
                "view": self.view_key}

    def accounts_overview(self):
        """账号库 + 运行状态(给页面下拉框 + 并行开关)。"""
        try:
            lst = accounts.list_accounts(owner=getattr(self, "owner", "") or None)
        except Exception:  # noqa: BLE001
            lst = []
        with self.lock:
            running = set(self.engines)
            parallel = set(self.parallel)
            view = self.view_key
        for a in lst:
            a["running"] = a["key"] in running
            a["parallel"] = a["key"] in parallel
            a["priority"] = self.priorities.get(a["key"], 2)
            eng = self.engines.get(a["key"])
            if eng is not None and hasattr(eng, "_automation_snapshot"):
                try:
                    automation = eng._automation_snapshot()
                    enabled = sum(1 for r in automation["rules"] if r["enabled"])
                    latest = (automation.get("history") or [{}])[0]
                    a["automation"] = {"enabled": enabled,
                                       "paused": automation.get("paused", False),
                                       "last_status": latest.get("status", "waiting"),
                                       "last_summary": latest.get("summary", "尚未执行")}
                except Exception:  # noqa: BLE001
                    pass
            # 紧凑总览: 一屏看清每个在跑的号的关键态(有无罩/待领/报错/打怪/健康)。
            # 只有真正有引擎在跑的号才有摘要; 没跑的号前端显示"未托管"。
            if eng is not None and hasattr(eng, "_overview_summary"):
                try:
                    a["summary"] = eng._overview_summary()
                except Exception:  # noqa: BLE001
                    pass
        return {"list": lst, "active": view, "view": view,
                "parallel": sorted(parallel),
                "running": sorted(k for k in running if k)}


def _eng_hunting(eng):
    """这个引擎是不是在打怪?

    ⚠️ `self.hunter` 有三种形态(None / AutoHunter 对象 / 状态字典),
    而且**假引擎**(测试里的 FakeEngine)可能根本没有 `_hunter_active`。
    ⇒ 这里做一次统一兜底, 免得各处再各写一遍 `hunter.state.get(...)`
    —— 那种写法碰到 dict 形态就 AttributeError(2026-11-21 线上 500 根因)。
    """
    if eng is None:
        return False
    fn = getattr(eng, "_hunter_active", None)
    if callable(fn):
        try:
            return bool(fn())
        except Exception:  # noqa: BLE001
            pass
    h = getattr(eng, "hunter", None)
    if isinstance(h, dict):
        return bool(h.get("running"))
    st = getattr(h, "state", None)
    return bool(st and st.get("running"))


class PlatformManager(object):
    """多用户平台: 用户目录 -> 各自的 EngineManager。

    为什么要有这一层: `EngineManager` 的状态(并行集 / 查看指针 / 引擎表)
    全是**对象属性**。10 个人共用一个实例, 等于 10 个人共用一套"谁在跑、
    在看哪个号"的状态 —— A 点开后台运行, B 的账号列表里也会多一个;
    A 切到小号, B 那边也跟着跳。所以每个登录用户一个独立实例。

    生命周期: 登录时按需创建, 登出后**不立即销毁**(下一次登录大概率还是他,
    重建引擎要重新连游戏服, 代价大), 交给 `_sweep()` 按空闲时间回收。
    """

    #: 用户运行时空闲多久回收(秒)。30 分钟没动作 = 没人看, 引擎停掉省内存。
    IDLE_TTL = 30 * 60

    def __init__(self, args):
        self.args = args
        self.lock = threading.RLock()
        self.users = {}          # owner -> EngineManager
        self.seen = {}           # owner -> 最后一次活跃时间戳

    def get(self, owner, touch=True):
        """取(或建)某用户的运行时。owner 为空表示单用户模式。

        ⚠️ **平台模式下 owner 为空 = 没人登录**(未登录的请求),
        绝不能在这里建运行时(2026-11-16 服务器实测):

        * 无主运行时的 `owner` 是空的 ⇒ 它的账号锁**不带 owner 前缀**,
          和真正用户那个引擎的锁**是两把** ⇒ 同一个游戏号开出两条连接,
          互相看不见、互相踢;
        * 实测: 无主运行时把 boss 的号也拉起来轮询, 它那条连接把
          **自动打怪**的连接踢掉了(猎人报「连接被服务端关闭」)。

        单用户部署走的是 `Handler.manager`(不是 PlatformManager), 不经过这里。
        """
        owner = str(owner or "")
        if not owner:
            return None
        with self.lock:
            m = self.users.get(owner)
            if m is None:
                m = EngineManager(self.args, owner=owner or None)
                try:
                    m.start()
                except Exception:  # noqa: BLE001
                    pass
                self.users[owner] = m
            if touch:
                self.seen[owner] = time.time()
            return m

    def touch(self, owner):
        with self.lock:
            self.seen[str(owner or "")] = time.time()

    def drop(self, owner):
        """立刻停掉并移除某用户的运行时(封禁 / 删用户时用)。"""
        owner = str(owner or "")
        with self.lock:
            m = self.users.pop(owner, None)
            self.seen.pop(owner, None)
        if m is not None:
            try:
                m.stop_all()
            except Exception:  # noqa: BLE001
                pass
        return m is not None

    def sweep(self):
        """回收长时间没人用的运行时。返回被回收的 owner 列表。"""
        now = time.time()
        dead = []
        with self.lock:
            for owner, m in list(self.users.items()):
                if owner == "":          # 单用户/本地模式永不回收
                    continue
                # 本机管理员 = 宿主 App 自己(安卓端没有"别人"), 回收掉
                # 等于把 App 的后台运行全停了 —— 它永远不回收。
                if owner == LOCAL_ADMIN_UID:
                    continue
                if now - self.seen.get(owner, now) > self.IDLE_TTL:
                    dead.append((owner, m))
                    self.users.pop(owner, None)
                    self.seen.pop(owner, None)
        for _owner, m in dead:
            try:
                m.stop_all()
            except Exception:  # noqa: BLE001
                pass
        return [o for o, _m in dead]

    def stop_all(self):
        with self.lock:
            ms = list(self.users.values())
            self.users.clear()
            self.seen.clear()
        for m in ms:
            try:
                m.stop_all()
            except Exception:  # noqa: BLE001
                pass

    def view_engine(self):
        """单用户模式下的"当前查看引擎"(本地/安卓端沿用)。

        ⚠️ 平台模式下 `get("")` 现在返回 None(没人登录就不建运行时,
        见 `get()` 的注释) —— 这里要兜住, 不能 AttributeError。
        """
        m = self.get("")
        return m.view_engine() if m is not None else None

    # ------------------------------------------------ 管理员: 跨用户只读视图
    def preview(self, uid):
        """只登记不建引擎(给"用户存在但从没登录过"的情况摸底)。

        为什么不能直接 `get()`: `PlatformManager.get` 会 `start()` 一个新的
        EngineManager —— 它会把该用户所有"后台运行"的账号**全部拉起来**。
        管理员只是点了一下「账号状态」, 不该产生这种副作用, 所以这里建完
        不 start、也不塞进 `self.users`(免得下次真用户登录时拿到一个没跑
        起来的实例)。
        """
        uid = str(uid or "")
        with self.lock:
            m = self.users.get(uid)
            if m is not None:
                return m, False
        try:
            m = EngineManager(self.args, owner=uid or None)
        except Exception:  # noqa: BLE001
            return None, False
        return m, True




_bind_shared_module(__name__, _ENGINE_SHARED_FORWARD)
