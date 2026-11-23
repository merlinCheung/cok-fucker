#!/bin/bash
# 验证 cok-console 部署
echo "=== 端口监听 ==="
ss -tlnp | grep 8770 || echo "(未监听 8770)"
echo "=== systemd 启用状态 ==="
systemctl is-enabled cok-console
echo "=== systemd 运行状态 ==="
systemctl is-active cok-console
echo "=== web token ==="
TOKEN=$(cat /root/cok-deploy/cok/data/.cok-web-token 2>/dev/null)
echo "TOKEN=$TOKEN"
echo "=== HTTP 状态码 ==="
CODE=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:8770/?t=$TOKEN")
echo "HTTP_CODE=$CODE"
echo '部署验证完成'
