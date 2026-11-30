#!/bin/bash
# 发布前端资源(商城折叠 / 渲染修复)
# 用法: bash deploy_webui.sh
set -euo pipefail
DEPLOY=/root/cok-deploy
UP=/tmp/cok-deploy-upload
FILES="cok_webui.js cok_webui.html"
TS=$(date +%Y%m%d_%H%M%S)
BAK="$DEPLOY/_bak_mall_js_$TS"

mkdir -p "$BAK"
for f in $FILES; do
  cp "$DEPLOY/cok/resources/$f" "$BAK/"
done
echo "BACKUP=$BAK"

for f in $FILES; do
  test -f "$UP/$f" || { echo "MISSING_UPLOAD=$f"; exit 1; }
  cp "$UP/$f" "$DEPLOY/cok/resources/$f"
done
echo "COPIED"

echo "--- 线上 md5 ---"
md5sum "$DEPLOY/cok/resources/cok_webui.js" "$DEPLOY/cok/resources/cok_webui.html"
echo "--- 商城折叠标记(JS 命中数 / HTML 命中数) ---"
grep -c "data-fold=\"cardMall" "$DEPLOY/cok/resources/cok_webui.js" || true
grep -c "data-fold=\"cardMallAll\"" "$DEPLOY/cok/resources/cok_webui.html" || true
echo "===DEPLOY_DONE==="
