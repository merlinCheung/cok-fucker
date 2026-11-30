#!/usr/bin/env python3
"""捐献参数取证: 面板原始字段 + option 编码扫描。

背景: `al.science.donate {scienceId, option}` 一律回 E000000(参数无效) ——
      连**正在研究**的科技也一样, 所以问题不在"目标科技选错", 在**参数形态**。
      已知:
        * native 反汇编: 参数就是 scienceId(INT) + option(INT)
        * option 0-based / 1-based 未定死(低/中/高 = 0/1/2 或 1/2/3)
      ⇒ 这里把 option 0..5 全扫一遍, 并用**进度增量**反推每次捐的是哪一档。

用法:
  python3 probe_donate_options.py                     # 扫在研科技
  python3 probe_donate_options.py --sid 250700         # 指定科技
  python3 probe_donate_options.py --scan 3            # 最多扫 3 次成功就停

> ⚠⚠ **2026-11-30 更新**: 本脚本原本用**裸 python int** 发 `option`, 而
> `cok_sfs.encode_value()` 会把 0~255 的 int 编成 **BYTE(0x02)** ——
> 服务端解析参数失败, 一律回 `E000000`。这正是"自动捐献一直捐不出去"的根因
> (不是账号被拒/冷却)。现在改成显式 `TypedInt(x, SFS_INT)`。
> `option` 的取值已定死为 **1-based**(低=1/中=2/高=3), 2026-11-30 真服真捐验证。
> 详见 `cok/docs/ALLIANCE.md`「捐献已正向验证」。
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
from cok_alliance import _call, _int, read_science  # noqa: E402
from cok_sfs import TypedInt, SFS_INT  # noqa: E402

ACCOUNTS_DIR = os.path.join(_ROOT, "data", "accounts")


def pick_account(uid=None):
    if uid:
        return os.path.join(ACCOUNTS_DIR, "%s.json" % uid)
    with open(os.path.join(ACCOUNTS_DIR, ".active")) as f:
        name = f.read().strip()
    return os.path.join(ACCOUNTS_DIR, "%s.json" % name)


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


def progress_of(c, sid):
    sci = read_science(c)
    for s in (sci.get("list") or []):
        if str(s.get("scienceId")) == str(sid):
            return _int(s.get("currentPro"))
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--uid", default="")
    ap.add_argument("--sid", default="", help="指定 scienceId(默认用在研那个)")
    ap.add_argument("--scan", type=int, default=6, help="option 扫描上限")
    args = ap.parse_args()

    account_path = pick_account(args.uid or None)
    uid = str(load_account(account_path).get("gameUid") or "")
    try:
        lock = account_lock(timeout=30, purpose="probe donate options", key=uid)
    except AccountBusy as e:
        print("!! 账号正被占用: %s" % e)
        return
    with lock:
        run(args, account_path)


def run(args, account_path):
    c, acc = connect(account_path)
    try:
        sci = read_science(c)
        if not sci.get("ok"):
            print("!! science.data.init 失败: %s" % sci.get("error"))
            return
        sid = args.sid or sci.get("researching") or ""
        if not sid:
            print("!! 没有在研科技, 用 --sid 指定")
            return
        print("== 目标 scienceId=%s (在研=%s) ==" % (sid, sci.get("researching")))

        ok, p, code, msg = _call(c, "al.science.fresh", {"scienceId": _int(sid)})
        print("\n== al.science.fresh 原始字段 ==")
        if not ok:
            print("   失败: %s %s" % (code, msg))
        for k in sorted(p.keys()):
            if str(k).startswith("_cok_"):
                continue
            print("   %-20s %s" % (k, p.get(k)))

        print("\n== option 扫描 ==")
        for opt in range(0, args.scan):
            before = progress_of(c, sid)
            ok, pp, code, msg = _call(c, "al.science.donate",
                                      {"scienceId": TypedInt(_int(sid), SFS_INT),
                                      "option": TypedInt(opt, SFS_INT)})
            raw = {k: v for k, v in (pp or {}).items() if not str(k).startswith("_cok_")}
            after = progress_of(c, sid)
            delta = None if (before is None or after is None) else (after - before)
            print("  option=%-2s -> %-6s %-9s 进度 %s -> %s (Δ%s) %s" % (
                opt, "接受" if ok else "拒绝", code or "", before, after, delta,
                json.dumps(raw, ensure_ascii=False)[:160]))
    finally:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    main()
