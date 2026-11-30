#!/usr/bin/env python3
"""捐献冷却取证: 找 donateAvailable / donateCDTime, 确认 4H 冷却到什么时候。

背景: `al.science.donate {scienceId, option}` 一律 E000000(操作无效) ——
      参数形态已用 native 反汇编确认无误(scienceId:INT + option:INT,
      见 libgame.so 0xdd6da0), 所以拒绝多半来自**服务端状态**, 最可能是
      玩家自己的捐献冷却(donateAvailable / donateCDTime)。

本脚本:
  1) 登录后把 init 推送里所有含 "donate" 的字段递归找出来
  2) 试 al.science.donate.cd 的各种参数形态, 打印原始返回
  3) 试 al.check / al.attr 里有没有 donate 字段
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(_ROOT, "core"))
sys.path.insert(0, os.path.join(_ROOT, "tools"))
from cok_client import AccountBusy, CokClient, account_lock, load_account  # noqa: E402
from cok_alliance import _call, _int  # noqa: E402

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
        c = CokClient(account=acc, timeout=12)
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


def find_keys(obj, needle="donate", path="", hits=None, depth=0):
    """递归找所有 key 含 needle 的字段。"""
    if hits is None:
        hits = []
    if depth > 12:
        return hits
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = "%s.%s" % (path, k)
            if needle in str(k).lower():
                hits.append((p, v))
            find_keys(v, needle, p, hits, depth + 1)
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj[:50]):
            find_keys(v, needle, "%s[%d]" % (path, i), hits, depth + 1)
    return hits


def main():
    uid = sys.argv[1] if len(sys.argv) > 1 else ""
    account_path = pick_account(uid or None)
    key = str(load_account(account_path).get("gameUid") or "")
    try:
        lock = account_lock(timeout=30, purpose="probe donate cd", key=key)
    except AccountBusy as e:
        print("!! 账号正被占用: %s" % e)
        return
    with lock:
        run(account_path)


class Conn:
    """带"断线自动重连"的连接包装 —— 服务端会随机把连接掀掉(同账号重连)。"""

    def __init__(self, account_path):
        self.path = account_path
        self.c, self.acc = connect(account_path)

    def call(self, cmd, params=None):
        for attempt in range(3):
            ok, p, code, msg = _call(self.c, cmd, params)
            if str(code) != "TIMEOUT":
                return ok, p, code, msg
            print("[!] %s 超时, 重连后重试(%d)" % (cmd, attempt + 1))
            try:
                self.c.close()
            except Exception:  # noqa: BLE001
                pass
            self.c, self.acc = connect(self.path)
        return ok, p, code, msg


def run(account_path):
    cn = Conn(account_path)
    c = cn.c
    try:
        # ---- 1) init 推送里的 donate 字段 ----
        init = getattr(c, "init_params", None) or {}
        print("== init 推送里含 donate 的字段 ==")
        hits = find_keys(init, "donate")
        if not hits:
            print("   (init 里没有 donate 字段)")
        for p, v in hits[:40]:
            print("   %-46s %s" % (p, json.dumps(v, ensure_ascii=False)[:160]))

        # ---- 2) donate.cd 各种参数形态 ----
        print("\n== al.science.donate.cd 各种参数形态 ==")
        for name, params in (
            ("无参", {}),
            ("scienceId=250300", {"scienceId": 250300}),
            ("scienceId=254500", {"scienceId": 254500}),
            ("scienceId字符串", {"scienceId": "254500"}),
            ("type=1", {"type": 1}),
        ):
            ok, p, code, msg = cn.call("al.science.donate.cd", params)
            raw = {k: v for k, v in (p or {}).items() if not str(k).startswith("_cok_")}
            print("  %-16s -> %s %-9s %s" % (
                name, "OK" if ok else "ERR", code or "", json.dumps(raw, ensure_ascii=False)[:200]))

        # ---- 3) al.check / al.attr 里的 donate 字段 ----
        for cmd in ("al.check", "al.attr"):
            ok, p, code, msg = cn.call(cmd)
            print("\n== %s (%s) 里的 donate 字段 ==" % (cmd, "ok" if ok else code))
            if not ok:
                continue
            hits = find_keys(p, "donate")
            if not hits:
                print("   (没有 donate 字段)")
            for path, v in hits[:30]:
                print("   %-46s %s" % (path, json.dumps(v, ensure_ascii=False)[:160]))

        # ---- 4) 联盟科技树里有没有 donate 字段 ----
        ok, p, code, msg = cn.call("science.data.init")
        print("\n== science.data.init 里的 donate 字段 ==")
        if ok:
            hits = find_keys(p, "donate")
            for path, v in hits[:30]:
                print("   %-46s %s" % (path, json.dumps(v, ensure_ascii=False)[:160]))
            if not hits:
                print("   (没有 donate 字段)")
                print("   顶层键: %s" % ", ".join(
                    k for k in (p or {}) if not str(k).startswith("_cok_"))[:300])
        else:
            print("   失败: %s" % code)
    finally:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    main()
