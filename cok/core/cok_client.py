#!/usr/bin/env python3
"""COK（列王的纷争 中国服）游戏服直连客户端 —— 只读用法。

用法:
    python3 cok_client.py --cmd cmd.ping
    python3 cok_client.py --cmd daily.quest.ls
    python3 cok_client.py --account my_account.json --cmd get.user.info.multi --params '{"uids":[<gameUid>]}'
    python3 cok_client.py --dump-only          # 只做离线回环自检, 不连服务器

协议要点（全部经字节级实证，见 COK-游戏服协议实测报告.md）：
  * 线格式  : [flags:1][length:2 大端] + SFS 载荷
  * 登录握手: 全程明文
      ① → {p:{bin:true, cl:"Android", api:"1.8.0"}, a:0, c:0}
      ② ← {p:{ct,ms,tk}, a:0, c:0}
      ③ → {p:{p:{...登录参数...}, zn:"COK2223", pw:"", un:"<gameUid>"}, a:1, c:0}
      ④ ← {p:{p:{..., id:"<前缀>_<密钥ID>", ver:"<base64>"}}, a:1, c:0}   ← 关键
  * 会话密钥: key = md5_hex(id 中下划线之前的部分)，keyId = int(id 下划线之后)
  * 业务请求: params = XOR(key, SFS明文)
  * 业务响应: blob = XOR(key, zlib(SFS明文))，解码 = XOR → 去 2 字节 zlib 头 → inflate → SFS
"""
# --- 包自举: 直接 `python3 cok/core/xxx.py` 时把 cok/ 加进 sys.path ---
import os as _os
import sys as _sys

_PKG_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _os.path.isdir(_PKG_ROOT) and _PKG_ROOT not in _sys.path:
    _sys.path.insert(0, _PKG_ROOT)
_CORE = _os.path.join(_PKG_ROOT, "core")
if _os.path.isdir(_CORE) and _CORE not in _sys.path:
    _sys.path.insert(0, _CORE)
import cok_paths  # noqa: E402
from cok_paths import resource as _res  # noqa: E402
from cok_paths import data_dir as _data_dir  # noqa: E402

import argparse
import binascii
import contextlib
import errno
import fcntl
import json
import os
import random
import re
import socket
import struct
import sys
import threading
import time
import uuid as uuidlib
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402

from cok_sfs import (  # noqa: E402
    encode_object, flatten, xor_buf, read_value, Reader,
    derive_session_key, derive_login_fields, sign_code_from_cert, parse_best,
    TypedInt, SFS_BYTE, SFS_SHORT, SFS_INT, SFS_LONG,
    restore_typed_fields, MIN_APP_VERSION, ver_tuple,
)

DEFAULT_HOST = "42.192.152.154"   # 游戏服(2026-10-23 由设备侧 getpeername 确认)
DEFAULT_PORT = 32231
# 线上抓包里的游戏服域名(serverId 2223 对应 s<serverId>.cok.elexcok.com)。
# 该域名只在渠道 DNS 下有记录, 公网 DNS 无 A 记录, 所以默认仍用抓包时的 IP,
# 需要时用 --host s2223.cok.elexcok.com 覆盖。
SERVER_DOMAIN_FMT = "s{server_id}.cok.elexcok.com"

# 线上真实 bin 握手帧(用于帧级等价自检)
REAL_BIN_FRAME = (
    "800036120003000170120003000362696e01010002636c080007416e64726f6964"
    "0003617069080005312e382e300001610300000001630200"
)

#: **登录用的 appVersion 下限**(2026-11-19 实测, 血泪教训)。
#:
#: 游戏服已经升到 12.10.0(登录响应里的 ``p.p.serverVersion`` = 12.10.0, 资源
#: 清单也全换了版本)。客户端 appVersion 低于这个下限时, 服务端**仍然接受登录
#: 并正常下发会话 id**(看起来一切正常), 但会把会话**降级**: **所有业务命令
#: 一律静默丢弃** —— build.info / overview_new.data / dailyQuest2025.data /
#: mall.data ... 全部回 0 字节, 页面表现为"几个账号均显示异常 / 命令无响应";
#: 只有 cmd.ping 这种不带业务数据的命令还有响应(纯明文 serverNowTime),
#: 所以特别有迷惑性(看起来"连上了、登录成功了")。
#:
#: 实测三档:
#:   appVersion=12.06.0 → 登录成功, build.info 回 **0 字节**(会话被降级)
#:   appVersion=12.08.0 → 登录被拒 E100103 ec=28
#:   appVersion=12.10.0 → 登录成功, build.info **正常返回数据**
#:
#: 所以这里取"下限"而不是"固定值": 账号库 / APK 里存的旧版本号会被自动抬到
#: 12.10.0(将来客户端版本更高也不受影响)。常量本体在 cok_sfs(协议层),
#: cok_accounts 采集公共字段时也用同一个下限, 免得旧值被写回缓存。
MIN_APP_VERSION = MIN_APP_VERSION


def _ver_tuple(v):
    """版本号 -> 可比较的元组(见 cok_sfs.ver_tuple)。"""
    return ver_tuple(v)


# 账号凭据模板(从设备/渠道登录复原后填入，提交前请勿硬编码真值)。
# 必填字段: pfId / platformToken / gameUid / deviceId / uuid / signCode /
#   buildCode / baseActiveKey / parseRegisterId / host / port / pf / channelSign
ACCOUNT = {
    "pfId": "<渠道:平台身份, 如 nearme:g1372797742670953701>",
    "platformToken": "<平台 token>",
    "gameUid": "<游戏服唯一 uid>",
    "deviceId": "<设备 id>",
    "uuid": "<账号 uuid(游戏服下发)>",
    "buildCode": "<构建码(32 位 hex)>",
    "signCode": "<签名码(32 位 hex)>",
    "host": "txaia-cok.elexapp.com",
    "port": 32231,
    "baseActiveKey": "<baseActiveKey>",
    "packageName": "com.hcg.cok.nearme.gamecenter",
    "appVersion": MIN_APP_VERSION,
    "luaVersion": "release_12.06.0_25",
    "serverId": "2223",
    "parseRegisterId": "<uuid4>",
    "pf": "cn_nearme",
    "channelSign": "bang",
    "isSmall": "kao",
    "isHDLogin": "0",
    "lang": "zh_CN",
    "region": "CN",
    "fromCountry": "CN",
    "subscriberId": "default",
    "phoneDevice": "default",
    "pfchild": "",
    "gaid": "",
    "gmUid": "",
    "gmLogin": TypedInt(0, SFS_INT),
    "afUID": "",
    "googlePlay": "",
    "pfSign": "",
    "linkname": "",
    "instantAppCookie": "",
    "zn": "COK2223",
    "pw": "",
    "device_info": {
        "operator_name": "CHN-CT",
        "screen_h": TypedInt(2577, SFS_INT),
        "screen_w": TypedInt(1240, SFS_INT),
        "os_build": "PHK110_16.0.5.1201(CN01)",
        "screen_density": TypedInt(560, SFS_INT),
        "operators": "UNKNOWN",
        "os_version": "9.9.9",
        "model": "PHK110",
        "os_serial": "unknown",
        "os_fgpt": "OnePlus/PHK110/OP5913L1:16/BP2A.250605.015/T.20e88f8_46f605_46f603:user/release-keys",
        "network_type": TypedInt(0, SFS_INT),
    },
}


def log(*a):
    print(*a, flush=True)


#: 脱敏占位符形态(形如 "<baseActiveKey>" / "<签名码(32 位 hex)>")。
#: 它**不是凭据** —— 当真值发给服务端, 服务端会丢弃所有加密指令
#: (登录却成功, 表现是"连上了但界面全空", 极难查)。
#:
#: ⚠ 上面 ACCOUNT 字典的**内容**别乱动: android-app/app/build.gradle 靠正则
#:   `(?sm)^ACCOUNT = \{.*?^\}\n` 把整个块换成安卓版安全模板(脱敏),
#:   匹配到的是**第一个行首的 }**。所以: 字典内部不能出现行首的 `}`,
#:   也不能在 ACCOUNT 之前再放一个 ACCOUNT = { —— 匹配不到就静默失败,
#:   桌面端凭据会被原样打进 APK(构建自检会拦下来, 但别去踩)。
_PLACEHOLDER_RE = re.compile(r"^<.*>$", re.S)


def _is_placeholder(value):
    """判断一个值是不是脱敏占位符(形如 "<baseActiveKey>")。"""
    return isinstance(value, str) and bool(_PLACEHOLDER_RE.match(value.strip()))


def _public_defaults():
    """协议公共字段的默认值: 内置模板 + 本地缓存/账号库里的**真值**。

    模板(ACCOUNT)在公开仓库里是脱敏占位符, 真值优先。
    真值来源见 cok_accounts.public_fields() —— baseActiveKey 这类是
    **协议级**公共字段(实测所有账号同值), 账号库里存的是从真机登录
    复原出来的真值。
    """
    out = dict(ACCOUNT)
    try:
        import cok_accounts as _accounts
        for k, v in _accounts.public_fields().items():
            if v and not _is_placeholder(v):
                out[k] = v
    except Exception:  # noqa: BLE001
        pass
    return out


class CokError(Exception):
    pass


# --------------------------------------------------------------------------
# 账号互斥锁(进程间)
# --------------------------------------------------------------------------
# 游戏服**同账号只允许一个连接**。网页控制台、命令扫描脚本、frida 采集
# 如果同时用同一个账号, 服务端会主动把其中一条踢掉 —— 表现成
# "连接被服务端关闭", 很容易被误判成协议问题。
# 这里用 flock 做**跨进程**互斥: 谁先拿到锁谁连, 别人直接跳过。
_HERE = os.path.dirname(os.path.abspath(__file__))
#: 账号互斥锁文件。可用环境变量 COK_ACCOUNT_LOCK_FILE 覆盖 ——
#: 测试要用独立锁, 否则会跟正在运行的网页控制台抢同一个账号。
#: ⚠️ 这个变量只覆盖**目录**(见 `lock_file_for` 的说明), 不再"一设就锁死所有 key"。

ACCOUNT_LOCK_FILE = os.environ.get(
    "COK_ACCOUNT_LOCK_FILE", os.path.join(_data_dir(), ".cok-account.lock"))

#: 账号 id -> 文件名的清洗(多账号时每个账号一把锁)。
_LOCK_KEY_RE = re.compile(r"[^0-9A-Za-z_-]")


def lock_file_for(key=None):
    """按账号 id 解析锁文件路径。

    **多账号隔离的地基**: 每个账号一把锁文件 ⇒ 各号互不阻塞、可真正并行在线。
    (同进程内多个引擎是并行轮询的, 用一把共享锁 = 五个号的 3 分钟节奏被串成一条线,
    表现为"后台看着在跑, 实际一次只动一个账号"。)

    * 环境变量 COK_ACCOUNT_LOCK_FILE 设了 ⇒ 覆盖**目录**:
      `<该目录>/<safe_key>.lock`(key 空则 `<该目录>/.account.lock`)。
      测试靠它把锁指到 tmp 目录, 不会跟正在运行的网页控制台抢账号。
    * 没设 ⇒ `cok/data/.cok-account-<safe_key>.lock`(与 `cok/data/accounts/`
      同级的 uid 目录并列); key 为空 ⇒ `.cok-account.lock`(兼容无账号场景)。

    ⚠️ 曾经这里是"环境变量一旦设了就无条件返回它、忽略 key" ⇒ **安卓端**
    (`android_entry.py` 里设了这个变量)所有账号共用一把锁, 多账号直接退化成单账号:
    五个号排队, 后台"同时在线"是假的。
    """
    env = os.environ.get("COK_ACCOUNT_LOCK_FILE", "").strip()
    key = str(key or "").strip()
    if not key:
        if env:
            os.makedirs(os.path.dirname(os.path.abspath(env)) or ".", exist_ok=True)
        return env or os.path.join(_HERE, ".cok-account.lock")
    safe = _LOCK_KEY_RE.sub("_", key) or "default"
    if env:
        # 覆盖的是**目录**: 测试把锁指到 tmp 目录; 目录不存在时建出来,
        # 否则 os.open 直接 FileNotFoundError(以前所有 key 共用一个文件, 不会遇到)。
        os.makedirs(env, exist_ok=True)
        return os.path.join(env, "%s.lock" % safe)
    d = _data_dir()
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        pass
    return os.path.join(d, ".cok-account-%s.lock" % safe)


class AccountBusy(CokError):
    """账号正被别的进程/线程占用(同账号只允许一个连接)。"""


