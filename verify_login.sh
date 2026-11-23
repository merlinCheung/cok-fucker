#!/bin/bash
# 验证 boss 账号登录 API
TOKEN=$(cat /root/cok-deploy/cok/data/.cok-web-token 2>/dev/null)
echo "WEB_TOKEN=$TOKEN"

echo "=== 1. 登录页 ==="
curl -s -o /dev/null -w 'HTTP_CODE=%{http_code}\n' "http://127.0.0.1:8770/?t=$TOKEN"

echo "=== 2. boss 登录 API ==="
RESP=$(curl -s -X POST http://127.0.0.1:8770/api/login \
  -H "Content-Type: application/json" \
  -d '{"username":"boss","password":"Zym22692762$$"}' \
  -w ' HTTP_CODE=%{http_code}')
echo "$RESP"

echo "=== 3. 用户列表 ==="
python3 -c "import sqlite3; conn=sqlite3.connect('/root/cok-deploy/cok/data/platform.db'); cur=conn.execute('select username, role, must_change_pwd from users'); [print(dict(zip(['username','role','must_change_pwd'], r))) for r in cur.fetchall()]"

echo '登录验证完成'
