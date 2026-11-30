#!/bin/bash
# 发布前端资源(商城渲染修复)
set -euo pipefail
DEPLOY=/root/cok-deploy
UP=/tmp/cok-deploy-upload
TS=$(date +%Y%m%d_%H%M%S)
BAK="$DEPLOY/_bak_mall_js_$TS"

mkdir -p "$BAK"
cp "$DEPLOY/cok/resources/cok_webui.js" "$BAK/"
echo "BACKUP=$BAK"

test -f "$UP/cok_webui.js" || { echo "MISSING_UPLOAD"; exit 1; }
cp "$UP/cok_webui.js" "$DEPLOY/cok/resources/cok_webui.js"
echo "COPIED"

echo "--- 线上 md5 ---"
md5sum "$DEPLOY/cok/resources/cok_webui.js"
echo "--- 修复标记(应为 1) ---"
grep -c "const n=Object.keys(states).length;" "$DEPLOY/cok/resources/cok_webui.js"
echo "--- 旧写法残留(应为 0) ---"
grep -c "if(hint){" "$DEPLOY/cok/resources/cok_webui.js"
grep -A2 "if(hint){" "$DEPLOY/cok/resources/cok_webui.js" | grep -c "const n=Object.keys" || true
echo "===JS_DEPLOY_DONE==="
