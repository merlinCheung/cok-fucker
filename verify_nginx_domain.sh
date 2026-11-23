#!/bin/bash
# 验证 nginx 按域名转发：只有 Host: cok.xhaier.cn 才转发到 8770
TOKEN=$(cat /root/cok-deploy/cok/data/.cok-web-token 2>/dev/null)
echo "TOKEN=$TOKEN"

echo "=== 使用域名 cok.xhaier.cn 访问（应转发到 8770 -> 200） ==="
CODE=$(curl -s -o /dev/null -w '%{http_code}' -H 'Host: cok.xhaier.cn' "http://127.0.0.1/?t=$TOKEN")
echo "HTTP_CODE=$CODE"

echo "=== 使用 IP 直接访问 80 端口（不匹配 cok.xhaier.cn，应 NOT 转发，可能是默认页/404） ==="
CODE2=$(curl -s -o /dev/null -w '%{http_code}' -H 'Host: 111.229.48.195' "http://127.0.0.1/?t=$TOKEN")
echo "HTTP_CODE_IP=$CODE2"

echo '域名绑定验证完成'
