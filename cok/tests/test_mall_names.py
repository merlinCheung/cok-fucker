#!/usr/bin/env python3
"""商城命名 / 分类回归测试(2026-11-24)。

## 现场

用户报了三个商城 bug:

1. 「刷新商店」名字不对 —— 实际是 **不稳定商店**(mallId 132)
2. 「分页商店」应该是 **联盟商店** 的一部分(mallId 139)
3. 「联盟商店」还分好几类(英雄/装备/龙技能/战技书/护身符/外来文明/科技)

根因: 早期版本**按响应字段特征猜名字** —— 有 `refreshTime` 就叫「刷新商店」,
有 `pageCount` 就叫「分页商店」, 128 号按货币猜成「联盟商店」。全是猜的。

真实名字有据可查(不是猜的):

* 客户端反编译 Lua
  - `game/shop/UnstableShop/UnstableShopView.lua`  → `new(132)` 不稳定智慧商店
  - `game/NewAllianceStore/NewAllianceStoreCtl.lua` → `shopId = "139"` 新联盟商店
  - `game/NewAllianceStore/NewAllianceStoreMainView.lua` → storeIcon = 分类页签
* 语言表 `reverse/apk-extract/assets/local/text_zh_CN.ini`
  - 52045668=不稳定商店  115206=联盟商店  684920=印记商店
  - 672285=英雄 672286=装备 672287=龙技能 672288=战技书
  - 672289=护身符 672291=科技 52247191=外来文明 53110402=上古神器
  - 105003=联盟积分 115810=联盟荣誉 672245=游侠点数 672246=锻冶点数
  - 672247=驯师点数 672248=学者点数 672249=信徒点数 672250=福音点数 672251=炼金点数
* 线上实测(2026-11-24 只读 mall.data)
  - 132 → goodsArray/groupid(10..17)/refreshTime
  - 139 → goodsArray/group(18..24)/pageCount/countMax, 价格是 **双价** "1800;6000"

## 本测试锁住的行为

1. MALLS 用的是查得出的那套名字(132=不稳定商店 / 139=联盟商店 / 128=霸主币商店…)
2. 源码里不再出现旧错名(「刷新商店」「分页商店」「商店146」这种占位名)
3. 分类表和游戏语言表对得上(读得到本地语言表时核对, 读不到就跳过)
4. `list_mall` 能把 group/groupid 翻成分类名, 并把联盟商店的双价拆成 price/price2
5. 前端兜底名表和后端 MALLS 一致(后端没加载上时前端显示的名字也得对)
6. 前端渲染: 联盟商店按分类分块(分类标题行), 价格带货币名 + 第二价

跑法:
    python3 cok/tests/test_mall_names.py
"""

import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "cok", "core"))

import cok_mall  # noqa: E402

FAILED = []

#: 客户端 Lua 里「分类id → (语言id, 分类名, 货币名)」的对照(人工核对过一次)
ALLIANCE_CAT_LANG = {
    "18": ("672285", "英雄", "672245", "游侠点数"),
    "19": ("672286", "装备", "672246", "锻冶点数"),
    "20": ("672287", "龙技能", "672247", "驯师点数"),
    "21": ("672288", "战技书", "672248", "学者点数"),
    "22": ("672289", "护身符", "672249", "信徒点数"),
    "23": ("52247191", "外来文明", "672250", "福音点数"),
    "24": ("672291", "科技", "672251", "炼金点数"),
    "1": ("105003", "联盟积分", "105003", "联盟积分"),
    "2": ("115810", "联盟荣誉", "115810", "联盟荣誉"),
}

UNSTABLE_CAT_LANG = {
    "10": ("53110402", "上古神器"),
    "11": ("672286", "装备"),
    "12": ("672291", "科技"),
    "13": ("672285", "英雄"),
    "14": ("672288", "战技书"),
    "15": ("52247191", "外来文明"),
    "16": ("672287", "龙技能"),
    "17": ("169956", "通用"),
}

#: 商城 id → (语言id, 期望名字)  —— 名字出处见文件头
MALL_NAME_LANG = {
    "132": ("52045668", "不稳定商店"),
    "139": ("115206", "联盟商店"),
}

#: 期望的商城名(人工核对过一次, 改了这里也要改 cok_mall.py)
EXPECTED_NAMES = {
    "15": "道具商城",
    "124": "粉尘商店",
    "125": "积分商城",
    "128": "霸主币商店",
    "132": "不稳定商店",
    "134": "龙塔商店",
    "139": "联盟商店",
    "145": "积分商店",
    "146": "深渊币商店",
    "147": "竞猜币商店",
    "148": "狂欢纪念币商店",
}

