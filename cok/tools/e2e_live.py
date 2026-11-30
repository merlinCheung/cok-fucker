#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""COK 线上端到端测试(直接驱动**跑着的** HTTP 服务)。

它不是单元测试 —— 它连的是真服务、真游戏服, 走的是用户真实路径:
登录会话 → /api/state → /api/action(打怪/背包/保护罩/切号)。

用法(在服务器上):
    python3 -m cok.tools.e2e_live --base http://127.0.0.1:8770 --user boss

设计要点:
* **不碰用户密码**: 直接往 platform.db 的 sessions 表插一条临时会话,
  用完即删 —— 用户那边零感知。
* **每个场景独立可跑**: `--only hunt` 只跑打怪; 失败不阻断其它场景。
* **留下证据**: 每个场景都记下 HTTP 状态、耗时、关键返回字段,
  以及场景前后服务器日志的错误增量。
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))

# 不走系统代理(本机 127.0.0.1 会被代理劫持)
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ------------------------------------------------------------------ 会话
def make_session(db_path, username, ttl=1800):
    """往 platform.db 插一条临时会话, 返回 (sid, uid)。"""
    con = sqlite3.connect(db_path, timeout=10)
    try:
        cur = con.execute("select uid from users where username=?", (username,))
        row = cur.fetchone()
        if not row:
            raise RuntimeError("库里没有用户 %s" % username)
        uid = row[0]
        sid = "e2e-" + secrets.token_urlsafe(24)
        h = hashlib.sha256(sid.encode()).hexdigest()
        now = time.time()
        con.execute(
            "INSERT OR REPLACE INTO sessions(sid_hash,uid,created_at,expires_at,"
            "last_seen,ip,ua) VALUES(?,?,?,?,?,?,?)",
            (h, uid, now, now + ttl, now, "127.0.0.1", "cok-e2e-live"))
        con.commit()
        return sid, uid
    finally:
        con.close()


def drop_session(db_path, sid):
    h = hashlib.sha256(sid.encode()).hexdigest()
    con = sqlite3.connect(db_path, timeout=10)
    try:
        con.execute("DELETE FROM sessions WHERE sid_hash=?", (h,))
        con.commit()
    finally:
        con.close()


# ------------------------------------------------------------------ HTTP
class Client(object):
    """HTTP 客户端。

    ⚠️ `account`: 网页层按 **?account=<key>** 路由到对应账号的引擎
    (`Handler._eng()`)。不传就落到"当前查看账号" —— 测别的号必须传,
    否则测的永远是当前那个视图账号。
    """

    def __init__(self, base, sid, timeout=120, account=""):
        self.base = base.rstrip("/")
        self.sid = sid
        self.timeout = timeout
        self.account = str(account or "")

    def _req(self, path, body=None):
        url = self.base + path
        if self.account:
            sep = "&" if "?" in url else "?"
            url += sep + "account=" + urllib.parse.quote(self.account)
        data = None
        headers = {"Cookie": "cok_sid=%s" % self.sid}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers,
                                     method="POST" if body is not None else "GET")
        t0 = time.time()
        try:
            resp = _OPENER.open(req, timeout=self.timeout)
            raw = resp.read()
            code = resp.getcode()
        except urllib.error.HTTPError as e:
            raw = e.read()
            code = e.getcode()
        except Exception as e:  # 网络层错误
            return {"__http_error__": "%s: %s" % (type(e).__name__, e)}, time.time() - t0
        try:
            obj = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            obj = {"__raw__": raw[:400].decode("utf-8", "replace")}
        return obj, time.time() - t0

    def get(self, path):
        return self._req(path)

    def action(self, action, **kw):
        body = {"action": action}
        body.update(kw)
        return self._req("/api/action", body)


