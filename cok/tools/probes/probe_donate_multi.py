#!/usr/bin/env python3
"""多账号捐献实测: 找一个**没在冷却**的账号, 验证"能不能捐给非在研科技"。

背景:
  * `al.science.donate {scienceId: INT, option: INT}` 形态已用 native 确认
    (libgame.so 0xdd6da0: scienceId=arg1, option=arg2, 都是 INT);
  * 客户端 lua `AllianceScienceDonateView:onSendDonate(_type)` 对**点到的那个科技**
    调 `ScienceController:startDonate(scienceId, _type)`, _type=1/2/3 对应低/中/高;
  * 但主号现在所有 option 都被拒(E000000), 且 `al.science.donate.cd` 也回 E100160
    ⇒ 高度怀疑是**玩家捐献冷却**(文案 115802「您捐献的过于热情…」)。

本脚本: 遍历账号, 逐个看联盟/冷却/科技树, 对**非在研**科技真捐一次(低档), 打印结果。

用法:
  python3 probe_donate_multi.py                 # 只看状态
  python3 probe_donate_multi.py --donate        # 真捐一次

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


def account_files():
    out = []
    for name in sorted(os.listdir(ACCOUNTS_DIR)):
        if not name.endswith(".json") or ".items" in name or ".bag" in name:
            continue
        out.append(os.path.join(ACCOUNTS_DIR, name))
    return out


def connect(account_path, attempts=2):
    last = None
    for i in range(attempts):
        acc = load_account(account_path)
        c = CokClient(account=acc, timeout=12)
        try:
            c.connect()
            c.bin_handshake()
            c.login()
            try:
                c.receive_pushes(wait=4.0)
            except Exception:  # noqa: BLE001
                pass
            try:
                c.call("cmd.finishinit", retries=1, timeout=10)
            except Exception:  # noqa: BLE001
                pass
            return c, acc
        except Exception as e:  # noqa: BLE001
            last = e
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(4)
    raise last if last else RuntimeError("connect failed")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--donate", action="store_true")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    out = []
    for path in account_files():
        name = os.path.basename(path)
        try:
            acc = load_account(path)
        except Exception as e:  # noqa: BLE001
            print("[%s] 账号文件读不了: %s" % (name, str(e)[:80]))
            continue
        uid = str(acc.get("gameUid") or "")
        if not acc.get("host"):
            print("[%s] 无 host, 跳过" % name)
            continue
        try:
            lock = account_lock(timeout=20, purpose="donate multi probe", key=uid)
        except AccountBusy as e:
            print("[%s] 被占用: %s" % (name, str(e)[:60]))
            continue
        with lock:
            rec = probe(name, path, args.donate)
            out.append(rec)
    if args.out:
        with open(args.out, "w") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print("\n写出: %s" % args.out)


def probe(name, path, do_donate):
    uid = os.path.basename(path)[:-5]
    try:
        c, acc = connect(path)
    except Exception as e:  # noqa: BLE001
        print("[%s] 建连失败: %s" % (uid, str(e)[:100]))
        return {"uid": uid, "ok": False, "error": str(e)[:120]}
    rec = {"uid": uid, "label": acc.get("label") or "", "ok": True}
    try:
        sci = read_science(c)
        if not sci.get("ok"):
            print("[%s] 科技树失败: %s" % (uid, sci.get("errorCode")))
            rec["scienceError"] = sci.get("errorCode")
            return rec
        lst = sci.get("list") or []
        researching = sci.get("researching") or ""
        rec["researching"] = researching
        rec["scienceCount"] = len(lst)
        # 联盟 id
        ok, p, code, msg = _call(c, "al.check")
        rec["alCheck"] = code or "ok"
        # 冷却探针(其实它是"花金币清CD", 这里只是看服务端是否放行)
        cok, cp, ccode, cmsg = _call(c, "al.science.donate.cd", {})
        rec["cdCode"] = ccode or "ok"
        # 候选目标: 非在研 + 未满
        cands = [s for s in lst if not s.get("researching") and not s.get("full")]
        rec["candCount"] = len(cands)
        # 面板: 找一个低档可用、消耗基础资源的目标
        target = None
        for s in cands[:6]:
            ok, pp, code, msg = _call(c, "al.science.fresh", {"scienceId": _int(s.get("scienceId"))})
            if not ok:
                continue
            if pp.get("midAvailable") in (1, True, "1") or pp.get("lowRes") in (0, "0"):
                target = (s, pp)
                break
        if target:
            s, pp = target
            rec["target"] = s.get("scienceId")
            rec["targetPro"] = "%s/%s" % (s.get("currentPro"), s.get("needPro"))
            rec["targetLow"] = "res=%s x%s" % (pp.get("lowRes"), pp.get("lowNum"))
            rec["targetMidAvail"] = pp.get("midAvailable")
        print("[%s] 在研=%s 科技数=%d 可捐候选=%d cd=%s 目标=%s" % (
            uid, researching, len(lst), len(cands), rec["cdCode"], rec.get("target")))
        # ---- 对照组: 在研科技自己(未满的话)先捐一次 ----
        res = [s for s in lst if s.get("researching")]
        if res and not res[0].get("full"):
            rs = res[0]
            print("   在研 %s 进度 %s/%s (未满)" % (
                rs.get("scienceId"), rs.get("currentPro"), rs.get("needPro")))
            if do_donate:
                ok, pp2, code, msg = _call(c, "al.science.donate",
                                           {"scienceId": TypedInt(_int(rs.get("scienceId")), SFS_INT),
                                           "option": TypedInt(1, SFS_INT)})
                raw = {k: v for k, v in (pp2 or {}).items() if not str(k).startswith("_cok_")}
                print("   >>> 对照: 捐在研 %s option=1 -> %s %s %s" % (
                    rs.get("scienceId"), "✅接受" if ok else "拒绝", code or "",
                    json.dumps(raw, ensure_ascii=False)[:160]))
                rec["donateResearching"] = {"scienceId": rs.get("scienceId"), "ok": ok,
                                            "errorCode": code, "params": raw}
        if do_donate and target:
            s, pp = target
            before = _int(s.get("currentPro"))
            ok, pp2, code, msg = _call(c, "al.science.donate",
                                       {"scienceId": TypedInt(_int(s.get("scienceId")), SFS_INT),
                                       "option": TypedInt(1, SFS_INT)})
            raw = {k: v for k, v in (pp2 or {}).items() if not str(k).startswith("_cok_")}
            print("   >>> 捐 %s option=1 -> %s %s %s" % (
                s.get("scienceId"), "✅接受" if ok else "拒绝", code or "",
                json.dumps(raw, ensure_ascii=False)[:160]))
            rec["donate"] = {"scienceId": s.get("scienceId"), "option": 1,
                             "ok": ok, "errorCode": code, "params": raw,
                             "before": before}
    finally:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass
    return rec


if __name__ == "__main__":
    main()
