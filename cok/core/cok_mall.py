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
  124  粉尘商店(宝石粉尘兑换, 15 商品)
  125  积分商城(积分好礼, 14 商品)
  128  霸主币商店(7 商品)
  132  不稳定商店(103 商品, refreshTime)
  134  龙塔商店(龙塔试炼币兑换, 29 商品, page 分三类)
  139  联盟商店(61 商品, pageCount/resetTime)
  145  积分商店(22 商品, score 货币)
  146  深渊币商店(14 商品)
  147  竞猜币商店(14 商品)
  148  狂欢纪念币商店(17 商品)
  ... 其它 mallId 1..150 扫描可发现更多(103/112/115~118/129/130/136~138/140)

## 名称是怎么定的(别再按响应字段瞎猜)

早期版本按响应里的字段特征命名 —— 有 refreshTime 就叫「刷新商店」,
有 pageCount 就叫「分页商店」—— **全错**。现名字全部来自客户端真源:

  * 客户端反编译 Lua:
      game/shop/UnstableShop/UnstableShopView.lua  → 132 = 不稳定智慧商店
      game/NewAllianceStore/NewAllianceStoreCtl.lua → 139 = 新联盟商店
      game/equipment/gem/EquipmentGemController.lua → 124 = 粉尘商店(宝石精炼产物兑换)
      game/NewDragon/DragonBag/DragonBagShopView.lua → 134 = 龙背包/龙塔商店(按 page 分页签)
      game/shop/AllStoreView.lua                    → 全部商店面板(shopType)
  * 语言表 `assets/local/text_zh_CN.ini`:
      52045668 = 不稳定商店   115206 = 联盟商店   684920 = 印记商店
      672285=英雄 672286=装备 672287=龙技能 672288=战技书
      672289=护身符 672291=科技 52247191=外来文明 53110402=上古神器
      105003=联盟积分 115810=联盟荣誉 672245=游侠点数 672246=锻冶点数
      672247=驯师点数 672248=学者点数 672249=信徒点数 672250=福音点数
      672251=炼金点数
  * 线上实测(2026-11-24, 111.229.48.195, 只读 mall.data):
      132 → goodsArray/groupid(10..17)/refreshTime
      139 → goodsArray/group(18..24)/pageCount/countMax, 价格是 **双价** "点数价;荣誉价"

## 联盟商店(139)的分类与双价

  group 18..24 = 分类页签(英雄/装备/龙技能/战技书/护身符/外来文明/科技),
  1/2 = 联盟积分 / 联盟荣誉。
  每个商品带两套价: `price="1800;6000"` + `currId="24;2"`
  ⇒ 第一价用该分类的职业点数(炼金点数), 第二价用联盟荣誉。
  货币道具 id → 名字走 `resources/id-names.json`(霸主币/深渊币/竞猜币…)。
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
#: 名字全部有据可查(客户端 Lua + 语言表 + 线上实测), 依据见文件头注释。
MALLS = {
    "15":  {"name": "道具商城",       "desc": "主商城 · mallId 15"},
    "124": {"name": "粉尘商店",       "desc": "宝石粉尘兑换 · mallId 124"},
    "125": {"name": "积分商城",       "desc": "积分好礼 · mallId 125"},
    "128": {"name": "霸主币商店",     "desc": "霸主币兑换 · mallId 128"},
    "132": {"name": "不稳定商店",     "desc": "不稳定智慧原子/力量因子 · mallId 132"},
    "134": {"name": "龙塔商店",       "desc": "龙塔试炼币兑换 · mallId 134"},
    "139": {"name": "联盟商店",       "desc": "联盟积分/荣誉 + 职业点数 · mallId 139"},
    "145": {"name": "积分商店",       "desc": "score 货币 · mallId 145"},
    "146": {"name": "深渊币商店",     "desc": "深渊币兑换 · mallId 146"},
    "147": {"name": "竞猜币商店",     "desc": "竞猜币兑换 · mallId 147"},
    "148": {"name": "狂欢纪念币商店", "desc": "狂欢纪念币兑换 · mallId 148"},
}

