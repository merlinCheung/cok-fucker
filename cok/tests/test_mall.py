#!/usr/bin/env python3
"""商城功能回归测试(2026-11-23 线上「商城读取全部 Broken pipe」的修复)。

## 现场

页面上点「商城」/「刷新所有商城」, 所有商城卡片全是 `Broken pipe`。
根因: ondemand 模式下 daemon 轮询结束会 `close()` 掉 `daemon.client`,
但**指针还留着** —— 下一次商城操作直接复用这条**已经死掉的 socket**,
`mall.data` 一发就断。

## 本测试锁住的行为

1. 商城操作必须**先放掉旧连接再重建**, 拿到的是新 socket, 不是死连接
2. `mall.buy` 失败(已下架/已达上限等错误码)后, 连接置空 → 下次操作强制重连
3. `mall.data` 期间连接被服务端关闭 → **停止继续读后面的商城**, 并置空连接
4. 首次轮询把商城状态**只读**初始化出来(供页面展示), **绝不**自动购买
5. 状态已有就不再全量重读(省流量)
6. `mall` 必须注册成「游戏服动作」(否则 /api/action 不会路由到引擎)
7. 视图结构完整: states / auto / malls / last_note / last_at

跑法:
    python3 cok/tests/test_mall.py
"""

import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "core"))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

import cok_mall  # noqa: E402
import cok_web  # noqa: E402
import cok_web_shared  # noqa: E402

FAILED = []


def check(name, cond, detail=""):
    print("  [%s] %s%s" % ("ok" if cond else "FAIL", name,
                           ("  <- " + detail) if (detail and not cond) else ""))
    if not cond:
        FAILED.append(name)
    return cond


class FakeClient(object):
    """假游戏服连接: 记录每次 call, close() 置位。"""

    def __init__(self, name="c", error=None, error_code=None):
        self.name = name
        self.closed = False
        self.calls = []
        self._error = error                 # 抛异常(模拟 Broken pipe)
        self._error_code = error_code       # 返回业务错误码(模拟 350173)

    def call(self, cmd, params=None, **kw):
        self.calls.append((cmd, dict(params or {})))
        if self._error is not None:
            raise self._error
        if cmd == cok_mall.CMD_BUY and self._error_code:
            return {"__params__": {"errorCode": self._error_code}}
        if cmd == cok_mall.CMD_DATA:
            return {"__params__": {"goodsArray": [
                {"itemId": "200201", "targetId": "t-%s" % params.get("mallId"),
                 "price": 10, "itemNum": 1},
            ]}}
        return {"__params__": {}}

    def close(self):
        self.closed = True

    def cmd_count(self, cmd):
        return len([1 for c, _ in self.calls if c == cmd])


class FakeDaemon(object):
    def __init__(self, client=None):
        self.client = client
        self.events = []

    def emit(self, kind, payload):
        self.events.append((kind, payload))


def stub_engine(client=None):
    """造一个只够跑商城逻辑的引擎桩。"""
    eng = cok_web.Engine.__new__(cok_web.Engine)
    eng.lock = threading.RLock()
    eng.op_lock = threading.RLock()
    eng.daemon = FakeDaemon(client)
    eng.connected = False
    # _ensure_client -> _close_stale_hunter_client 会摸这两个字段
    eng.hunter = None
    eng.hunter_client = None
    eng.account_key = ""
    eng.names = {}          # _err_text 查错误码文本表
    eng.mall_states = {}
    eng.mall_auto_buy = {}
    eng.mall_auto_buy_last_note = ""
    eng.mall_auto_buy_last_at = 0
    return eng


def install_ensure(eng, factory):
    """替换 _ensure_client, 保持真实语义: **只有没有连接时才建**。

    真实实现 `_ensure_client` 在 daemon.client 还挂着(哪怕是死连接)时**什么都不做**,
    这正是本次 bug 的成因 —— 商城操作必须自己先放掉再重建。
    """
    calls = []

    def fake_ensure():
        calls.append(1)
        if eng.daemon.client is None:
            eng.daemon.client = factory()

    eng._ensure_client = fake_ensure
    return calls


# ---------------- 1. 商城操作必须重建连接 ----------------

def test_mall_action_rebuilds_connection():
    """★ 核心回归: 商城操作不能复用 daemon 留下的死连接。"""
    stale = FakeClient("stale")
    fresh = FakeClient("fresh")
    used = []

    eng = stub_engine(stale)
    install_ensure(eng, lambda: fresh)

    orig_list = cok_mall.list_mall

    def spy_list(cli, mall_id):
        used.append(cli)
        return orig_list(cli, mall_id)

    cok_mall.list_mall = spy_list
    try:
        res = eng._action_locked("mall", {"op": "list-malls"})
    finally:
        cok_mall.list_mall = orig_list

    check("旧连接已被放掉", stale.closed is True)
    check("重建后拿到的是新连接", eng.daemon.client is fresh,
          "daemon.client=%r" % (eng.daemon.client,))
    check("商城读取用的是新连接", used and all(c is fresh for c in used),
          "used=%r" % ([c.name for c in used],))
    check("返回结构含 malls + view", bool(res.get("malls")) and "view" in res)


