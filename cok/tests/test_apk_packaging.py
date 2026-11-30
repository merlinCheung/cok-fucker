#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""安卓 APK 打包清单守卫: 清单漏一个模块 ⇒ 安卓端 import 就炸。

背景(2026-11-25 实锤): 定时任务调度层重构给 `cok_engine.py` 加了
`import cok_tasks as _tasks`(模块级硬依赖), 但安卓打包清单
(`android-app/app/build.gradle` 的 `preparePythonSources`)是**显式列举**的,
没跟着加 ⇒ 安卓端 `import cok_engine` 直接 ImportError, 整个控制台起不来。
清单不会自动带上新模块, 所以必须有守卫。

跑法: python3 cok/tests/test_apk_packaging.py
"""
import ast
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
GRADLE = os.path.join(ROOT, "android-app", "app", "build.gradle")
CORE = os.path.join(ROOT, "cok", "core")
TOOLS = os.path.join(ROOT, "cok", "tools")

FAILED = []


def check(name, cond, detail=""):
    print("  [%s] %s%s" % ("ok" if cond else "FAIL", name,
                           ("  <- " + detail) if (detail and not cond) else ""))
    if not cond:
        FAILED.append(name)
    return cond


def packaged_modules():
    """从 build.gradle 的 preparePythonSources 里解析出打包清单。"""
    if not os.path.isfile(GRADLE):
        return None
    text = open(GRADLE, encoding="utf-8").read()
    m = re.search(r'tasks\.register\("preparePythonSources"\)\s*\{(.*?)\n\}\n',
                  text, re.S)
    body = m.group(1) if m else text
    return set(re.findall(r'include\s+"([^"]+)"', body))


def local_modules():
    mods = {}
    for d in (CORE, TOOLS):
        if not os.path.isdir(d):
            continue
        for f in os.listdir(d):
            if f.endswith(".py"):
                mods[f] = os.path.join(d, f)
    return mods


def imports_of(path):
    out = set()
    try:
        tree = ast.parse(open(path, encoding="utf-8").read())
    except Exception:
        return out
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out.add(a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                out.add(node.module.split(".")[0])
    return out


def main():
    print("== 安卓 APK 打包清单守卫 ==")
    packaged = packaged_modules()
    if packaged is None:
        print("  [skip] 找不到 build.gradle")
        return 0
    locals_ = local_modules()
    py_packaged = {p for p in packaged if p.endswith(".py")}
    check("清单里带了模块", len(py_packaged) > 20, "只有 %d 个" % len(py_packaged))

    # 逐个模块看它 import 的本地模块有没有进清单
    missing = {}
    seen = set()
    stack = [p for p in py_packaged if p in locals_]
    while stack:
        mod = stack.pop()
        if mod in seen:
            continue
        seen.add(mod)
        for imp in imports_of(locals_[mod]):
            name = imp + ".py"
            if name not in locals_:
                continue
            if name not in packaged:
                missing.setdefault(name, set()).add(mod)
            elif name not in seen:
                stack.append(name)

    check("所有被 import 的本地模块都在打包清单里", not missing,
          "漏了: %s" % "; ".join("%s(被 %s 引用)" % (k, ",".join(sorted(v)))
                                 for k, v in sorted(missing.items())))

    # 定点回归: cok_tasks 是 cok_engine 的模块级硬依赖
    check("清单带上了 cok_tasks.py", "cok_tasks.py" in packaged)
    check("cok_engine.py 在清单里", "cok_engine.py" in packaged)
    check("cok_tasks 确实被 cok_engine import",
          "cok_tasks" in imports_of(locals_.get("cok_engine.py", "")),
          "")

    print("\n%s" % ("全部通过" if not FAILED else "失败 %d 项: %s"
                    % (len(FAILED), ", ".join(FAILED))))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
