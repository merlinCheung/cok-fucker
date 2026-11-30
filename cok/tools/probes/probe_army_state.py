#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针: 这个号到底还有多少**空闲兵**? 「开始打怪」失败是真没兵还是代码 bug?

**为什么查这个**(2026-11-21 线上最后一处 FAIL):
`hunt/运行中` 场景对某些账号一直 FAIL, 报的错是
「没有有空闲兵的兵种(全在治疗中?), 或库存不足」。

这句话有**两种完全不同的含义**, 必须用游戏服的**原始数据**区分:
  * (A) 代码 bug —— 读库存读错了 / 读到的是别的号 / 读的时候连接还没建好;
  * (B) 真实游戏状态 —— 兵**确实**全派在外面行军或治疗中, `free=0`。

本探针**绕开网页层**, 直接登录游戏服调 `world.user.march`, 把:
  * `army` 原始字段(每个兵种的 id/free/march/power/…)
  * `m` 每一支在外部队(uuid/st/et/兵数)
  * `read_march()` / `usable_army()` / `plan_squads()` 的实际输出
全打出来 ⇒ (A)/(B) 一眼可分。

⚠️ **注意**: 游戏服同账号只保留最新一条连接, 本探针登录会**踢掉**该号的
   猎人连接 / 轮询连接(它们会在下一轮自动重连), 测完请等一轮再验证。

用法:
    python3 -m cok.tools.probes.probe_army_state --account <gameUid> [--per 50] [--squads 4]
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from cok.core import cok_accounts as accounts  # noqa: E402
from cok.core import cok_hunt  # noqa: E402
from cok.core.cok_client import CokClient  # noqa: E402


