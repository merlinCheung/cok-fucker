#!/bin/bash
# 问题2 实证: 日常任务为什么不执行。全部用固定字符串 grep, 不用正则括号。
J="journalctl -u cok-console --no-pager --since -60min"

echo "===== 近60分钟 事件计数 ====="
printf "  成功state事件 : %s\n" "$($J | grep -c '\"watch\"')"
printf "  连接被服务端关闭: %s\n" "$($J | grep -c '连接被服务端关闭')"
printf "  App在线让出    : %s\n" "$($J | grep -c 'App 在线')"
printf "  让出账号       : %s\n" "$($J | grep -c '让出账号')"
printf "  账号被其他工具占用: %s\n" "$($J | grep -c '账号被其他工具占用')"
printf "  后台轮询已关闭  : %s\n" "$($J | grep -c '后台轮询已关闭')"

echo
echo "===== 近60分钟 各类自动任务事件(kind) ====="
for k in welfare dock_auto sky_auto score_auto mall_auto_buy alliance assist auto_sign autoshield sign; do
  n=$($J | grep -c "$k")
  printf "  %-16s %s\n" "$k" "$n"
done

echo
echo "===== 近60分钟 每个 kind 出现次数(前25) ====="
$J | sed -n 's/.*\] \([a-zA-Z_]*\) {.*/\1/p' | sort | uniq -c | sort -rn | head -25

echo
echo "===== 近3分钟原始日志尾巴 ====="
journalctl -u cok-console --no-pager --since -3min | tail -25
