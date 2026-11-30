#!/usr/bin/env python3
"""前端作用域回归测试: 防止「函数被吞进别的函数体」这种静默故障。

## 现场(2026-11-23)

商城页「刷新」接口有数据返回, 但页面一片空白。浏览器控制台:

    ReferenceError: renderMall is not defined
        at refresh (webui.js:2158:137)

根因: `renderScore()` **少了一个收尾 `}`**, 而文件后面又多了一个孤立的 `}`。
JS 语法合法(所以页面其它地方照常跑), 但从 `intVal` 到 `buyMallOne`、
以及 `$('btnMallRefreshAll').onclick=...` 这一整段被吞进了 `renderScore` 的函数体
⇒ 它们不再是全局函数 ⇒ 渲染链跑到 `renderMall(st)` 直接抛 ReferenceError,
**整个刷新链中断**(后面的联盟/协助/背包等也一起不刷新),
商城卡片永远进不了 DOM。

这类故障最阴的地方: 语法检查(node --check)完全通过, 只有真的在浏览器里
跑一遍、或者用 node 沙箱执行一遍才会暴露。

## 本测试锁住的行为

1. `cok_webui.js` 在 node 沙箱(带 DOM stub)里**能加载**(语法/结构合法)
2. 商城相关函数必须是**全局函数**: renderMall / buyMallOne /
   saveMallAutoItems / cok_mall_meta / intVal
3. 其它渲染函数也必须全局: renderScore / renderWelfare / renderAlliance /
   renderAssist / renderEvents / renderBag / renderDock / refresh ...
4. 「刷新所有商城」按钮的 onclick 必须在加载后真的挂上(不是死代码)
5. 源码护栏: `renderMall` 里 `const n=...` 必须声明在 `if(hint){` **之前**
   (曾经写在块内、块外使用 → ReferenceError)

跑法:
    python3 cok/tests/test_webui_scope.py
"""

import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
JS = os.path.abspath(os.path.join(HERE, "..", "resources", "cok_webui.js"))

FAILED = []


def check(name, cond, detail=""):
    print("  [%s] %s%s" % ("ok" if cond else "FAIL", name,
                           ("  <- " + detail) if (detail and not cond) else ""))
    if not cond:
        FAILED.append(name)
    return cond


# ─────────────────── node 沙箱: 真跑一遍前端脚本 ───────────────────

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
  setTimeout: () => 0, clearTimeout: noop, setInterval: () => 0, clearInterval: noop,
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

