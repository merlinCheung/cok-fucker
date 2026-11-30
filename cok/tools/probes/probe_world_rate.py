#!/usr/bin/env python3
"""探针 v3: 判决实验 —— 服务端限速是**按账号**还是**按 IP**。

背景(2026-11-26 实测):
  * 连续 7 次 world.get: 中位 208ms
  * 紧接着连续 60 次: 中位 1514ms, 且 60 次内纹丝不动(1512~1520ms)
    ⇒ 服务端在**限速**, 不是本地网络慢。
  * 上一次全图扫描实测 0.81s/请求(8311s / 10201 次)。

要回答的问题:
  1. 新账号(从没扫过)是不是也慢?  —— 慢 = 按 IP 限速, 并行没用
                                     不慢 = 按账号限速, 多账号并行有效
  2. 慢连接**等一会儿**会不会恢复?  —— 决定要不要加"冷却"
  3. 慢的时候**间隔 sleep** 会不会变快?  —— 决定限速是"频率惩罚"还是"熔断"

用法:
  python3 probe_world_rate.py --accounts 136063574002223,99900001,44056610002223
"""
import argparse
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
    c = cok_client.CokClient(timeout=25.0, account=account).connect()
    c.bin_handshake()
    c.login()
    for _ in range(2):
        try:
            c.call("cmd.ping")
        except Exception:
            pass
    return c


def probe(acc_key, n=15, sleep_between=0.0, cx=600, cy=600):
    """返回 (延迟列表, 每次返回的地块数)。"""
    acc = accounts.get_account(acc_key)
    if not acc:
        return None, None, "账号不存在"
    sid = int(acc.get("serverId") or 2223)
    try:
        c = connect(acc)
    except Exception as e:
        return None, None, "连接失败: %s" % str(e)[:120]
    lat, tiles = [], []
    try:
        for i in range(n):
            if sleep_between:
                time.sleep(sleep_between)
            t0 = time.time()
            r = cok_map.fetch_area(c, cx + (i % 20), cy, sid)
            lat.append((time.time() - t0) * 1000)
            tiles.append(len(r.get("tiles") or []))
    except Exception as e:
        return lat, tiles, "中断: %s" % str(e)[:120]
    finally:
        try:
            c.close()
        except Exception:
            pass
    return lat, tiles, ""


def fmt(lat, tiles, note=""):
    if not lat:
        return "  (无数据) %s" % note
    s = sorted(lat)
    med = s[len(s) // 2]
    avg = sum(lat) / len(lat)
    tt = sum(tiles) if tiles else 0
    return ("  n=%-3d 中位 %6.0fms  均值 %6.0fms  min %6.0fms  max %6.0fms  "
            "地块共 %5d  %s"
            % (len(lat), med, avg, s[0], s[-1], tt, note))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--accounts", default="136063574002223,99900001,44056610002223")
    ap.add_argument("--n", type=int, default=15)
    ap.add_argument("--sleep", type=float, default=0.0)
    args = ap.parse_args()

    keys = [k.strip() for k in args.accounts.split(",") if k.strip()]
    print("=" * 72)
    print("判决实验: 限速按账号 还是 按 IP  (每账号 %d 次 world.get)" % args.n)
    print("=" * 72)
    for k in keys:
        lat, tiles, note = probe(k, n=args.n, sleep_between=args.sleep)
        print("%-18s %s" % (k, fmt(lat, tiles, note)))

    print("\n--- 同一账号, 每次之间 sleep %.2fs ---" % args.sleep)
    k = keys[0]
    lat, tiles, note = probe(k, n=args.n, sleep_between=args.sleep)
    print("%-18s %s" % (k, fmt(lat, tiles, note)))

    print("\n--- 间隔 1.5s 再试第二个账号(测熔断是否恢复) ---")
    time.sleep(1.5)
    if len(keys) > 1:
        lat, tiles, note = probe(keys[1], n=args.n)
        print("%-18s %s" % (keys[1], fmt(lat, tiles, note)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
