#!/bin/bash
# 验证宝塔 nginx 反向代理 -> cok 控制台
TOKEN=$(cat /root/cok-deploy/cok/data/.cok-web-token 2>/dev/null)
echo "TOKEN=$TOKEN"
echo "=== 80 端口监听 ==="
ss -tlnp | grep ':80 ' || echo "(未监听 80)"
echo "=== 通过 80 端口访问 cok 控制台 ==="
CODE=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1/?t=$TOKEN")
echo "HTTP_CODE=$CODE"
echo "=== 通过 8770 直接访问（对照） ==="
CODE2=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:8770/?t=$TOKEN")
echo "HTTP_CODE_8770=$CODE2"
echo '宝塔反向代理验证完成'