#: 联盟商店(139)的货币 → 名字
#: (客户端 NewAllianceStoreCtl.CurrencyType: 1=联盟积分 2=联盟荣耀 18..24=职业点数)
ALLIANCE_CURRENCY = {
    "1":  "联盟积分",
    "2":  "联盟荣誉",
    "18": "游侠点数",
    "19": "锻冶点数",
    "20": "驯师点数",
    "21": "学者点数",
    "22": "信徒点数",
    "23": "福音点数",
    "24": "炼金点数",
}

#: 联盟商店(139)商品的 group → 分类名(客户端 NewAllianceStoreMainView.storeIcon)
ALLIANCE_CATEGORY = {
    "1":  "联盟积分",
    "2":  "联盟荣誉",
    "18": "英雄",
    "19": "装备",
    "20": "龙技能",
    "21": "战技书",
    "22": "护身符",
    "23": "外来文明",
    "24": "科技",
}

#: 不稳定商店(132)商品的 groupid → 分类名(客户端 UnstableShopView.UnstableTabIcon)
UNSTABLE_CATEGORY = {
    "10": "上古神器",
    "11": "装备",
    "12": "科技",
    "13": "英雄",
    "14": "战技书",
    "15": "外来文明",
    "16": "龙技能",
    "17": "通用",
}

#: 龙塔商店(134)商品的 page → 分类名
#: (客户端 NewDragon/DragonBag/DragonBagShopView: getPage1/2/3Data 按 page 分,
#:  页签名 52512380=道具 52512381=结晶 52512382=龙技能)
DRAGON_TOWER_CATEGORY = {
    "0": "道具",
    "1": "结晶",
    "2": "龙技能",
}

#: mallId → (分类字段名, {分类id: 分类名})
#: 只有这几个商城带分类页签; 其余商城的商品平铺。
MALL_CATEGORIES = {
    "132": ("groupid", UNSTABLE_CATEGORY),
    "134": ("page", DRAGON_TOWER_CATEGORY),
    "139": ("group", ALLIANCE_CATEGORY),
}


def _cat_sort_key(cid):
    """分类 id 自然序(数字优先): "1","2","18".."24" / "10".."17"。"""
    n = _num(cid)
    return (0, n, "") if n is not None else (1, 0, str(cid))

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


