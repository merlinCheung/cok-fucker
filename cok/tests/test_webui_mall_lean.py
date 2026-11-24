#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""商城配置在 lean 精简快照下**不被清空**的前端回归(2026-11-24 线上丢配置)。

## 现场

阶段二给 /api/state 加了 lean 精简快照: 看板/背包页的主轮询省掉只在功能/商城
页用的 mall/alliance/sky/score/assist 五块。但渲染函数每轮都跑, 它们写的是
`const mall = st.mall || {}` —— 把"字段不存在(lean 省掉了)"误当成"配置为空",
于是用**空配置重建整张商城卡**(勾选清空/周期复位), 重建后的 onchange 闭包捕获
空 auto, 用户一改参数 saveMallAutoItems 就把空配置存回后端 ⇒ **真丢配置**。

## 本测试锁住的行为

1. `st` 里**没有** `mall` 键(lean)⇒ renderMall 直接 return, `#mallCards` 原样保留;
2. `st.mall` **存在但为空** ⇒ renderMall 正常执行(区分"缺失" vs "空");
3. 同样的守卫对 alliance/sky/score/assist 生效。

跑法: python3 cok/tests/test_webui_mall_lean.py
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


RUNNER = r"""
const fs = require('fs'), vm = require('vm');
const src = fs.readFileSync(process.argv[2], 'utf8');
function el(id){
  return {
    id: id||'', style:{}, dataset:{}, className:'', innerHTML:'', textContent:'',
    value:'', checked:false, disabled:false, scrollTop:0, scrollHeight:0,
    children:[], childNodes:[], parentNode:null,
    classList:{ add(){}, remove(){}, toggle(){}, contains(){return false;} },
    addEventListener(){}, removeEventListener(){}, appendChild(){}, remove(){},
    querySelectorAll(){ return []; }, querySelector(){ return null; },
    closest(){ return null; }, contains(){ return false; },
    getAttribute(){ return null; }, setAttribute(){}, removeAttribute(){},
    insertAdjacentHTML(){},
  };
}
const cache = {};
const doc = {
  getElementById(id){ if(!cache[id]) cache[id]=el(id); return cache[id]; },
  querySelector(){ return null; }, querySelectorAll(){ return []; },
  addEventListener(){}, removeEventListener(){}, createElement(){ return el(); },
  createTextNode(){ return el(); },
  body: el('body'), documentElement: el('html'), hidden:false,
  title:'', cookie:'', readyState:'complete', activeElement:null,
};
const noop = function(){};
const ctx = {
  document: doc, console:{log:noop,warn:noop,error:noop},
  localStorage:{getItem(){return null;}, setItem:noop, removeItem:noop},
  location:{href:'http://x/', search:'', hash:'', reload:noop},
  navigator:{userAgent:'node', clipboard:{}},
  setTimeout:()=>0, clearTimeout:noop, setInterval:()=>0, clearInterval:noop,
  requestAnimationFrame:()=>0, fetch:()=>Promise.reject(new Error('stub')),
  alert:noop, confirm:()=>true, prompt:()=>'',
  JSON, Math, Date, Object, Array, String, Number, Boolean, RegExp, Error, Promise,
  Set, Map, Symbol, Proxy, Reflect, parseInt, parseFloat, isNaN,
  encodeURIComponent, decodeURIComponent, URLSearchParams,
  performance:{now:()=>0}, matchMedia:()=>({matches:false, addEventListener:noop}),
  addEventListener:noop, removeEventListener:noop, scrollTo:noop,
  innerWidth:1200, innerHeight:800, devicePixelRatio:1,
  getComputedStyle:()=>({getPropertyValue(){return '';}}),
};
ctx.window=ctx; ctx.globalThis=ctx; ctx.self=ctx;
vm.createContext(ctx);
process.on('unhandledRejection', function(){});
const out = { loaded:false, error:'' };
try { vm.runInContext(src, ctx, {filename:'cok_webui.js'}); out.loaded=true; }
catch(e){ out.error=(e&&e.message)||String(e); }
if(out.loaded){
  const SENT = 'SENTINEL_KEEP_ME';
  // 1) 先放哨兵, 再喂 lean(无 mall 键): 应原样保留
  cache['mallCards'] = el('mallCards');
  cache['mallCards'].innerHTML = SENT;
  cache['mallCards'].dataset.sig = 'OLDSIG';
  try { ctx.renderMall({}); } catch(e){ out.mallErr=(e&&e.message)||String(e); }
  out.mall_absent_kept = (cache['mallCards'].innerHTML === SENT);

  // 2) mall 字段存在(哪怕为空)⇒ 应执行渲染, 哨兵被替换
  cache['mallCards'].innerHTML = SENT;
  cache['mallCards'].dataset.sig = '';
  try { ctx.renderMall({ mall:{ states:{}, auto:{}, malls:{'15':{name:'道具商城',desc:'x'}} } }); }
  catch(e){ out.mallErr2=(e&&e.message)||String(e); }
  out.mall_present_rendered = (cache['mallCards'].innerHTML !== SENT);

  // 3) 其余四个 tab-only 渲染器: 缺字段时保留哨兵
  function kept(fn, boxId, key){
    cache[boxId] = el(boxId);
    cache[boxId].innerHTML = SENT;
    try { ctx[fn]({}); } catch(e){ return 'ERR:'+((e&&e.message)||e); }
    return cache[boxId].innerHTML === SENT;
  }
  out.alliance_kept = kept('renderAlliance','allianceList','alliance');
  out.sky_kept      = kept('renderSky','skyList','sky');
  out.score_kept    = kept('renderScore','scoreList','score');
  out.assist_kept   = kept('renderAssist','assistList','assist');
}
console.log(JSON.stringify(out));
"""


def find_node():
    for cand in ("node", "nodejs"):
        for d in os.environ.get("PATH", "").split(os.pathsep):
            p = os.path.join(d, cand)
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p
    return None


def main():
    node = find_node()
    if not node:
        print("  [SKIP] 没有 node，跳过")
        return 0
    fd, runner = tempfile.mkstemp(prefix="cok-mall-lean-", suffix=".js")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(RUNNER)
        proc = subprocess.run([node, runner, JS], capture_output=True,
                              text=True, timeout=60)
        line = (proc.stdout or "").strip().splitlines()
        r = json.loads(line[-1]) if line else {"loaded": False,
                                                "error": (proc.stderr or "")[:200]}
    finally:
        try:
            os.unlink(runner)
        except OSError:
            pass

    print("== 商城配置在 lean 下不被清空 ==")
    if not check("前端脚本加载无异常", r.get("loaded") is True, r.get("error", "")):
        print("\n❌ 失败")
        return 1
    check("lean(无 mall 键)时商城卡原样保留", r.get("mall_absent_kept") is True,
          r.get("mallErr", ""))
    check("mall 字段存在时正常重渲", r.get("mall_present_rendered") is True,
          r.get("mallErr2", ""))
    check("lean 时联盟卡保留", r.get("alliance_kept") is True, str(r.get("alliance_kept")))
    check("lean 时天空之境卡保留", r.get("sky_kept") is True, str(r.get("sky_kept")))
    check("lean 时积分卡保留", r.get("score_kept") is True, str(r.get("score_kept")))
    check("lean 时领地卡保留", r.get("assist_kept") is True, str(r.get("assist_kept")))
    if FAILED:
        print("\n❌ 失败 %d 项:" % len(FAILED))
        for n in FAILED:
            print("  - %s" % n)
        return 1
    print("\n✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
