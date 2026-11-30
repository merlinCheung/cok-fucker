#!/bin/bash
# 在服务器本机登录控制台, 拉 /api/admin/diag, 只打印关键部分:
#   - 真正被 flock 占着的锁
#   - 卡住账号 361541086002219 对应引擎的状态
#   - 所有 cok-* 线程的栈顶(定位死等位置)
set -e
# ⚠️ systemd 单元文件里的 `$$` 是"字面量 $"的转义 ⇒ 实际传给进程的管理员
#    密码是单个 $(ps 里看到的是 `Zym22692762$`)。先试单 $, 不行再试双 $。
login() {
  curl -s -c /tmp/cok.cookie -H 'Content-Type: application/json' \
       --data-binary "$1" http://127.0.0.1:8770/api/login
}
R="$(login '{"username":"boss","password":"Zym22692762$"}')"
case "$R" in
  *'"ok": true'*|*'"ok":true'*) : ;;
  *) R="$(login '{"username":"boss","password":"Zym22692762$$"}')" ;;
esac
echo "login: $R"
curl -s -b /tmp/cok.cookie http://127.0.0.1:8770/api/admin/diag >/tmp/cok.diag
python3 - <<'PY'
import json
d = json.load(open("/tmp/cok.diag"))
print("pid:", d.get("pid"))
print("\n== locks (接口看到的持有者) ==")
for L in d.get("locks", []):
    print("  ", L.get("lock_key"), "->", L.get("holder"))
if not d.get("locks"):
    print("   (接口未报告任何持有锁)")
print("\n== engines (卡住账号 + 任何有 last_error 的) ==")
for e in d.get("engines", []):
    ak = str(e.get("account_key") or "")
    if "361541086002219" in ak or e.get("last_error"):
        print("  owner=%s key=%s lk=%s" % (e.get("owner"), ak, e.get("lock_key")))
        print("    holder=%r hunter=%s phase=%r" % (
            e.get("lock_holder"), e.get("hunter_running"), e.get("phase")))
        print("    connected=%s last_ok_poll=%s last_poll=%s" % (
            e.get("connected"), e.get("last_ok_poll"), e.get("last_poll")))
        print("    poll_paused=%r last_error=%r" % (
            e.get("poll_paused"), e.get("last_error")))
print("\n== cok-* 线程栈顶 ==")
for t in d.get("threads", []):
    print("  [%s] daemon=%s" % (t.get("name"), t.get("daemon")))
    for fr in (t.get("stack") or [])[:8]:
        print("       ", fr)
PY