# ------------------------------------------------------------------ 日志
def journal_since(unit, since_ts, limit=400):
    """取某个时刻之后的 systemd 日志行数与错误行。"""
    try:
        out = subprocess.run(
            ["journalctl", "-u", unit, "--no-pager", "--since", "@%d" % int(since_ts)],
            capture_output=True, text=True, timeout=30).stdout
    except Exception:
        return 0, []
    lines = [l for l in out.splitlines() if l.strip()]
    bad = [l for l in lines
           if re.search(r"CokError|Traceback|unknown type|连接被服务端关闭|解析失败|"
                        r"无响应|失败", l)]
    return len(lines), bad


def warmup(cli, seconds):
    """等引擎建连 + 首轮轮询成功。

    ⚠️ 平台层是**懒创建**的: 服务重启后, 没人访问过就**没有任何引擎**,
    第一个 /api/state 才会把 manager 和引擎建起来; 引擎起来还要跑一轮
    (login.init 40~60s)才有数据。不等就测, 必然测到"空"状态。
    """
    t0 = time.time()
    last = {}
    while time.time() - t0 < seconds:
        st, _ = cli.get("/api/state")
        st = st if isinstance(st, dict) else {}
        last = st
        # ⚠️ 2026-11-22: 必须等**刚刚**成功的一轮, 不能只看 last_ok_poll > 0。
        #    上一轮跑完时它就是个非零的旧时间戳 ⇒ warmup 立刻"通过" ⇒
        #    接着的「体力读取」撞上还没建好的连接 ⇒ 假失败(体力 None)。
        _lo = float(st.get("last_ok_poll") or 0)
        ok = _lo > 0 and (time.time() - _lo) < 120
        print("   warmup %4.0fs  connected=%s last_ok_poll=%s offline_hold=%s"
              % (time.time() - t0, st.get("connected"),
                 st.get("last_ok_poll"), st.get("offline_hold")), flush=True)
        if ok:
            print("   -> 引擎已连上并完成首轮轮询", flush=True)
            return True
        time.sleep(8)
    print("   -> warmup 超时(引擎仍未完成一轮轮询): last_ok_poll=%s"
          % last.get("last_ok_poll"), flush=True)
    return False


