#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定时任务看板真浏览器端到端验证(Playwright)。

把真实的 cok_webui.html/css/js 加载进 Chromium, 拦截 /api/* 喂一份含定时任务
流水的假快照, 验证"定时任务"卡片在真实 DOM 里渲染出表格、翻译出中文名、
显示结果与原因, 并截图留档。这是 node 沙箱测不到的一环: 真 DOM + 真渲染链
(switchTab/refresh/renderSchedule 串起来跑)。

跑法: python3 cok/tests/e2e_schedule_board.py [--headed]
机器上没有 playwright/chromium 时自动跳过(返回 0)。
"""

import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.abspath(os.path.join(HERE, "..", "resources"))
OUT_PNG = os.path.join(HERE, "_e2e_schedule_board.png")


def _snapshot():
    now = int(time.time())
    return {
        "me": {"ok": True, "user": "e2e", "role": "user"},
        "automation": {
            "paused": False, "mode": "execute",
            "labels": {
                "mall_auto_buy": "商城自动购买", "autoWelfare": "福利自动领取",
                "dockAutoReward": "港口自动领取", "assistAuto": "一键完成自动执行",
            },
            "history": [
                {"at": now, "rule": "mall_auto_buy", "status": "success",
                 "source": "auto", "summary": "商城 15 已购买 科研石 ×1，花费200",
                 "reason": ""},
                {"at": now - 12, "rule": "autoWelfare", "status": "skipped",
                 "source": "auto", "summary": "自动领取福利未执行",
                 "reason": "自动打怪占用连接"},
                {"at": now - 30, "rule": "dockAutoReward", "status": "success",
                 "source": "auto", "summary": "港口已领取 3 笔奖励", "reason": ""},
                {"at": now - 60, "rule": "assistAuto", "status": "failed",
                 "source": "auto", "summary": "一键完成失败",
                 "reason": "读取面板超时"},
                {"at": now - 90, "rule": "autoSign", "status": "success",
                 "source": "manual", "summary": "手动签到(不该出现在看板)",
                 "reason": ""},
            ],
            "alerts": [], "rules": [], "policy": {},
            "tasks": [
                {"key": "mall_auto_buy", "label": "商城自动购买", "every": 300,
                 "default_every": 300, "disabled": False, "period": "daily",
                 "write": True},
                {"key": "welfare_tick", "label": "福利中心", "every": 600,
                 "default_every": 300, "disabled": False, "period": "daily",
                 "write": True},
                {"key": "alliance_tick", "label": "联盟面板", "every": 300,
                 "default_every": 300, "disabled": True, "period": "none",
                 "write": False},
            ],
        },
        "accounts": [], "events": [], "settings": {},
        "connected": True, "phase": "空闲",
    }


def main(argv):
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        print("  [SKIP] 没有 playwright，跳过真浏览器端到端")
        return 0
    headed = "--headed" in argv
    import json
    snap = _snapshot()

    def read(name):
        with open(os.path.join(RES, name), encoding="utf-8") as f:
            return f.read()

    html = read("cok_webui.html")
    css = read("cok_webui.css")
    js = read("cok_webui.js")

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
                path = url.split("://", 1)[-1]
                path = path[path.find("/"):].split("?")[0]
                if path in ("/", "/index.html"):
                    return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
                if path == "/webui.css":
                    return route.fulfill(status=200, content_type="text/css; charset=utf-8", body=css)
                if path == "/webui.js":
                    return route.fulfill(status=200, content_type="application/javascript; charset=utf-8", body=js)
                if path == "/api/me":
                    return route.fulfill(status=200, content_type="application/json", body=json.dumps(snap["me"]))
                if path in ("/api/state", "/api/overview"):
                    return route.fulfill(status=200, content_type="application/json", body=json.dumps(snap))
                if path.startswith("/api/"):
                    return route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True}))
                return route.fulfill(status=200, content_type="text/plain", body="")

            page.route("**/*", route_handler)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto("http://local.test/?t=e2e", wait_until="networkidle")
            # 看板是默认 Tab; 等渲染链把流水铺进 #schedList
            page.wait_for_timeout(1500)
            sched = page.inner_html("#schedList")
            sum_txt = page.inner_text("#schedSum")
            tasks_html = page.inner_html("#schedTasks")

            check("页面无 JS 运行时错误", not errors, "; ".join(errors)[:300])
            check("定时任务卡片渲染出表格", "<table" in sched)
            check("翻译出商城中文名", "商城自动购买" in sched)
            check("成功项显示做了什么(科研石)", "科研石" in sched)
            check("跳过项显示原因(自动打怪占用连接)", "自动打怪占用连接" in sched)
            check("失败项显示原因(读取面板超时)", "读取面板超时" in sched)
            check("过滤掉手动触发的记录", "手动签到(不该出现在看板)" not in sched)
            check("汇总行有内容", bool(sum_txt.strip()))
            # 任务设置区(运维): 开关 + 间隔输入 + 停用态
            check("任务设置区渲染出来", "任务设置" in tasks_html)
            check("有启用开关", "schedEnabled" in tasks_html)
            check("有间隔输入框", "schedEvery" in tasks_html)
            n_checked = page.eval_on_selector_all(
                "#schedTasks .schedEnabled",
                "els => els.filter(e => e.checked).length")
            n_total = page.eval_on_selector_all(
                "#schedTasks .schedEnabled", "els => els.length")
            check("3 个任务行", n_total == 3, "n=%s" % n_total)
            check("停用的联盟任务开关未勾选(3 个里 2 个勾选)", n_checked == 2,
                  "checked=%s" % n_checked)
            # 真点一下停用开关, 验证动作发得出(拦截器对未知 /api 返回 ok)
            page.uncheck("#schedTasks .schedEnabled[data-key='mall_auto_buy']")
            page.wait_for_timeout(300)
            check("切换开关后无 JS 错误", not errors, "; ".join(errors)[:300])

            page.screenshot(path=OUT_PNG, full_page=True)
            print("  截图: %s" % OUT_PNG)
            browser.close()
    except Exception as e:  # noqa: BLE001
        print("  [FAIL] 端到端执行异常: %s" % str(e)[:300])
        return 1

    if failed:
        print("\n❌ 失败 %d 项" % len(failed))
        return 1
    print("\n✅ 真浏览器端到端全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