def _fmt_troops(entry):
    """把一行行军明细里的兵数解析出来(三种形态都认, 见 cok_hunt._march_troops)。"""
    total, dead = cok_hunt._march_troops(entry)
    return total, dead


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--account", default="", help="gameUid 或账号 key")
    ap.add_argument("--per", type=int, default=50, help="每队目标人数")
    ap.add_argument("--squads", type=int, default=4, help="并行队伍数")
    ap.add_argument("--mix", type=int, default=1, help="每队兵种数")
    ap.add_argument("--timeout", type=float, default=180.0)
    ap.add_argument("--json", default="", help="把结果写成 json")
    args = ap.parse_args()

    acct = None
    if args.account:
        acct = accounts.get_account(args.account)
    if not acct:
        key = accounts.get_active_key()
        acct = accounts.get_account(key) if key else None
    if not acct:
        print("没有可用账号")
        return 2

    print("=" * 78)
    print("账号 %s (%s) @ %s:%s"
          % (acct.get("gameUid"), acct.get("nickname") or acct.get("name") or "?",
             acct.get("host"), acct.get("port")))
    print("=" * 78)

    cl = CokClient(acct.get("host"), int(acct.get("port") or 32231),
                    args.timeout, acct)
    t0 = time.time()
    try:
        cl.connect()
        cl.bin_handshake()
        cl.login()
        print("登录成功 (%.1fs)" % (time.time() - t0))
    except Exception as e:  # noqa: BLE001
        print("登录失败: %s: %s" % (type(e).__name__, e))
        return 1

    out = {"gameUid": acct.get("gameUid"), "ok": False, "rows": [], "marches": []}
    try:
        try:
            cl.receive_pushes(wait=3.0)
        except Exception:
            pass
        t1 = time.time()
        r = cl.call("world.user.march", {}, retries=2, timeout=args.timeout)
        out["call_seconds"] = round(time.time() - t1, 2)
        p = r.get("__params__") or {}
        print("world.user.march 成功 (%.2fs), params 字段: %s"
              % (out["call_seconds"], sorted(p.keys())))
        print()

        raw_army = p.get("army") or []
        print("-" * 78)
        print("① 服务端原始 army 数组 (共 %d 项)" % len(raw_army))
        print("-" * 78)
        for a in raw_army:
            if not isinstance(a, dict):
                print("   非 dict 项: %r" % (a,))
                continue
            out["rows"].append({k: a.get(k) for k in a.keys()})
            print("   id=%-10s name=%-16s free=%-7s march=%-7s power=%-12s speed=%s load=%s"
                  % (a.get("id"), a.get("name"), a.get("free"), a.get("march"),
                     a.get("power"), a.get("speed"), a.get("load")))
            extra = {k: v for k, v in a.items()
                     if k not in ("id", "name", "free", "march", "power",
                                  "speed", "load")}
            if extra:
                print("        其它字段: %s" % json.dumps(extra, ensure_ascii=False))
        print()

        # 用项目自己的解析函数再算一遍
        rm = cok_hunt.read_march(cl)
        usable = cok_hunt.usable_army(rm["army"])
        print("-" * 78)
        print("② read_march() 解析结果")
        print("-" * 78)
        print("   all(全部兵种) = %d 项; army(free>0) = %d 项; usable_army = %d 项"
              % (len(rm["all"]), len(rm["army"]), len(usable)))
        for a in rm["all"]:
            print("      id=%-10s free=%-7s march=%-7s power=%s"
                  % (a["id"], a["free"], a["march"], a.get("power")))
        print()

        print("-" * 78)
        print("③ 在外部队明细 (m 数组, 共 %d 支)" % len(rm["marches"]))
        print("-" * 78)
        if not rm["marches"]:
            print("   (无在外部队)")
        for u, e in rm["marches"].items():
            total, dead = _fmt_troops(e)
            out["marches"].append({"uuid": u, "total": total, "dead": dead,
                                   "st": e.get("st"), "et": e.get("et")})
            print("   uuid=%s  st=%s et=%s  在外=%s 阵亡=%s"
                  % (u, e.get("st"), e.get("et"), total, dead))
        print()

        print("-" * 78)
        print("④ plan_squads(per=%s, squads=%s, mix=%s) —— 打怪编成结果"
              % (args.per, args.squads, args.mix))
        print("-" * 78)
        plan = cok_hunt.plan_squads(rm["army"], args.per, args.squads, args.mix)
        print("   squads=%s num=%s total=%s short=%s"
              % (plan.get("squads"), plan.get("num"), plan.get("total"),
                 plan.get("short")))
        print("   note: %s" % plan.get("note"))
        for i, s in enumerate(plan.get("slots") or []):
            print("   队%d: %s" % (i + 1, json.dumps(s, ensure_ascii=False)))
        print()

        if usable:
            verdict = "有空闲兵, 可以出征"
        elif rm["marches"]:
            verdict = ("**真实游戏状态**: 没有 free>0 的兵种, 但有 %d 支部队在外行军"
                       " ⇒ 兵全派出去了, 等它们回来就有兵(不是代码 bug)"
                       % len(rm["marches"]))
        else:
            verdict = ("**真实游戏状态**: 兵种列表里 free 全是 0 且无在外部队"
                       " ⇒ 兵在治疗中/刚阵亡待复活(不是代码 bug)")
        print("=" * 78)
        print("判定: %s" % verdict)
        print("=" * 78)
        out["ok"] = True
        out["usable_count"] = len(usable)
        out["army_count"] = len(rm["army"])
        out["all_count"] = len(rm["all"])
        out["march_count"] = len(rm["marches"])
        out["plan"] = {"squads": plan.get("squads"), "num": plan.get("num"),
                       "total": plan.get("total"), "short": plan.get("short"),
                       "note": plan.get("note")}
        out["verdict"] = verdict
    except Exception as e:  # noqa: BLE001
        print("读库存失败: %s: %s" % (type(e).__name__, e))
        out["error"] = "%s: %s" % (type(e).__name__, e)
    finally:
        try:
            cl.close()
        except Exception:
            pass

    if args.json:
        with open(args.json, "w") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print("\n已写 %s" % args.json)
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
