#!/usr/bin/env python3
"""联盟捐献目标取证: 搞清楚"到底哪些科技能捐"。

背景(2026-10-31 的旧结论): "捐献只能给正在研究的那一个科技"。
      用户 2026-11-26 反馈: 实际可捐献的科技有很多, 捐多次会触发 4H 冷却。
      ⇒ 需要拿真服重新验一遍这个结论。

本脚本(默认只读):
  1) science.data.init -> 科技树全量(标出在研 / 满进度)
  2) 逐个科技 al.science.fresh {scienceId} -> 捐献面板有没有开放的档位 + 消耗
  3) 逐个科技 al.science.donate.cd {scienceId} -> 服务端"当前允许捐献"的门控
  4) --donate 时: 真发 al.science.donate, 先试在研科技(基线), 再试非在研科技
     ⚠ 真副作用(消耗资源), 只在确实要验证时加 --donate

用法:
  python3 probe_donate_targets.py                    # 只读
  python3 probe_donate_targets.py --uid 136063574002223
  python3 probe_donate_targets.py --donate --max 5    # 带真捐(最多 5 个非在研目标)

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
TIERS = (("low", "低"), ("mid", "中"), ("high", "高"))


def pick_account(uid=None):
    if uid:
        return os.path.join(ACCOUNTS_DIR, "%s.json" % uid)
    active = os.path.join(ACCOUNTS_DIR, ".active")
    if os.path.exists(active):
        with open(active) as f:
            name = f.read().strip()
        if name:
            p = os.path.join(ACCOUNTS_DIR, "%s.json" % name)
            if os.path.exists(p):
                return p
    raise SystemExit("找不到账号(用 --uid 指定)")


def connect(account_path, attempts=3):
    """建连 + 登录 + 收 init 推送。

    ⚠ 服务端偶尔会在登录后立刻把连接掀掉(同账号重连/推送时序), 所以这里
    带重试 —— 单次失败不代表账号有问题。
    """
    last = None
    for i in range(attempts):
        acc = load_account(account_path)
        c = CokClient(account=acc, timeout=10)
        try:
            c.connect()
            c.bin_handshake()
            c.login()
            # ⚠ 必须照 daemon 的顺序来: 登录后先收 init 推送, 再发 cmd.finishinit。
            #    少了这一步, 服务端的 init 帧会被后面的第一条业务命令"串帧"认领
            #    (日志: "[!] xxx 用退路认了 p.c=init 的帧"), 表现为连接被服务端关闭。
            try:
                c.receive_pushes(wait=5.0)
            except Exception as e:  # noqa: BLE001
                print("[!] receive_pushes: %s" % str(e)[:100])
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


def tier_state(p, key):
    """返回 (是否开放, 原始 Available 值)。"""
    av = p.get(key + "Available")
    if av is None:
        return None, None          # 服务端没这个字段 -> 低档默认开放
    return av in (1, True, "1"), av


def open_tiers(p):
    out = []
    for key, name in TIERS:
        is_open, raw = tier_state(p, key)
        if is_open is None:
            out.append(name)        # 没字段 => 开放
        elif is_open:
            out.append(name)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--uid", default="")
    ap.add_argument("--donate", action="store_true", help="真发捐献命令(有副作用)")
    ap.add_argument("--max", type=int, default=5, help="--donate 时最多试几个非在研目标")
    ap.add_argument("--skip-scan", action="store_true",
                    help="跳过逐科技面板扫描(直接进真捐阶段; 一条连接发太多命令会被掀)")
    ap.add_argument("--out", default="", help="把结果写到这个 json")
    args = ap.parse_args()

    account_path = pick_account(args.uid)
    acc0 = load_account(account_path)
    uid = str(acc0.get("gameUid") or "")
    # ⚠ 同账号只允许一条活连接 —— 必须抢账号锁, 否则会把正在跑的网页控制台踢下线
    try:
        lock = account_lock(timeout=30, purpose="probe donate targets", key=uid)
    except AccountBusy as e:
        print("!! 账号正被占用: %s" % e)
        return
    with lock:
        run(args, account_path)


def run(args, account_path):
    c, acc = connect(account_path)
    out = {"uid": acc.get("gameUid"), "at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "steps": [], "donateTries": []}
    try:
        # ---- 1) 科技树 ----
        sci = read_science(c)
        if not sci.get("ok"):
            print("!! science.data.init 失败: %s %s" % (sci.get("errorCode"), sci.get("error")))
            return
        lst = sci.get("list") or []
        researching = sci.get("researching") or ""
        print("== 科技树 %d 项, 在研=%s ==" % (len(lst), researching))
        print("%-9s %-4s %-5s %10s %-10s %-6s %s" % (
            "scienceId", "lv", "star", "currentPro", "needPro", "满", "标记"))
        for s in lst:
            flags = []
            if s.get("researching"):
                flags.append("在研")
            if s.get("full"):
                flags.append("满")
            if s.get("percent"):
                flags.append("%d%%" % s.get("percent"))
            print("%-9s %-4s %-5s %10s %-10s %-6s %s" % (
                s.get("scienceId"), s.get("level"), s.get("star"),
                s.get("currentPro"), s.get("needPro"),
                "是" if s.get("full") else "", " ".join(flags)))
        out["science"] = sci

        # ---- 2)+3) 逐个科技: 面板开放档位 + CD 门控 ----
        rows = []
        if not args.skip_scan:
            print("\n== 逐科技: 面板开放档位 / 消耗 / CD 门控 ==")
            print("%-9s %-5s %-14s %-14s %-9s" % (
                "scienceId", "在研", "开放档位", "低档消耗", "cd"))
            for s in lst:
                sid = s.get("scienceId")
                ok, p, code, msg = _call(c, "al.science.fresh", {"scienceId": _int(sid)})
                tiers = []
                cost = ""
                if ok:
                    tiers = open_tiers(p)
                    cost = "%s x%s" % (p.get("lowRes"), p.get("lowNum"))
                else:
                    tiers = ["面板错误:%s" % (code or "")]
                cok, cp, ccode, cmsg = _call(c, "al.science.donate.cd",
                                              {"scienceId": _int(sid)})
                print("%-9s %-5s %-14s %-14s %-9s" % (
                    sid, "是" if s.get("researching") else "",
                    ",".join(tiers) or "-", cost,
                    "OK" if cok else (ccode or "?")))
                rows.append({
                    "scienceId": sid, "researching": bool(s.get("researching")),
                    "full": bool(s.get("full")), "currentPro": s.get("currentPro"),
                    "needPro": s.get("needPro"), "percent": s.get("percent"),
                    "tiers": tiers, "cost": cost, "cdOk": cok, "cdCode": ccode,
                })
            out["targets"] = rows
        else:
            # 跳过扫描: 候选直接从科技树来(未满 = 还没攒够, 理论可捐)
            for s in lst:
                rows.append({
                    "scienceId": s.get("scienceId"),
                    "researching": bool(s.get("researching")),
                    "full": bool(s.get("full")),
                    "currentPro": s.get("currentPro"),
                    "needPro": s.get("needPro"), "percent": s.get("percent"),
                    "tiers": ["低"], "cost": "", "cdOk": None, "cdCode": None,
                })

        # ---- 4) 真捐(可选) ----
        if args.donate:
            print("\n== 真捐: 基线(在研) + 非在研科技 ==")

            def try_donate(sid, option=1, label=""):  # option 1-based: 1=低档
                ok, p, code, msg = _call(c, "al.science.donate",
                                         {"scienceId": TypedInt(_int(sid), SFS_INT),
                                         "option": TypedInt(option, SFS_INT)})
                raw = {k: v for k, v in (p or {}).items() if not str(k).startswith("_cok_")}
                print("  捐 %-9s %-6s option=%s -> %s %-9s %s" % (
                    sid, label, option, "✅接受" if ok else "拒绝", code or "",
                    json.dumps(raw, ensure_ascii=False)[:140]))
                rec = {"scienceId": sid, "option": option, "ok": ok,
                       "errorCode": code, "params": raw, "label": label}
                out["donateTries"].append(rec)
                return rec

            # 基线: 在研科技
            if researching:
                try_donate(researching, 0, "在研")
            # 非在研科技: 优先挑"中档也开放"的(说明服务端明确放行), 再挑只有低档的
            cand = [r for r in rows
                    if not r["researching"] and not r["full"]
                    and any(t in ("中", "高") for t in r["tiers"])]
            cand += [r for r in rows
                     if not r["researching"] and not r["full"]
                     and r["tiers"] == ["低"]]
            n = 0
            for r in cand:
                if n >= args.max:
                    break
                rec = try_donate(r["scienceId"], 0, "非在研")
                n += 1
                if str(rec.get("errorCode")) == "E100160":
                    print("  (冷却中, 停止后续尝试)")
                    break
    finally:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass

    if args.out:
        with open(args.out, "w") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print("\n写出: %s" % args.out)


if __name__ == "__main__":
    main()