# ------------------------------------------------------------------ 场景
class Runner(object):
    def __init__(self, cli, args):
        self.cli = cli
        self.args = args
        self.results = []

    def record(self, name, ok, detail, extra=None):
        if detail is None:
            detail = "(无返回)"
        # ok=None ⇒ SKIP(不是产品故障, 但这一项没验到)
        skip = ok is None
        self.results.append({"name": name, "ok": (None if skip else bool(ok)),
                             "skip": skip,
                             "detail": str(detail), "extra": extra or {}})
        flag = "SKIP" if skip else ("PASS" if ok else "FAIL")
        print("[%s] %-22s %s" % (flag, name, detail), flush=True)
        return bool(ok)

    def wait_state(self, pred, timeout, label, interval=0.8):
        """轮询 /api/state 直到 pred(state) 为真或超时。

        ⚠️ 2026-11-22: 间隔从 2.0 秒收紧到 0.8 秒 —— 猎人有时**秒退**
        (例: 「今日找怪次数已用完」⇒ 起来几秒就自己停),
        2 秒的采样会**错过那个窗口**, 看起来像"根本没起来"。
        """
        t0 = time.time()
        last = None
        while time.time() - t0 < timeout:
            st, _ = self.cli.get("/api/state")
            last = st
            try:
                if pred(st):
                    return True, st, time.time() - t0
            except Exception:
                pass
            time.sleep(interval)
        return False, last, time.time() - t0

    # ---------- 场景 ----------
    def s_state(self):
        st, dt = self.cli.get("/api/state")
        ok = isinstance(st, dict) and "__http_error__" not in st and "hunt" in st
        d = "state %s %.1fs" % (st.get("__http_error__", "ok") if isinstance(st, dict)
                               else "?", dt)
        # ⚠️⚠️ **2026-11-22 终验轮**: 必须确认**读的就是被测账号**。
        #    `/api/state` 返回的是**当前视图账号**, 而 `?account=` 只路由 action。
        #    忘了 account-switch ⇒ 测的是上一个号 ⇒ 结论全错(线上已踩: 第一个号
        #    读到的是另一个号的背包 total=847)。
        want = getattr(self.args, "account", "") or ""
        cur = ""
        if isinstance(st, dict):
            cur = str(st.get("account") or st.get("key") or
                      (st.get("account_key") or ""))
            if not cur:
                accs = st.get("accounts") or {}
                if isinstance(accs, dict):
                    cur = str(accs.get("active") or accs.get("view") or "")
        if want and cur and cur != want:
            ok = False
            d += " ← 视图账号是 %s, 不是被测的 %s" % (cur, want)
        self.record("state/连通", ok, d,
                    {"connected": st.get("connected"), "view_account": cur,
                     "want_account": want} if ok else st)
        return ok

    def s_stamina(self):
        """体力读取: **体力值必须读到**。

        ⚠️ 2026-11-22: 以前还要求「没有 error」⇒ **把"上次打怪启动失败"也算成
        体力读取失败**。体力读到了(154/1000)却被判 FAIL, 那是误判 ——
        体力读不到才是症状(页面显示「读取失败」)。
        ⇒ 现在: 体力读到 = PASS; error 照样记进明细(能看见), 但不当失败。
        """
        st, dt = self.cli.get("/api/state")
        hunt = (st or {}).get("hunt") or {}
        err = hunt.get("error")
        stam = hunt.get("stamina")
        ok = stam is not None
        note = ""
        if isinstance(hunt, dict) and hunt.get("note") and stam is None:
            note = " ← %s" % str(hunt.get("note"))[:60]
        d = ("体力 %s/%s%s%s" % (stam, hunt.get("stamina_max"), "" if not err else
                              " ← error: %s" % err[:90], note)) if isinstance(st, dict) else "?"
        self.record("hunt/体力读取", ok, d, {"hunt": hunt})
        return ok

    def s_bag(self):
        """背包: 拉一次 login.init, 等 bag 快照落地。"""
        st0, _ = self.cli.get("/api/state")
        before = int((st0 or {}).get("bag_at") or 0)
        r, dt = self.cli.action("bag-refresh")
        if not (isinstance(r, dict) and r.get("ok")):
            self.record("bag/拉背包", False,
                        "bag-refresh 拒绝: %s" % (r.get("error") if isinstance(r, dict) else r))
            return False
        ok, st, waited = self.wait_state(
            lambda s: int((s or {}).get("bag_at") or 0) > before
            or ((s or {}).get("bag") or {}).get("loaded"),
            timeout=self.args.bag_timeout, label="bag")
        bag = ((st or {}).get("bag") or {})
        n = bag.get("total")
        ok = bool(ok and n)
        self.record("bag/拉背包", ok,
                    "total=%s shields=%s potions=%s (%.0fs)" % (
                        n, len(bag.get("shields") or []),
                        len(bag.get("potions") or []), waited),
                    {"bag_at": (st or {}).get("bag_at"), "error": bag.get("error")})
        return ok

    def s_hunt(self):
        """打怪: 启动 → 体力可读 → 停止。"""
        st0, _ = self.cli.get("/api/state")
        was_running = bool(((st0 or {}).get("hunter") or {}).get("running"))
        if was_running:
            print("    (打怪已在运行, 先停掉)")
            self.cli.action("hunt", op="auto-stop")
            time.sleep(5)
        r, _ = self.cli.action("hunt", op="auto-start")
        if not (isinstance(r, dict) and r.get("ok")):
            self.record("hunt/启动", False,
                        "auto-start 失败: %s" % (r.get("error") if isinstance(r, dict) else r))
            return False
        self.record("hunt/启动", True, "已受理: %s" % str(r.get("note") or "")[:70])
        ok, st, waited = self.wait_state(
            lambda s: bool(((s or {}).get("hunter") or {}).get("running")),
            timeout=self.args.hunt_timeout, label="hunt")
        hunt = ((st or {}).get("hunt") or {})
        runner = ((st or {}).get("hunter") or {})
        herr = str(hunt.get("error") or "")
        detail = "running=%s 体力=%s%s" % (
            runner.get("running"), hunt.get("stamina"),
            "" if not herr else " ← hunt.error=%s" % herr[:80])
        ok = bool(ok and runner.get("running"))
        # ⚠️⚠️ **区分「产品故障」和「真实游戏状态」(2026-11-22 终验轮)**:
        #    打怪起不来/秒退, 但原因是**游戏自己的限制** ⇒ 这是**游戏状态**,
        #    不是我们的 bug。已实测到的三种:
        #      * 「没有有空闲兵的兵种(全在治疗中?), 或库存不足」—— 兵都在治疗/行军
        #      * 「今日找怪次数已用完(非 VIP 每天 6 次…)」—— 非VIP的每日次数限制
        #      * 猎人自己 stop 时写的 note
        #    ⇒ 这种情况标 **SKIP**(不算产品 FAIL), 但必须在报告里说清楚。
        #    真正的产品故障(EBADF / 帧错位 / 连接被掀)才是 FAIL。
        rnote = str(runner.get("note") or "")
        game_limit = ("今日找怪次数已用完" in rnote or "没有有空闲兵" in rnote
                      or "库存不足" in rnote or "找不到怪" in rnote
                      or "体力不足" in rnote)
        if not ok and ("没有有空闲兵" in herr or "库存不足" in herr or game_limit):
            self.record("hunt/运行中", None,
                        "[游戏状态] " + detail + " | 猎人说明=%s" % rnote[:80],
                        {"skip_reason": "游戏自身限制(找怪次数用完/兵在治疗或行军), 非产品故障",
                         "kills": runner.get("kills"),
                         "stamina": hunt.get("stamina"), "hunt_error": herr,
                         "note": rnote})
            # 不算产品 FAIL, 但这一项没验到
            return True
        self.record("hunt/运行中", ok, detail,
                    {"kills": runner.get("kills"), "stamina": hunt.get("stamina"),
                     "hunt_error": herr, "note": rnote})
        # 停止
        r2, _ = self.cli.action("hunt", op="auto-stop")
        ok2 = bool(isinstance(r2, dict) and r2.get("ok"))
        self.record("hunt/停止", ok2,
                    "auto-stop: %s" % (r2.get("note") if isinstance(r2, dict) else r2))
        return ok and ok2

    def s_hunt_race(self):
        """★ RC-19 专项: 打怪**启动流程进行中**就点「停止打怪」。

        旧行为(线上实录 2026-11-21 20:36:14 / 2026-11-22 08:26:33):
        启动流程刚建好连接、正准备读兵种库存, 轮询线程/停止按钮把那条连接
        关掉 ⇒ 启动线程读库存时 `[Errno 9] Bad file descriptor` ⇒
        「点开始打怪失败」, 而且报错完全看不懂。

        ⚠️ 2026-11-22 (RC-19 收尾): 上面那个窗口只是**第一段**。
        启动流程实测 12~20 秒(建连占大头), **读库存途中**点停止同样会
        甩 EBADF 出来(线上实录 2026-11-22 09:58:50)⇒
        ⇒ 这里**在多个时点各点一次停止**(0.5/3/8 秒), 覆盖启动的各个阶段;
        ⇒ 断言也**只查「启动流程结束」那一行**, 不把别的场景的 EBADF 算进来。
        """
        import re as _re
        ts = time.time()
        ebad = []
        for delay in (0.5, 3.0, 8.0):
            r, _ = self.cli.action("hunt", op="auto-start")
            time.sleep(delay)
            r2, _ = self.cli.action("hunt", op="auto-stop")
            time.sleep(6)
            _n, bad = journal_since(self.args.unit, ts)
            for l in bad:
                if ("启动流程结束" in l
                        and _re.search(r"Bad file descriptor|Errno 9", l)):
                    ebad.append(l)
        st, _ = self.cli.get("/api/state")
        hunt = (st or {}).get("hunt") or {}
        err = str(hunt.get("error") or "")
        # ⚠️ 2026-11-22 (RC-25): 用户**自己**点的停止 ⇒ 不该挂"启动打怪失败"。
        #    旧行为会留一条永久的红色报错 ⇒ `switch/切后体力可读` 判 FAIL。
        ok = not ebad and not err
        self.record("hunt/启动中停止", ok,
                    "多时点停止(0.5/3/8s): EBADF=%d | hunt.error=%r | %s" % (
                        len(ebad), err[:60],
                        (r2.get("note") if isinstance(r2, dict) else r2)),
                    {"ebad_lines": ebad[:3], "hunt_error": err})
        return ok

    def s_shield(self):
        """保护罩: 剩余时间 + 槽位 + 背包里的保护罩道具。"""
        st, _ = self.cli.get("/api/state")
        sh = (st or {}).get("shield") or {}
        end = sh.get("end_ms") or 0
        slots = sh.get("slots") or []
        bitems = sh.get("backpack_items") or []
        bag = (st or {}).get("bag") or {}
        shields = bag.get("shields") or []
        ok = bool(shields) and (end > 0 or bool(slots) or bool(bitems))
        self.record("shield/保护罩", ok,
                    "剩余=%s 槽位=%d 背包罩道具=%d 快照罩=%d bag_at=%s" % (
                        end, len(slots), len(bitems), len(shields),
                        (st or {}).get("bag_at")),
                    {"shield": sh, "bag_shields": shields})
        r, _ = self.cli.action("shieldslots")
        ok2 = bool(isinstance(r, dict) and r.get("ok"))
        self.record("shield/槽位接口", ok2,
                    "slots=%s" % (len(r.get("slots") or []) if isinstance(r, dict) else r))
        return ok and ok2

    def s_switch(self):
        """切号: 切过去再切回来, 每次都要体力可读、不报错。"""
        st, _ = self.cli.get("/api/state")
        accs = (st or {}).get("accounts") or {}
        if isinstance(accs, list):          # 兼容旧结构
            lst = accs
            cur = ""
            for a in lst:
                if isinstance(a, dict) and a.get("active"):
                    cur = a.get("key") or ""
        else:
            lst = accs.get("list") or []
            cur = accs.get("active") or accs.get("view") or ""
        others = [a.get("key") for a in lst
                  if isinstance(a, dict) and a.get("key") and a.get("key") != cur]
        if not others:
            self.record("switch/切号", False, "没有可切的第二个账号")
            return False
        target = others[0]
        r, _ = self.cli.action("account-switch", key=target)
        ok = bool(isinstance(r, dict) and r.get("ok"))
        self.record("switch/切到 %s" % target, ok,
                    r.get("note") or r.get("error") if isinstance(r, dict) else str(r))
        time.sleep(8)
        st2, _ = self.cli.get("/api/state")
        hunt2 = (st2 or {}).get("hunt") or {}
        ok2 = not hunt2.get("error")
        self.record("switch/切后体力可读", ok2,
                    "hunt.error=%s stamina=%s" % (hunt2.get("error"), hunt2.get("stamina")),
                    {"hunt": hunt2})
        # 切回来
        if cur:
            self.cli.action("account-switch", key=cur)
            time.sleep(5)
        return ok and ok2