# ---------------------------------------------------------------------------
# 进程内「同账号只允许一条活连接」登记表
# ---------------------------------------------------------------------------
#: 账号连接身份 -> 当前活着的 CokClient
#:
#: ⚠️ **为什么需要(2026-11-16 服务器实测)**:
#:   游戏服同账号**只保留最新的一条连接**。实测: 同账号开第二条连接后,
#:   旧的那条立刻被服务端关闭("连接被服务端关闭(已收 0/3 字节)"),
#:   新连接毫发无损 —— 即"后登录的赢"。
#:   于是网页控制台只要在自动打怪期间**又连一次**同账号(轮询重连、
#:   页面点一下按钮、`_ensure_client()` 发现 client 是 None 就重连……),
#:   猎人那条连接就会被踢掉, 表现是
#:   「连接断开, 已自动停止: 连接被服务端关闭(已收 0/3 字节)」。
#:
#: ⇒ 所以**在进程内先管住**: 同一账号同时只允许一个 CokClient 活着。
#:   第二条连接直接拒绝(AccountBusy), 而不是让服务端去踢我们自己的连接。
#:
#: 跨进程(命令扫描器 vs 网页控制台)靠 flock 文件锁(cok_client.account_lock)。
#: 已登记的活连接: identity -> **list[CokClient]**(2026-11-20 改)
#:
#: ⚠️ 为什么是 list 而不是单个: 一个进程里同一个账号会先后建出**多条**连接
#: (网页自己的 daemon.client、并行引擎各一条、猎人一条……), 它们**同时活着**,
#: 却共用同一个 identity。原来这里只存最后一条, 于是 `drop_identity` 只能关掉
#: 那一条, 真正挡路的另一条永远关不掉 —— 用户点「断开连接」后重连, 仍报
#: 「同账号已有另一条活跃连接」, 而且**永远**连不上。
#: 改成 list 之后,"按身份断开"才能真的把这一身份下的连接全收干净。
_LIVE_CONNS = {}
_LIVE_CONNS_MUTEX = threading.Lock()


def conn_identity(account=None, host=None, port=None):
    """算一个账号的"连接身份": 同一个身份 = 同一个游戏账号 + 同一个区服节点。

    身份算不出来(没有 uid 字段)时返回 None —— 那就不参与进程内互斥,
    避免把不相干的连接误判成同一个账号。
    """
    acc = account or {}
    uid = str(acc.get("gameUid") or acc.get("uid") or acc.get("platformUid") or "")
    if not uid:
        return None
    h = host or acc.get("host") or ""
    p = port or acc.get("port") or ""
    return "%s@%s:%s" % (uid, h, p)


def live_connection(identity):
    """查这个账号身份当前有没有活着的连接(没有返回 None)。"""
    if not identity:
        return None
    with _LIVE_CONNS_MUTEX:
        lst = list(_LIVE_CONNS.get(identity) or ())
    for cur in lst:
        if cur.sock is None:
            continue
        # 服务端已经把连接关了的话(sock 还在但已 EOF), 不算"活着" —— 允许重连。
        if cur.sock_dead():
            continue
        return cur
    return None


def live_connections(identity):
    """该身份下**所有还连着**的连接(可能有多条: 网页自己 + 并行引擎 + 猎人)。"""
    if not identity:
        return []
    with _LIVE_CONNS_MUTEX:
        lst = list(_LIVE_CONNS.get(identity) or ())
    out = []
    for cur in lst:
        try:
            if cur.sock is not None and not cur.sock_dead():
                out.append(cur)
        except Exception:  # noqa: BLE001
            continue
    return out


def claim_connection(identity, client):
    """登记一条活连接(同身份可有多条; 重复登记同一条则忽略)。"""
    if not identity:
        return True
    with _LIVE_CONNS_MUTEX:
        lst = _LIVE_CONNS.setdefault(identity, [])
        if not any(x is client for x in lst):
            lst.append(client)
    return True


def release_connection(identity, client=None):
    """注销一条连接(close 时调用)。

    ``client is None`` 表示"清掉全部"(只有测试/强制清理在用);
    正常路径一定带 client, 只摘掉它自己 —— 否则会把同账号**别人**那条
    误摘掉, 登记表就再也不是"谁在连着"的真实写照。
    """
    if not identity:
        return
    with _LIVE_CONNS_MUTEX:
        lst = _LIVE_CONNS.get(identity)
        if not lst:
            return
        if client is None:
            _LIVE_CONNS.pop(identity, None)
            return
        left = [x for x in lst if x is not client]
        if left:
            _LIVE_CONNS[identity] = left
        else:
            _LIVE_CONNS.pop(identity, None)


def all_live_connections():
    """进程内**所有**还活着的连接(跨账号)。

    用途: 诊断"这个账号到底被谁连着"。线上出过"锁显示 auto-hunt 占用、
    但网页看不到任何猎人"的情况(2026-11-21)—— 光看锁文件猜不出来,
    必须能一眼看到"谁建了这条连接、活了多久、发了多少请求"。
    """
    out = []
    with _LIVE_CONNS_MUTEX:
        items = list(_LIVE_CONNS.items())
    for identity, lst in items:
        for cur in lst:
            try:
                if cur.sock is None or cur.sock_dead():
                    continue
                diag = {}
                try:
                    diag = cur.conn_diag() or {}
                except Exception:  # noqa: BLE001
                    diag = {}
                out.append({
                    "identity": identity,
                    "owner_tag": getattr(cur, "owner_tag", "") or "-",
                    "pid": getattr(cur, "owner_pid", None),
                    "tid": getattr(cur, "owner_tid", None),
                    "host": getattr(cur, "host", ""),
                    "port": getattr(cur, "port", 0),
                    "age": int(diag.get("age") or 0),
                    "requests": int(diag.get("requests") or 0),
                    "key_id": getattr(cur, "key_id", None),
                })
            except Exception:  # noqa: BLE001
                continue
    return out


def drop_identity(identity):
    """强制关掉并注销某账号身份下的**全部**连接, 返回清掉几条。

    ⚠️ 为什么要这个(2026-11-20 线上「无法断开连接」):
    一个进程里, 同一个账号可能先后留下**多个** CokClient 对象 ——
    网页自己的、并行引擎的、猎人跑完没关干净的……
    只 `close()` 手里那个对象, 等于只关掉了"其中一条";
    真正挡路的往往是**另一条**。
    用户点「重连」→ 建连前查到这个身份还"活着"→ 报
    「同账号已有另一条活跃连接」, 且**永远**重连不上(因为那条没人去关)。
    这里按身份统一收干净, 断开的语义才和用户预期一致。
    """
    if not identity:
        return 0
    with _LIVE_CONNS_MUTEX:
        lst = _LIVE_CONNS.pop(identity, [])
    n = 0
    for cur in lst:
        try:
            cur.close()
            n += 1
        except Exception:  # noqa: BLE001
            continue
    return n


#: 进程内持锁状态。flock 是**按 fd**生效的, 同一进程里另开一个 fd 去 flock
#: 同一个文件会和自己冲突 —— 所以同线程嵌套取锁必须走计数, 不能再 flock。
#:
#: ⚠️ 但「可重入」只能对**同一个线程**成立。计数是进程级的, 如果不分线程,
#: 另一个线程(poll 轮询 vs 打怪线程)会误以为自己拿到了独占权, 两个线程
#: 同时连游戏服 → 服务端互踢(表现为"连接被服务端关闭")。
#: 所以这里记住持有者的 thread id, 只有同线程才走计数。
#:
#: 多账号: 每把锁(每个账号一个锁文件)各记一份状态, 按锁文件路径索引。
_LOCK_MUTEX = threading.Lock()
_LOCK_STATES = {}


def _lock_state(path):
    """取某锁文件的进程内持锁状态(没有则初始化)。调用方须持 _LOCK_MUTEX。"""
    st = _LOCK_STATES.get(path)
    if st is None:
        st = {"fd": None, "depth": 0, "purpose": "", "tid": None}
        _LOCK_STATES[path] = st
    return st


def _release_lock_once(path):
    """把进程内持锁计数减一; 归零时真正解锁并关 fd。

    注意: 释放**不**校验线程 —— 打怪的锁是 action 线程拿的, 却由打怪线程
    通过 emit("done"/"stopped") 归还, 跨线程释放是设计内的。
    真正要防的是"另一个线程假装自己拿到了锁"(nested 判定), 那在
    account_lock 里按 thread id 判定。
    """
    fdd = None
    with _LOCK_MUTEX:
        st = _lock_state(path)
        st["depth"] = max(0, st["depth"] - 1)
        if st["depth"] == 0:
            fdd = st["fd"]
            st["fd"] = None
            st["purpose"] = ""
            st["tid"] = None
    if fdd is not None:
        try:
            # ⚠️ 必须在解锁**之前**清掉持有者信息 —— flock 释放了但文件里
            # 还留着 "pid purpose" 的话, 页面会显示一个根本不存在的占用者。
            # ftruncate 只改长度, 不动 fd 偏移量 —— 必须先 lseek 回 0,
            # 否则 write 会写进空洞, 文件里留下一堆 NUL。
            os.ftruncate(fdd, 0)
            os.lseek(fdd, 0, os.SEEK_SET)
            os.write(fdd, b"free\n")
        except OSError:
            pass
        try:
            fcntl.flock(fdd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fdd)
        except OSError:
            pass


def _thread_alive(tid):
    """这个 thread id 对应的线程还在吗?

    `threading.enumerate()` 只返回**还没结束**的线程, 所以已结束的
    (异常退出 / 正常返回)线程查不到 —— 这正是我们要的判据。
    """
    if tid is None:
        return False
    try:
        for t in threading.enumerate():
            if t.ident == tid:
                return True
    except Exception:  # noqa: BLE001
        return True      # 查不了就当作"还活着"(保守: 不抢锁)
    return False


