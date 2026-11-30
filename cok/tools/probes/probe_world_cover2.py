#!/usr/bin/env python3
"""探针 v2: 决定性实验 —— 覆盖窗口边界 / 长连接降速 / 步长对比。

三个实验:
  A. 原始地块字段 + 窗口包围盒(找有没有"洞" -> 窗口是不是连续矩形)
  B. 连续 60 次请求的延迟走势(服务端会不会越跑越慢)
  C. 细步长 vs 粗步长 覆盖同一片区域, 比对**玩家集合**是否一致
     —— 这是"能不能把 STEP 从 12 提到 24"的判决实验

只读命令, 零消耗。
"""
import argparse
import os
import sys
import time
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "core"))

import cok_client  # noqa: E402
import cok_map  # noqa: E402
import cok_accounts as accounts  # noqa: E402

SILENT = os.environ.get("COK_PROBE_QUIET") == "1"


def connect(account):
    c = cok_client.CokClient(timeout=20.0, account=account).connect()
    c.bin_handshake()
    c.login()
    for _ in range(2):
        try:
            c.call("cmd.ping")
        except Exception:
            pass
    return c


def fetch(c, cx, cy, sid):
    return cok_map.fetch_area(c, cx, cy, server_id=sid)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--account-key", default="136063574002223")
    ap.add_argument("--cx", type=int, default=630)
    ap.add_argument("--cy", type=int, default=600)
    ap.add_argument("--strip", type=int, default=60, help="C 实验条带宽度")
    args = ap.parse_args()

    acc = accounts.get_account(args.account_key)
    if not acc:
        print("[!] 账号库里没有 %s" % args.account_key)
        return 2
    sid = int(acc.get("serverId") or 2223)
    c = connect(acc)
    try:
        # ---------- A. 原始字段 + 窗口包围盒 ----------
        print("=" * 70)
        print("A. 原始地块结构 + 覆盖窗口包围盒")
        print("=" * 70)
        r = fetch(c, args.cx, args.cy, sid)
        tiles = r.get("tiles") or []
        print("  地块数: %d" % len(tiles))
        keys = Counter()
        for t in tiles:
            for k in t.keys():
                keys[k] += 1
        print("  字段出现次数: %s" % dict(keys))
        for t in tiles[:3]:
            print("    样本: %s" % json.dumps(t, ensure_ascii=False)[:220])
        pts = [cok_map.index_to_point(t.get("i")) for t in tiles]
        pts = [p for p in pts if p]
        if pts:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            print("  包围盒: x %d~%d (相对 %d~%d, 宽 %d)  y %d~%d (相对 %d~%d, 宽 %d)" % (
                min(xs), max(xs), min(xs) - args.cx, max(xs) - args.cx, max(xs) - min(xs) + 1,
                min(ys), max(ys), min(ys) - args.cy, max(ys) - args.cy, max(ys) - min(ys) + 1))
            # 洞分析: 窗口内有多少格是空的
            area = (max(xs) - min(xs) + 1) * (max(ys) - min(ys) + 1)
            print("  包围盒面积 %d, 实际地块 %d (密度 %.1f%%)" % (area, len(pts), 100.0 * len(pts) / area))

        # ---------- B. 连续请求延迟走势 ----------
        print("\n" + "=" * 70)
        print("B. 连续 60 次请求的延迟走势(同一连接, 不 sleep)")
        print("=" * 70)
        lat = []
        for i in range(60):
            t0 = time.time()
            fetch(c, args.cx + (i % 20), args.cy, sid)
            lat.append((time.time() - t0) * 1000)
        for k in range(0, 60, 10):
            seg = lat[k:k + 10]
            print("  第 %2d~%2d 次: 均值 %6.0fms  中位 %6.0fms  max %6.0fms" % (
                k + 1, k + 10, sum(seg) / len(seg), sorted(seg)[len(seg) // 2], max(seg)))
        print("  全程: 均值 %.0fms  中位 %.0fms  max %.0fms" % (
            sum(lat) / len(lat), sorted(lat)[len(lat) // 2], max(lat)))
        # 模拟全图: 按中位算总时长
        med = sorted(lat)[len(lat) // 2]
        print("  → 中位 %.0fms × 10201 请求 = %.1f 分钟" % (med, med * 10201 / 1000 / 60))

        # ---------- C. 步长对比 ----------
        print("\n" + "=" * 70)
        print("C. 步长对比: 同一片区域, 细扫 vs 粗扫, 比玩家集合")
        print("=" * 70)
        y = args.cy
        x0 = args.cx
        w = args.strip

        def run(fine_step):
            found = {}
            reqs = 0
            t0 = time.time()
            for x in range(x0, x0 + w + 1, fine_step):
                r = fetch(c, x, y, sid)
                reqs += 1
                for t in (r.get("tiles") or []):
                    uid = t.get("uid")
                    if not uid:
                        continue
                    pt = cok_map.index_to_point(t.get("i"))
                    if not pt:
                        continue
                    found.setdefault(str(uid), set()).add(pt)
            return found, reqs, time.time() - t0

        fine, rf, tf = run(2)
        print("  细扫 step=2 : %d 请求, %.1fs, %d 个 uid" % (rf, tf, len(fine)))
        for step in (12, 20, 24, 25, 26):
            got, rq, tt = run(step)
            miss = set(fine) - set(got)
            extra = set(got) - set(fine)
            # 位置差异: 同一个 uid 位置不同也算差异
            posdiff = sum(1 for u in set(fine) & set(got) if fine[u] != got[u])
            print("  step=%-2d      : %d 请求, %.1fs, %d 个 uid | 漏 %d, 多 %d, 位置不一致 %d"
                  % (step, rq, tt, len(got), len(miss), len(extra), posdiff))
            if miss:
                sample = list(miss)[:3]
                print("       漏掉的 uid: %s" % sample)
    finally:
        try:
            c.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    import json  # noqa: E402  (A 段用)
    raise SystemExit(main())
