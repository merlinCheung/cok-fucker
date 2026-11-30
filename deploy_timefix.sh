#!/bin/bash
# 外科式部署时钟修复(cok_engine.py + cok_daemon.py: localtime->gmtime)。
# 先 diff 确认增量只有时钟那几处, 再备份+覆盖, 重启, 最后用探针验证引擎时钟。
set -e
DEP=/root/cok-deploy
TS="$(date +%Y%m%d_%H%M%S)"

for f in core/cok_engine.py core/cok_daemon.py; do
  echo "===== DIFF $f ====="
  diff -u "$DEP/cok/$f" "/tmp/$(basename $f)" | head -60 || true
  echo
done

echo "===== 备份 + 覆盖 ====="
mkdir -p "$DEP/_bak_timefix_$TS"
cp "$DEP/cok/core/cok_engine.py" "$DEP/cok/core/cok_daemon.py" "$DEP/_bak_timefix_$TS/"
cp /tmp/cok_engine.py "$DEP/cok/core/cok_engine.py"
cp /tmp/cok_daemon.py "$DEP/cok/core/cok_daemon.py"
echo "已备份 _bak_timefix_$TS, 已覆盖"

echo "===== 语法检查 ====="
cd "$DEP" && python3 -c "import ast; ast.parse(open('cok/core/cok_engine.py').read()); ast.parse(open('cok/core/cok_daemon.py').read()); print('语法 OK')"

echo "===== 重启 ====="
systemctl restart cok-console && sleep 6 && systemctl is-active cok-console
curl -s -o /dev/null -w 'HTTP=%{http_code}\n' http://127.0.0.1:8770/

echo "===== 验证: 引擎时钟是否已回到真实北京时间 ====="
cd "$DEP" && python3 /tmp/probe_ctx_time.py 2>&1 | sed -n '2,20p'

echo "===== 等 20 秒看有没有开始跑商城购买 ====="
sleep 20
journalctl -u cok-console --no-pager --since -1min | grep -E 'mall_auto|商城.*已购买|已达购买|未到购买时段' | tail -15 || echo '(暂无商城购买日志, 下一轮到期才会跑)'
