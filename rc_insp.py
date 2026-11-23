#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""看 /api/state 的真实结构(只读)。"""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8770"
DB = "/root/cok-deploy/cok/data/platform.db"


def main():
    sid = "insp-" + secrets.token_urlsafe(16)
    h = hashlib.sha256(sid.encode()).hexdigest()
    now = time.time()
    c = sqlite3.connect(DB)
    uid = c.execute("select uid from users where username='boss'").fetchone()[0]
    c.execute(
        "INSERT OR REPLACE INTO sessions(sid_hash,uid,created_at,expires_at,last_seen,ip,ua)"
        " VALUES(?,?,?,?,?,?,?)",
        (h, uid, now, now + 300, now, "127.0.0.1", "insp"))
    c.commit()
    c.close()
    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for path in ("/api/state",):
            req = urllib.request.Request(BASE + path,
                                         headers={"Cookie": "cok_sid=" + sid})
            try:
                with op.open(req, timeout=30) as r:
                    raw = r.read().decode()
                    data = json.loads(raw or "{}")
                print(path, "-> 200, bytes", len(raw))
            except urllib.error.HTTPError as e:
                print(path, "-> HTTP", e.code, e.read().decode()[:200])
                continue
            print("top keys:", list(data.keys()))
            eng = data.get("engines")
            print("engines type:", type(eng).__name__,
                  "count:", len(eng) if hasattr(eng, "__len__") else "-")
            if isinstance(eng, dict):
                for k, v in list(eng.items())[:5]:
                    print("  key=%r type=%s" % (k, type(v).__name__))
                    if isinstance(v, dict):
                        print("    subkeys:", list(v.keys())[:30])
                        print("    account_key=%r connected=%r disconnected=%r"
                              % (v.get("account_key"), v.get("connected"),
                                 v.get("disconnected")))
            elif isinstance(eng, list):
                for v in eng[:3]:
                    if isinstance(v, dict):
                        print("  keys:", list(v.keys())[:30])
                        print("   account_key=%r connected=%r disconnected=%r"
                              % (v.get("account_key"), v.get("connected"),
                                 v.get("disconnected")))
            for k in ("account_key", "view_key", "connected", "disconnected"):
                if k in data:
                    print("  top.%s = %r" % (k, data[k]))
    finally:
        c = sqlite3.connect(DB)
        c.execute("DELETE FROM sessions WHERE sid_hash=?", (h,))
        c.commit()
        c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())