#: 这些错名一旦回来就是 bug(它们是当年"猜"出来的)
BANNED_NAMES = ["刷新商店", "分页商店", "商店146", "商店147", "商店148"]


def check(name, cond, detail=""):
    print("  [%s] %s%s" % ("ok" if cond else "FAIL", name,
                           ("  <- " + detail) if (detail and not cond) else ""))
    if not cond:
        FAILED.append(name)
    return cond


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def _lang_table():
    """本地游戏语言表 id→中文(读不到返回 None)。"""
    p = os.path.join(ROOT, "reverse", "apk-extract", "assets", "local", "text_zh_CN.ini")
    if not os.path.isfile(p):
        return None
    out = {}
    with open(p, encoding="utf-8", errors="replace") as f:
        for line in f:
            if "=" not in line:
                continue
            k, _, v = line.partition("=")
            k = k.strip()
            if k.isdigit():
                out[k] = v.strip()
    return out


class FakeClient(object):
    """假游戏服连接: 按 mallId 返回写死的真实结构。"""

    def __init__(self, resp):
        self.resp = resp
        self.calls = []

    def call(self, cmd, params=None, **kw):
        self.calls.append((cmd, dict(params or {})))
        return {"__params__": self.resp}


def _resp139():
    """线上实测的联盟商店结构(2026-11-24)。"""
    return {
        "goodsArray": [
            {"itemType": 1, "targetId": "54077001", "currType": "7;7", "itemId": "36013200",
             "itemNum": 200, "price": "1800;6000", "buyTimes": 130, "refreshType": 2,
             "currId": "24;2", "resetTime": 1795412949612, "alreadyBuyTimes": 0,
             "group": "24", "order": 2405},
            {"itemType": 1, "targetId": "54077002", "currType": "7;7", "itemId": "36012730",
             "itemNum": 200, "price": "360;1200", "buyTimes": 130, "currId": "19;2",
             "alreadyBuyTimes": 0, "group": "19", "order": 1905},
            {"itemType": 1, "targetId": "54077003", "currType": "7;7", "itemId": "36010714",
             "itemNum": 200, "price": "360;1200", "buyTimes": 130, "currId": "24;2",
             "alreadyBuyTimes": 0, "group": "24", "order": 2406},
        ],
        "pageCount": 20, "countMax": 100,
    }


def _resp132():
    """线上实测的不稳定商店结构(2026-11-24)。"""
    return {
        "goodsArray": [
            {"itemId": "36011682", "itemNum": 1, "targetId": "53169204", "price": 200,
             "buyTimes": 6, "groupid": 11, "currType": 3, "refresh": 3,
             "currId": "36011817", "alreadyBuyTimes": 0, "order": 1131},
            {"itemId": "36011683", "itemNum": 1, "targetId": "53169205", "price": 100,
             "buyTimes": 6, "groupid": 16, "currType": 3, "refresh": 3,
             "currId": "36011817", "alreadyBuyTimes": 0, "order": 1601},
        ],
        "refreshTime": 1795564800583,
    }


def _resp128():
    """线上实测的霸主币商店结构(2026-11-24)。"""
    return {
        "goodsArray": [
            {"itemId": "36005558", "itemNum": 0, "targetId": "52325121", "price": 1024,
             "buyTimes": 100, "currType": 3, "currId": "36009061",
             "alreadyBuyTimes": 0, "minNum": 1},
        ],
    }


def test_mall_names():
    print("== 1. 商城名用的是查得出的那套 ==")
    for mid, name in EXPECTED_NAMES.items():
        got = (cok_mall.MALLS.get(mid) or {}).get("name")
        check("mallId %s → %s" % (mid, name), got == name, "实际 %r" % got)
    check("139 是联盟商店(不是分页商店)",
          cok_mall.MALLS["139"]["name"] == "联盟商店")
    check("132 是不稳定商店(不是刷新商店)",
          cok_mall.MALLS["132"]["name"] == "不稳定商店")
    check("128 是霸主币商店(不是联盟商店)",
          cok_mall.MALLS["128"]["name"] == "霸主币商店")


