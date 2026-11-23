#!/bin/bash
# 检查 cok 控制台当前状态
echo "=== 1. systemd 服务状态 ==="
systemctl is-active cok-console
systemctl is-enabled cok-console

echo "=== 2. 80 端口监听 ==="
ss -tlnp | grep ':80 ' || echo "(80 未监听)"
ss -tlnp | grep ':8770' || echo "(8770 未监听)"

echo "=== 3. platform.db 用户 ==="
python3 -c "import sqlite3; conn=sqlite3.connect('/root/cok-deploy/cok/data/platform.db'); cur=conn.execute('select username, role, must_change_pwd from users'); [print(dict(zip(['username','role','must_change_pwd']), r)) for r in cur.fetchall()]" 2>/dev/null || echo "(读取失败)"

echo "=== 4. 账号库所有账号及 owner ==="
python3 -c "
import sys
sys.path.insert(0, '/root/cok-deploy/cok/core')
import cok_accounts
accs = cok_accounts.list_accounts()
for a in accs:
    print(a.get('key'), '| owner=', repr(a.get('owner')), '| label=', a.get('label'))
" 2>/dev/null || echo "(读取失败)"

echo "=== 5. web token ==="
cat /root/cok-deploy/cok/data/.cok-web-token 2>/dev/null
echo

echo '检查完成'