SCENARIOS = [
    ("state", "s_state", "服务连通 /api/state"),
    ("stamina", "s_stamina", "体力读取(页面'读取失败'的来源)"),
    ("bag", "s_bag", "拉背包(login.init)"),
    ("shield", "s_shield", "保护罩剩余时间 / 槽位"),
    ("hunt", "s_hunt", "打怪启动-运行-停止"),
    ("race", "s_hunt_race", "启动流程中点停止(RC-19 专项: 不许出现 EBADF)"),
    ("switch", "s_switch", "切换账号后的可用性"),
]


def main(argv=None):
    ap = argparse.ArgumentParser(description="COK 线上端到端测试")
    ap.add_argument("--base", default="http://127.0.0.1:8770")
    ap.add_argument("--user", default="boss")
    ap.add_argument("--db", default="/root/cok-deploy/cok/data/platform.db")
    ap.add_argument("--unit", default="cok-console")
    ap.add_argument("--only", default="", help="逗号分隔的场景名")
    ap.add_argument("--bag-timeout", type=float, default=150.0)
    ap.add_argument("--hunt-timeout", type=float, default=180.0)
    ap.add_argument("--json", default="", help="把结果写到该 json 文件")
    ap.add_argument("--account", default="", help="要测的账号 key(按 ?account= 路由)")
    ap.add_argument("--warmup", type=float, default=0.0,
                    help="先轮询 /api/state 等待引擎建连+首轮轮询成功的秒数")
    ap.add_argument("--diag", action="store_true", help="把 /api/admin/diag 也抓下来")
    ap.add_argument("--reconnect", action="store_true",
                    help="测试前先发一次 reconnect(解除'按住离线', 立刻建连)")
    args = ap.parse_args(argv)

    # ⚠️⚠️ **互斥锁(2026-11-22)**: 线上终验是**独占视图**的 ——
    #    它会切账号、切视图。**同时跑第二份(或别的脚本在同一个号上切视图)**
    #    ⇒ 两边抢同一个视图 ⇒ 结论互相污染。
    #    线上踩过: 终验跑到第二个号时, 我在旁边跑了个切号探针, 把视图切走 ⇒
    #    `state/连通` 判 FAIL、读数全是别的号的。
    #    ⇒ 用一个锁文件把"整个账号空间"独占起来, 抢不到就直接退出。
    lock_path = os.environ.get("COK_E2E_LOCK", "/tmp/cok-e2e.lock")
    lock_fd = None
    try:
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(lock_fd, ("pid=%d t=%d\n" % (os.getpid(), time.time())).encode())
    except FileExistsError:
        try:
            age = time.time() - os.path.getmtime(lock_path)
        except OSError:
            age = 0
        if age < 3600:
            print("!! 已经有 E2E 在跑(锁 %s, %d 秒前创建) —— 拒绝并发。"
                  "确认没有别的 E2E 后删掉 %s 再跑。"
                  % (lock_path, int(age), lock_path), flush=True)
            return 3
        try:
            os.unlink(lock_path)
            lock_fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(lock_fd, ("pid=%d t=%d\n" % (os.getpid(), time.time())).encode())
        except OSError:
            print("!! 拿不到 E2E 锁 %s" % lock_path, flush=True)
            return 3

    try:
        return _run(args)
    finally:
        try:
            if lock_fd is not None:
                os.close(lock_fd)
            os.unlink(lock_path)
        except OSError:
            pass


