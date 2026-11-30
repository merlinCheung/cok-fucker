#!/usr/bin/env python3
"""实测 world.get 的**覆盖窗口**和**真实单请求耗时**。

目的(加速调研):
  1. 覆盖窗口到底多宽? —— 现在 STEP=12, 如果实际覆盖是 24 宽, 就能把步长
     提到 24, 请求数直接减半(每格从被扫 4 次变成 1 次)。
  2. 一个请求真实多久? —— 文档说 0.17s, 但最近一次全图扫描 10201 请求
     用了 8311s = 0.81s/请求, 慢了 4.8 倍。要知道瓶颈在**延迟**还是**请求数**。
  3. 同一个 uid 是不是真的会在响应里出现多个位置(脏数据)。

只读命令, 零消耗。用法:
  python3 probe_world_cover.py --account-key 136063574002223
  python3 probe_world_cover.py --account-key 136063574002223 --step 6
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "core"))

import cok_client  # noqa: E402
import cok_map  # noqa: E402
import cok_accounts as accounts  # noqa: E402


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


def rel_coords(points, cx, cy):
    """把点位 index 换算成相对中心的 (dx, dy)。"""
    out = []
    for p in points:
        pt = cok_map.index_to_point(p.get("i"))
        if not pt:
            continue
        out.append((pt[0] - cx, pt[1] - cy, p.get("uid"), p.get("o")))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--account-key", default="136063574002223")
    ap.add_argument("--cx", type=int, default=600)
    ap.add_argument("--cy", type=int, default=600)
    ap.add_argument("--step", type=int, default=6,
                    help="相邻探测中心的间距")
    ap.add_argument("--count", type=int, default=6,
                    help="沿 x 方向探几个中心")
    ap.add_argument("--repeat", type=int, default=1,
                    help="每个中心重复请求几次(量延迟抖动)")
    ap.add_argument("--json-out", default="")
    args = ap.parse_args()

    acc = accounts.get_account(args.account_key)
    if not acc:
        print("[!] 账号库里没有 %s" % args.account_key)
        return 2
    print("[*] 账号: %s (%s)" % (args.account_key, acc.get("label") or ""))

    c = connect(acc)
    try:
        # ---- 1. 覆盖窗口 ----
        print("\n=== 覆盖窗口(沿 x 方向, 间距 %d) ===" % args.step)
        header = "%-16s %6s %6s %6s %6s %8s" % (
            "center", "n", "dx_min", "dx_max", "dy_max", "耗时ms")
        print(header)
        all_rel = []
        lat = []
        for i in range(args.count):
            cx = args.cx + i * args.step
            cy = args.cy
            for _ in range(args.repeat):
                t0 = time.time()
                r = cok_map.fetch_area(c, cx, cy, server_id=int(acc.get("serverId") or 2223))
                dt = (time.time() - t0) * 1000
                lat.append(dt)
            pts = r.get("tiles") or []
            rel = rel_coords(pts, cx, cy)
            all_rel.extend(rel)
            if rel:
                dxs = [d[0] for d in rel]
                dys = [d[1] for d in rel]
                print("%-16s %6d %6d %6d %6d %8.0f" % (
                    "(%d,%d)" % (cx, cy), len(rel), min(dxs), max(dxs), max(dys), dt))
            else:
                print("%-16s %6d %6s %6s %6s %8.0f" % (
                    "(%d,%d)" % (cx, cy), 0, "-", "-", "-", dt))

        # ---- 2. 并发条带的并集覆盖 ----
        if all_rel:
            dxs = [d[0] for d in all_rel]
            dys = [d[1] for d in all_rel]
            print("\n=== 全部探测合计 ===")
            print("  相对 x 范围: %d ~ %d  (宽 %d)" % (min(dxs), max(dxs), max(dxs) - min(dxs) + 1))
            print("  相对 y 范围: %d ~ %d  (宽 %d)" % (min(dys), max(dys), max(dys) - min(dys) + 1))
            # 每个相对 x 列上出现过多少点 —— 看是不是"整列整列"的连续块
            from collections import Counter
            cx_cnt = Counter(d[0] for d in all_rel)
            cy_cnt = Counter(d[1] for d in all_rel)
            print("  相对 x 每列点数: %s" % ", ".join(
                "%d:%d" % (k, cx_cnt[k]) for k in sorted(cx_cnt)))
            print("  相对 y 每行点数: %s" % ", ".join(
                "%d:%d" % (k, cy_cnt[k]) for k in sorted(cy_cnt)))

        # ---- 3. 同一 uid 多位置? ----
        byuid = {}
        for dx, dy, uid, name in all_rel:
            byuid.setdefault(str(uid), []).append((dx, dy, name))
        multi = {u: v for u, v in byuid.items() if len(v) > 1}
        print("\n=== 脏数据检查 ===")
        print("  出现过的 uid: %d, 其中出现>1 次的: %d" % (len(byuid), len(multi)))
        for u, v in list(multi.items())[:5]:
            print("    uid=%s name=%s 位置=%s" % (u, v[0][2], v[:6]))

        # ---- 4. 延迟 ----
        if lat:
            lat_s = sorted(lat)
            print("\n=== 单请求耗时 ===")
            print("  n=%d  min=%.0fms  中位=%.0fms  max=%.0fms  均值=%.0fms" % (
                len(lat), lat_s[0], lat_s[len(lat_s) // 2], lat_s[-1],
                sum(lat) / len(lat)))
            print("  → 按中位算, 全图 %d 次请求需 %.1f 分钟" % (
                10201, lat_s[len(lat_s) // 2] * 10201 / 1000 / 60))

        if args.json_out:
            with open(args.json_out, "w", encoding="utf-8") as f:
                json.dump({"lat": lat, "n_rel": len(all_rel)}, f)
    finally:
        try:
            c.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