def _reclaim_stale_lock(path):
    """回收**泄漏**的账号锁: 进程内持有者线程已经死了。

    ⚠️⚠️ 为什么需要(2026-11-21 线上根因):
    这把锁是 flock(按 fd 生效)。持有它的线程如果**异常退出**、没走到
    `__exit__`, 那把 fd 不会被关, flock 也就不会释放 ⇒
    **这个账号被永久锁死**: 网页轮询/体力/保护罩/背包/点打怪全部报
    "账号正被占用", 而且**同进程内也抢不回来**(flock 按 fd, 同进程
    另开一个 fd 也会冲突) ⇒ 只有重启服务才能恢复。

    ⇒ 现在: 取锁失败时先看"进程内记录的持有者线程"是不是已经死了 ——
    是 ⇒ 判定为泄漏锁, 强行解锁并接管。

    返回 True = 已回收, 调用方应该重试。
    """
    with _LOCK_MUTEX:
        st = _lock_state(path)
        depth = st.get("depth") or 0
        tid = st.get("tid")
        fdd = st.get("fd")
        if not depth or tid is None or fdd is None:
            return False
        if _thread_alive(tid):
            return False
    # 持有者线程已经死了 ⇒ 锁泄漏了(没人会来 __exit__) ⇒ 强行解锁
    try:
        os.ftruncate(fdd, 0)
        os.lseek(fdd, 0, os.SEEK_SET)
        os.write(fdd, b"free\n")
    except OSError:
        pass
    try:
        fcntl.flock(fdd, fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(fdd)
    except OSError:
        pass
    with _LOCK_MUTEX:
        st = _lock_state(path)
        st["fd"] = None
        st["depth"] = 0
        st["purpose"] = ""
        st["tid"] = None
    log("[!] 回收了泄漏的账号锁(%s): 持有者线程已死, 账号重新可用"
        % os.path.basename(path))
    return True


@contextlib.contextmanager
def account_lock(timeout=0.0, purpose="", key=None):
    """占用账号互斥锁(进程内可重入)。

    timeout=0 表示**不等待**, 拿不到就立刻抛 AccountBusy(调用方应当跳过本轮)。
    用法:
        with account_lock(timeout=5, purpose="web poll"):
            ...连游戏服...

    key 是账号 id(gameUid)。不传则用默认单账号锁(行为同改造前);
    传了则每个账号一把独立锁, 不同账号并发不互相阻塞。

    **可重入**: 同一**线程**里嵌套取锁不会自己把自己挡掉(只加计数)。
    这条必须有 —— 网页控制台的 action() 已经持锁, 里面的
    _hunter_start() 要把锁**继续持有**到打怪结束, 如果嵌套取锁失败,
    点「开始自动打怪」就会报"账号被占用"。

    ⚠️ **可重入只对同一个线程成立**。另一个线程(比如后台轮询)来取锁时,
    必须真的去 flock —— flock 按 fd 生效, 同进程不同 fd 也会冲突, 于是
    另一个线程会拿到 AccountBusy 而不是假装自己拿到了独占权。
    否则两个线程会同时连游戏服, 服务端把其中一个踢掉。
    """  # noqa: E501
    path = lock_file_for(key)
    with _LOCK_MUTEX:
        st = _lock_state(path)
        nested = (st["depth"] > 0
                  and st["tid"] == threading.get_ident())
    if nested:
        with _LOCK_MUTEX:
            _lock_state(path)["depth"] += 1
        try:
            yield
        finally:
            _release_lock_once(path)
        return

    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    deadline = time.time() + max(0.0, timeout)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as e:
                if e.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                # ⚠️ 拿不到锁时先看是不是**泄漏的锁**(持有者线程已死):
                #    是就回收掉再抢 —— 否则这个账号会被永久锁死(2026-11-21 线上根因)。
                if _reclaim_stale_lock(path):
                    continue
                if time.time() >= deadline:
                    raise AccountBusy(
                        "账号正被占用(同账号只允许一个连接)%s"
                        % (("; " + purpose) if purpose else ""))
                time.sleep(0.2)
        try:
            os.ftruncate(fd, 0)
            os.write(fd, ("%d %s\n" % (os.getpid(), purpose or "-")).encode())
        except OSError:
            pass
        with _LOCK_MUTEX:
            st = _lock_state(path)
            st["fd"] = fd
            st["depth"] = 1
            st["purpose"] = purpose
            st["tid"] = threading.get_ident()
        try:
            yield
        finally:
            _release_lock_once(path)
    except BaseException:
        # 还没成功拿到锁就退出了(flock 失败/抛异常) —— 别把 fd 泄漏掉
        with _LOCK_MUTEX:
            st = _lock_state(path)
            if st["fd"] == fd:
                st["fd"] = None
                st["depth"] = 0
                st["tid"] = None
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def account_holder(key=None):
    """当前锁文件里记的持有者(给页面显示用)。

    ⚠️ **以 flock 为准, 不以文件内容为准**(2026-11-16 服务器实测):
    文件里的 "pid purpose" 是**拿锁时写、还锁时清**的; 持有者进程被
    kill / 脚本被 timeout 杀掉时, 锁早就随进程退出释放了, 但文件里还留着
    "12345 web-poll" —— 页面据此显示
    「账号正被占用 · 当前持有: 12345 web-poll」, 极具误导性
    (实测就是探测脚本被 timeout 杀掉后留下的残留)。

    ⇒ 先探一次 flock: 拿得到 = 没人真的占着 = 返回空;
      拿不到 = 真有人占着 = 再读文件里的 holder 文本。
    """
    path = lock_file_for(key)
    held = True
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError:
        return ""
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            held = False
        except OSError:
            held = True
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    if not held:
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            # 清掉 NUL / 空白 —— 文件可能被旧版本写过空洞
            raw = " ".join(f.read().split("\0")).strip()
            # "free" 是空闲占位, 不是持有者
            return "" if raw == "free" else raw
    except Exception:
        return ""


def account_is_busy(key=None):
    """锁现在是否被别人占着(不抢, 只看)。"""
    fd = os.open(lock_file_for(key), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        except OSError:
            return True
    finally:
        os.close(fd)


def account_holder_info(key=None):
    """锁持有者信息。

    flock 的锁绑在 open file description 上, **同进程用另一个 fd 再 flock 也会失败**,
    所以「本进程正在用账号」时 `account_is_busy()` 会返回 True —— 那是自指, 不是别人占用。
    这里把「是不是我自己」单独算出来, 免得页面拿自己占的锁报警。

    返回 {'holder': 原始字符串, 'pid': int|None, 'self': bool}
    """
    raw = account_holder(key)
    pid = None
    parts = raw.split()
    if parts and parts[0].isdigit():
        try:
            pid = int(parts[0])
        except ValueError:
            pid = None
    return {"holder": raw, "pid": pid,
            "self": pid is not None and pid == os.getpid()}


#: 持有者用途里代表「**长时独占**」的关键词 —— 碰到这些不该等, 要立刻让路。
#: (自动打怪要整段占着账号; 全图扫描同理)
_LONG_HOLD_PURPOSES = ("auto-hunt", "hunter", "scan-world", "scan", "collect")


def holder_is_transient_self(key=None):
    """锁的持有者是不是**本进程的短时占用**(比如网页后台轮询线程)。

    ⚠️ 为什么需要这个判断(2026-11-16 线上反馈):
    flock 绑在 open file description 上, **同进程用另一个 fd 再 flock 也会失败** ——
    所以网页后台轮询线程拿着锁的时候, 用户点「重连」会被**自己人**挡下,
    报「账号正被占用(同账号只允许一个连接)」, 而用户明明看到所有连接都已断开。
    这类占用是**瞬时**的(轮询一轮就还), 正确做法是**退避重试**, 不是直接失败。

    但持有者是「自动打怪 / 全图扫描」时(长时独占), 就不该等 ——
    那种情况要立刻让路并给明确提示。

    返回 True = 本进程短时占用(可以等); False = 不是(不该等)。
    """
    info = account_holder_info(key)
    if not info.get("self"):
        return False
    holder = (info.get("holder") or "").lower()
    for kw in _LONG_HOLD_PURPOSES:
        if kw in holder:
            return False
    return True


@contextlib.contextmanager
def account_lock_retry(timeout=12.0, purpose="", key=None,
                       backoff=0.3, max_backoff=1.2):
    """拿不到锁时, 遇到「本进程短时占用」就退避重试。

    与 `account_lock` 的区别:
    * `account_lock(timeout=N)` —— 拿不到就干等 N 秒, 等不到就抛 AccountBusy;
      等的过程中**不看**是谁占着。
    * `account_lock_retry` —— 等不到时先看持有者:
      - 持有者是**本进程**的后台轮询(短时) -> 继续退避重试(它马上就还)
      - 持有者是别的进程 / 自动打怪 / 全图扫描 -> 立刻抛, 别让用户干等

    用在「网页操作」这类必须真正拿到锁才行的路径上(点重连 / 开自动打怪)。
    """
    deadline = time.time() + max(0.0, timeout)
    attempt = 0
    ctx = None
    while True:
        attempt += 1
        ctx = account_lock(timeout=0.0, purpose=purpose, key=key)
        try:
            ctx.__enter__()
        except AccountBusy:
            if time.time() >= deadline or not holder_is_transient_self(key):
                raise
            time.sleep(min(backoff * attempt, max_backoff))
            continue
        break
    try:
        yield
    finally:
        try:
            ctx.__exit__(None, None, None)
        except Exception:  # noqa: BLE001
            pass


def apply_account_types(acc, template=None):
    """把账号 dict 里的整数字段恢复成正确的 SFS 类型(见 cok_sfs.restore_typed_fields)。

    JSON 存盘会把 TypedInt 退化成裸 int, 再读回来时 SFS 编码类型就变了
    (gmLogin 0 -> BYTE, screen_h 2577 -> SHORT), 服务端会直接拒登。
    """
    if not isinstance(acc, dict):
        return acc
    tmpl = template if template is not None else ACCOUNT
    return restore_typed_fields(acc, tmpl)


def load_account(source=None):
    """加载账号参数。

    source 可以是:
      None        -> 用内置默认值
      "<文件路径>"  -> 读 JSON 文件
      "device"     -> 直接从设备 SharedPreferences 读(需 root)
    """
    if source == "device":
        from cok_account import load_account as _la
        return _la()
    if source and os.path.isfile(source):
        with open(source, encoding="utf-8") as fh:
            return apply_account_types(json.load(fh))
    return {}


def load_typed_catalog(path=None):
    """载入带 SFS 类型的命令参数目录。

    服务端对参数类型敏感: 同一个字段用 STRING 传会返回 E000000, 用 INT 就正常。
    另外合并 `param-types-override.json`(静态反出但没抓到包的手工修正),
    手工条目可用 "auto": false 表示只纠正类型、不自动补默认值。
    """
    here = os.path.dirname(os.path.abspath(__file__))
    if path is None:
        path = _res("command-catalog-typed.json")
    cat = {}
    for p in (path, _res("param-types-override.json")):
        try:
            with open(p, encoding="utf-8") as fh:
                d = json.load(fh)
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        for cmd, specs in d.items():
            if cmd.startswith("_") or not isinstance(specs, list):
                continue
            cat.setdefault(cmd, [])
            have = {s.get("key") for s in cat[cmd]}
            for s in specs:
                if s.get("key") not in have:
                    cat[cmd].append(s)
    return cat


_TYPE_MAP = {
    "BYTE": SFS_BYTE, "SHORT": SFS_SHORT, "INT": SFS_INT, "LONG": SFS_LONG,
}


def encode_param(value, type_name):
    """按目录里记录的类型把值转成可编码对象。"""
    if type_name in _TYPE_MAP:
        try:
            return TypedInt(int(value), _TYPE_MAP[type_name])
        except (TypeError, ValueError):
            return str(value)
    if type_name == "BOOL":
        return bool(int(value)) if str(value) not in ("true", "True") else True
    return value


def _resp_is_empty(decoded):
    """这条响应是不是"空壳"(有命令名但没有有效 params)。

    ⚠️ 为什么需要它(2026-11-20 线上「日常一键领取全不好用」根因):

    服务端把会话降级 / 丢掉新连接的首条业务请求时, **照样会回**一条
    `p.c` == 请求名的帧, 只是里面没有真正的 params —— `_decode_response`
    于是走 `__raw__` 兜底, 返回 `{"__raw__": obj}`; 参数是空 dict 时
    返回 `{"__qqq__": None, "__cmd__": ..., "__params__": {}}`。
    这两种都**不是**有效响应, 但命令名对得上, 老代码就当成功返回了:
      * 上层拿到空 dict ⇒ 页面/自动化"读不到数据";
      * 真正那条数据帧还在 socket 里 ⇒ 下一次 `_recv_exact(3)` 读到的是
        它**载荷中间**的字节 ⇒ 帧头错位 ⇒ `unknown type 0x.. at 0`。

    所以这里把"空壳"识别出来, 让调用方继续等真正的数据帧(而不是返回空)。
    """
    if not isinstance(decoded, dict):
        return False
    if "__raw__" in decoded and len(decoded) <= 2:
        return True
    p = decoded.get("__params__")
    if p is not None and not p:
        # 空 dict / 空 list 都算空壳; 有 __qqq__ 也不代表有数据
        return True
    return False


class CokClient(object):
    #: 请求命令名 → 服务端实际回的命令名。
    #:
    #: ⚠️ 服务端对少数命令回的 `p.c` 和请求名不一样, 精确匹配就永远等不到
    #: (2026-11-19 实测): `login.init` 的响应里 `p.c` 是 **`init`**,
    #: 响应体 17KB, `p.p = {qqq: 密钥ID, rlQW45Y: hex}`, 解出来就是背包数据。
    #: 没有这张表时, 那个 17KB 的帧被当成推送丢掉, 命令一直等到超时。
    RESP_ALIASES = {
        "login.init": ("init",),
        # ⚠️ 服务端的 `p.c` **不能当"响应命令名"用**(2026-11-20 抓帧实测):
        #    build.info            -> 回 `init`
        #    overview_new.data     -> 回 `push.server.action`
        #    dailyQuest2025.data   -> 回 `overview_new.data`(← 上一条的!)
        # 也就是说 `p.c` 是"服务端这条消息自己的名字", 号跟请求对不上;
        # 真正的响应**就是服务端下一条主动推的数据帧**(中间夹着 push.server.action
        # 这类推送)。
        #   ⇒ 老代码按 `p.c == 请求名` 精确匹配 ⇒ 大部分命令"无响应",
        #     而帧还留在 socket 里 ⇒ 后续命令读到错位字节 ⇒ `unknown type 0x78 at 0`。
        # 现在: 请求之后**第一帧业务数据**(非推送)就算本命令的响应。
        "build.info": ("init", "build.info"),
        "overview_new.data": ("push.server.action", "overview_new.data"),
        "dailyQuest2025.data": ("overview_new.data", "dailyQuest2025.data"),
    }
    #: 推送类命令名(服务端主动下发, **不是**任何请求的响应)。
    #: 读到这些要跳过继续等; 也用来判断"这一帧是不是业务数据"。
    PUSH_CMDS = ("push.server.action", "push.notice", "push.chat")

    def __init__(self, host=DEFAULT_HOST, port=DEFAULT_PORT, timeout=30.0, account=None):
        # ⚠️ 超时**永远不能是 None**(None = 阻塞模式): 服务端把连接踢掉后
        # recv 会永远不返回, 整个进程卡死。兜一个默认值。
        self.timeout = timeout or 30.0
        self.account = dict(ACCOUNT)
        if account:
            self.account.update(account)
        # Imported accounts from early Android builds can contain explicit
        # empty values for protocol-wide defaults. ``dict.update`` would let
        # those blanks erase the packaged defaults: login still succeeds, but
        # the server silently discards every encrypted feature request. Only
        # restore fields which are shared protocol configuration, never an
        # account identity or channel token.
        #
        # ⚠ 2026-11-12: 默认值**不能是脱敏占位符**。公开仓库里 ACCOUNT 的
        #   baseActiveKey 是 "<baseActiveKey>" 这种形态, 把它当真值回填 =
        #   给服务端发一个假字段 —— 登录能过, 但服务端会丢弃所有加密指令
        #   (表现是"连上了但界面全空")。真值从本地缓存/账号库取
        #   (cok_accounts.public_fields), 那是协议级公共字段, 所有账号同值。
        defaults = _public_defaults()
        for key in ("baseActiveKey", "appVersion", "luaVersion", "channelSign",
                    "isSmall", "isHDLogin", "lang", "region", "fromCountry",
                    "subscriberId", "phoneDevice", "pfchild", "gaid", "gmUid",
                    "afUID", "googlePlay", "pfSign", "linkname",
                    "instantAppCookie"):
            cur = self.account.get(key)
            if cur and not _is_placeholder(cur):
                continue  # 已有真值, 保留
            dv = defaults.get(key)
            if dv and not _is_placeholder(dv):
                self.account[key] = dv
        # ⚠️ appVersion 下限(2026-11-19): 游戏服已升到 12.10.0, 老版本客户端
        # 登录会被"降级" —— 会话建立成功但**所有业务命令被静默丢弃**(回 0 字节)。
        # 账号库 / APK 种子里存的旧版本号在这里统一抬到下限。
        cur_ver = str(self.account.get("appVersion") or "")
        if _ver_tuple(cur_ver) < _ver_tuple(MIN_APP_VERSION):
            self.account["appVersion"] = MIN_APP_VERSION
        if not self.account.get("parseRegisterId"):
            # This is an installation registration marker, not an account
            # credential. A locally generated UUID is valid for Android
            # imports which did not have one persisted yet.
            self.account["parseRegisterId"] = str(uuidlib.uuid4())
        if not isinstance(self.account.get("device_info"), dict) or not self.account["device_info"]:
            self.account["device_info"] = dict(ACCOUNT.get("device_info") or {})
        else:
            # The Android package used to persist the literal placeholder
            # ``Android`` as os_version. This field is a protocol client
            # marker (rather than the device's Android release); the official
            # client sends the fixed value from ACCOUNT. That placeholder
            # authenticates, yet makes the server drop every feature command.
            # Repair existing imports in memory so users needn't re-add roles.
            device_info = self.account["device_info"]
            if device_info.get("os_version") == "Android":
                device_info["os_version"] = (ACCOUNT.get("device_info") or {}).get(
                    "os_version", "9.9.9")
        # Compatibility migration for Guopan accounts imported by builds which
        # omitted platformToken. The server-facing token is the role part of
        # ``ewanqf:<token>``; deriving it locally repairs existing accounts
        # without exposing credentials or requiring a second password login.
        pf_id = str(self.account.get("pfId") or "")
        if pf_id.startswith("ewanqf:") and ":" in pf_id:
            # Account dictionaries are first overlaid onto a generic template.
            # A legacy import can therefore carry a *non-empty token from a
            # different channel*. For Guopan, pfId and platformToken identify
            # the same selected role, so the pfId suffix is authoritative.
            self.account["platformToken"] = pf_id.partition(":")[2]
        # ⚠️ 贴回 SFS 整数类型: 账号可能来自 JSON(多账号库 / --account 文件),
        #    JSON 会把 TypedInt(INT) 退化成裸 int, 编码时 gmLogin 变成 BYTE、
        #    device_info 里的数字变成 SHORT —— 服务端对登录参数类型敏感,
        #    类型一错就拒登(响应 id 是数字 + init.error 推送)。
        restore_typed_fields(self.account, ACCOUNT)
        # 账号里带的服务器地址优先(设备上的 account_ip/account_port)
        self.host = self.account.get("host") or host
        self.port = int(self.account.get("port") or port)
        # 建连者身份(进程 + 线程): "这个账号的连接是谁占着" 要能一眼看出来,
        # 否则同账号多引擎/多运行时的问题只能靠猜。
        self.owner_pid = os.getpid()
        self.owner_tid = threading.get_ident()
        self.owner_tag = ""
        self.sock = None
        self.key = None
        self.key_id = None
        #: 进程内互斥用的账号身份(同账号同节点 = 同一条连接身份)
        self.conn_identity = conn_identity(self.account, self.host, self.port)
        #: 统计: 这条连接发了多少条业务命令(诊断"被踢前发了多少请求"用)
        self.req_count = 0
        #: 这条连接是什么时候建立的(诊断"活了多久被踢"用)
        self.connected_at = 0.0
        self.cok_prefix = random.randint(100000, 999999)
        self.seq = 0
        self.catalog = load_typed_catalog()
        self.rbuf = b""
        # 服务端主动推送帧(与请求命令不匹配的响应)。原先被静默丢弃,
        # 现在收集起来, 供"被攻击自动开保护罩"这类事件触发使用。
        self.pushes = []
        #: 可选的响应观察者: on_response(cmd, decoded) —— 解码后的**每个**
        #: 响应和推送都会调一次。用来被动学习"服务端下发的道具实例 uuid"
        #: (玩家背包没有只读接口, 只能从下发事件里学)。
        self.on_response = None
        # ⚠️⚠️ **同一条 socket 的 I/O 互斥锁**(2026-11-21 线上根因修复)。
        #
        # 这个协议**不是多路复用**的: 一条连接上, 请求和响应必须严格一问一答。
        # 以前 `call()` 没有任何锁, 于是两个线程(网页轮询 / 猎人 / 背包刷新 /
        # 推送监听)同时用同一个 CokClient 发命令时:
        #   * A 发出请求1, B 发出请求2;
        #   * A 先读到响应2 —— 那是 B 的! A 把它当成自己的结果返回了;
        #   * B 一直等不到响应1 -> 超时 -> 重发 -> 请求越堆越多。
        # 线上日志里的铁证(2026-11-21):
        #   "[!] al.showhelp 用退路认了 p.c=al.task.get.published 的帧"
        #   "[!] al.donate.rank.today 用退路认了 p.c=science.data.init 的帧"
        #   "[!] 帧解析失败(unpack_from requires a buffer of at least 49287 bytes
        #      for unpacking 2 bytes at offset 49285 (actual buffer size is 33))"
        # —— 最后那条是**帧错位**: 一个线程把另一个线程的载荷当帧头解了,
        # 于是后面整条连接全是垃圾(滑窗重对齐、`unknown type 0x..` 连环)。
        #
        # ⇒ 现在所有会读 socket 的入口(call / receive_pushes)都持这把锁,
        #   同一条连接上永远只有一个线程在等响应。
        self._io_lock = threading.RLock()

    def _io(self):
        """取这条连接的 I/O 锁(懒加载)。

        有些地方用 `CokClient.__new__(CokClient)` 直接造对象(测试里),
        绕过了 `__init__` ⇒ 锁可能不存在 ⇒ 这里兜底建一个。
        """
        lk = getattr(self, "_io_lock", None)
        if lk is None:
            lk = threading.RLock()
            self._io_lock = lk
        return lk
        # 登录后服务端下发的 `init` 推送(全局状态)。**只在这里下发**的数据
        # 有: cargo(码头宝箱的奖励物品/刷新时间)、building、assets 等。
        # 不缓存下来的话, 这些数据就永远拿不到 —— 端口卡片第一行
        # (type=0 的"码头宝箱"位)就是这么显示不出来的。
        self.init_params = {}

    # ---------------- 底层 ----------------
    def sock_dead(self):
        """这条连接是不是已经死了(服务端关了 / socket 没了)。

        判据: socket 没了 = 死; socket 还能 select 出"可读"且 peek 到底是
        **空** = 服务端已发 FIN = 死; 可读但有数据 = 服务端推了包(正常)。
        """
        s = self.sock
        if s is None:
            return True
        try:
            import select as _select
            r, _, _ = _select.select([s], [], [], 0)
            if not r:
                return False
            try:
                peek = s.recv(1, socket.MSG_PEEK)
            except (BlockingIOError, InterruptedError):
                return False
            except OSError:
                return True
            return peek == b""
        except Exception:  # noqa: BLE001
            return False

    def connect(self, retries=3, backoff=5.0, force=False):
        """连游戏服。

        ⚠️ **同账号只允许一条活连接**(进程内互斥):
        游戏服只保留**最新**的连接, 旧的那条会被服务端立刻关掉
        (实测 2026-11-16)。所以这里在建连**之前**先查登记表:
        同一个账号已经有活连接时直接抛 AccountBusy ——
        **绝不能**去建第二条连接把网页自己的/打怪那条踢掉。

        `force=True` 给" rightful owner"(自动打怪)用: 它会把别人那条
        **真正关掉**再建自己的。

        ⚠️⚠️ **force 不是"跳过检查", 是"我来接管"**(2026-11-16 服务器实测):
        原来 force=True 只是**跳过**检查, 自己那条照样建 —— 于是
        "无主运行时"的网页连接(见 `PlatformManager.get("")`)和猎人那条
        **同时存在**, 两条都是活的; 之后网页那边一发请求, 服务端就把
        猎人那条关掉(日志: 猎人 `连接被服务端关闭(已收 0/3 字节)`,
        网页那边 seq 连续、毫发无损)。
        ⇒ 现在 force=True 会**先 close() 掉别人那条**, 保证任一时刻
        这个账号只有一条连接。
        """
        other = live_connection(self.conn_identity)
        if other is not None and other is not self:
            # ⚠️ **同进程**里的"占用"多半不是真占用, 而是上一轮同步/并行引擎
            # 留下的**还没被任何人持有**的残留连接(它甚至在 CLOSE_WAIT 里)。
            # 这时还去逼用户"先停掉正在占用这个账号的任务"是死路:
            # 那条连接没有任何页面入口能关掉它 —— 用户看到的就是
            # 「点了重连, 报同账号已有另一条活跃连接, 永远连不上」。
            # ⇒ 同进程内直接接管(force 语义), 只有**跨进程**才提示用户。
            try:
                same = (getattr(other, "owner_pid", None) == os.getpid())
            except Exception:  # noqa: BLE001
                same = False
            if not force and not same:
                raise AccountBusy(
                    "同账号已有另一条活跃连接(游戏服只保留最新的一条): "
                    "请先停掉正在占用这个账号的任务"
                    "(占用者 pid=%s 标签=%s 身份=%s)"
                    % (getattr(other, "owner_pid", "?"),
                       getattr(other, "owner_tag", "") or "-",
                       getattr(other, "conn_identity", "?")))
            try:
                other.close()
            except Exception:  # noqa: BLE001
                pass
            # 保险: 登记表可能还指向别的对象(同一身份被反复建连过)
            try:
                drop_identity(self.conn_identity)
            except Exception:  # noqa: BLE001
                pass
        last = None
        for attempt in range(retries):
            try:
                self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
                self.sock.settimeout(self.timeout)
                self.connected_at = time.time()
                log("[*] 已连接 %s:%d" % (self.host, self.port))
                claim_connection(self.conn_identity, self)
                return self
            except Exception as e:  # noqa: BLE001
                last = e
                log("[!] 连接失败(%d/%d): %s" % (attempt + 1, retries, e))
                if attempt + 1 < retries:
                    time.sleep(backoff)
        raise CokError("无法连接 %s:%d —— %s" % (self.host, self.port, last))

    def close(self):
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass
        self.sock = None
        release_connection(self.conn_identity, self)

    def conn_diag(self):
        """连接诊断信息(被踢时告诉用户"活了多久 / 发了多少请求")。"""
        age = 0.0
        if self.connected_at:
            age = max(0.0, time.time() - self.connected_at)
        return {
            "age": round(age, 1),
            "requests": int(self.req_count),
            "identity": self.conn_identity or "",
        }

    def _send_frame(self, obj):
        payload = encode_object(obj)
        frame = bytes([0x80]) + struct.pack(">H", len(payload)) + payload
        self.sock.sendall(frame)
        return frame

    def _recv_exact(self, n):
        while len(self.rbuf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise CokError("连接被服务端关闭（已收 %d/%d 字节）" % (len(self.rbuf), n))
            self.rbuf += chunk
        out, self.rbuf = self.rbuf[:n], self.rbuf[n:]
        return out

    @staticmethod
    def _is_zlib_head(head):
        """判断 head 是不是 zlib 流的开头(CMF/FLG)。

        zlib 头 2 字节: CMF=0x78(deflate/32K窗口), FLG 使 (CMF<<8|FLG)%31==0。
        """
        return len(head) >= 2 and head[0] == 0x78 and ((head[0] << 8) | head[1]) % 31 == 0

    def _skip(self, n):
        """丢掉缓冲里的 n 个字节(不够就从 socket 补读)。"""
        while len(self.rbuf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise CokError("连接被服务端关闭（需要 %d 字节，只收到 %d 字节）"
                               % (n, len(self.rbuf)))
            self.rbuf += chunk
        self.rbuf = self.rbuf[n:]

    def _read_zlib_stream(self, seed=b""):
        """把 socket 里的字节当成**一整条裸 deflate 流**读到结束。

        ⚠️ 2026-11-19 三个实测出来的坑(游戏服升到 12.10.0 后才暴露):

        1. **长度字段不可信**: 服务端的大响应帧(实测 14KB 帧)帧头的长度字段
           与实际流长度经常对不上, 所以这里**一律不用长度**, 解到 deflate 流
           自然结束为止。
        2. **服务端的 adler32 校验和是错的**(实测: 下发 6d650500, 实际算出
           7a65a11e)。`zlib.decompress` 会因此报 "incorrect data check" 直接
           失败 —— 所以这里用 **raw deflate**(wbits=-15), 不校验 adler32。
        3. 流后面多出来的字节(adler32 + 后续帧)必须退回缓冲, 否则后面全错位。

        seed 是已经读出来的**裸 deflate 数据**(不含 zlib 的 2 字节头)。
        """
        d = zlib.decompressobj(-15)
        out = []
        data = seed + self.rbuf
        self.rbuf = b""
        while True:
            try:
                out.append(d.decompress(data))
            except zlib.error as e:
                # 不是我们的流(短错误帧 / 心跳): 丢弃已读字节, 下一轮
                # 从 socket 重新对齐帧头。
                break
            if d.eof:
                # 多读出来的字节要退回缓冲, 否则后面的帧全错位
                if d.unused_data:
                    self.rbuf = d.unused_data + self.rbuf
                break
            chunk = self.sock.recv(65536)
            if not chunk:
                raise CokError("连接被服务端关闭（zlib 流未结束）")
            data = chunk
        return b"".join(out)

    def _skip_adler32(self, prefix=b""):
        """吃掉 zlib 流尾部的 4 字节 adler32(raw deflate 不消费它)。

        ⚠️ zlib 流的格式保证: `CMF FLG + deflate 数据 + adler32(4)`。
        raw deflate(wbits=-15) 解到 eof 就停, **不消费** adler32。
        帧头声明的长度如果只覆盖到 deflate 末尾, 那 4 个字节就还在 socket 里 ——
        不吃掉它, 下一帧的帧头就变成 adler32 的前 3 字节 ⇒ 永久错位。

        读不到(服务端没发/连接已关)时**原样退回**, 绝不能吃掉下一帧的头。

        `prefix` = 已经在缓冲里、但**还没喂给解压器**的那段字节 ——
        adler32 可能就在它里面(服务端一次发来一大坨时就会这样),
        这时要从 prefix 里取, 不能再去 socket 拿
        (否则会把**下一帧的帧头**当成 adler32 吃掉 ⇒ 永久错位)。
        """
        need = 4 - len(prefix)
        if need <= 0:
            self.rbuf = prefix[4:] + self.rbuf
            return
        if self.sock is None:
            return
        old = None
        try:
            old = self.sock.gettimeout()
            self.sock.settimeout(2.0)
        except Exception:  # noqa: BLE001
            old = None
        chunk = b""
        try:
            chunk = self.sock.recv(need)
        except Exception:  # noqa: BLE001
            chunk = b""
        finally:
            try:
                if old is not None:
                    self.sock.settimeout(old)
            except Exception:  # noqa: BLE001
                pass
        buf = prefix + chunk
        if len(buf) < 4:
            # 没凑满 4 字节 ⇒ 不是 adler32(或者还没到) ⇒ 退回去, 宁可不跳也不吃错
            self.rbuf = buf + self.rbuf
        else:
            self.rbuf = buf[4:] + self.rbuf

    def _read_zlib_payload(self, length=None, restore_on_fail=False):
        """读一条压缩帧的载荷并解压。返回 (SFS 值, 是否成功)。

        `restore_on_fail=True` 是**探测性解码**模式: 解不动时把读走的所有字节
        (缓冲里的 + 从 socket 补读的) 原样退回 `rbuf`, 供调用方继续找。
        正常路径(length 已知)不要开 —— 那条路径的契约是"边界已锁死,
        失败也照样消费掉 length 字节, 下一帧从正确位置开始"。

        ⚠️⚠️ **帧边界必须在解压之前就锁死**(2026-11-21 线上根因修复)。

        旧实现是"先流式解到 eof, 边界靠运气": 一旦 `zlib.decompress` 抛错
        (数据根本不是 deflate 流), 我们已经不知道消费了多少字节 ⇒ 下一轮
        `_recv_exact(3)` 从**载荷中间**读 ⇒ 帧头错位 ⇒
        `unknown type 0x.. at 0` ⇒ 只能滑窗一个字节一个字节地重扫 ⇒
        十万字节的载荷被整个丢掉(线上日志 rbuf=103618 就是这么来的)。

        现在:
          1. **先按帧头声明的长度把载荷读满** —— 边界在这一刻就确定了;
          2. 再按 raw deflate 流式解到 eof(流不够长就从 socket 继续补读);
          3. 解完把多余的字节(adler32 + 下一帧)退回缓冲。

        这样即使长度字段失真也**不会错位**:
          * 长度偏大 → 多读进来的下一帧字节落在 `unused_data` 里, 退回去即可;
          * 长度偏小 → 解压时发现流没结束, 从 socket 接着补读;
          * 解压失败 → 边界仍然清楚(已消费 length 字节), 下一帧从正确位置开始,
            **不需要滑窗重扫**。
        """
        # 1) 按帧头长度读满载荷(锁死帧边界)
        if length is not None and length >= 2:
            data = self._recv_exact(length)
            # ⚠️⚠️⚠️ **绝不能把 rbuf 清空**(2026-11-27 cn1 官方渠道根因):
            #   `_recv_exact(length)` 只取走 length 字节, **socket 里已经读到的
            #   后续字节还留在 rbuf 里**(一次 recv 就能带回几十 KB)。
            #   旧代码这里 `self.rbuf = b""` 把它们**全丢了** ⇒ 大响应
            #   (服务端一次发几百 KB)时, 第一帧读完后后面几十 KB 直接蒸发
            #   ⇒ 从此每帧都从错误位置读 ⇒ 永久错位 ⇒ 表现就是
            #   "命令无响应"(cn1 微博渠道的背包就是这么拉不到的, 实测:
            #   0xa0 小帧(762B)读完后 rbuf 里还剩 64535 字节被清零)。
            #   ⇒ 这些字节必须**接着喂给解压流**(它可能就是同一条压缩消息
            #     的后半段), 或在消息结束后原样退回 rbuf。
            pending = self.rbuf
            self.rbuf = b""
        else:
            data = self.rbuf
            self.rbuf = b""
            pending = b""
        if len(data) < 2:
            if restore_on_fail:
                self.rbuf = data + pending + self.rbuf
            return None, False
        # 载荷头两字节必须是合法的 zlib 头(CMF=0x78 且 (CMF<<8|FLG)%31==0),
        # 否则这帧不是压缩帧 —— 但**边界已经锁死**(上面按 length 读满了),
        # 所以直接放弃这帧即可, 不需要滑窗重扫。
        if not (data[0] == 0x78 and ((data[0] << 8) | data[1]) % 31 == 0):
            if restore_on_fail:
                self.rbuf = data + pending + self.rbuf
            return None, False
        # 2) raw deflate(wbits=-15) 流式解到 eof
        d = zlib.decompressobj(-15)
        out = []
        consumed = data               # 已从缓冲取走、还没喂进解压器的字节序前缀
        # ⚠️⚠️ **zlib 头只能跳一次**(2026-11-21 线上根因修复)。
        # 旧代码在"无 length"分支里已经 `data = data[2:]` 跳过一次, 后面
        # `payload = data[2:]` **又跳了一次** ⇒ 每次走心跳分支(zlib 头跨帧)
        # 就丢掉 deflate 流的**头 2 个字节** ⇒ 解压失败 ⇒ 只能滑窗 1 字节
        # 重对齐 ⇒ 把十万字节的载荷整个丢掉(线上 rbuf=111416 / 65502 连环
        # "unknown type 0x.. at 0"就是这么来的), 连接从此报废。
        payload = data[2:]          # 跳过 zlib 头(CMF/FLG) —— 只跳这一次
        while True:
            try:
                out.append(d.decompress(payload))
            except zlib.error:
                # 解不动 ⇒ 这帧不是我们要的流。但**边界仍然清楚**
                # (上面已经按 length 读满了) ⇒ 直接放弃这帧即可,
                # 下一帧从正确位置开始, 不需要滑窗重扫。
                if restore_on_fail:
                    self.rbuf = consumed + self.rbuf
                return None, False
            if d.eof:
                break
            # ⚠️ **先把缓冲里剩下的字节喂完, 再去 socket 拿**
            #   (顺序不能反: 缓冲里的字节在流上更靠前)。
            if pending:
                payload = pending
                consumed += pending
                pending = b""
                continue
            chunk = self.sock.recv(65536)
            if not chunk:
                if restore_on_fail:
                    self.rbuf = consumed + self.rbuf
                    return None, False
                raise CokError("连接被服务端关闭（zlib 流未结束）")
            consumed += chunk
            payload = chunk
        if d.unused_data:
            # 顺序是 [adler32(4)][下一帧 ...]; raw deflate 不消费 adler32 尾巴,
            # 必须跳过这 4 字节, 只把"下一帧"退回 rbuf, 否则下一帧的帧头
            # 就是 adler32 的前 3 字节 ⇒ 帧错位 ⇒ unknown type 0x40 at 0。
            # ⚠️ unused_data 可能不足 4 字节(服务端提前关闭连接), 此时只退回剩余
            if len(d.unused_data) >= 4:
                self.rbuf = d.unused_data[4:] + pending + self.rbuf
            else:
                self.rbuf = d.unused_data + pending + self.rbuf
        else:
            # ⚠️⚠️ **adler32 可能还在 socket 里**(2026-11-21 线上根因修复)。
            #    帧头声明的长度有时**只覆盖 zlib 头 + deflate 数据**, 不含
            #    尾部那 4 字节 adler32 ⇒ deflate 正好在载荷末尾结束 ⇒
            #    `d.unused_data` 是空的 ⇒ 那 4 个字节还躺在 socket 里。
            #    不吃掉它 ⇒ 下一帧的"帧头"变成 adler32 的前 3 字节 ⇒
            #    永久错位 ⇒ 滑窗 1 字节重对齐把整条载荷丢掉
            #    (线上 rbuf=111416 / 77156 连环 unknown type 0x.. at 0)。
            #    ⇒ zlib 流的格式保证 adler32 一定紧跟在 deflate 后面, 这里补吃。
            #    ⚠️ adler32 可能就在 pending 里(缓冲里已读到的字节),
            #    这时要从 pending 取, 不能去 socket 拿。
            self._skip_adler32(prefix=pending)
        try:
            return read_value(Reader(b"".join(out))), True
        except (ValueError, IndexError):
            return None, False

    def _recv_frame(self, deadline=None):
        # ⚠️⚠️ **全局 deadline(2026-11-24 线上根因)**: 这个循环原来**没有总时限**,
        #    只有每次 `recv` 的 socket 超时(默认 30s)。于是只要对端**持续**有字节
        #    (心跳帧 0xa8 每隔几秒一条)就会不停 `continue`, 永远不返回 ——
        #    而真正那条业务/登录响应因为"同账号只允许一个连接"被顶替后**再也不来**。
        #    结果: 后台轮询线程卡在这里 25 分钟不动, 一直攥着 account_lock(web-poll),
        #    这个号的背包/切号/体力全被"账号被占用"挡死(服务器实测: lock mtime 停在
        #    启动时刻, 线程栈卡在 do_poll)。
        #    ⇒ 传入 deadline 后: 到点就抛 socket.timeout, 调用方(call/握手/登录)
        #    据此失败并**释放账号锁**, 下一轮自然重连。deadline=None 时行为同改造前。
        while True:
            if deadline is not None and time.time() > deadline:
                raise socket.timeout(
                    "接收帧超时(只收到心跳/无本命令响应, 可能连接已被同账号顶替)")
            head = self._recv_exact(3)
            flags = head[0]
            length = (head[1] << 8) | head[2]
            # ⚠️⚠️ **zlib 头自己就是帧的起点**(2026-11-21 线上根因):
            #    服务端发大包时, 压缩数据**前面不一定有 flags+length 帧头** ——
            #    实测原始字节: `a8 00 03 | 35 cd 78 | 9c <deflate...> | adler32(4)`,
            #    也就是 `78 9c` 这个 zlib 头**跨在心跳帧和压缩数据之间**。
            #    旧代码把 0x78 当 flags ⇒ 0x78 & 0x20 == 0 ⇒ 当普通帧 ⇒
            #    SFS 解析必失败 ⇒ 滑窗 1 字节重对齐 ⇒ 把整条载荷丢掉
            #    (线上 rbuf=111416 / 77156 连环 unknown type 0x.. at 0)。
            # ⇒ 识别到合法 zlib 头 ⇒ 直接按压缩帧解(没有帧头、没有长度)。
            if flags == 0x78 and ((0x78 << 8) | head[1]) % 31 == 0:
                self.rbuf = head + self.rbuf
                obj, ok = self._read_zlib_payload()
                if ok:
                    return 0xa0, obj, obj
                continue
            # ⚠️ 压缩帧: **载荷开头两字节**才是 zlib 头, 不是帧头!
            # 旧代码拿 head[:2](=flags + 长度高位)去判断, head[0] 是 flags
            # 永远不可能等于 0x78 ⇒ 流式分支是死代码, 一律走
            # "按长度读满 → zlib.decompress"。而服务端(12.10.0)的长度字段
            # 经常失真、adler32 还算错 ⇒ 必然 zlib.error ⇒ drain() 把 socket
            # 冲干净 ⇒ 后面所有帧错位, 表现为"命令无响应"。
            # 现在改成: 看载荷头 → 裸 deflate 流式解。
            if flags & 0x20:
                if flags == 0xa8:
                    # ⚠️ 心跳帧(flags=0xa8)格式实测(2026-11-21 chk57 210KB 流):
                    #   帧头 a8 00 03, 载荷 3 字节 = [1字节心跳] + [zlib 头第一字节 0x78]
                    #   zlib 头第二字节 0x9c 在下一字节(不在心跳帧载荷里)
                    #   ⇒ 服务端把 zlib 头**跨在心跳帧和下一帧之间**!
                    #   旧代码: 退回 chunk[-2:] 作为 zlib 头，但实测载荷末尾 2 字节
                    #   是 [fb 78]，只有最后 1 字节 0x78 是 zlib 头第一字节，
                    #   第二字节 0x9c 已经在 chunk 外面 ⇒ 永远匹配不上完整 zlib 头
                    #   ⇒ 0x9c 被当成下一帧 flags ⇒ 0x9c 0x00 0x14 当帧头 ⇒ 错位。
                    # 修复: 如果 chunk 最后 1 字节是 0x78，从 socket 再读 1 字节(0x9c),
                    #   把 0x78 0x9c 作为完整 zlib 头退回 rbuf，进入压缩帧处理。
                    if length < 1:
                        self._recv_exact(length)
                        continue
                    chunk = self._recv_exact(length)
                    n = len(chunk)
                    # ⚠️⚠️ **心跳帧载荷末尾可能带着"下一条消息"的前缀**
                    #   (2026-11-27 cn1 官方渠道 login.init 实测, 原始字节):
                    #     a8 00 04 | dc 5d 78 9c | <318KB 裸 deflate 数据> | adler32(4)
                    #   这条 318KB 的巨型响应**没有 3 字节帧头**, 它的 zlib 头
                    #   就是心跳帧载荷末尾那 2 字节 `78 9c` —— 服务端的长度字段
                    #   把下一条消息的开头**算进了心跳帧**里(长度失真)。
                    #   ⇒ 旧代码只认"chunk[-1] == 0x78"(zlib 头只有 1 字节在载荷里),
                    #     这 2 字节完整头的情况直接当心跳内容丢掉 ⇒ zlib 头被吞 ⇒
                    #     后面 318KB 变成"无头的裸 deflate", 滑窗重扫必然失败 ⇒
                    #     表现就是 "login.init 无响应"(背包拉不到)。
                    #   修复: 载荷末尾是**完整合法 zlib 头**时, 把它退回缓冲,
                    #     走"无帧头压缩流"解码(见 `_read_zlib_payload`)。
                    if n >= 2 and self._is_zlib_head(chunk[-2:]):
                        self.rbuf = chunk[-2:] + self.rbuf
                        obj, ok = self._read_zlib_payload(restore_on_fail=True)
                        if ok:
                            return 0xa8, obj, obj
                        # 误判(这 2 字节不是真的 zlib 头) ⇒ 当普通心跳内容丢掉
                        self.rbuf = self.rbuf[2:]
                        continue
                    if n >= 1 and chunk[-1] == 0x78:
                        # zlib 头第一字节在心跳帧载荷末尾，再读 1 字节
                        try:
                            nxt = self._recv_exact(1)
                        except CokError:
                            # 服务端提前关闭连接，放弃这个 zlib 头
                            continue
                        # ⚠️⚠️ **偷来的这个字节必须验证**(2026-11-21 线上根因):
                        # 旧代码"读到 1 个字节就当成 zlib 头第二字节", 但它有
                        # 可能是**下一帧的 flags 字节**! 一旦这样, 我们就把下一帧
                        # 的帧头吃掉了 ⇒ 从这里开始整条连接永久错位 ⇒
                        # `unknown type 0x.. at 0` 连环 + 滑窗重对齐把十万字节
                        # 的载荷整个丢掉(线上 rbuf=103618 就是这么来的)。
                        # ⇒ 只有当这个字节**确实能让 zlib 头成立**
                        #   ((0x78<<8|b) % 31 == 0, 如 0x789c) 才当 zlib 头;
                        #   否则**原样退回缓冲**, 按正常帧头继续。
                        if ((0x78 << 8) | nxt[0]) % 31 == 0:
                            self.rbuf = chunk[-1:] + nxt + self.rbuf
                            obj, ok = self._read_zlib_payload(restore_on_fail=True)
                            if ok:
                                return 0xa8, obj, obj
                            # 解不动 ⇒ 这 2 字节不是 zlib 头, 当心跳内容丢掉
                            self.rbuf = self.rbuf[2:]
                            continue
                        # ⚠️ 不是 zlib 头 ⇒ 这 1 个字节是**下一帧的 flags**,
                        #    必须原样退回, 否则下一帧的帧头就丢了。
                        self.rbuf = nxt + self.rbuf
                    # 其余是心跳内容, 丢掉
                    continue
                # 普通压缩数据帧: 载荷**整体**按帧头长度读满(边界在这一刻锁死),
                # 再统一解压。zlib 头的合法性检查放在 `_read_zlib_payload` 里 ——
                # 它在读满之后才检查, 所以"这帧其实不是压缩帧"时边界依然清楚,
                # 下一帧从正确位置开始, **不需要滑窗重扫**
                # (旧实现: 先偷 2 字节判断 zlib 头 → 不合法时只补读 length-2
                #  字节 → 边界虽然对, 但后面那次"流式解"会读穿下一帧 ⇒ 错位)。
                if length < 2:
                    self._recv_exact(length)
                    continue
                obj, ok = self._read_zlib_payload(length=length)
                if ok:
                    return flags, obj, obj
                # 解压失败：这帧的边界已锁死, 继续下一帧即可
                continue
            # ⚠️ 用滑动窗口找合法帧头:
            #   - 服务端可能发心跳/推送/login.init 之外的其他帧,
            #     它们的 flags+length 跟我们按"先 3 字节定长再读"的协议
            #     不一定对得上 ⇒ 一旦按错的 length 读 payload, 后面 socket
            #     全程错位(实测 login.init 连环 unknown type 0x40/0x71/0xda/0xf4...,
            #     长度字段 1~9 万字节全都对不上真实帧边界)。
            #   - 老代码"丢 payload 继续读"会让错位永久化。
            # 新策略: 把 3 字节头退回 rbuf, 然后**滑动窗口**扫描
            # rbuf 寻找下一个看起来像合法帧头的位置:
            #   ① flags 带 0x80 且 (flags & ~0x38) 是合理的 0x80/0xa0/0xa8/0x88/0x98
            #   ② length 在 1..16MB(给大响应留空间)
            #   ③ rbuf 凑齐 3+length 字节再尝试 SFS 解析
            #   解析失败 → 滑窗跳过 1 字节, 继续找。rbuf 不够就阻塞读 socket。
            #   flags 合法性用宽松判断: 最高位 0x80 = "有帧头", 低 5 位
            #   里只要不超过 0x3f 都接受(给未来 flags 扩展留余地)。
            # ⚠️ 普通数据帧(0x20 位=0)的长度上限必须限制:
            #   这些帧没有 zlib 头, 长度字段必须可信; 错位后读到巨大的 ln
            #   (例如 0x54=84 或 0xf8=248) 会 wastefully 尝试读 1.6MB 然后
            #   SFS 解析失败, 浪费大量时间。实际普通帧都 < 64KB, 超过这个值
            #   几乎一定是错位。压缩帧(0x20 位=1)长度字段经常失真, 上限放宽。
            self.rbuf = head + self.rbuf
            while True:
                if deadline is not None and time.time() > deadline:
                    raise socket.timeout(
                        "滑窗扫描超时(持续收到无法对齐的帧, 可能连接已被顶替)")
                # ⚠️ **无帧头的压缩流**(2026-11-27 cn1 实测):
                #   服务端下发大响应时, 这条消息**没有 3 字节帧头** ——
                #   裸 deflate 数据直接跟在上一帧后面(只有 zlib 头 78 xx)。
                #   这时缓冲开头就是合法 zlib 头 ⇒ 直接走流式解压,
                #   别去猜帧边界(猜也猜不中: 压缩数据里到处都是"像帧头"的字节)。
                if len(self.rbuf) >= 2 and self._is_zlib_head(self.rbuf[:2]):
                    obj, ok = self._read_zlib_payload(restore_on_fail=True)
                    if ok:
                        return 0xa0, obj, obj
                    # 解不动 ⇒ 滑窗跳过 1 字节继续找(退回来的字节还在 rbuf 里)
                    self.rbuf = self.rbuf[1:]
                    continue
                if len(self.rbuf) >= 3:
                    h0 = self.rbuf[0]
                    ln = (self.rbuf[1] << 8) | self.rbuf[2]
                    is_compressed = bool(h0 & 0x20)
                    max_len = 16 * 1024 * 1024 if is_compressed else 64 * 1024
                    looks_like_frame = (
                        (h0 & 0x80) and
                        (h0 & 0x40) == 0 and  # 0xa0/0xa8/0x80/0x88/0x98 都过, 0xc0+/0xe0+ 不过
                        0 < ln <= max_len
                    )
                    if looks_like_frame and len(self.rbuf) >= 3 + ln:
                        payload = self.rbuf[3:3 + ln]
                        # 先尝试 SFS 解析; 解析失败则滑窗跳过 1 字节
                        try:
                            obj = read_value(Reader(payload))
                        except (ValueError, IndexError, struct.error) as e:
                            log("[!] 帧解析失败(%s), 滑窗跳过 1 字节重对齐 (rbuf=%d)"
                                % (e, len(self.rbuf)))
                            self.rbuf = self.rbuf[1:]
                            continue
                        except Exception as e:  # noqa: BLE001
                            # 其他解析异常(struct.error / UnicodeDecodeError 等)
                            # 也当作候选帧解析失败, 滑窗跳过 1 字节
                            log("[!] 帧解析异常(%s), 滑窗跳过 1 字节重对齐 (rbuf=%d)"
                                % (e, len(self.rbuf)))
                            self.rbuf = self.rbuf[1:]
                            continue
                        # 普通数据帧: 同时要检查 payload 看起来不像压缩帧
                        # (压缩帧 0x20 已经在上面 flags&0x20 分支处理)
                        if h0 & 0x20:
                            # 理论走不到这里(0xa0 已被上面分支吃掉),
                            # 出现就说明 flags 已经被错误识别为 0x20 之外的值,
                            # 这里保守滑窗跳过 1 字节
                            self.rbuf = self.rbuf[1:]
                            continue
                        self.rbuf = self.rbuf[3 + ln:]
                        return h0, obj, obj
                    elif not looks_like_frame:
                        # 当前字节不可能作帧头, 滑窗跳过 1 字节
                        self.rbuf = self.rbuf[1:]
                        continue
                # rbuf 不够 3+length 或候选头需要更多字节: 从 socket 补
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise CokError("连接被服务端关闭（滑窗扫描中）")
                self.rbuf += chunk

    def drain(self):
        """丢掉 socket 里残留的字节(错位后可能有迟到的旧响应)。

        ⚠️ 响应错位是致命的: 一个**迟到**的旧响应会被下一个请求"认领"
        (命令名相同), 于是那个请求拿到的是**别的中心**的数据 —— 坐标整个
        写错。所以校验发现对不上时, 必须先把 socket 洗干净再重发。
        """
        if not self.sock:
            return 0
        total = 0
        try:
            self.sock.settimeout(0.05)
            while True:
                chunk = self.sock.recv(65536)
                if not chunk:
                    break
                total += len(chunk)
        except (socket.timeout, OSError):
            pass
        finally:
            try:
                self.sock.settimeout(self.timeout)
            except OSError:
                pass
        self.rbuf = b""
        return total

    @staticmethod
    def _resp_cmd(obj):
        """从原始响应对象取命令名。"""
        p = obj.get("p") if isinstance(obj, dict) else None
        if isinstance(p, dict):
            c = p.get("c")
            if isinstance(c, str):
                return c
        return None

    @staticmethod
    def _resp_params(obj):
        """从原始响应对象取 params 段。

        线上结构有两种:
          bin 响应   : {"p": {ct, ms, tk}, "a":0, "c":0}          -> p 本身就是 params
          登录/业务  : {"p": {"p": {...}, ...}, "a":.., "c":..}    -> p.p 才是 params
        """
        p = obj.get("p") if isinstance(obj, dict) else None
        if not isinstance(p, dict):
            return {}
        inner = p.get("p")
        if isinstance(inner, dict):
            return inner
        return p

    # ---------------- 握手与登录 ----------------
    def bin_handshake(self):
        """bin 握手: 换游戏服 token(tk)。全程明文。

        信封类型必须与客户端一致: a=SHORT(0x03), c=BYTE(0x02)
        """
        self._send_frame({
            "p": {"bin": True, "cl": "Android", "api": "1.8.0"},
            "a": TypedInt(0, SFS_SHORT),
            "c": TypedInt(0, SFS_BYTE),
        })
        # 握手必须有总时限: 对端被同账号顶替后只回心跳不回握手帧时, 不能干等。
        flags, obj, f = self._recv_frame(deadline=time.time() + self.timeout)
        tk = self._resp_params(obj).get("tk")
        if not tk:
            raise CokError("bin 握手失败: %s" % json.dumps(f, ensure_ascii=False, default=str)[:300])
        bp = self._resp_params(obj)
        log("[+] bin 握手成功 tk=%s ct=%s ms=%s" % (tk, bp.get("ct"), bp.get("ms")))
        self.tk = tk
        return tk

    def login(self):
        """登录: 发明文登录请求, 从响应里取 id 并派生会话密钥。"""
        acc = self.account
        t = int(time.time())
        # Real client login uses the bootstrap sequence number 000000.  The
        # first encrypted request must then be 000001; starting login at 1
        # still permits authentication but channel game servers can silently
        # discard every subsequent feature request in that session.
        derived = derive_login_fields(
            t, acc["gameUid"], acc["appVersion"], acc.get("signCode"), acc.get("buildCode")
        )
        params = {
            "appVersion": acc["appVersion"],
            "luaVersion": acc["luaVersion"],
            "pfId": acc["pfId"],
            "gaid": acc["gaid"],
            "isHDLogin": acc["isHDLogin"],
            "pfchild": acc["pfchild"],
            "signCode": derived["signCode"],
            "buildCode": derived["buildCode"],
            "deviceId": acc["deviceId"],
            "isSmall": acc["isSmall"],
            "uuid": acc["uuid"],
            "serverId": acc["serverId"],
            "phoneDevice": acc["phoneDevice"],
            "gmUid": acc["gmUid"],
            "packageName": acc["packageName"],
            "lang": acc["lang"],
            "SecurityCode": derived["SecurityCode"],
            "cc": derived["cc"],
            "fromCountry": acc["fromCountry"],
            "gmLogin": acc["gmLogin"],
            "cmdBaseTime": str(t),
            "subscriberId": acc["subscriberId"],
            "gameUid": str(acc["gameUid"]),
            "newbasekey": "%032x" % random.getrandbits(128),
            "afUID": acc["afUID"],
            "googlePlay": acc["googlePlay"],
            "pfSign": acc["pfSign"],
            "platformToken": acc["platformToken"],
            "device_info": acc["device_info"],
            "parseRegisterId": acc["parseRegisterId"],
            "_cok_": "%06d%06d" % (self.cok_prefix, self.seq),
            "pf": acc["pf"],
            "channelSign": acc["channelSign"],
            "baseActiveKey": acc["baseActiveKey"],
            "linkname": acc["linkname"],
            "region": acc["region"],
            "instantAppCookie": acc["instantAppCookie"],
        }
        env = {
            "p": {
                "p": params,
                "zn": acc["zn"],
                "pw": acc["pw"],
                "un": str(acc["gameUid"]),
            },
            "a": TypedInt(1, SFS_SHORT),
            "c": TypedInt(0, SFS_BYTE),
        }
        self._send_frame(env)
        # 登录同样要有总时限: 被顶替后登录响应再也不来, 只有心跳 —— 不能死等。
        flags, obj, f = self._recv_frame(deadline=time.time() + self.timeout)
        lp = self._resp_params(obj)

        # 服务端拒绝登录时不会下发 id。先翻译常见错误，避免把根因误报成
        # “登录响应里没有 id 字段”。
        if lp.get("ep") or lp.get("ec"):
            ep = lp.get("ep")
            ec = lp.get("ec")
            codes = [str(code) for code in ep] if isinstance(ep, list) else []
            zone_error = next((code for code in codes
                               if code.startswith("E003_ZONE_")), "")
            if zone_error:
                err_msg = ("登录失败：账号区服不匹配（服务端要求 COK%s，错误码 %s）"
                           % (zone_error.rsplit("_", 1)[-1], zone_error))
            elif codes:
                err_msg = "登录失败：服务器拒绝登录（错误码 %s）" % ", ".join(codes)
            else:
                err_msg = "登录失败：服务器返回异常响应"
            if ec:
                err_msg += " ec=%s" % ec
            raise CokError(err_msg)

        id_str = lp.get("id")
        if not id_str:
            raise CokError("登录响应里没有 id 字段: %s"
                           % json.dumps(lp, ensure_ascii=False, default=str)[:400])
        self.key, self.key_id = derive_session_key(id_str)
        log("[+] 登录成功  id=%s" % id_str)
        log("[+] 会话密钥 = %s   密钥ID = %s" % (self.key.decode(), self.key_id))
        return self.key, self.key_id

    # ---------------- 业务命令 ----------------
    def call(self, cmd, params=None, retries=1, timeout=None):
        """发一条业务命令并返回解码后的 params 明文(读操作)。

        实测: 新连接登录后, 服务端会**丢弃第一条加密业务请求**(不返回任何东西),
        重发同一条即可正常响应。所以这里默认在超时后自动重发一次。

        ⚠️⚠️ **全程持 `self._io_lock`**(2026-11-21): 这个协议是一问一答的,
        不是多路复用。同一条连接上两个线程同时 call 会互相读走对方的响应帧
        (线上日志: "al.showhelp 用退路认了 p.c=al.task.get.published 的帧"),
        严重的还会把整条连接读歪(帧错位 → unknown type 连环)。
        """
        if self.key is None:
            raise CokError("尚未登录")
        with self._io():
            return self._call_locked(cmd, params, retries, timeout)

    def _call_locked(self, cmd, params=None, retries=1, timeout=None):
        """`call()` 的实现体(调用方必须已持 `self._io_lock`)。"""
        sock = self.sock
        previous_timeout = None
        self.req_count += 1
        if sock is not None:
            previous_timeout = sock.gettimeout()
            # ⚠️ **必须保证 socket 有超时**: 以前只在显式传 timeout 时才设,
            # 而一旦这条 socket 被设成阻塞模式(None), 服务端把连接踢掉后
            # recv 就**永远不返回** —— 进程卡死在 select 里(2026-11-15 服务器实测:
            # 扫描器卡了 5 分钟没动静, 页面看着像"点了没反应")。
            sock.settimeout(timeout if timeout is not None else self.timeout)
        try:
            last = None
            for attempt in range(retries + 1):
                try:
                    return self._call_once(cmd, params, timeout=timeout)
                except socket.timeout as e:
                    last = e
                    if attempt < retries:
                        log("[!] %s 无响应,重发一次(服务端会丢弃新连接的首条业务请求)" % cmd)
                        continue
                    raise CokError("命令 %s 无响应" % cmd)
                except CokError as e:
                    if "连接被服务端关闭" in str(e):
                        raise
                    last = e
                    if attempt < retries:
                        # 帧错位/截断类失败: 旧响应可能还压在 socket 里,
                        # 重发前先 drain 干净, 否则重试读到的还是错位字节。
                        if "解析失败" in str(e) or "unknown type" in str(e):
                            self.drain()
                        log("[!] %s 失败(%s),重试一次" % (cmd, e))
                        continue
                    raise
            raise CokError("命令 %s 失败: %s" % (cmd, last))
        finally:
            if sock is not None:
                try:
                    sock.settimeout(previous_timeout
                                    if previous_timeout is not None else self.timeout)
                except OSError:
                    pass

    def _call_once(self, cmd, params=None, timeout=None):
        self.seq += 1
        t = int(time.time())
        p = {
            "_cok_": "%06d%06d" % (self.cok_prefix, self.seq),
            # The live client sends this as an SFS STRING, even though it is
            # a Unix timestamp.  Sending an INT authenticates successfully
            # but channel servers silently drop subsequent feature requests.
            "cmdBaseTime": str(t),
            "newbasekey": "%032x" % random.getrandbits(128),
        }
        if params:
            p.update(params)
        # 按带类型目录补齐/纠正参数类型(服务端对类型敏感)
        for spec in (self.catalog.get(cmd) or []):
            k = spec["key"]
            if k in p:
                p[k] = encode_param(p[k], spec["type"])
            elif spec.get("auto", True) and k not in ("_cok_", "cmdBaseTime", "newbasekey"):
                p[k] = encode_param(spec["value"], spec["type"])
        plain = encode_object(p)
        cipher = xor_buf(plain, self.key)
        # ⚠️ `_cok_` 必须等于请求发出去的值(2026-11-20 抓帧实证):
        # 服务端**不保证**回显 `p.c`, 但它会在解密的 params 里带
        # `p.p._cok_ = "<cok_prefix><seq>"` —— 那才是"这条响应用于哪个请求"
        # 的唯一可靠依据。之前按 p.c 猜(别名表 + 非推送就认)会在
        # 一条命令响应滞后/错帧时把**上一条的数据**当成这一条的结果。
        env = {
            "p": {"p": {"params": cipher}, "r": TypedInt(-1, SFS_INT), "c": cmd},
            "a": TypedInt(13, SFS_SHORT),
            "c": TypedInt(1, SFS_BYTE),
        }
        self._pending_cok = p["_cok_"]
        self._send_frame(env)
        # Keep Android field diagnostics useful without writing account data,
        # session keys, request bodies, or random replay-prevention values.
        log("[protocol] tx cmd=%s seq=%d params_bytes=%d" %
            (cmd, self.seq, len(plain)))

        # ⚠️ deadline 必须跟着**调用方给的 timeout** 走(2026-11-22):
        #    以前只把 timeout 设到 socket 上, deadline 却永远用 self.timeout(30 秒)
        #    ⇒ 读兵种库存明明只要 0.1 秒, 却要干等 30 秒(打怪启动被拖成半分钟)。
        deadline = time.time() + (timeout if timeout is not None else self.timeout)
        last_push = None
        last_push_cmd = ""
        while True:
            # ⚠️ **把 deadline 传进去**(2026-11-24): 下面虽然有 `time.time() > deadline`
            #    的检查, 但它只在 `_recv_frame()` **返回之后**才跑。被同账号顶替后
            #    服务端只发心跳、不发本命令响应 ⇒ `_recv_frame` 在内部靠心跳一直
            #    `continue`, 永不返回 ⇒ 这个超时检查根本执行不到 ⇒ 线程卡死、
            #    account_lock 攥着不放(服务器实测卡 25 分钟)。传入 deadline 后,
            #    到点 `_recv_frame` 自己抛 socket.timeout, 下面照常当"命令无响应"处理。
            flags, obj, f = self._recv_frame(deadline=deadline)
            rcmd = self._resp_cmd(obj)
            decoded = None
            # ① 首选: 解密后的 params 里 `_cok_` 与本次请求一致 ⇒ 铁定是本命令的响应
            _foreign = False
            try:
                decoded = self._decode_response(obj, cmd)
            except Exception as e:  # noqa: BLE001
                # ⚠️ 解密失败说明这帧不是我们的响应（可能是推送、心跳、或其它命令的帧）。
                # 旧代码静默吞掉异常 → 后面按 p.c 退路认帧 → 把别的命令的数据当成
                # 本命令结果返回。现在：打印警告，但不中断循环，继续等下一帧。
                decoded = None
                if rcmd and not str(rcmd).startswith("push."):
                    log("[!] %s 响应帧解密失败: %s (rcmd=%s, 可能是推送/其它帧)"
                        % (cmd, e, rcmd))
                # 兜底：如果 rcmd 不是推送且看起来像业务响应，尝试原始 obj 当 decoded
                if rcmd and not str(rcmd).startswith("push.") and isinstance(obj, dict):
                    decoded = obj  # 至少让下面的退路逻辑能工作
            if decoded is not None and not _resp_is_empty(decoded):
                # ⚠️⚠️ `_cok_` 在 **`__params__` 里面**(2026-11-21 线上根因):
                # `_decode_response` 返回的是
                #   {"__qqq__":…, "__cmd__":…, "__params__": {… 解密后的参数 …}}
                # 而服务端回显的 `_cok_` 就在那层参数里(实测:
                # params 字段 = ['_cok_', 'army', 'm'])。
                # 旧代码读的是**顶层** `decoded.get("_cok_")` —— 永远是 None ⇒
                # "匹配 _cok_"这条**主匹配路径从来没生效过**, 线上 100% 的响应
                # 都是"(匹配 p.c)"或"用退路认了 p.c=… 的帧"。
                # ⇒ 后果: 只要服务端把别的命令的帧排在这条前面(推送、心跳、
                #    上一条命令的滞后响应), 就会把**别的命令的数据**当成这条的
                #    结果返回 —— 线上日志里的
                #    "al.showhelp 用退路认了 p.c=al.task.get.published 的帧"
                #    就是这么来的。
                params = decoded.get("__params__")
                if not isinstance(params, dict):
                    params = {}
                got_cok = str(params.get("_cok_") or decoded.get("_cok_") or "")
                # ⚠️ **只有"看起来确实是我们的标记"才拿它做判定**。
                # 我们的标记格式 = 6 位随机前缀 + 6 位序号 = 12 位数字。
                # 服务端要是回显成别的形状(或者某个命令压根不带这个字段),
                # 就当"没有标记" —— 继续走 p.c 退路, 绝不能把正常帧判成异帧。
                _mine = (len(got_cok) == 12 and got_cok.isdigit()
                         and got_cok.startswith("%06d" % self.cok_prefix))
                if _mine and got_cok == self._pending_cok:
                    log("[protocol] rx cmd=%s flags=0x%02x (匹配 _cok_)"
                        % (cmd, flags))
                    self._maybe_merge_cargo(decoded)
                    return decoded
                # ⚠️ **带我们的标记但对不上 ⇒ 铁定不是本命令的响应**。
                #    绝不能按 p.c 名字兜底接受它 —— 那正是"把别的命令的数据
                #    当成本命令结果"的根源(线上: al.showhelp 认走了
                #    al.task.get.published 的帧)。跳过, 继续等自己那条。
                _foreign = _mine and got_cok != self._pending_cok
                if _foreign:
                    log("[protocol] rx cmd=%s flags=0x%02x (_cok_=%s ≠ 本次 %s, 跳过)"
                        % (cmd, flags, got_cok, self._pending_cok))
            # ② 退路: p.c 恰好等于请求名(老行为, 兼容性最好)
            alias = rcmd != cmd and rcmd in self.RESP_ALIASES.get(cmd, ())
            is_push = bool(rcmd) and str(rcmd).startswith("push.")
            if (rcmd == cmd or alias) and decoded is not None \
                    and not _resp_is_empty(decoded) and not _foreign:
                log("[protocol] rx cmd=%s flags=0x%02x (匹配 p.c)"
                    % (cmd, flags))
                self._maybe_merge_cargo(decoded)
                return decoded
            # ③ 最后退路: 非推送的业务帧。只在**没有更准的匹配**时用,
            #    并且记下来 —— 若之后收到了 _cok_ 对不上的帧, 说明这条是错认。
            if rcmd and not is_push and decoded is not None \
                    and not _resp_is_empty(decoded):
                if last_push is None:
                    last_push = decoded
                    last_push_cmd = rcmd
                    log("[!] %s 用退路认了 p.c=%s 的帧(等 _cok_ 对齐)" % (cmd, rcmd))
                    # ⚠️ 这帧**不是**本命令的响应, 但它是服务端下发的有效信息
                    #    (例如 world.effect.push) —— 别把它从推送队列里漏掉。
                    try:
                        self.pushes.append(decoded)
                    except Exception:  # noqa: BLE001
                        pass
                    continue
            # 推送帧(服务端主动下发): 收集, 不丢弃
            if rcmd:
                try:
                    pd = self._decode_response(obj, rcmd)
                    self.pushes.append(pd)
                    self._maybe_merge_cargo(pd)
                except Exception:  # noqa: BLE001
                    self.pushes.append({"__cmd__": rcmd})
                if len(self.pushes) > 300:
                    del self.pushes[:-300]
            if time.time() > deadline:
                # ⚠️⚠️ **2026-11-22 线上根因**: 以前超时时**不管这帧的 p.c 是什么**
                #    都把它当结果返回。于是 `world.user.march` 等不到自己的响应时,
                #    拿到的是服务端登录后主动下发的 **init 帧**(那里面根本没有
                #    army 字段) ⇒ 读库存"成功"但结果为空 ⇒ 上层报
                #    「没有有空闲兵的兵种(全在治疗中?), 或库存不足」
                #    —— 报错完全指错方向(线上实录 2026-11-21 20:36)。
                # ⇒ 只有 p.c **就是本命令**的帧才配当结果; 否则老实报超时,
                #    让上层重发(重发这条是有效的: 服务端会丢弃新连接的首条请求)。
                if last_push is not None and last_push_cmd == cmd:
                    log("[!] %s 超时前只认到退路帧(p.c=%s), 返回它"
                        % (cmd, last_push_cmd))
                    return last_push
                raise CokError("等待命令 %s 的响应超时(只收到 p.c=%s 的帧, 不是本命令的响应)"
                               % (cmd, last_push_cmd or rcmd or "-"))

    def take_pushes(self):
        """取走并清空收到的服务端推送帧列表。

        每项形如 {"__cmd__": "push.world.injured", "__params__": {...}}
        """
        out = list(self.pushes)
        self.pushes = []
        return out

    def receive_pushes(self, wait=0.0):
        """Read unsolicited server frames without bypassing the frame buffer.

        Login can be followed by an encrypted ``init`` push.  Callers used to
        read the socket directly for it, which bypassed ``rbuf`` and could
        split a later response across two readers.  Keep every frame on the
        same decoder path instead.
        """
        if self.sock is None:
            return []
        # ⚠️ 与 `call()` 共用同一把锁: 推送读取和业务命令抢同一条 socket,
        #    不加锁就会出现"推送线程把业务的响应帧读走"(2026-11-21 线上根因)。
        with self._io():
            return self._receive_pushes_locked(wait)

    def _receive_pushes_locked(self, wait=0.0):
        """`receive_pushes()` 的实现体(调用方必须已持 `self._io_lock`)。"""
        previous_timeout = self.sock.gettimeout()
        deadline = time.monotonic() + max(0.0, float(wait or 0.0))
        received = []
        try:
            while True:
                remaining = deadline - time.monotonic()
                if wait and remaining <= 0:
                    break
                self.sock.settimeout(min(1.0, remaining) if wait else 0.05)
                try:
                    # ⚠️ 同样把总时限交给 _recv_frame: 否则对端持续发心跳时它会在
                    #    内部一直 continue, 连 `remaining <= 0` 的检查都执行不到。
                    _, obj, _ = self._recv_frame(
                        deadline=time.time() + (min(1.0, remaining) if wait else 0.05))
                except socket.timeout:
                    if not wait:
                        break
                    continue
                except CokError:
                    # ⚠️ 帧解析失败(unknown type / truncated / 连接被关闭):
                    # 推送是"尽力而为"的旁路, **不能让单次坏帧拖死整条连接**。
                    # 旧行为是抛给调用方 —— 调用方(daemon.connect 的 grab_init)
                    # 一般 catch 住, 但 socket 已被坏帧污染, 后面的 login.init /
                    # finishinit / 日常命令全部跟着"连接被服务端关闭"⇒ 表现为
                    # "拉取背包一直卡在拉取中"(2026-11-20 服务器实测)。
                    # 现在: drain 一下把残留冲掉, 退出循环让连接能继续用。
                    try:
                        self.drain()
                    except Exception:  # noqa: BLE001
                        pass
                    break
                rcmd = self._resp_cmd(obj)
                if not rcmd:
                    continue
                try:
                    decoded = self._decode_response(obj, rcmd)
                except Exception:  # noqa: BLE001
                    decoded = {"__cmd__": rcmd}
                self.pushes.append(decoded)
                self._maybe_merge_cargo(decoded)
                received.append(decoded)
                if len(self.pushes) > 300:
                    del self.pushes[:-300]
        finally:
            try:
                self.sock.settimeout(previous_timeout)
            except OSError:
                pass
        return received

    def _maybe_merge_cargo(self, decoded):
        """把"码头宝箱"状态合并进缓存。

        宝箱(cargo)状态会出现在三个地方, 都会带**最新**值:
          * `init` 推送(登录时) —— 整个 init 缓存一份
          * `cargo.reward` 的**响应**(领取后: 立刻变成新物品 + 新倒计时)
          * 带 cargo 的推送(push.adreward 等)

        不合并的话, 领完之后页面还显示旧物品/旧倒计时。
        """
        ip = decoded.get("__params__")
        if not isinstance(ip, dict) or not ip:
            return
        if (decoded.get("__cmd__") or "") == "init":
            self.init_params = ip
            return
        cg = ip.get("cargo")
        if not isinstance(cg, dict):
            # 有些帧把宝箱字段直接摊在顶层
            if "rewardInfo" in ip or "rewardTime" in ip:
                cg = {k: ip.get(k) for k in
                      ("rewardInfo", "rewardTime", "times") if k in ip}
        if isinstance(cg, dict) and cg and self.init_params:
            self.init_params["cargo"] = cg

    def _decode_response(self, obj, cmd):
        """解码响应。

        两种形态:
        1) 明文 params(登录响应、cmd.ping 等): 直接挂在 p.p 下, 没有 qqq
        2) 加密 params(业务命令): p.p.qqq = 密钥ID, 另一个"混淆键"的值是
           hex 串 = XOR(key, zlib(SFS明文))
        """
        pp = self._resp_params(obj)
        rcmd = self._resp_cmd(obj)
        if not pp:
            return self._notify(cmd, {"__raw__": obj})
        qqq = pp.get("qqq")
        if qqq is None:
            return self._notify(cmd, {"__qqq__": None, "__cmd__": rcmd or cmd,
                    "__params__": flatten(pp) if not isinstance(pp, dict) else {k: v for k, v in pp.items()}})
        # 加密 params: 找值为长 hex 串的字段
        blob_key = None
        for k, v in pp.items():
            if k == "qqq":
                continue
            if isinstance(v, str) and len(v) > 32 and all(c in "0123456789abcdefABCDEF" for c in v):
                blob_key = k
                break
        if blob_key is None:
            return self._notify(cmd, {"__qqq__": qqq, "__cmd__": rcmd or cmd, "__raw__": obj})
        raw_hex = pp[blob_key]
        blob = binascii.unhexlify(raw_hex)
        x = xor_buf(blob, self.key)
        if x[:1] == b"\x78":
            body = zlib.decompressobj(-15).decompress(x[2:])
        else:
            body = zlib.decompress(x)
        # 用 parse_best: 它会尝试所有 SFS_ARRAY 编码模式并要求完整消费缓冲区
        inner, mode = parse_best(body)
        return self._notify(cmd, {"__qqq__": qqq, "__cmd__": rcmd or cmd, "__mode__": mode,
                "__params__": flatten(inner) if not isinstance(inner, dict) else inner})

    def _notify(self, cmd, decoded):
        """把解码后的响应/推送交给可选的观察者。

        用途: 自动打怪要喝背包里的体力药水, 而**玩家背包没有只读接口** ——
        道具实例 uuid 只能从"服务端下发道具"的响应里学到(领奖/掉落/获得)。
        调用方挂一个 on_response 钩子即可被动学到。
        """
        hook = getattr(self, "on_response", None)
        if hook is not None:
            try:
                hook(cmd, decoded)
            except Exception:  # noqa: BLE001
                pass
        return decoded


# ---------------- 离线自检 ----------------
def frame_bytes(obj):
    payload = encode_object(obj)
    return bytes([0x80]) + struct.pack(">H", len(payload)) + payload


def selftest():
    """不连服务器: 验证 编包 → XOR → 解包 → 派生密钥 的回环正确性。"""
    log("=== 离线回环自检 ===")
    key = b"5c64b9a7217a78b2e96ae87d4beaa36b"
    plain = encode_object({"_cok_": "123456000001", "cmdBaseTime": "1792658351",
                           "newbasekey": "a" * 32})
    cipher = xor_buf(plain, key)
    back = flatten(read_value(Reader(xor_buf(cipher, key))))
    ok1 = back.get("_cok_") == "123456000001"

    blob = xor_buf(zlib.compress(plain), key)
    x = xor_buf(blob, key)
    body = zlib.decompressobj(-15).decompress(x[2:])
    back2 = flatten(read_value(Reader(body)))
    ok2 = back2.get("cmdBaseTime") == "1792658351"

    # 登录字段派生自检: 输入(accountId/signCode/buildCode)**从 ACCOUNT 读**,
    # 不写死在源码里 —— 写死的话这些真凭据会被打进安卓 APK。
    # 安卓包里 ACCOUNT 是空模板(见 android-app/app/build.gradle), 这一项跳过。
    _acct = ACCOUNT
    if _acct.get("gameUid") and _acct.get("signCode") and _acct.get("buildCode"):
        d = derive_login_fields(1792658351, _acct["gameUid"], "12.06.0",
                                _acct["signCode"], _acct["buildCode"])
        ok3 = (d["SecurityCode"] == "014707b6687e72c32caeb40200833222"
               and d["cc"] == "2a6cb8e03c0cac24492d589d1dede6fb")
    else:
        ok3 = None   # 没有凭据(安卓包) -> 跳过, 不算失败
    k, kid = derive_session_key("4c462c581c94244362f283cd83766e4b_85")
    ok4 = k == key and kid == 85

    # 帧级等价: 重建的 bin 帧必须与线上真实帧逐字节一致
    mine_bin = frame_bytes({
        "p": {"bin": True, "cl": "Android", "api": "1.8.0"},
        "a": TypedInt(0, SFS_SHORT),
        "c": TypedInt(0, SFS_BYTE),
    })
    ok5 = mine_bin.hex() == REAL_BIN_FRAME

    log("  请求 XOR 回环      : %s" % ("OK" if ok1 else "FAIL"))
    log("  响应 XOR+zlib 回环 : %s" % ("OK" if ok2 else "FAIL"))
    log("  登录字段派生       : %s" % ("SKIP(无凭据)" if ok3 is None
                                          else ("OK" if ok3 else "FAIL")))
    log("  会话密钥派生       : %s" % ("OK" if ok4 else "FAIL"))
    log("  bin 帧逐字节等价   : %s" % ("OK" if ok5 else "FAIL"))
    if not ok5:
        log("    线上: %s" % REAL_BIN_FRAME)
        log("    我方: %s" % mine_bin.hex())
    return all((ok1, ok2, ok3 is not False, ok4, ok5))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=DEFAULT_HOST)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--cmd", default="cmd.ping", help="要发送的命令名(只读命令)")
    ap.add_argument("--params", default="{}", help="命令参数 JSON")
    ap.add_argument("--account", help="账号参数 JSON 文件(覆盖默认值)")
    ap.add_argument("--account-device", action="store_true",
                    help="从设备 SharedPreferences 自动读取账号与服务器地址")
    ap.add_argument("--timeout", type=float, default=30.0)
    ap.add_argument("--dump-only", action="store_true", help="只做离线自检")
    ap.add_argument("--no-login", action="store_true", help="跳过登录")
    ap.add_argument("--no-ping", action="store_true", help="登录后不自动发 cmd.ping")
    args = ap.parse_args()

    if args.dump_only:
        return 0 if selftest() else 1

    account = None
    if args.account_device:
        account = load_account("device")
        log("[+] 已从设备读取账号: %s" % json.dumps(
            {k: account.get(k) for k in ("pfId", "gameUid", "host", "port")}, ensure_ascii=False))
    elif args.account:
        account = load_account(args.account)

    c = CokClient(args.host, args.port, args.timeout, account)
    try:
        c.connect()
        if not args.no_login:
            c.bin_handshake()
            c.login()
            if not args.no_ping:
                # 新连接先发一条 cmd.ping：实测服务端需要先收到这一条才会正常回业务命令
                try:
                    c.call("cmd.ping")
                    log("[+] 已完成握手 ping")
                except Exception as e:  # noqa: BLE001
                    log("[!] 握手 ping 失败(继续): %s" % e)
        res = c.call(args.cmd, json.loads(args.params))
        log("\n=== %s 响应 ===" % args.cmd)
        if "__params__" in res:
            log("  qqq(密钥ID) = %s   线上命令 = %s" % (res.get("__qqq__"), res.get("__cmd__")))
            for k, v in res["__params__"].items():
                log("  %-28s = %s" % (k, str(v)[:160]))
        else:
            log(json.dumps(res, ensure_ascii=False, indent=2))
    finally:
        c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
