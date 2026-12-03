#!/usr/bin/env python3
"""`al.science.donate` **参数编码**取证探针(2026-11-30)。

## 为什么要有这个探针

现象: `al.science.donate {scienceId, option}` 在**所有账号 / 所有科技 / 所有 option
值(0~5, int 与 string 都试过)**下, 服务端一律回 `E000000`。

按项目自己的实测报告(`cok/docs/COK-游戏服协议实测报告.md` §6.7):
**`E000000` = 参数类型/结构错**(不是"业务状态不满足", 那是 `E000004`)。

⇒ 所以问题几乎肯定在**参数编码**上, 而不在"目标科技选错"或"冷却"。

## 根因假设(本地证据)

1. `cok_sfs.encode_value()` 对**裸 python int** 是"能塞多小塞多小":
   `0 <= v <= 0xFF` → **BYTE(0x02)**; `<= 0x7FFF` → SHORT(0x03); 否则 INT(0x04)。
   ⇒ `option = 1/2/3` 被编码成 **BYTE**, 而 `scienceId = 251600` 恰好 > 0x7FFF
   被编码成 INT。**同一个请求里两个字段类型不同**。
2. 客户端 native 用 `CCInteger` 封参数(ALLIANCE.md 已记录), SFS2X 的 CCInteger
   是 **INT(0x04)**。
3. 抓包 `raw-stream-44056610002223.bin` 里服务端下发的 `scienceId` 也是
   `04 00 03 e3 50` = **INT(0x04)**。

⇒ 假设: `option` 必须发 **INT(0x04)**, 我们一直发的是 BYTE(0x02) → 服务端解析
   失败 → `E000000`。

## 探测方法(零副作用)

先用**进度已满**的科技(`currentPro >= needPro`)当靶子:
捐给满科技在业务上必然被拒(E100126), 所以**不会真的花掉资源**。

* 参数编码**错** → 服务端解析失败 → `E000000`
* 参数编码**对** → 进入业务判断 → 回 `E100126` 之类的**业务错误码**

⇒ 只要看到非 `E000000` 的码, 就说明编码被服务端认了。再用同一个编码打一个
**未满**的科技, 用进度增量确认真的捐成功了(这一步有真实副作用, 用 `--donate` 开)。

## 用法

    python3 probe_donate_types.py --uid 136063574002223            # 只做零副作用扫描
    python3 probe_donate_types.py --uid 136063574002223 --donate    # 扫到后再真捐一次验证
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
from cok_sfs import TypedInt, SFS_BYTE, SFS_SHORT, SFS_INT, SFS_LONG  # noqa: E402

ACCOUNTS_DIR = os.path.join(_ROOT, "data", "accounts")

#: 各种整数类型标签 → 编码出来的字节
_INT_ENC = {
    "BYTE": TypedInt(0, SFS_BYTE),
    "SHORT": TypedInt(0, SFS_SHORT),
    "INT": TypedInt(0, SFS_INT),
    "LONG": TypedInt(0, SFS_LONG),
}


def _sid_variants(sid):
    """scienceId 的两种编码: INT / STRING。"""
    return [
        ("INT", TypedInt(int(sid), SFS_INT)),
        ("STRING", str(sid)),
    ]


def _opt_variants():
    """档位参数的编码形态。"""
    return [
        ("BYTE", _INT_ENC["BYTE"]),
        ("INT", _INT_ENC["INT"]),
        ("SHORT", _INT_ENC["SHORT"]),
        ("LONG", _INT_ENC["LONG"]),
        ("STRING", "1"),
    ]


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
            return _int(s.get("currentPro")), _int(s.get("needPro"))
    return None, None


def _mk(sid_enc, sid, opt_key, opt_type, opt_value=1):
    """构造一份请求参数。"""
    p = {"scienceId": sid_enc}
    if opt_type in _INT_ENC:
        p[opt_key] = TypedInt(int(opt_value), _INT_ENC[opt_type].sfs_type)
    elif opt_type == "STRING":
        p[opt_key] = str(opt_value)
    else:
        p[opt_key] = int(opt_value)
    return p


def sweep(c, sid, full_sid, reconn=None):
    """扫编码组合。返回命中的组合(没命中返回 None)。

    reconn: 断线(TIMEOUT)时的重连回调, 返回新的 client。
    """
    combos = []
    # 优先级: 键名 option/type/donateType × option 类型 INT/BYTE/SHORT/LONG/STRING
    for opt_key in ("option", "type", "donateType"):
        for opt_type in ("INT", "BYTE", "SHORT", "LONG", "STRING"):
            for sid_type, _v in _sid_variants(sid):
                combos.append((sid_type, opt_key, opt_type))
    # 去重
    seen = set()
    uniq = []
    for x in combos:
        if x in seen:
            continue
        seen.add(x)
        uniq.append(x)

    print("\n== 编码扫描(靶子=已满科技 %s, 全程零副作用)==" % full_sid)
    for sid_type, opt_key, opt_type in uniq:
        params = _mk(TypedInt(int(sid), SFS_INT) if sid_type == "INT" else str(sid),
                     sid, opt_key, opt_type, 1)
        ok, p, code, msg = _call(c, "al.science.donate", params)
        if code == "TIMEOUT" and reconn:
            print("  [连接被掀, 重连后重试这一组]")
            c = reconn()
            ok, p, code, msg = _call(c, "al.science.donate", params)
        raw = {k: v for k, v in (p or {}).items() if not str(k).startswith("_cok_")}
        hit = "" if (code == "E000000" or ok) else "   <<<< 非 E000000!"
        print("  scienceId=%-6s %-10s=%-6s -> %-6s %-9s %s%s" % (
            sid_type, opt_key, opt_type, "接受" if ok else "拒绝",
            code or "", (msg or "")[:40], hit))
        if not ok and code != "E000000":
            return (sid_type, opt_key, opt_type)
        if ok:
            return (sid_type, opt_key, opt_type)
    return None


def try_donate(c, sid, combo, tier_value=1):
    """用命中的编码真捐一次, 用进度增量确认。"""
    sid_type, opt_key, opt_type = combo
    before, need = progress_of(c, sid)
    params = _mk(TypedInt(int(sid), SFS_INT) if sid_type == "INT" else str(sid),
                 sid, opt_key, opt_type, tier_value)
    ok, p, code, msg = _call(c, "al.science.donate", params)
    raw = {k: v for k, v in (p or {}).items() if not str(k).startswith("_cok_")}
    after, _need2 = progress_of(c, sid)
    print("\n== 真捐验证: scienceId=%s %s=%s(值%d) ==" % (sid, opt_key, opt_type, tier_value))
    print("   结果: %s %s %s" % ("接受" if ok else "拒绝", code or "", msg or ""))
    print("   原始返回: %s" % json.dumps(raw, ensure_ascii=False)[:400])
    print("   进度: %s -> %s (need=%s)" % (before, after, need))
    return ok, before, after


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--uid", default="")
    ap.add_argument("--sid", default="", help="真捐用的科技(默认自动挑一个未满的)")
    ap.add_argument("--donate", action="store_true", help="扫到编码后真捐一次验证")
    ap.add_argument("--tier", type=int, default=1, help="真捐用的档位值(1=低)")
    args = ap.parse_args()

    account_path = pick_account(args.uid or None)
    uid = str(load_account(account_path).get("gameUid") or "")
    try:
        lock = account_lock(timeout=30, purpose="probe donate types", key=uid)
    except AccountBusy as e:
        print("!! 账号正被占用: %s" % e)
        return
    with lock:
        run(args, account_path)


def run(args, account_path):
    c, acc = connect(account_path)

    def _reconn():
        nonlocal c
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass
        c, _acc = connect(account_path, attempts=3)
        return c

    try:
        sci = read_science(c)
        if not sci.get("ok"):
            print("!! science.data.init 失败: %s" % sci.get("error"))
            return
        lst = sci.get("list") or []
        full = [s for s in lst if s.get("full")]
        open_ = [s for s in lst if not s.get("full")]
        print("== 科技树: 共 %d, 已满 %d, 未满 %d ==" % (len(lst), len(full), len(open_)))
        if not full:
            print("!! 没有已满科技可当零副作用靶子, 只能直接真捐扫描(会有副作用)")
            return
        # 靶子: 已满、且资源档次最多的科技(最容易给出明确业务码)
        full_sid = full[0].get("scienceId")
        for s in full:
            if s.get("star"):
                full_sid = s.get("scienceId")
                break
        print("== 零副作用靶子: %s (进度 %s/%s) ==" % (
            full_sid, full[0].get("currentPro"), full[0].get("needPro")))

        combo = sweep(c, full_sid, full_sid, reconn=_reconn)
        if not combo:
            print("\n!! 所有编码组合都是 E000000 —— 假设不成立, 需要重新找原因")
            return
        print("\n>>> 命中编码: scienceId=%s, 档位键=%s, 档位类型=%s" % combo)
        if not args.donate:
            print("   (加 --donate 可以再对未满科技真捐一次验证)")
            return
        sid = args.sid or (max(open_, key=lambda s: _int(s.get("percent")))
                           if open_ else "")
        if not sid:
            print("!! 没有未满科技")
            return
        tgt = None
        for s in open_:
            if str(s.get("scienceId")) == str(sid):
                tgt = s
                break
        tgt = tgt or open_[0]
        print("== 真捐目标: %s (进度 %s/%s) ==" % (
            tgt.get("scienceId"), tgt.get("currentPro"), tgt.get("needPro")))
        try_donate(c, tgt.get("scienceId"), combo, args.tier)
    finally:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    main()
