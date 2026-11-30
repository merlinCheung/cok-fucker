#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证修复: 走我们**修改后的** cok_mall.list_mall(124), 打印每件商品页面会
收到的 alreadyBuyTimes / buyTimes。买满的号应显示 5000/5000(而不是 None/5000)。
只读, 不买东西。用法: python3 verify_buycount.py <gameUid> [mallId]
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
for cand in (os.path.join(HERE, "cok", "core"),
             os.path.join("/root/cok-deploy", "cok", "core")):
    if os.path.isdir(cand):
        sys.path.insert(0, cand)
        break

os.environ.setdefault("COK_ACCOUNT_LOCK_FILE",
                      os.path.join(tempfile.gettempdir(),
                                   "cok-vbc-%d" % os.getpid()))

from cok_client import CokClient, account_lock, apply_account_types  # noqa: E402
import cok_accounts as cas  # noqa: E402
import cok_mall  # noqa: E402

uid = sys.argv[1] if len(sys.argv) > 1 else "351542128002216"
mall_id = sys.argv[2] if len(sys.argv) > 2 else "124"

acc = apply_account_types(dict(cas.get_account(uid)))
cl = CokClient(timeout=20, account=acc)

with account_lock(timeout=10, purpose="vbc", key=uid):
    cl.connect()
    cl.bin_handshake()
    cl.login()
    # 服务端会丢弃新连接的"头几条"业务请求(实测 init 帧顶替), 多 warm 几次,
    # 并对 list_mall 重试, 直到真的拿到商品(避免误判成 ok=False)。
    for _ in range(3):
        try:
            cl.call("mall.data", {"mallId": str(mall_id)}, retries=1)
        except Exception:  # noqa: BLE001
            pass
    st = {}
    for _ in range(4):
        st = cok_mall.list_mall(cl, mall_id)
        if st.get("ok") and (st.get("goods") or []):
            break
    print("list_mall ok=%s 商品数=%d"
          % (st.get("ok"), len(st.get("goods") or [])), flush=True)
    if not st.get("ok"):
        print("  (list_mall 失败: %s)"
              % (st.get("error") or st.get("errorCode") or "未知"), flush=True)
    for g in (st.get("goods") or []):
        bt = g.get("buyTimes")
        ab = g.get("alreadyBuyTimes")
        reached = (bt not in (None, 0)) and (ab is not None) and (int(ab) >= int(bt))
        print("  targetId=%-10s 已买/上限=%s/%s  页面会显示=%s"
              % (g.get("targetId"), ab, bt,
                 "已达上限" if reached else "可买"), flush=True)
    cl.close()
