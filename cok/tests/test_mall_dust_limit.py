#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""粉尘商店(mallId 124)限购识别回归(2026-11-24 线上"已达上限却显示可买")。

## 现场

粉尘商店买满后页面仍显示"购买"按钮、自动购买也识别不出上限。

## 根因

粉尘商店(124)的 `mall.data` **不下发 buyTimes**。游戏客户端
(EquipmentSmeltShopCell.lua)用 `buyTimes or '1'` 把它兜底成"限购 1 次";
而我们两头都把"缺失"当成 0=不限购:
  * 前端 renderMall: `canBuy = !limit || already<limit`, limit=0 → 永远可买;
  * 后端 _mall_tick: `if limit and already>=limit`, limit=0 → 识别不出上限。
默认值正好跟游戏相反, 所以只有 124 崩。

## 本测试锁住的行为

1. mallId 124 缺失 buyTimes ⇒ 归一为 1(与游戏客户端一致);
2. 124 显式给了 buyTimes ⇒ 原样保留(不覆盖);
3. 其它商城缺失 buyTimes ⇒ 保持 None(真·不限购, 绝不能误判成 1)。

跑法: python3 cok/tests/test_mall_dust_limit.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "core"))

import cok_mall  # noqa: E402

FAILED = []


def check(name, cond, detail=""):
    print("  [%s] %s%s" % ("ok" if cond else "FAIL", name,
                           ("  <- " + detail) if (detail and not cond) else ""))
    if not cond:
        FAILED.append(name)
    return cond


class FakeClient(object):
    """按 mallId 返回一份 goodsArray;targetId → 该商品原始字段。"""

    def __init__(self, goods_by_mall):
        self._g = goods_by_mall

    def call(self, cmd, params=None, **kw):
        mid = str((params or {}).get("mallId") or "")
        return {"__params__": {"goodsArray": self._g.get(mid, [])}}


def _goods_of(st, target_id):
    for g in st.get("goods") or []:
        if str(g.get("targetId")) == str(target_id):
            return g
    return None


def test_dust_missing_buytimes_normalized_to_1():
    """粉尘商店(124)缺失 buyTimes ⇒ 归一为 1。"""
    cli = FakeClient({"124": [
        {"targetId": "d1", "itemId": "36007480", "alreadyBuyTimes": 1},  # 已买满
        {"targetId": "d2", "itemId": "36007480", "alreadyBuyTimes": 0},  # 未买
    ]})
    st = cok_mall.list_mall(cli, "124")
    g1 = _goods_of(st, "d1")
    g2 = _goods_of(st, "d2")
    check("124 缺失 buyTimes 归一为 1(已买满那件)", g1 and g1.get("buyTimes") == 1,
          str(g1))
    check("124 缺失 buyTimes 归一为 1(未买那件)", g2 and g2.get("buyTimes") == 1,
          str(g2))
    # 复刻前端判断: canBuy = !limit || already<limit
    def can_buy(g):
        limit = int(g.get("buyTimes") or 0)
        already = int(g.get("alreadyBuyTimes") or 0)
        return (not limit) or already < limit
    check("买满那件现在判定为不可买(已达上限)", g1 and can_buy(g1) is False)
    check("未买那件仍可买", g2 and can_buy(g2) is True)


def test_dust_explicit_buytimes_preserved():
    """124 若显式给了 buyTimes ⇒ 原样保留, 不被归一覆盖。"""
    cli = FakeClient({"124": [
        {"targetId": "d3", "itemId": "36007480", "buyTimes": 5, "alreadyBuyTimes": 2},
    ]})
    st = cok_mall.list_mall(cli, "124")
    g = _goods_of(st, "d3")
    check("124 显式 buyTimes=5 保留", g and g.get("buyTimes") == 5, str(g))


def test_other_mall_missing_buytimes_stays_unlimited():
    """其它商城(如主商城 15)缺失 buyTimes ⇒ 保持 None(真·不限购)。"""
    cli = FakeClient({"15": [
        {"targetId": "s1", "itemId": "100", "alreadyBuyTimes": 3},
    ]})
    st = cok_mall.list_mall(cli, "15")
    g = _goods_of(st, "s1")
    check("主商城缺失 buyTimes 保持 None(不被误判成 1)",
          g and g.get("buyTimes") is None, str(g))


def main():
    for fn in (test_dust_missing_buytimes_normalized_to_1,
               test_dust_explicit_buytimes_preserved,
               test_other_mall_missing_buytimes_stays_unlimited):
        print("== %s ==" % fn.__name__)
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            FAILED.append("%s 抛异常: %s" % (fn.__name__, e))
    if FAILED:
        print("\n❌ 失败 %d 项:" % len(FAILED))
        for n in FAILED:
            print("  - %s" % n)
        return 1
    print("\n✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
