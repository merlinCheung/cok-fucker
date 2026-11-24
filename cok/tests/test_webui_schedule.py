#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定时任务看板(renderSchedule)前端回归。

看板只读地消费 st.automation(/api/state 已带), 把"后台自动触发了什么、结果
如何、为什么没做"按时间倒序列成一张表。本测试在 node 沙箱里真跑 renderSchedule,
锁住:
  1. renderSchedule 是全局函数(没被吞进别的函数体);
  2. 喂一份含 history + labels 的快照, 能渲染出表格, 且用 labels 把
     mall_auto_buy 翻成「商城自动购买」;
  3. source==='manual' 的记录被过滤掉(看板只看自动触发);
  4. 跳过/等待看 reason(为什么没做), 成功/失败看 summary(做了什么);
  5. 空历史时给友好空态, 不抛异常。

跑法: python3 cok/tests/test_webui_schedule.py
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
const path = process.argv[2];
const src = fs.readFileSync(path, 'utf8');
function el(id){
  return {
    id: id || '', style: {}, dataset: {}, className: '', innerHTML: '', textContent: '',
    value: '', checked: false, disabled: false, scrollTop: 0, scrollHeight: 0,
    children: [], childNodes: [], parentNode: null,
    classList: { add(){}, remove(){}, toggle(){}, contains(){ return false; } },
    addEventListener(){}, removeEventListener(){}, appendChild(){}, remove(){},
    querySelectorAll(){ return []; }, querySelector(){ return null; }, closest(){ return null; },
    getAttribute(){ return null; }, setAttribute(){}, removeAttribute(){},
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
  performance: { now: () => 0 }, matchMedia: () => ({ matches: false, addEventListener: noop }),
  addEventListener: noop, removeEventListener: noop, scrollTo: noop,
  innerWidth: 1200, innerHeight: 800, devicePixelRatio: 1,
  getComputedStyle: () => ({ getPropertyValue(){ return ''; } }),
};
ctx.window = ctx; ctx.globalThis = ctx; ctx.self = ctx;
vm.createContext(ctx);
process.on('unhandledRejection', function(){});

const out = { loaded: false, error: '', isFn: false };
try {
  vm.runInContext(src, ctx, { filename: 'cok_webui.js' });
  out.loaded = true;
} catch (e) { out.error = (e && e.message) || String(e); }
if (out.loaded) {
  out.isFn = typeof ctx.renderSchedule === 'function';
  const now = Math.floor(Date.now()/1000);
  const snap = { automation: {
    paused: false, mode: 'execute',
    labels: { mall_auto_buy: '商城自动购买', autoWelfare: '福利自动领取' },
    history: [
      { at: now,   rule: 'mall_auto_buy', status: 'success', source: 'auto',
        summary: '商城 15 已购买 科研石 ×1', reason: '' },
      { at: now-5, rule: 'autoWelfare', status: 'skipped', source: 'auto',
        summary: '自动领取福利未执行', reason: '已暂停全部自动化' },
      { at: now-9, rule: 'autoSign', status: 'success', source: 'manual',
        summary: '手动签到', reason: '' },
    ],
  }};
  try {
    ctx.renderSchedule(snap);
    const html = (cache['schedList'] || {}).innerHTML || '';
    out.html = html;
    out.hasTable = html.indexOf('<table') >= 0;
    out.hasMallLabel = html.indexOf('商城自动购买') >= 0;
    out.hasWelfareLabel = html.indexOf('福利自动领取') >= 0;
    out.showsSkipReason = html.indexOf('已暂停全部自动化') >= 0;
    out.showsSuccessSummary = html.indexOf('科研石') >= 0;
    out.dropsManual = html.indexOf('手动签到') < 0;
    out.sum = (cache['schedSum'] || {}).textContent || '';
  } catch (e) { out.renderErr = (e && e.message) || String(e); }

  // 空历史: 友好空态, 不抛异常
  try {
    cache['schedList'] = el('schedList');
    ctx.renderSchedule({ automation: { history: [], labels: {} } });
    out.emptyHtml = (cache['schedList'] || {}).innerHTML || '';
    out.emptyOk = out.emptyHtml.indexOf('empty') >= 0;
  } catch (e) { out.emptyErr = (e && e.message) || String(e); }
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


def run_sandbox():
    node = find_node()
    if not node:
        return None
    fd, runner = tempfile.mkstemp(prefix="cok-sched-runner-", suffix=".js")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(RUNNER)
        proc = subprocess.run([node, runner, JS], capture_output=True,
                              text=True, timeout=60)
        out = (proc.stdout or "").strip().splitlines()
        if not out:
            return {"loaded": False, "error": (proc.stderr or "no output")[:300]}
        return json.loads(out[-1])
    except Exception as e:  # noqa: BLE001
        return {"loaded": False, "error": str(e)[:300]}
    finally:
        try:
            os.unlink(runner)
        except OSError:
            pass


def main():
    print("== 定时任务看板 renderSchedule ==")
    r = run_sandbox()
    if r is None:
        print("  [SKIP] 机器上没有 node，跳过沙箱检查")
        return 0
    if not check("前端脚本加载无异常", r.get("loaded") is True, r.get("error", "")):
        print("\n❌ 失败")
        return 1
    check("renderSchedule 是全局函数", r.get("isFn") is True)
    check("渲染出表格", r.get("hasTable") is True, r.get("renderErr", ""))
    check("用 labels 翻译商城名", r.get("hasMallLabel") is True)
    check("用 labels 翻译福利名", r.get("hasWelfareLabel") is True)
    check("跳过项显示原因(为什么没做)", r.get("showsSkipReason") is True)
    check("成功项显示做了什么", r.get("showsSuccessSummary") is True)
    check("过滤掉手动触发的记录", r.get("dropsManual") is True)
    check("空历史给友好空态", r.get("emptyOk") is True, r.get("emptyErr", ""))
    if FAILED:
        print("\n❌ 失败 %d 项:" % len(FAILED))
        for n in FAILED:
            print("  - %s" % n)
        return 1
    print("\n✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