def _run(args):
    want = set(x.strip() for x in (args.only or "").split(",") if x.strip())
    sid, uid = make_session(args.db, args.user)
    cli = Client(args.base, sid, account=args.account)
    r = Runner(cli, args)
    t0 = time.time()
    print("== COK 线上 E2E | base=%s user=%s uid=%s account=%s =="
          % (args.base, args.user, uid, args.account or "(当前视图)"), flush=True)
    if args.reconnect:
        # ⚠️⚠️ **2026-11-22 终验轮**: `?account=` **只路由 action**, 并不切视图。
        #    `/api/state` 永远返回**当前视图账号** ⇒ 不先 `account-switch` 的话,
        #    测的可能是**上一个号**(上一轮 E2E 留下的视图), 结论全错。
        #    线上实测: 终验轮第一个号 351542128002216 读到的是
        #    44056610002223 的背包(total=847) ⇒ 「体力 None」假失败。
        #    ⇒ 先把视图切到被测账号, 之后所有读数才是这个号的。
        if args.account:
            rs, _ = cli.action("account-switch", key=args.account)
            print("-- 切到被测账号: %s"
                  % json.dumps(rs, ensure_ascii=False)[:160], flush=True)
            time.sleep(3)
        # ⚠️ 2026-11-23: 打怪**严格按账号隔离** —— 切号**不会**再把打怪
        #    平移到新号(旧的 `_carry_jobs` 已删)。所以切号后新号身上不该有
        #    猎人; 但仍要预清理一次: 切号前那个号可能**自己**还在打怪,
        #    而它留在后台并行集里 ⇒ 它的账号锁被占着(与本号无关)。
        #    这里停的是**当前查看账号**自己的打怪, 保证测的是干净起点。
        rr, _ = cli.action("hunt", op="auto-stop")
        print("-- 预清理: 停掉本号残留打怪 %s"
              % json.dumps(rr, ensure_ascii=False)[:120], flush=True)
        # ⇒ 等到本号真的没在跑, 再开始测。
        for _ in range(30):
            time.sleep(1.0)
            st, _ = cli.get("/api/state")
            if not (isinstance(st, dict)
                    and ((st.get("hunter") or {}).get("running"))):
                break
        print("-- 预清理完成", flush=True)
        rr, _ = cli.action("reconnect")
        print("-- reconnect: %s" % json.dumps(rr, ensure_ascii=False)[:300],
              flush=True)
        time.sleep(3)
    if args.warmup > 0:
        warmup(cli, args.warmup)
    if args.diag:
        d = cli.get("/api/admin/diag")
        print("-- /api/admin/diag --", flush=True)
        print(json.dumps(d, ensure_ascii=False, indent=1)[:4000], flush=True)
        r.diag = d
    try:
        for key, meth, desc in SCENARIOS:
            if want and key not in want:
                continue
            print("\n--- %s (%s) ---" % (key, desc), flush=True)
            ts = time.time()
            nlines, bad = journal_since(args.unit, ts)
            try:
                getattr(r, meth)()
            except Exception as e:  # noqa: BLE001
                r.record(key, False, "场景异常: %s: %s" % (type(e).__name__, e))
            time.sleep(1)
            nlines2, bad2 = journal_since(args.unit, ts)
            new_bad = bad2[len(bad):] if len(bad2) >= len(bad) else bad2
            if new_bad:
                print("    (期间服务器日志新增 %d 条异常)" % len(new_bad), flush=True)
                for l in new_bad[:6]:
                    print("      %s" % l[:190], flush=True)
                r.results[-1].setdefault("extra", {})["server_errors"] = new_bad[:12]
    finally:
        try:
            drop_session(args.db, sid)
        except Exception:
            pass

    print("\n===== 汇总 (%d 个场景, 用时 %.0fs) =====" % (len(r.results), time.time() - t0))
    npass = sum(1 for x in r.results if x["ok"] is True)
    nskip = sum(1 for x in r.results if x.get("skip"))
    nfail = sum(1 for x in r.results if x["ok"] is False)
    for x in r.results:
        flag = "SKIP" if x.get("skip") else ("PASS" if x["ok"] else "FAIL")
        print("  %-4s %-22s %s" % (flag, x["name"], str(x.get("detail") or "")[:100]))
    print("  => %d 通过 / %d 失败 / %d 跳过(真实游戏状态, 非产品故障)"
          % (npass, nfail, nskip))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(r.results, f, ensure_ascii=False, indent=1, default=str)
        print("  结果已写入 %s" % args.json)
    return 0 if nfail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