def test_mall_action_ensures_client_twice():
    """商城分支里必须自己再 ensure 一次(外层 ensure 拿到的是死连接)。"""
    eng = stub_engine(FakeClient("stale"))
    calls = install_ensure(eng, lambda: FakeClient("fresh"))
    orig_list = cok_mall.list_mall
    cok_mall.list_mall = lambda cli, mid: {"ok": True, "mallId": str(mid), "goods": []}
    try:
        eng._action_locked("mall", {"op": "list-malls"})
    finally:
        cok_mall.list_mall = orig_list
    check("外层 ensure 一次 + 商城分支 ensure 一次", len(calls) == 2,
          "calls=%d" % len(calls))


# ---------------- 2. 购买失败后强制重连 ----------------

def test_buy_failure_clears_connection():
    """购买失败(错误码)后连接置空 → 下次操作强制重连, 不复用坏连接。"""
    cli = FakeClient("c", error_code=350173)
    eng = stub_engine(cli)
    install_ensure(eng, lambda: cli)

    orig_buy = cok_mall.buy_mall_item
    orig_list = cok_mall.list_mall

    def fake_buy(c, mall_id, target_id, num=1, force_buy=0):
        return {"ok": False, "errorCode": 350173, "error": "已下架/已达上限"}

    cok_mall.buy_mall_item = fake_buy
    cok_mall.list_mall = lambda c, mid: {"ok": True, "mallId": str(mid), "goods": []}
    try:
        res = eng._action_locked("mall", {"op": "buy-mall", "mallId": "125",
                                          "targetId": "t-1"})
    finally:
        cok_mall.buy_mall_item = orig_buy
        cok_mall.list_mall = orig_list

    check("购买失败时返回 ok=False", res.get("ok") is False)
    check("失败后连接已置空(强制下次重连)", eng.daemon.client is None,
          "daemon.client=%r" % (eng.daemon.client,))
    check("失败后旧连接已关闭", cli.closed is True)


# ---------------- 3. 连接断开后停止继续读 ----------------

def test_list_malls_stops_on_broken_connection():
    """第一个商城就断 → 不再继续读后面的商城(避免一串 Broken pipe)。"""
    cli = FakeClient("c", error=BrokenPipeError("Broken pipe"))
    eng = stub_engine(cli)
    install_ensure(eng, lambda: cli)

    orig_list = cok_mall.list_mall

    def fake_list(c, mid):
        return orig_list(c, mid)

    cok_mall.list_mall = fake_list
    try:
        res = eng._action_locked("mall", {"op": "list-malls"})
    finally:
        cok_mall.list_mall = orig_list

    check("断开后只读了第一个商城", cli.cmd_count(cok_mall.CMD_DATA) == 1,
          "读了 %d 次" % cli.cmd_count(cok_mall.CMD_DATA))
    check("断开后连接置空", eng.daemon.client is None)
    check("断开后旧连接已关闭", cli.closed is True)
    check("返回仍然带 malls 字段", "malls" in res)


# ---------------- 4. 首次 tick 只读初始化, 不购买 ----------------

def test_mall_tick_initializes_without_buying():
    """首轮轮询把商城状态读出来给页面看, 但绝不能自动买。"""
    cli = FakeClient("c")
    eng = stub_engine(cli)
    eng._today_str = lambda: "2026-11-23"

    eng._mall_tick(client=cli)

    check("所有已知商城都有状态", set(eng.mall_states) == set(cok_mall.MALLS),
          "有 %d 个" % len(eng.mall_states))
    check("状态是读取成功的", all(st.get("ok") for st in eng.mall_states.values()))
    check("没有发生任何购买", cli.cmd_count(cok_mall.CMD_BUY) == 0,
          "buy %d 次" % cli.cmd_count(cok_mall.CMD_BUY))
    check("每个商城只读了一次", cli.cmd_count(cok_mall.CMD_DATA) == len(cok_mall.MALLS),
          "data %d 次" % cli.cmd_count(cok_mall.CMD_DATA))