const out = { loaded: false, error: '', missing: [], mallBtnWired: false };
try {
  vm.runInContext(src, ctx, { filename: 'cok_webui.js' });
  out.loaded = true;
} catch (e) {
  out.error = (e && e.message) || String(e);
}
if (out.loaded) {
  const names = [
    'renderMall', 'buyMallOne', 'saveMallAutoItems', 'cok_mall_meta', 'intVal',
    'renderScore', 'renderWelfare', 'renderAlliance', 'renderAssist',
    'renderEvents', 'renderBag', 'renderDock', 'renderShield', 'renderSky',
    'renderHunt', 'renderOverview', 'renderHeader', 'refresh', 'switchTab',
    'switchAccount', 'renderStaminaItems', 'renderLocate', 'renderScan',
  ];
  out.missing = names.filter(function(n){ return typeof ctx[n] === 'undefined'; });
  const btn = cache['btnMallRefreshAll'];
  out.mallBtnWired = !!(btn && typeof btn.onclick === 'function');

  // 商城折叠: 让 renderMall 真跑一遍, 看渲染出的卡片有没有折叠按钮
  out.mallFold = { rendered: false, foldBtns: 0, cardId: false };
  try {
    ctx.renderMall({ mall: {
      states: { '15': { ok: true, goods: [{ targetId: 't1', itemId: 'i1', price: 10, name: 'x' }] } },
      auto: {}, malls: { '15': { name: '道具商城', desc: 'mallId 15' } },
    } });
    const html = (cache['mallCards'] || {}).innerHTML || '';
    out.mallFold.rendered = true;
    out.mallFold.foldBtns = (html.match(/data-fold="cardMall/g) || []).length;
    out.mallFold.cardId = html.indexOf('id="cardMall15"') >= 0;
  } catch (e) {
    out.mallFold.error = (e && e.message) || String(e);
  }
}
console.log(JSON.stringify(out));
"""


def run_sandbox():
    """在 node 沙箱里加载前端脚本, 返回 {loaded, error, missing, mallBtnWired}。"""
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
    fd, runner = tempfile.mkstemp(prefix="cok-webui-runner-", suffix=".js")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(RUNNER)
        proc = subprocess.run([node, runner, JS], capture_output=True,
                              text=True, timeout=60)
        out = (proc.stdout or "").strip().splitlines()
        if not out:
            return {"loaded": False, "error": (proc.stderr or "no output")[:300],
                    "missing": [], "mallBtnWired": False}
        return json.loads(out[-1])
    except Exception as e:  # noqa: BLE001
        return {"loaded": False, "error": str(e)[:300],
                "missing": [], "mallBtnWired": False}
    finally:
        try:
            os.unlink(runner)
        except OSError:
            pass


def test_script_loads():
    print("== 1. 前端脚本在 node 沙箱里能加载 ==")
    r = run_sandbox()
    if r is None:
        print("  [SKIP] 机器上没有 node，跳过沙箱检查")
        return
    check("脚本加载无异常", r.get("loaded") is True, r.get("error", ""))


def test_functions_are_global():
    print("== 2/3. 关键函数必须在全局作用域 ==")
    r = run_sandbox()
    if r is None:
        print("  [SKIP] 没有 node，跳过")
        return
    if not r.get("loaded"):
        check("脚本可加载(前置)", False, r.get("error", ""))
        return
    missing = r.get("missing") or []
    check("没有函数被吞进别的函数体", not missing,
          "缺失: %s" % ", ".join(missing))
    check("renderMall 是全局函数", "renderMall" not in missing)


def test_mall_button_wired():
    print("== 4. 「刷新所有商城」按钮真的挂上了 onclick ==")
    r = run_sandbox()
    if r is None:
        print("  [SKIP] 没有 node，跳过")
        return
    check("btnMallRefreshAll.onclick 存在", bool(r.get("mallBtnWired")))


def test_render_mall_scope_guard():
    print("== 5. 源码护栏: renderMall 里 n 的声明位置 ==")
    src = open(JS, encoding="utf-8").read()
    i = src.find("function renderMall(st){")
    if not check("找到 renderMall", i >= 0):
        return
    body = src[i:i + 2500]
    decl = body.find("const n=Object.keys(states).length;")
    use = body.find("hint.textContent = n")
    if not check("renderMall 里有 n 的声明", decl >= 0):
        return
    check("n 的声明在第一次使用之前", decl < use,
          "decl@%d use@%d" % (decl, use))
    # n 必须不在 if(hint) 块内声明(那会变成块作用域)
    hint_block = body.find("if(hint){")
    check("n 声明不在 if(hint) 块内", not (hint_block >= 0 and decl > hint_block),
          "if(hint)@%d decl@%d" % (hint_block, decl))


def test_mall_cards_foldable():
    print("== 6. 商城卡片可折叠 ==")
    r = run_sandbox()
    if r is None:
        print("  [SKIP] 没有 node，跳过")
        return
    fold = r.get("mallFold") or {}
    check("renderMall 能跑通", fold.get("rendered") is True, fold.get("error", ""))
    check("商城卡片带折叠按钮", (fold.get("foldBtns") or 0) >= 1,
          "foldBtns=%s" % fold.get("foldBtns"))
    check("商城卡片 id 正确(cardMall<mallId>)", fold.get("cardId") is True)

    src = open(JS, encoding="utf-8").read()
    i = src.find("function renderMall(st){")
    # 函数体到**下一个顶层函数**为止
    nxt = src.find("\nfunction ", i + 10)
    body = src[i:nxt] if i >= 0 and nxt > i else ""
    check("renderMall 重建后调用 applyFold()(折叠状态才不会被刷新弹回去)",
          "applyFold();" in body)


def test_mall_outer_card_foldable():
    print("== 7. 商城外层卡片也有折叠按钮 ==")
    html_path = os.path.join(os.path.dirname(JS), "cok_webui.html")
    html = open(html_path, encoding="utf-8").read()
    check('外层商城卡片带 data-fold="cardMallAll"',
          'data-fold="cardMallAll"' in html)


def main():
    for fn in (test_script_loads, test_functions_are_global,
               test_mall_button_wired, test_render_mall_scope_guard,
               test_mall_cards_foldable, test_mall_outer_card_foldable):
        fn()
    if FAILED:
        print("\n❌ 失败 %d 项:" % len(FAILED))
        for n in FAILED:
            print("  - %s" % n)
        return 1
    print("\n✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