def _num(v):
    """把 "1800" / 1800 / 1800.5 统一成数字; 转不了返回 None。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        pass
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def _split_pair(v):
    """拆 "1800;6000" 这种双价 ⇒ (第一价, 第二价, 原文)。

    联盟商店(139)的商品带两套价: 第一价用该分类的职业点数, 第二价用联盟荣誉。
    拆不开就当单价处理(其它商城都是单个数字)。
    """
    if v is None:
        return None, None, None
    if isinstance(v, str) and ";" in v:
        parts = [p.strip() for p in v.split(";")]
        nums = [_num(p) for p in parts]
        first = nums[0] if nums else None
        second = nums[1] if len(nums) > 1 else None
        return first, second, v
    return _num(v), None, v


def _currency_names(mall_id, curr_id):
    """把 currId 翻译成人话。

    - 联盟商店(139): currId = "24;2" ⇒ ["炼金点数", "联盟荣誉"]
    - 其它商城: currId = 货币道具 id ⇒ id-names.json 里的道具名(霸主币/深渊币…)
    """
    if curr_id is None:
        return []
    if isinstance(curr_id, str) and ";" in curr_id:
        parts = [p.strip() for p in curr_id.split(";")]
    else:
        parts = [str(curr_id).strip()]
    names = _load_item_names()
    out = []
    for p in parts:
        if mall_id == "139" and p in ALLIANCE_CURRENCY:
            out.append(ALLIANCE_CURRENCY[p])
        elif p and names.get(p):
            out.append(names[p])
        else:
            out.append(p or "")
    return out


def list_mall(client, mall_id):
    """读取指定商城的所有商品(只读)。

    返回 {ok, mallId, name, desc, goods:[...], categories:[{id,name,curr}],
       keys, error, errorCode}

    goods 里每项:
      targetId itemId itemNum name          —— 商品本体
      price price2                           —— 单价 / 双价第二价(联盟商店)
      currName currName2                     —— 货币名(人话), 第二价用哪个货币
      groupName                              —— 分类名(带页签的商城才有)
      buyTimes alreadyBuyTimes               —— 限购

    ⚠ 字段是**精简过**的: 这份数据整体进 /api/state 快照(单号 200KB+,
    页面 5 秒一轮), 每多一个字段就是每件商品多几十字节。
    只留页面/自动购买真用得上的; 原始字段(star/refresh/currType/currId…)要查
    直接看 mall.data 的原始响应, 别往这个结构里堆。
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
    mid = str(mall_id)
    cat_field, cat_map = MALL_CATEGORIES.get(mid, (None, {}))
    # 分类页签顺序 = 分类 id 的自然序(10..17 / 1,2,18..24)
    cat_order = {cid: i for i, cid in enumerate(sorted(cat_map, key=_cat_sort_key))}
    ga = p.get("goodsArray") or []
    goods = []
    group_ids = []
    for g in ga:
        iid = str(g.get("itemId") or "")
        price, price2, _price_text = _split_pair(g.get("price"))
        currs = _currency_names(mid, g.get("currId"))
        group = g.get(cat_field) if cat_field else None
        group_s = str(group) if group is not None else ""
        if group_s and group_s not in group_ids:
            group_ids.append(group_s)
        # 粉尘商店(124)的 mall.data **不下发 buyTimes**: 游戏客户端
        # (EquipmentSmeltShopCell.lua)用 `buyTimes or '1'` 兜底成"限购 1 次"。
        # 我们若按缺失=0(=无限购)处理, 买满后仍显示"可购买", 自动购买也识别
        # 不出上限 —— 这正是线上"粉尘商店已达上限却显示可买"的根因。
        # ⇒ 只对 124 把缺失的 buyTimes 归一为 1, 和游戏语义一致。
        #    其它商城缺失 buyTimes 确实表示"不限购", 绝不能动(否则会把无限购
        #    商品误判成限购 1 次)。显式 0 保持 0(与游戏 `0 or '1'`→0 一致)。
        bt = g.get("buyTimes")
        if mid == "124" and bt is None:
            bt = 1
        # ⚠️⚠️ **2026-11-25 服务器实测根因**: 服务端下发的"已买次数"字段名是
        #    **`buyCount`**, 不是 `alreadyBuyTimes`。粉尘商店(124)只给 buyCount
        #    (实测买满的号 buyCount=5000=buyTimes, 没买的号 buyCount=0), 根本不给
        #    alreadyBuyTimes。我们之前全链路只读 alreadyBuyTimes ⇒ 124 永远算
        #    已买=0 ⇒ 上限预检查形同虚设 ⇒ 每轮都去买、每轮被 350173 弹回刷屏。
        #    ⇒ 统一: alreadyBuyTimes 缺失时回退到 buyCount。其它商城两者都在/
        #    只有 alreadyBuyTimes 时行为不变。
        already = g.get("alreadyBuyTimes")
        if already is None:
            already = g.get("buyCount")
        goods.append({
            "targetId": str(g.get("targetId") or ""),
            "itemId": iid,
            "itemNum": g.get("itemNum"),
            "price": price,
            "price2": price2,
            "currName": currs[0] if currs else "",
            "currName2": currs[1] if len(currs) > 1 else "",
            "buyTimes": bt,
            "alreadyBuyTimes": already,
            "groupName": cat_map.get(group_s) or "",
            "name": names.get(iid) or ("道具 " + iid),
            # ↓ 排序用的临时字段, 出循环就删(不给前端)
            "_order": _num(g.get("order")) or 0,
            "_cat": cat_order.get(group_s, 999),
        })
    # 排序: 先分类, 再商城自带 order, 再 targetId —— 页面按分类分块显示
    goods.sort(key=lambda x: (x["_cat"], x["_order"],
                              _num(x.get("targetId")) if _num(x.get("targetId")) is not None else 0))
    for g in goods:
        g.pop("_cat", None)
        g.pop("_order", None)
    # 分类页签清单(给页面渲染分类标题用) —— 按页签顺序排, 不按服务端返回顺序
    categories = []
    if cat_map:
        for gid in sorted(group_ids, key=lambda x: cat_order.get(x, 999)):
            categories.append({
                "id": gid,
                "name": cat_map.get(gid) or gid,
                "curr": ALLIANCE_CURRENCY.get(gid, "") if mid == "139" else "",
            })
    meta = MALLS.get(mid, {"name": "商城 %s" % mall_id, "desc": "mallId %s" % mall_id})
    return {
        "ok": True,
        "mallId": mid,
        "name": meta["name"],
        "desc": meta["desc"],
        "goods": goods,
        "categories": categories,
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
