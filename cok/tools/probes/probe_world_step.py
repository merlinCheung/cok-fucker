#!/usr/bin/env python3
"""探针 v5: 判决实验 —— 在**全新连接**上比较不同步长的真实覆盖率。

⚠️ 关键前提(2026-11-26 新发现, 推翻之前的结论):
   `world.get` 在**同一条连接上是增量的** —— 服务端记住这条连接已经下发过哪些格子,
   重复请求同一区域**只返回新增/变化的格子**。
   ⇒ 每种步长必须用**全新连接**测, 否则后面的步长会被前面的增量状态污染,
      看起来像"漏", 其实是"早就发过了"。
   ⇒ 同理, 同一条连接上**重扫同一区域 = 白扫**(第二次 0 地块)。

本探针:
  A. 验证增量语义: 同连接重复请求同一中心 / 换连接再请求
  B. 每个步长用**全新连接**扫同一条带子, 比 uid 集合 + 请求数
  C. 算全图请求数与预估耗时

用法: python3 probe_world_step.py --accounts 44056610002223,1125641597002221
"""
import argparse
import os
import sys
import time
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "core"))

import cok_client  # noqa: E402
import cok_map  # noqa: E402
import cok_accounts as accounts  # noqa: E402


def connect(account):
    c = cok_client.CokClient(timeout=15.0, account=account).connect()
    c.bin_handshake()
    c.login()
    for _ in range(2):
        try:
            c.call("cmd.ping")
        except Exception:
            pass
    return c


def grab(c, cx, cy, sid, out):
    r = cok_map.fetch_area(c, cx, cy, server_id=sid)
    for t in (r.get("tiles") or []):
        uid = t.get("uid")
        if not uid:
            continue
        pt = cok_map.index_to_point(t.get("i"))
        if pt:
            out[str(uid)].add(pt)
    return len(r.get("tiles") or [])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--accounts", default="44056610002223,1125641597002221")
    ap.add_argument("--cx", type=int, default=600)
    ap.add_argument("--cy", type=int, default=600)
    ap.add_argument("--strip", type=int, default=72)
    ap.add_argument("--steps", default="12,20,24,25,26")
    args = ap.parse_args()

    keys = [k.strip() for k in args.accounts.split(",") if k.strip()]
    accs = {k: accounts.get_account(k) for k in keys}
    accs = {k: v for k, v in accs.items() if v}
    if not accs:
        print("[!] 没有可用账号")
        return 2

    # ---------- A. 验证增量语义 ----------
    print("=" * 76)
    print("A. 验证增量语义")
    print("=" * 76)
    k = keys[0]
    acc = accs[k]
    sid = int(acc.get("serverId") or 2223)
    c = connect(acc)
    try:
        n1 = grab(c, args.cx, args.cy, sid, defaultdict(set))
        n2 = grab(c, args.cx, args.cy, sid, defaultdict(set))
        n3 = grab(c, args.cx + 1, args.cy, sid, defaultdict(set))
        print("  同连接 请求同一中心 第1次: %d 地块" % n1)
        print("  同连接 请求同一中心 第2次: %d 地块   ← 增量语义: 只回新增" % n2)
        print("  同连接 挪 1 格再请求    : %d 地块" % n3)
    finally:
        c.close()
    c = connect(acc)
    try:
        n4 = grab(c, args.cx, args.cy, sid, defaultdict(set))
        print("  **换新连接** 请求同一中心 : %d 地块   ← 服务端重置状态, 全量下发" % n4)
    finally:
        c.close()

    # ---------- B. 每个步长用全新连接 ----------
    print("\n" + "=" * 76)
    print("B. 各步长(全新连接)扫同一条 %d 格宽带子" % args.strip)
    print("=" * 76)
    results = {}
    ki = 0
    for st in [int(x) for x in args.steps.split(",")]:
        key = keys[ki % len(keys)]
        ki += 1
        acc = accs[key]
        sid = int(acc.get("serverId") or 2223)
        c = connect(acc)
        got = defaultdict(set)
        t0 = time.time()
        n = 0
        try:
            for x in range(args.cx, args.cx + args.strip + 1, st):
                grab(c, x, args.cy, sid, got)
                n += 1
        finally:
            c.close()
        dt = time.time() - t0
        results[st] = set(got)
        print("  step=%-3d 账号 %-16s 请求 %3d  uid %3d  耗时 %5.1fs (%.0f ms/req)"
              % (st, key, n, len(got), dt, 1000 * dt / max(1, n)))

    ref = max(results.values(), key=len) if results else set()
    print("\n  以最多的 step=%d (%d uid) 为基准:" % (
        max(results, key=lambda s: len(results[s])), len(ref)))
    for st in sorted(results):
        got = results[st]
        miss = ref - got
        print("    step=%-3d 缺 %2d 个  多 %2d 个   %s"
              % (st, len(miss), len(got - ref), sorted(miss)[:5]))

    # ---------- C. 推算全图 ----------
    print("\n" + "=" * 76)
    print("C. 推算全图 (1201×1201)")
    print("=" * 76)
    for st in sorted(results):
        cols = (1200 // st) + 1
        req = cols * cols
        for lat, tag in ((0.204, "204ms"), (0.56, "560ms")):
            print("  step=%-3d 请求 %5d  ≈ %5.1f 分钟 @%s"
                  % (st, req, req * lat / 60, tag))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
