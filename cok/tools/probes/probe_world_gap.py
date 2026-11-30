#!/usr/bin/env python3
"""探针 v4: 搞清楚 world.get 到底会漏什么 —— 决定「快 + 不漏」怎么设计。

已证事实(2026-11-26):
  * 覆盖窗口 ≈ 25×25 格(相对 -13~+12), 每次只返回窗口里**有内容的格子**
  * 好账号延迟中位 204ms, 60 次请求纹丝不动
  * ⚠️ 步长对比: 细扫 step=2 得 27 个 uid, step=12 只有 23 个 —— **step=12 漏 22%**

本探针要回答:
  A. 漏的机制是「几何缝隙」(窗口没盖住) 还是「服务端随机省略」(同一格多次请求
     也可能不返回)? —— 两者对应的解法完全不同
  B. 步长-覆盖率曲线(step 1/2/4/6/8/10/12)
  C. **交错扫描**: 相邻中心错开半个步长(step=12 交 step=12, 或 step=24 交 step=24),
     能否用 2 倍请求换回覆盖率 —— 这是「既快又不漏」最可能的关键

用法: python3 probe_world_gap.py --account-key 44056610002223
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
    c = cok_client.CokClient(timeout=25.0, account=account).connect()
    c.bin_handshake()
    c.login()
    for _ in range(2):
        try:
            c.call("cmd.ping")
        except Exception:
            pass
    return c


def grab(c, cx, cy, sid, out):
    """请求一次, 把带 uid 的地块写进 out[uid] = set((x,y))。"""
    r = cok_map.fetch_area(c, cx, cy, server_id=sid)
    for t in (r.get("tiles") or []):
        uid = t.get("uid")
        if not uid:
            continue
        pt = cok_map.index_to_point(t.get("i"))
        if not pt:
            continue
        out[str(uid)].add(pt)
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--account-key", default="44056610002223")
    ap.add_argument("--cx", type=int, default=600)
    ap.add_argument("--cy", type=int, default=600)
    ap.add_argument("--strip", type=int, default=48)
    args = ap.parse_args()

    acc = accounts.get_account(args.account_key)
    if not acc:
        print("[!] 账号不存在")
        return 2
    sid = int(acc.get("serverId") or 2223)
    c = connect(acc)
    try:
        # ---------- A/B. 参考真值: step=1 ----------
        print("=" * 74)
        print("A. 参考真值 (step=1 逐格扫, %d 请求)" % (args.strip + 1))
        print("=" * 74)
        ref = defaultdict(set)
        t0 = time.time()
        for x in range(args.cx, args.cx + args.strip + 1):
            grab(c, x, args.cy, sid, ref)
        print("  耗时 %.1fs, 真值 uid 数: %d" % (time.time() - t0, len(ref)))

        # ---------- A2. 遗漏机制 ----------
        print("\n" + "=" * 74)
        print("A2. 遗漏机制: 对每个 uid, 它在哪些中心出现过(相对真值位置)")
        print("=" * 74)
        # 每个 uid 的真值位置 = 它在参考扫里出现次数最多的坐标
        from collections import Counter
        truth = {}
        for u, pts in ref.items():
            cnt = Counter(pts)
            truth[u] = max(cnt.items(), key=lambda kv: (kv[1], -kv[0][0]))[0]
        # 统计每个 uid 的真值 x, 看细扫里它覆盖了多少个中心
        by_x = defaultdict(list)
        for u, (x, y) in truth.items():
            by_x[x].append(u)
        print("  真值位置 x 分布: %s" % ", ".join(
            "%d:%d人" % (k, len(v)) for k, v in sorted(by_x.items())))

        # 找 step=12 漏掉的那些 uid, 逐个中心探它到底在不在
        step12 = defaultdict(set)
        for x in range(args.cx, args.cx + args.strip + 1, 12):
            grab(c, x, args.cy, sid, step12)
        missed = set(ref) - set(step12)
        print("\n  step=12 漏掉 %d 个: %s" % (len(missed), list(missed)[:8]))
        for u in list(missed)[:4]:
            tx, ty = truth.get(u, (None, None))
            hits = []
            for dx in range(-14, 15):
                r = cok_map.fetch_area(c, tx + dx, ty, server_id=sid)
                found = any(str(t.get("uid")) == u
                            for t in (r.get("tiles") or [])
                            if t.get("uid"))
                if found:
                    hits.append(dx)
            print("    uid=%s 真值(%s,%s) → 在相对中心 %s 处出现过"
                  % (u, tx, ty, hits if hits else "**一次都没有**"))
            if hits:
                print("       连续性: %s" % ("连续" if len(hits) == max(hits) - min(hits) + 1
                                           else "★断续★(服务端随机省略)"))

        # ---------- B. 步长-覆盖率曲线 ----------
        print("\n" + "=" * 74)
        print("B. 步长-覆盖率曲线 (同一带子)")
        print("=" * 74)
        base = len(ref)
        for st in (1, 2, 4, 6, 8, 10, 12):
            got = defaultdict(set)
            n = 0
            for x in range(args.cx, args.cx + args.strip + 1, st):
                grab(c, x, args.cy, sid, got)
                n += 1
            miss = base - len(set(got) & set(ref))
            print("  step=%-3d 请求 %3d  uid %3d/%3d  覆盖 %5.1f%%  漏 %2d"
                  % (st, n, len(set(got) & set(ref)), base,
                     100.0 * len(set(got) & set(ref)) / max(1, base), miss))

        # ---------- C. 交错扫描 ----------
        print("\n" + "=" * 74)
        print("C. 交错扫描: 相邻中心错开半个步长")
        print("=" * 74)
        for st in (8, 12, 16, 20, 24):
            got = defaultdict(set)
            n = 0
            for x in range(args.cx, args.cx + args.strip + 1, st):
                grab(c, x, args.cy, sid, got)
                n += 1
                grab(c, x + st // 2, args.cy, sid, got)
                n += 1
            hit = len(set(got) & set(ref))
            print("  交错 step=%-3d 请求 %3d  uid %3d/%3d  覆盖 %5.1f%%"
                  % (st, n, hit, base, 100.0 * hit / max(1, base)))
    finally:
        try:
            c.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
