#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针: 服务端到底会不会回显请求里的 `_cok_`?

这决定了响应匹配能不能用"唯一可靠依据"(`p.p._cok_`)来对齐。

做法:
1. 连游戏服 → 登录;
2. 记住本客户端生成的下一个 `_cok_`;
3. 发一条业务命令, 把收到的**所有帧**的解密 params 原样 dump 出来;
4. 报告: 收到的帧里有没有任何一帧带 `_cok_`, 值是不是我们发的那一个。

同时统计: 收到的帧各自的 `p.c` 是什么 —— 看响应名是不是跟请求名一致
(一致 ⇒ 可以按名字匹配; 不一致 ⇒ 必须靠 `_cok_`)。

用法:
    python3 -m cok.tools.probes.probe_cok_echo --account <key> [--cmd autoQueue.data]
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from cok.core import cok_client  # noqa: E402
from cok.core.cok_client import CokClient, load_account  # noqa: E402


def dump_params(v, depth=0, out=None):
    """把解出来的 SFS 值摊平成可打印的 dict。"""
    if out is None:
        out = {}
    if depth > 4:
        return out
    if isinstance(v, dict):
        for k, val in v.items():
            if isinstance(val, (dict, list)):
                dump_params(val, depth + 1, out)
            else:
                out[str(k)] = val
    elif isinstance(v, list):
        for i, val in enumerate(v[:20]):
            if isinstance(val, (dict, list)):
                dump_params(val, depth + 1, out)
            else:
                out["[%d]" % i] = val
    else:
        out["_v"] = v
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--account", default="", help="账号 key(默认用账号库 active)")
    ap.add_argument("--cmd", default="autoQueue.data")
    ap.add_argument("--wait", type=float, default=25.0)
    args = ap.parse_args()

    acct = load_account(args.account) if args.account else None
    if not acct:
        from cok.core import cok_accounts as accounts
        key = accounts.get_active_key()
        acct = accounts.get_account(key) if key else None
    if not acct:
        print("没有可用账号")
        return 2

    cl = CokClient(acct.get("host"), int(acct.get("port") or 32231), 30.0, acct)
    cl.connect()
    cl.bin_handshake()
    cl.login()
    try:
        cl.receive_pushes(wait=5.0)
    except Exception:
        pass

    print("=" * 72)
    print("账号 %s  host=%s port=%s" % (acct.get("gameUid"), cl.host, cl.port))
    print("=" * 72)

    # 先看一眼 cok_prefix / seq 机制
    print("cok_prefix=%s  seq=%s" % (getattr(cl, "cok_prefix", "?"), cl.seq))

    # 直接构造请求, 记录我们发出去的 _cok_
    want = "%06d%06d" % (cl.cok_prefix, cl.seq + 1)
    print("本次请求的 _cok_ = %s" % want)

    # 挂一个 on_response 钩子, 记录收到的每一帧
    seen = []

    def hook(cmd, decoded):
        try:
            pp = (decoded or {}).get("__params__")
            flat = dump_params(pp if isinstance(pp, dict) else decoded)
            seen.append((cmd, flat, decoded.get("__cmd__") if isinstance(decoded, dict) else None))
        except Exception as e:
            seen.append((cmd, {"_hook_error__": str(e)}, None))

    cl.on_response = hook

    try:
        r = cl.call(args.cmd)
        print("\ncall(%s) 返回 ok" % args.cmd)
    except Exception as e:
        print("\ncall(%s) 失败: %s" % (args.cmd, e))

    print("\n" + "=" * 72)
    print("收到的帧 (共 %d):" % len(seen))
    print("=" * 72)
    found_cok = None
    for i, (cmd, flat, rcmd) in enumerate(seen):
        keys = sorted(flat.keys())
        has_cok = "_cok_" in flat
        if has_cok and found_cok is None:
            found_cok = flat.get("_cok_")
        print("\n[%d] hook_cmd=%s  __cmd__=%s  字段=%s" % (i, cmd, rcmd, keys[:24]))
        if has_cok:
            print("     ★ _cok_ = %r  (我们发的是 %r)  %s"
                  % (flat.get("_cok_"), want,
                     "一致 ✔" if flat.get("_cok_") == want else "不一致 ✘"))
        # 打印前若干个标量字段
        scal = {k: v for k, v in flat.items()
                if not isinstance(v, (dict, list)) and k != "_cok_"}
        if scal:
            print("     标量: %s" % json.dumps(scal, ensure_ascii=False, default=str)[:400])

    print("\n" + "=" * 72)
    if not seen:
        print("结论: 一帧都没收到")
    elif found_cok is None:
        print("结论: ✘ 服务端**没有回显 `_cok_`** —— "
              "主匹配路径(decoded.get('_cok_'))永远不成立, "
              "只能退化到 p.c 名字匹配。")
    else:
        print("结论: ✔ 服务端回显了 `_cok_` = %r (我们发的是 %r) => %s"
              % (found_cok, want, "一致" if found_cok == want else "不一致"))
    print("=" * 72)
    return 0


if __name__ == "__main__":
    sys.exit(main())
