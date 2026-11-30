#!/usr/bin/env python3
"""探针 v6: 连接劣化曲线 + 重连策略 —— 决定扫描器该怎么跑。

已证事实(2026-11-26):
  * 全新连接 world.get 中位 **204ms**, 60 次请求纹丝不动
  * 同一账号跑久了: 请求变成 **1513~2596ms**, 响应**地块数变 0**
    ⇒ 连接进入"半死"状态, 不是服务端全局限速
  * 账号 136063574002223(主号)现在就是这状态: 1513ms + 0 地块
  * 账号 1125641597002221 现在登录直接 E002 拒绝

本探针:
  A. 所有账号体检: 能不能登录 / 延迟 / 有没有数据
  B. 单连接劣化曲线: 连打 N 次, 每 10 次报延迟 + 地块数 + 累计 uid
  C. 「劣化即重连」策略的可持续吞吐(对比单连接硬撑)

用法: python3 probe_world_degrade.py --n 150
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


def connect(acc):
    c = cok_client.CokClient(timeout=15.0, account=acc).connect()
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
    n = 0
    for t in (r.get("tiles") or []):
        n += 1
        uid = t.get("uid")
        if not uid:
            continue
        pt = cok_map.index_to_point(t.get("i"))
        if pt:
            out[str(uid)].add(pt)
    return n, r.get("ok"), str(r.get("error") or "")[:60]


def health(keys):
    print("=" * 76)
    print("A. 账号体检")
    print("=" * 76)
    good = []
    for k in keys:
        acc = accounts.get_account(k)
        if not acc:
            print("  %-18s ✗ 账号库里没有" % k)
            continue
        sid = int(acc.get("serverId") or 2223)
        try:
            c = connect(acc)
        except Exception as e:
            print("  %-18s ✗ 登录失败: %s" % (k, str(e)[:70]))
            continue
        out = defaultdict(set)
        lat, tiles = [], 0
        try:
            for i in range(6):
                t0 = time.time()
                n, ok, err = grab(c, 600 + i, 600, sid, out)
                lat.append((time.time() - t0) * 1000)
                tiles += n
                if not ok:
                    print("  %-18s ⚠ 第%d次失败: %s" % (k, i + 1, err))
        finally:
            try:
                c.close()
            except Exception:
                pass
        s = sorted(lat)
        med = s[len(s) // 2] if s else 0
        print("  %-18s 登录OK  中位 %6.0fms  max %6.0fms  地块 %5d  uid %3d  区服 %s"
              % (k, med, s[-1] if s else 0, tiles, len(out), sid))
        if tiles > 0 and med < 800:
            good.append(k)
    print("  → 可用账号: %s" % (good or "无"))
    return good


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--accounts",
                    default="44056610002223,136063574002223,1125641597002221,"
                            "99900002,99900001,205603687002224")
    ap.add_argument("--n", type=int, default=150)
    args = ap.parse_args()
    keys = [k.strip() for k in args.accounts.split(",") if k.strip()]

    good = health(keys)
    if not good:
        print("[!] 没有可用账号")
        return 1

    key = good[0]
    acc = accounts.get_account(key)
    sid = int(acc.get("serverId") or 2223)

    # ---------- B. 单连接劣化曲线 ----------
    print("\n" + "=" * 76)
    print("B. 单连接劣化曲线 (账号 %s, 连打 %d 次, 不重连)" % (key, args.n))
    print("=" * 76)
    c = connect(acc)
    out = defaultdict(set)
    lat = []
    tiles_all = 0
    try:
        for i in range(args.n):
            t0 = time.time()
            n, ok, err = grab(c, 600 + (i % 60), 600 + (i // 60) * 3, sid, out)
            dt = (time.time() - t0) * 1000
            lat.append(dt)
            tiles_all += n
            if (i + 1) % 10 == 0:
                s = sorted(lat[-10:])
                print("  第%4d次 | 最近10次 中位 %6.0fms  本次地块 %4d  累计uid %4d  %s"
                      % (i + 1, s[len(s) // 2], n, len(out),
                         ("OK" if ok else "失败:" + err)))
            if not ok and n == 0:
                print("  → 连接已死, 停止")
                break
    finally:
        try:
            c.close()
        except Exception:
            pass
    s = sorted(lat)
    print("  单连接: %d 次请求, 总耗时 %.1fs, 中位 %.0fms, 累计地块 %d, uid %d"
          % (len(lat), sum(lat) / 1000, s[len(s) // 2], tiles_all, len(out)))
    single_rate = len(lat) / (sum(lat) / 1000)

    # ---------- C. 劣化即重连 ----------
    print("\n" + "=" * 76)
    print("C. 「劣化即重连」策略 (同样的 %d 次请求)" % args.n)
    print("=" * 76)
    out2 = defaultdict(set)
    c = None
    lat2 = []
    tiles2 = 0
    reconnects = 0
    t_start = time.time()
    try:
        for i in range(args.n):
            if c is None:
                c = connect(acc)
            n, ok, err = grab(c, 600 + (i % 60), 600 + (i // 60) * 3, sid, out2)
            dt = time.time() - t_start
            lat2.append((dt - (lat2[-1] if lat2 else 0)) * 1000)
            tiles2 += n
            recent = sorted(lat2[-8:]) if len(lat2) >= 8 else sorted(lat2)
            med = recent[len(recent) // 2]
            if not ok or (len(lat2) >= 8 and med > 900):
                print("  → 第%d次触发重连 (中位 %.0fms, ok=%s)" % (i + 1, med, ok))
                try:
                    c.close()
                except Exception:
                    pass
                c = None
                reconnects += 1
                continue
    finally:
        try:
            if c:
                c.close()
        except Exception:
            pass
    total = time.time() - t_start
    print("  重连策略: %d 次请求, 总耗时 %.1fs, 重连 %d 次, 累计地块 %d, uid %d"
          % (len(lat2), total, reconnects, tiles2, len(out2)))
    print("  吞吐: 单连接 %.2f req/s  vs  重连策略 %.2f req/s"
          % (single_rate, len(lat2) / total))
    print("  → 全图 %d 请求: 单连接 %.1f 分钟, 重连策略 %.1f 分钟"
          % (10201, 10201 / single_rate / 60, 10201 / (len(lat2) / total) / 60))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
