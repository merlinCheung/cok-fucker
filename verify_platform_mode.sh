#!/bin/bash
# 验证平台模式登录页及 boss 登录
TOKEN=$(cat /root/cok-deploy/cok/data/.cok-web-token 2>/dev/null)
echo "TOKEN=$TOKEN"

echo "=== 1. 登录页（应返回登录 HTML，而非 403/重定向到控制台） ==="
curl -s -o /dev/null -w 'HTTP_CODE=%{http_code}\n' "http://127.0.0.1:8770/?t=$TOKEN"

echo "=== 2. 80 端口域名访问（应转发到登录页） ==="
curl -s -o /dev/null -w 'HTTP_CODE=%{http_code}\n' -H 'Host: cok.xhaier.cn' "http://127.0.0.1/?t=$TOKEN"

echo "=== 3. 检查 platform.db 用户 ==="
python3 -c "import sqlite3; conn=sqlite3.connect('/root/cok-deploy/cok/data/platform.db'); cur=conn.execute('select username, role, must_change_pwd from users'); [print(r) for r in cur.fetchall()]"

echo '平台模式验证完成'
