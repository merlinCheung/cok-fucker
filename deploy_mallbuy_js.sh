#!/bin/bash
# 外科式部署 cok_webui.js(手动购买按填写数量)。先 diff 确认增量, 再备份+覆盖。
set -e
DEP="/root/cok-deploy/cok/resources/cok_webui.js"
NEW="/tmp/cok_webui.js"
TS="$(date +%Y%m%d_%H%M%S)"

echo "===== 差异行数 ====="
diff "$DEP" "$NEW" | grep -c '^[<>]' || true

echo "===== 与手动购买相关的差异 ====="
diff "$DEP" "$NEW" | grep -nE 'mallBuyOne|buyMallOne|mallNum|num:' | head -30 || true

echo "===== 线上现有 buyMallOne(确认它现在写死 num:1) ====="
grep -nE 'buyMallOne|num:1|num:num|op:.buy-mall' "$DEP" | head || true

echo "===== 备份 + 覆盖 ====="
mkdir -p "/root/cok-deploy/_bak_mallbuyjs_$TS"
cp "$DEP" "/root/cok-deploy/_bak_mallbuyjs_$TS/"
cp "$NEW" "$DEP"
echo "已覆盖, 备份在 _bak_mallbuyjs_$TS"

echo "===== 覆盖后确认 buyMallOne 已按 num 购买 ====="
grep -nE 'function buyMallOne|num:num|mallNum' "$DEP" | head

echo "===== 覆盖后文件体积/行数 ====="
wc -l "$DEP"