def test_no_banned_names():
    print("== 2. 源码里不再有当年的错名 ==")
    # ⚠ 只查**代码里的字符串字面量**, 不查注释/文档字符串 ——
    #   模块 docstring 故意留着「当年错叫刷新商店/分页商店」这段历史说明,
    #   把注释也扫进去会误报。
    import ast
    py_path = os.path.join(ROOT, "cok", "core", "cok_mall.py")
    src = _read(py_path)
    if not src:
        check("读到 cok_mall.py", False, "文件不存在")
        return
    tree = ast.parse(src)
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            d = ast.get_docstring(node, clean=False)
            if d:
                docstrings.add(d)
    literals = [n.value for n in ast.walk(tree)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    for bad in BANNED_NAMES:
        hit = [v for v in literals if bad in v and v not in docstrings]
        check("cok_mall.py 代码里不含「%s」" % bad, not hit, repr(hit[:2]))
    js = _read(os.path.join(ROOT, "cok", "resources", "cok_webui.js"))
    for bad in BANNED_NAMES:
        check("cok_webui.js 不含「%s」" % bad, bad not in js)


def test_lang_table_agrees():
    print("== 3. 分类名和游戏语言表对得上 ==")
    lang = _lang_table()
    if not lang:
        print("  [SKIP] 本地没有游戏语言表(reverse/apk-extract/...)，跳过核对")
        return
    for gid, (lang_id, name, _cur_lang, _cur_name) in ALLIANCE_CAT_LANG.items():
        check("语言表 %s=%s" % (lang_id, name), lang.get(lang_id) == name,
              "语言表实际 %r" % lang.get(lang_id))
        got = cok_mall.ALLIANCE_CATEGORY.get(gid)
        check("联盟商店分类 %s=%s" % (gid, name), got == name, "实际 %r" % got)
    for gid, (lang_id, name) in UNSTABLE_CAT_LANG.items():
        check("语言表 %s=%s" % (lang_id, name), lang.get(lang_id) == name,
              "语言表实际 %r" % lang.get(lang_id))
        got = cok_mall.UNSTABLE_CATEGORY.get(gid)
        check("不稳定商店分类 %s=%s" % (gid, name), got == name, "实际 %r" % got)
    for mid, (lang_id, name) in MALL_NAME_LANG.items():
        check("语言表 %s=%s" % (lang_id, name), lang.get(lang_id) == name,
              "语言表实际 %r" % lang.get(lang_id))
    for gid, (_lang_id, _name, cur_lang, cur_name) in ALLIANCE_CAT_LANG.items():
        check("联盟商店货币 %s=%s" % (cur_lang, cur_name),
              lang.get(cur_lang) == cur_name, "语言表实际 %r" % lang.get(cur_lang))
        check("货币表 %s=%s" % (cur_lang, cur_name),
              cok_mall.ALLIANCE_CURRENCY.get(gid) == cur_name,
              "实际 %r" % cok_mall.ALLIANCE_CURRENCY.get(gid))


def test_list_mall_alliance():
    print("== 4. list_mall 能翻分类 + 拆双价 ==")
    r = cok_mall.list_mall(FakeClient(_resp139()), "139")
    check("读取成功", r.get("ok") is True, json.dumps(r, ensure_ascii=False)[:200])
    check("名字是联盟商店", r.get("name") == "联盟商店", r.get("name"))
    goods = r.get("goods") or []
    check("商品数对得上", len(goods) == 3, str(len(goods)))
    by_tid = {g["targetId"]: g for g in goods}
    g24 = by_tid.get("54077001") or {}
    check("group 24 → 科技", g24.get("groupName") == "科技", g24.get("groupName"))
    check("双价拆开: price=1800", g24.get("price") == 1800, repr(g24.get("price")))
    check("双价拆开: price2=6000", g24.get("price2") == 6000, repr(g24.get("price2")))
    check("货币名: 炼金点数", g24.get("currName") == "炼金点数", repr(g24.get("currName")))
    check("第二价货币: 联盟荣誉", g24.get("currName2") == "联盟荣誉", repr(g24.get("currName2")))
    g19 = by_tid.get("54077002") or {}
    check("group 19 → 装备", g19.get("groupName") == "装备", g19.get("groupName"))
    check("分类清单按顺序给页面",
          [c["name"] for c in (r.get("categories") or [])] == ["装备", "科技"],
          repr(r.get("categories")))
    check("分类按页签顺序排序(装备在前)",
          goods[0].get("groupName") == "装备", goods[0].get("groupName"))
    check("price 一定是数字(自动购买要拿它比价)",
          isinstance(g24.get("price"), (int, float)), repr(g24.get("price")))


def test_list_mall_unstable():
    print("== 5. 不稳定商店按 groupid 分组 ==")
    r = cok_mall.list_mall(FakeClient(_resp132()), "132")
    check("名字是不稳定商店", r.get("name") == "不稳定商店", r.get("name"))
    goods = r.get("goods") or []
    names = [g.get("groupName") for g in goods]
    check("groupid 11 → 装备", "装备" in names, repr(names))
    check("groupid 16 → 龙技能", "龙技能" in names, repr(names))
    check("货币名=不稳定力量因子",
          goods and goods[0].get("currName") == "不稳定力量因子",
          repr(goods[0].get("currName") if goods else None))
    check("分类清单给了页面",
          [c["name"] for c in (r.get("categories") or [])] == ["装备", "龙技能"],
          repr(r.get("categories")))


def test_list_mall_currency_named():
    print("== 6. 货币道具 id 翻成人话 ==")
    r = cok_mall.list_mall(FakeClient(_resp128()), "128")
    check("名字是霸主币商店", r.get("name") == "霸主币商店", r.get("name"))
    goods = r.get("goods") or []
    check("货币=霸主币", goods and goods[0].get("currName") == "霸主币",
          repr(goods[0].get("currName") if goods else None))
    check("单价仍是数字", goods and goods[0].get("price") == 1024,
          repr(goods[0].get("price") if goods else None))


def test_frontend_meta_matches_backend():
    print("== 7. 前端兜底名表 == 后端 MALLS ==")
    js = _read(os.path.join(ROOT, "cok", "resources", "cok_webui.js"))
    if not js:
        check("读到 cok_webui.js", False, "文件不存在")
        return
    # 抓 cok_mall_meta() 兜底表里的 'mallId': {name:'..', desc:'..'}
    found = dict(re.findall(r"'(\d+)':\{name:'([^']*)'", js))
    for mid, name in EXPECTED_NAMES.items():
        check("前端 %s → %s" % (mid, name), found.get(mid) == name,
              "实际 %r" % found.get(mid))
    check("前端表和后端表数量一致",
          len(found) == len(cok_mall.MALLS),
          "前端 %d / 后端 %d" % (len(found), len(cok_mall.MALLS)))


# ─────────────────── node 沙箱: 真渲染一遍商城页 ───────────────────

RUNNER = r"""
const fs = require('fs'), vm = require('vm');
const path = process.argv[2];
const src = fs.readFileSync(path, 'utf8');

function el(id){
  return {
    id: id || '', style: {}, dataset: {}, className: '', innerHTML: '', textContent: '',
    value: '', checked: false, disabled: false, scrollTop: 0, scrollHeight: 0,
    children: [], childNodes: [], parentNode: null, offsetHeight: 0, offsetWidth: 0,
    options: [], selectedIndex: 0, rows: [], cells: [], tagName: 'DIV', nodeType: 1,
    classList: { add(){}, remove(){}, toggle(){}, contains(){ return false; } },
    addEventListener(){}, removeEventListener(){}, appendChild(){}, remove(){},
    focus(){}, blur(){}, click(){}, scrollIntoView(){},
    querySelectorAll(){ return []; }, querySelector(){ return null; }, closest(){ return null; },
    contains(){ return false; },
    getAttribute(){ return null; }, setAttribute(){}, removeAttribute(){},
    getBoundingClientRect(){ return {x:0,y:0,width:0,height:0}; },
    insertAdjacentHTML(){},
  };
}
const cache = {};
const doc = {
  getElementById(id){ if(!cache[id]) cache[id] = el(id); return cache[id]; },
  querySelector(){ return null; }, querySelectorAll(){ return []; },
  addEventListener(){}, removeEventListener(){}, createElement(){ return el(); },
  createTextNode(){ return el(); },
  body: el('body'), documentElement: el('html'), hidden: false,
  title: '', cookie: '', readyState: 'complete', activeElement: null,
};
const noop = function(){};
const ctx = {
  document: doc, console: { log: noop, warn: noop, error: noop },
  localStorage: { getItem(){ return null; }, setItem: noop, removeItem: noop },
  location: { href: 'http://x/', search: '', hash: '', reload: noop },
  navigator: { userAgent: 'node', clipboard: {} },
  setTimeout: () => 0, clearTimeout: noop, setInterval: () => 0,
  requestAnimationFrame: () => 0,
  fetch: () => Promise.reject(new Error('stub')),
  alert: noop, confirm: () => true, prompt: () => '',
  JSON, Math, Date, Object, Array, String, Number, Boolean, RegExp, Error, Promise,
  Set, Map, Symbol, Proxy, Reflect, parseInt, parseFloat, isNaN,
  encodeURIComponent, decodeURIComponent, URLSearchParams,
  FileReader: function(){}, Blob: function(){}, URL: { createObjectURL(){ return ''; } },
  Event: function(){}, MutationObserver: function(){ this.observe = noop; },
  IntersectionObserver: function(){ this.observe = noop; },
  performance: { now: () => 0 }, matchMedia: () => ({ matches: false, addEventListener: noop }),
  addEventListener: noop, removeEventListener: noop, scrollTo: noop,
  innerWidth: 1200, innerHeight: 800, devicePixelRatio: 1,
  getComputedStyle: () => ({ getPropertyValue(){ return ''; } }),
};
ctx.window = ctx; ctx.globalThis = ctx; ctx.self = ctx;
vm.createContext(ctx);
process.on('unhandledRejection', function(){});

const out = { loaded: false, error: '', html: '' };
try {
  vm.runInContext(src, ctx, { filename: 'cok_webui.js' });
  out.loaded = true;
} catch (e) {
  out.error = (e && e.message) || String(e);
}
if (out.loaded) {
  try {
    ctx.renderMall({ mall: {
      states: { '139': { ok: true, goods: [
        { targetId: '54077001', itemId: '36013200', price: 1800, price2: 6000,
          currName: '炼金点数', currName2: '联盟荣誉',
          group: '24', groupName: '科技', name: '世界树晶核', buyTimes: 130,
          alreadyBuyTimes: 0 },
        { targetId: '54077002', itemId: '36012730', price: 360, price2: 1200,
          currName: '锻冶点数', currName2: '联盟荣誉',
          group: '19', groupName: '装备', name: '世界树之叶', buyTimes: 130,
          alreadyBuyTimes: 0 },
      ] } },
      auto: {}, malls: { '139': { name: '联盟商店', desc: '联盟积分/荣誉 + 职业点数 · mallId 139' } },
    } });
    out.html = (cache['mallCards'] || {}).innerHTML || '';
  } catch (e) {
    out.error = (e && e.message) || String(e);
  }
}
console.log(JSON.stringify(out));
"""


def _run_sandbox():
    node = None
    for cand in ("node", "nodejs"):
        for d in os.environ.get("PATH", "").split(os.pathsep):
            p = os.path.join(d, cand)
            if os.path.isfile(p) and os.access(p, os.X_OK):
                node = p
                break
        if node:
            break
    if not node:
        return None
    js = os.path.join(ROOT, "cok", "resources", "cok_webui.js")
    fd, runner = tempfile.mkstemp(prefix="cok-mallnames-runner-", suffix=".js")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(RUNNER)
        proc = subprocess.run([node, runner, js], capture_output=True,
                              text=True, timeout=60)
        out = (proc.stdout or "").strip().splitlines()
        if not out:
            return {"loaded": False, "error": (proc.stderr or "no output")[:300], "html": ""}
        return json.loads(out[-1])
    except Exception as e:  # noqa: BLE001
        return {"loaded": False, "error": str(e)[:300], "html": ""}
    finally:
        try:
            os.unlink(runner)
        except OSError:
            pass


def test_frontend_render():
    print("== 8. 前端: 联盟商店按分类分块 + 双价显示 ==")
    r = _run_sandbox()
    if r is None:
        print("  [SKIP] 机器上没有 node，跳过沙箱渲染")
        return
    if not r.get("loaded"):
        check("前端脚本能加载", False, r.get("error", ""))
        return
    html = r.get("html") or ""
    check("渲染出了商城卡", 'id="cardMall139"' in html)
    check("标题是联盟商店", ">联盟商店<" in html)
    check("有分类标题行", "mallCatRow" in html)
    check("分类名『科技』上了标题行", "科技" in html)
    check("分类名『装备』上了标题行", "装备" in html)
    check("价格带货币名(炼金点数)", "炼金点数" in html)
    check("第二价(联盟荣誉)也显示了", "联盟荣誉" in html)
    check("第二价数字在页面上", "6000" in html)
    check("没有裸的 '1800;6000' 这种串", "1800;6000" not in html)


def _resp124():
    """线上实测的粉尘商店结构(2026-11-24)。"""
    return {
        "goodsArray": [
            {"itemId": "36001886", "targetId": "52144617", "price": 80, "currType": 3,
             "currId": "36007480", "buyTimes": 6, "itemType": 1, "refresh": 2},
            {"itemId": "215607", "targetId": "52144629", "price": 1, "currType": 3,
             "currId": "36007480", "buyTimes": 5000, "itemType": 1, "refresh": 2},
        ],
    }


def _resp134():
    """线上实测的龙塔商店结构(2026-11-24, 按 page 分三个页签)。"""
    return {
        "goodsArray": [
            {"itemId": "36010415", "targetId": "53052774", "itemNum": 1, "price": 100,
             "currType": 3, "currId": "36011472", "buyTimes": 50, "alreadyBuyTimes": 0,
             "itemType": 1, "order": 6, "page": "0"},
            {"itemId": "36011473", "targetId": "53052775", "itemNum": 1, "price": 200,
             "currType": 3, "currId": "36011472", "buyTimes": 10, "alreadyBuyTimes": 0,
             "itemType": 1, "order": 7, "page": "0"},
            {"itemId": "36012488", "targetId": "53052777", "itemNum": 1, "price": 20,
             "currType": 3, "currId": "36011472", "buyTimes": 400, "alreadyBuyTimes": 0,
             "itemType": 1, "order": 9, "page": "1"},
        ],
    }


def test_new_malls():
    print("== 9. 新增的粉尘商店(124) / 龙塔商店(134) ==")
    r = cok_mall.list_mall(FakeClient(_resp124()), "124")
    check("124 名字是粉尘商店", r.get("name") == "粉尘商店", r.get("name"))
    goods = r.get("goods") or []
    check("124 货币=宝石粉尘", goods and goods[0].get("currName") == "宝石粉尘",
          repr(goods[0].get("currName") if goods else None))
    check("124 无分类(平铺)", not (r.get("categories") or []))

    r = cok_mall.list_mall(FakeClient(_resp134()), "134")
    check("134 名字是龙塔商店", r.get("name") == "龙塔商店", r.get("name"))
    goods = r.get("goods") or []
    check("134 货币=龙塔试炼币", goods and goods[0].get("currName") == "龙塔试炼币",
          repr(goods[0].get("currName") if goods else None))
    check("134 按 page 分页签",
          [c["name"] for c in (r.get("categories") or [])] == ["道具", "结晶"],
          repr(r.get("categories")))
    check("134 商品带分类名",
          goods and goods[0].get("groupName") == "道具",
          repr(goods[0].get("groupName") if goods else None))


def test_currency_names_from_item_table():
    print("== 10. 货币道具 id → 名字(id-names.json) ==")
    names = cok_mall._load_item_names()
    if not names:
        print("  [SKIP] 读不到 id-names.json，跳过")
        return
    check("36007480=宝石粉尘", names.get("36007480") == "宝石粉尘", repr(names.get("36007480")))
    check("36011472=龙塔试炼币", names.get("36011472") == "龙塔试炼币",
          repr(names.get("36011472")))


def test_new_malls_lang():
    print("== 11. 新商店名与页签名对得上语言表 ==")
    lang = _lang_table()
    if not lang:
        print("  [SKIP] 本地没有游戏语言表，跳过核对")
        return
    check("语言表 52132219=粉尘商店", lang.get("52132219") == "粉尘商店",
          repr(lang.get("52132219")))
    for lid, name in (("52512380", "道具"), ("52512381", "结晶"), ("52512382", "龙技能")):
        check("语言表 %s=%s" % (lid, name), lang.get(lid) == name, repr(lang.get(lid)))
    for gid, name in cok_mall.DRAGON_TOWER_CATEGORY.items():
        check("龙塔商店页签 %s=%s" % (gid, name),
              cok_mall.DRAGON_TOWER_CATEGORY[gid] == name)


def main():
    test_mall_names()
    test_no_banned_names()
    test_lang_table_agrees()
    test_list_mall_alliance()
    test_list_mall_unstable()
    test_list_mall_currency_named()
    test_frontend_meta_matches_backend()
    test_frontend_render()
    test_new_malls()
    test_currency_names_from_item_table()
    test_new_malls_lang()
    print("")
    if FAILED:
        print("❌ 失败 %d 项: %s" % (len(FAILED), "; ".join(FAILED)))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
