#!/usr/bin/env python3
"""COK 商城统一模块 —— 支持所有 mallId 商城的读取与购买。

来源(客户端反编译 Lua):
    game/shop/ShopMallController.lua        mall.data 的发送方
    game/ScoreMall/ScoreMallMgr.lua         积分商城管理类(shopType = 125)

命令
----
  读  mall.data    {mallId:"<N>"}   → {goodsArray, ...}
  买  mall.buy     {mallId, targetId, num, forceBuy} → {goodsObj, currObj, success}
  两个参数在客户端都是 CCString, 所以 mallId/targetId 一律传字符串。

已确认存在的商城(mallId → 名称):
  15   道具商城(206 商品)
  125  积分商城(积分好礼, 14 商品)
  128  联盟商店(7 商品)
  132  刷新商店(103 商品, refreshTime)
  139  分页商店(61 商品, pageCount/resetTime)
  145/146/147/148  刷新商店
  ... 其它 mallId 1..150 扫描可发现更多
"""

import os as _os
import sys as _sys

_PKG_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _os.path.isdir(_PKG_ROOT) and _PKG_ROOT not in _sys.path:
    _sys.path.insert(0, _PKG_ROOT)
_CORE = _os.path.join(_PKG_ROOT, "core")
if _os.path.isdir(_CORE) and _CORE not in _sys.path:
    _sys.path.insert(0, _CORE)

import json
import time

CMD_DATA = "mall.data"
CMD_BUY = "mall.buy"

#: 商城元数据: mallId → {name, desc}
#: 只有扫描确认存在的才列在这里, 其它 mallId 可动态加入
MALLS = {
    "15":   {"name": "道具商城",    "desc": "mallId 15 · 206 商品"},
    "125":  {"name": "积分商城",    "desc": "积分好礼 · mallId 125"},
    "128":  {"name": "联盟商店",    "desc": "联盟积分商品 · mallId 128"},
    "132":  {"name": "刷新商店",    "desc": "带刷新时间 · mallId 132"},
    "139":  {"name": "分页商店",    "desc": "分页商品 · mallId 139"},
    "145":  {"name": "积分商店",    "desc": "score 货币 · mallId 145"},
    "146":  {"name": "商店146",     "desc": "mallId 146"},
    "147":  {"name": "商店147",     "desc": "带刷新 · mallId 147"},
    "148":  {"name": "商店148",     "desc": "带刷新 · mallId 148"},
}

_ITEM_NAMES = None


def _params(resp):
    return (resp or {}).get("__params__") or resp or {}


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _load_item_names():
    """加载 id-names.json 的 item_names 表(进程级缓存)。"""
    global _ITEM_NAMES
    if _ITEM_NAMES is not None:
        return _ITEM_NAMES
    _ITEM_NAMES = {}
    try:
        _here = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
        _path = _os.path.join(_here, "resources", "id-names.json")
        with open(_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        _ITEM_NAMES = data.get("item_names", {}) or {}
    except Exception:  # noqa: BLE001
        _ITEM_NAMES = {}
    return _ITEM_NAMES


def list_mall(client, mall_id):
    """读取指定商城的所有商品(只读)。

    返回 {ok, mallId, name, goods:[{targetId,itemId,itemNum,price,star,refresh,
       currType,currId,buyTimes,alreadyBuyTimes,name}], keys, error, errorCode}
    """
    try:
        r = client.call(CMD_DATA, {"mallId": str(mall_id)})
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "mallId": str(mall_id), "error": str(e)[:160]}
    p = _params(r)
    if p.get("errorCode"):
        return {"ok": False, "mallId": str(mall_id),
                "errorCode": p.get("errorCode"), "keys": sorted(p.keys())}
    names = _load_item_names()
    ga = p.get("goodsArray") or []
    goods = []
    for g in ga:
        iid = str(g.get("itemId") or "")
        goods.append({
            "targetId": str(g.get("targetId") or ""),
            "itemId": iid,
            "itemNum": g.get("itemNum"),
            "price": g.get("price"),
            "star": g.get("star"),
            "refresh": g.get("refresh"),
            "currType": g.get("currType"),
            "currId": g.get("currId"),
            "buyTimes": g.get("buyTimes"),
            "alreadyBuyTimes": g.get("alreadyBuyTimes"),
            "name": names.get(iid) or ("道具 " + iid),
        })
    meta = MALLS.get(str(mall_id), {"name": "商城 %s" % mall_id, "desc": "mallId %s" % mall_id})
    return {
        "ok": True,
        "mallId": str(mall_id),
        "name": meta["name"],
        "desc": meta["desc"],
        "goods": goods,
        "keys": sorted(p.keys()),
        # 顶层刷新/积分等字段(不同商城字段不同, 透传)
        "refreshTime": p.get("refreshTime"),
        "resetTime": p.get("resetTime"),
        "monthIntegral": p.get("monthIntegral"),
        "curStar": p.get("curStar"),
        "score": p.get("score"),
        "pageCount": p.get("pageCount"),
        "countMax": p.get("countMax"),
    }


def buy_mall_item(client, mall_id, target_id, num=1, force_buy=0):
    """商城购买单个商品(真实写操作, 会扣货币)。

    返回 {ok, success, targetId, goodsObj, currObj, itemId, addNum,
       costNum, currItemId, errorCode, error}
    """
    try:
        r = client.call(CMD_BUY,
                        {"mallId": str(mall_id), "targetId": str(target_id),
                         "num": int(num), "forceBuy": int(force_buy)})
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "mallId": str(mall_id), "targetId": str(target_id),
                "error": str(e)[:160]}
    p = _params(r)
    if p.get("errorCode"):
        return {"ok": False, "mallId": str(mall_id), "targetId": str(target_id),
                "errorCode": p.get("errorCode")}
    goods = p.get("goodsObj") or {}
    curr = p.get("currObj") or {}
    return {
        "ok": True,
        "success": bool(p.get("success")),
        "mallId": str(mall_id),
        "targetId": str(target_id),
        "goodsObj": goods,
        "currObj": curr,
        "itemId": str(goods.get("itemId") or ""),
        "addNum": goods.get("addNum") or goods.get("num") or goods.get("count"),
        "costNum": curr.get("costNum") or curr.get("num") or curr.get("count"),
        "currItemId": str(curr.get("itemId") or ""),
    }
