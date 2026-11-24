#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""/api/state 体积优化回归(2026-11-24)。

背景: `/api/state` 单账号拉过背包后 ~180KB, 5 秒一轮 × 多人在线放大明显。
最大的一块是背包 `items` 全量(~155KB), 但它只在背包 Tab 用。本次把 items
从 state 里摘出、改走按需 `/api/bag`; state 只留元数据 + shields/potions 小子集。

本测试锁住:
  1. `_bag_view(full=False)`(给 /api/state): **不含 items**, 但保留
     at/total/loaded/refreshing 和 shields/potions(开罩/喝药仍要用);
  2. `_bag_view(full=True)`(给 /api/bag): 含完整 items;
  3. full=False 的序列化体积显著小于 full=True(优化确实省了带宽);
  4. 空背包两种模式都不炸。

跑法: python3 cok/tests/test_state_slim.py
"""

import json
import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "core"))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

import cok_stamina  # noqa: E402
import cok_web  # noqa: E402

FAILED = []


def check(name, cond, detail=""):
    print("  [%s] %s%s" % ("ok" if cond else "FAIL", name,
                           ("  <- " + detail) if (detail and not cond) else ""))
    if not cond:
        FAILED.append(name)
    return cond


def stub_engine(items):
    eng = cok_web.Engine.__new__(cok_web.Engine)
    eng.lock = threading.RLock()
    eng.account_key = "acct-test"
    eng._bag_refreshing = False
    eng.bag_snapshot = {"at": 1700000000, "items": items} if items is not None else None
    # _bag_view 依赖这两个: 保护罩规格表 + 道具名翻译。打桩成可控返回。
    eng._shield_specs = lambda: {"200001": {"name": "8小时罩", "duration": 28800}}
    eng._tr_item = lambda iid: "道具" + iid
    return eng


def _sample_items():
    # 一个保护罩道具 + 一个体力药水 + 50 个普通道具(模拟真实背包的"大头")
    pid = next(iter(cok_stamina.STAMINA_ITEMS))
    items = [{"itemId": "200001", "count": 3},
             {"itemId": pid, "count": 10}]
    for i in range(50):
        items.append({"itemId": "3%05d" % i, "count": i + 1})
    return items, pid


def test_state_view_omits_items():
    items, _ = _sample_items()
    eng = stub_engine(items)
    v = eng._bag_view(full=False)
    check("full=False 不含 items 键", "items" not in v, str(list(v.keys())))
    check("保留 loaded", v.get("loaded") is True)
    check("保留 at", v.get("at") == 1700000000)
    check("保留 total(全量计数)", v.get("total") == 52, "total=%s" % v.get("total"))
    check("保留 shields 子集", len(v.get("shields") or []) == 1)
    check("保留 potions 子集", len(v.get("potions") or []) == 1)


def test_bag_view_full_has_items():
    items, _ = _sample_items()
    eng = stub_engine(items)
    v = eng._bag_view(full=True)
    check("full=True 含 items", isinstance(v.get("items"), list))
    check("items 覆盖全部非零道具", len(v["items"]) == 52,
          "len=%s" % len(v.get("items") or []))
    check("同样带 shields/potions", bool(v.get("shields")) and bool(v.get("potions")))


def test_full_is_bigger_than_slim():
    items, _ = _sample_items()
    eng = stub_engine(items)
    slim = len(json.dumps(eng._bag_view(full=False), ensure_ascii=False))
    full = len(json.dumps(eng._bag_view(full=True), ensure_ascii=False))
    check("精简视图显著小于完整视图", slim * 2 < full,
          "slim=%d full=%d" % (slim, full))


def test_empty_bag_both_modes():
    eng = stub_engine(None)
    slim = eng._bag_view(full=False)
    full = eng._bag_view(full=True)
    check("空背包 full=False 不含 items", "items" not in slim)
    check("空背包 full=True items 为空列表", full.get("items") == [])
    check("空背包 loaded=False", slim.get("loaded") is False and full.get("loaded") is False)


def main():
    tests = [
        test_state_view_omits_items,
        test_bag_view_full_has_items,
        test_full_is_bigger_than_slim,
        test_empty_bag_both_modes,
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
        for n in FAILED:
            print("  - %s" % n)
        return 1
    print("\n✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