def test_mall_tick_skips_reinit_when_state_exists():
    """已有状态就不再全量重读(省流量)。"""
    cli = FakeClient("c")
    eng = stub_engine(cli)
    eng.mall_states = {"125": {"ok": True, "goods": []}}

    eng._mall_tick(client=cli)

    check("状态已有时不再全量重读", cli.cmd_count(cok_mall.CMD_DATA) == 0,
          "data %d 次" % cli.cmd_count(cok_mall.CMD_DATA))
    check("原状态保留", "125" in eng.mall_states)


# ---------------- 5. 视图 + 路由注册 ----------------

def test_mall_view_shape():
    eng = stub_engine()
    eng.mall_states = {"125": {"ok": True, "goods": [{"targetId": "t-1"}]}}
    eng.mall_auto_buy = {"125": [{"targetId": "t-1", "enabled": True}]}
    view = eng._mall_view()
    check("视图含 states", "125" in view.get("states", {}))
    check("视图含 auto", "125" in view.get("auto", {}))
    check("视图含商城元数据", "125" in view.get("malls", {}))
    check("视图含 last_note / last_at",
          "last_note" in view and "last_at" in view)


def test_mall_is_game_server_action():
    check("mall 已注册成游戏服动作", "mall" in cok_web_shared.GAME_SERVER_ACTIONS)


# ---------------- 定时购买配置持久化(勾选后刷新/重启不丢) ----------------

def test_set_mall_auto_buy_persists_to_settings():
    """★ 核心回归: 保存定时购买配置必须**落盘**(写进 settings 并 _save_settings),
    否则服务一重启(部署/回收)就回到未勾选 —— 这正是线上反馈的现象。"""
    eng = stub_engine()
    eng.settings = {}
    eng.settings_seq = {}
    saved = []
    eng._save_settings = lambda: saved.append(dict(eng.settings))
    eng._drop_daemon_client = lambda: None
    install_ensure(eng, lambda: FakeClient("fresh"))

    cfg = {"15": [{"targetId": "t-1", "name": "木", "period": "daily",
                   "maxPrice": "500", "num": "2", "enabled": True},
                  {"targetId": "", "name": "脏数据应被丢弃"}]}
    r = eng._action_locked("mall", {"op": "set-mall-auto-buy", "config": cfg})

    check("保存返回 ok", r.get("ok") is True)
    check("配置写进了 settings", eng.settings.get("mallAutoBuy") is not None)
    check("调用了 _save_settings 落盘", len(saved) == 1)
    item = (eng.settings.get("mallAutoBuy", {}).get("15") or [{}])[0]
    check("启用状态被保存", item.get("enabled") is True)
    check("脏条目(空 targetId)被丢弃",
          len(eng.settings.get("mallAutoBuy", {}).get("15", [])) == 1)
    check("maxPrice 归一成数字", item.get("maxPrice") == 500.0)
    check("num 归一成整数", item.get("num") == 2)
    check("内存与落盘一致", eng.mall_auto_buy == eng.settings["mallAutoBuy"])


def test_mall_auto_buy_restored_from_settings():
    """★ 重启恢复: settings 里存着配置时, 引擎初始化应把它还原进内存,
    页面刷新/服务重启后勾选状态还在。"""
    stored = {"15": [{"targetId": "t-9", "name": "铁", "period": "weekly",
                      "maxPrice": None, "num": 3, "forceBuy": 0,
                      "enabled": True}]}
    restored = cok_web.Engine._clean_mall_auto_buy({"15": list(stored["15"])})
    check("恢复出 15 号商城", "15" in restored)
    check("恢复的条目启用", restored["15"][0].get("enabled") is True)
    check("恢复的 targetId 正确", restored["15"][0].get("targetId") == "t-9")


def test_clean_mall_auto_buy_drops_garbage():
    """清洗 helper: 非 dict / 非 list / 缺 targetId 一律丢弃, 不让脏数据进内存。"""
    clean = cok_web.Engine._clean_mall_auto_buy({
        "15": [{"targetId": "ok"}, {"targetId": ""}, "不是dict", 123],
        "bad": "不是list",
        "16": [],
    })
    check("合法 mallId 保留", "15" in clean and "16" in clean)
    check("非 list 的 mallId 丢弃", "bad" not in clean)
    check("只留下合法条目", len(clean["15"]) == 1)
    check("非 dict 入参返回空", cok_web.Engine._clean_mall_auto_buy(None) == {})


def main():
    tests = [
        test_mall_action_rebuilds_connection,
        test_mall_action_ensures_client_twice,
        test_buy_failure_clears_connection,
        test_list_malls_stops_on_broken_connection,
        test_mall_tick_initializes_without_buying,
        test_mall_tick_skips_reinit_when_state_exists,
        test_mall_view_shape,
        test_mall_is_game_server_action,
        test_set_mall_auto_buy_persists_to_settings,
        test_mall_auto_buy_restored_from_settings,
        test_clean_mall_auto_buy_drops_garbage,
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
