#!/usr/bin/env python3
"""端到端验证**产品函数** `cok_alliance.auto_donate()`(2026-11-30)。

不走网页 API, 直接用真账号连游戏服跑一轮 `auto_donate`, 打印:
  * 可捐目标数 / 实际捐成的次数 / 每个科技的结果与被拒原因
  * 捐献前后的进度对比(证明真的加上了)

⚠ 真副作用: 会真的捐出去(低档, 一次 3000 资源换 200 贡献 + 进度)。
用法:
    python3 probe_auto_donate.py --uid 136063574002223 --tier low --max 6
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(_ROOT, "core"))
sys.path.insert(0, os.path.join(_ROOT, "tools"))
from cok_client import AccountBusy, CokClient, account_lock, load_account  # noqa: E402
import cok_alliance  # noqa: E402

ACCOUNTS_DIR = os.path.join(_ROOT, "data", "accounts")


def pick_account(uid=None):
    if uid:
        return os.path.join(ACCOUNTS_DIR, "%s.json" % uid)
    with open(os.path.join(ACCOUNTS_DIR, ".active")) as f:
        return os.path.join(ACCOUNTS_DIR, "%s.json" % f.read().strip())


def connect(account_path, attempts=3):
    last = None
    for i in range(attempts):
        acc = load_account(account_path)
        c = CokClient(account=acc, timeout=10)
        try:
            c.connect()
            c.bin_handshake()
            c.login()
            try:
                c.receive_pushes(wait=5.0)
            except Exception:  # noqa: BLE001
                pass
            c.call("cmd.finishinit", retries=1, timeout=min(12.0, c.timeout))
            try:
                c.call("cmd.ping")
            except Exception:  # noqa: BLE001
                pass
            return c, acc
        except Exception as e:  # noqa: BLE001
            last = e
            print("[!] 第 %d 次建连失败: %s" % (i + 1, str(e)[:120]))
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(6)
    raise SystemExit("建连连续失败: %s" % last)


def progress_map(c):
    sci = cok_alliance.read_science(c)
    out = {}
    for s in (sci.get("list") or []):
        out[str(s.get("scienceId"))] = {
            "currentPro": s.get("currentPro"), "needPro": s.get("needPro"),
            "percent": s.get("percent"), "full": s.get("full")}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--uid", default="")
    ap.add_argument("--tier", default="low", help="low/mid/high")
    ap.add_argument("--max", type=int, default=6, help="单轮最多碰几个科技")
    args = ap.parse_args()

    account_path = pick_account(args.uid or None)
    uid = str(load_account(account_path).get("gameUid") or "")
    try:
        lock = account_lock(timeout=30, purpose="probe auto donate", key=uid)
    except AccountBusy as e:
        print("!! 账号正被占用: %s" % e)
        return
    with lock:
        c, _acc = connect(account_path)
        try:
            before = progress_map(c)
            r = cok_alliance.auto_donate(c, tier_mode=args.tier,
                                         max_iter=args.max)
            after = progress_map(c)
            print("\n===== auto_donate 结果 =====")
            print("目标数      : %s" % r.get("targets"))
            print("本轮次数    : %s" % r.get("iterations"))
            print("捐成(accepted): %s" % r.get("accepted"))
            print("被拒(rejected): %s" % r.get("rejected"))
            print("冷却(cooldown): %s" % r.get("cooldown"))
            print("结束原因    : %s" % r.get("stop"))
            print("\n-- 逐科技结果 --")
            for x in (r.get("results") or []):
                print("  %-9s %-4s %-6s %s" % (
                    x.get("scienceId"), x.get("tier") or "",
                    "成功" if x.get("ok") else "被拒",
                    x.get("reason") or x.get("errorCode") or ""))
            print("\n-- 跳过的科技 --")
            for x in (r.get("skipped") or []):
                print("  %-9s %s" % (x.get("scienceId"), x.get("reason")))
            print("\n-- 进度变化 --")
            for x in (r.get("acted") or []):
                sid = str(x.get("scienceId"))
                b = before.get(sid) or {}
                a = after.get(sid) or {}
                print("  %-9s %s -> %s / %s   (Δ=%s)" % (
                    sid, b.get("currentPro"), a.get("currentPro"),
                    a.get("needPro"),
                    (a.get("currentPro") or 0) - (b.get("currentPro") or 0)))
            print("\n原始 JSON: %s" % json.dumps(
                {k: r.get(k) for k in ("targets", "iterations", "accepted",
                                       "rejected", "cooldown", "stop")},
                ensure_ascii=False))
        finally:
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":
    main()
