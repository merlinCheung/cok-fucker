#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""精简快照(lean)契约的真浏览器端到端验证(Playwright)。

阶段二优化: 看板/背包页主轮询走 `/api/state?lean=1`(省掉只在功能/商城页用的
alliance/mall/sky/score/assist 五块), 切到功能/商城页时再拉整份补上。

本测试把 lean 和完整请求返回**不同内容**来验证契约:
  * lean 响应里**没有** alliance/mall/sky/score/assist;
  * 完整响应里有, 且 alliance 带一个可识别标记;
  * 进页面(看板)默认走 lean —— 期间发出的 /api/state 请求都带 lean=1;
  * 切到「功能」Tab 后, 页面发出一条**不带 lean** 的 /api/state, 把联盟卡片填上。

跑法: python3 cok/tests/e2e_lean_state.py [--headed]
没有 playwright/chromium 时自动跳过。
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.abspath(os.path.join(HERE, "..", "resources"))


def _base_snapshot():
    return {
        "me": {"ok": True, "user": "e2e", "role": "user"},
        "connected": True, "phase": "空闲", "has_data": True,
        "accounts": [], "events": [], "settings": {},
        "queues": [], "states": {}, "automation": {"history": [], "labels": [], "tasks": []},
        "shield": {}, "hunt": {}, "hunter": {}, "dock": {}, "welfare": {},
        "stamina_items": [], "squad_presets": [],
    }


def main(argv):
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        print("  [SKIP] 没有 playwright，跳过")
        return 0
    headed = "--headed" in argv

    def read(name):
        with open(os.path.join(RES, name), encoding="utf-8") as f:
            return f.read()
    html, css, js = read("cok_webui.html"), read("cok_webui.css"), read("cok_webui.js")

    # 完整快照带这五块(alliance 带可识别标记); lean 快照不带。
    full = dict(_base_snapshot())
    full["alliance"] = {"loaded": True, "summary": {"researching": "LEAN_E2E_联盟标记"}}
    full["mall"] = {"states": {}, "auto": {}, "malls": {}}
    full["sky"] = {}
    full["score"] = {}
    full["assist"] = {"items": []}

    lean = dict(_base_snapshot())  # 不含那五块

    lean_hits = {"n": 0}
    full_hits = {"n": 0}
    failed = []

    def check(name, cond, detail=""):
        print("  [%s] %s%s" % ("ok" if cond else "FAIL", name,
                               ("  <- " + detail) if (detail and not cond) else ""))
        if not cond:
            failed.append(name)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=not headed)
            page = browser.new_page(viewport={"width": 1280, "height": 900})

            def route_handler(route):
                url = route.request.url
                tail = url.split("://", 1)[-1]
                path = tail[tail.find("/"):]
                bare = path.split("?")[0]
                is_lean = "lean=1" in path
                if bare in ("/", "/index.html"):
                    return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
                if bare == "/webui.css":
                    return route.fulfill(status=200, content_type="text/css; charset=utf-8", body=css)
                if bare == "/webui.js":
                    return route.fulfill(status=200, content_type="application/javascript; charset=utf-8", body=js)
                if bare == "/api/me":
                    return route.fulfill(status=200, content_type="application/json", body=json.dumps(full["me"]))
                if bare == "/api/state":
                    if is_lean:
                        lean_hits["n"] += 1
                        return route.fulfill(status=200, content_type="application/json", body=json.dumps(lean))
                    full_hits["n"] += 1
                    return route.fulfill(status=200, content_type="application/json", body=json.dumps(full))
                if bare.startswith("/api/"):
                    return route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True}))
                return route.fulfill(status=200, content_type="text/plain", body="")

            page.route("**/*", route_handler)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            page.goto("http://lean.test/?t=e2e", wait_until="networkidle")
            page.wait_for_timeout(1200)
            # 看板默认页: 主轮询应当都走 lean。
            check("进页面有 lean 请求", lean_hits["n"] >= 1, "lean=%d" % lean_hits["n"])
            check("进页面(看板)不发完整请求", full_hits["n"] == 0, "full=%d" % full_hits["n"])

            # 切到「功能」Tab → 应触发一条完整请求, 联盟卡片被填上。
            page.click(".navItem[data-tab='ops']")
            page.wait_for_timeout(1200)
            check("切到功能页后发出完整请求", full_hits["n"] >= 1, "full=%d" % full_hits["n"])
            # researching 字段由 renderAlliance 渲染进汇总行 #sumAlliance,
            # 标记出现在那里 = 完整数据确实流到了联盟卡片(lean 时 al.loaded 为假不会有)。
            sum_html = page.inner_text("#sumAlliance")
            check("联盟卡片被完整数据填上", "LEAN_E2E_联盟标记" in sum_html,
                  sum_html[:120])
            check("全程无 JS 运行时错误", not errors, "; ".join(errors)[:300])
            browser.close()
    except Exception as e:  # noqa: BLE001
        print("  [FAIL] 端到端执行异常: %s" % str(e)[:300])
        return 1

    if failed:
        print("\n❌ 失败 %d 项" % len(failed))
        return 1
    print("\n✅ lean 契约端到端全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
