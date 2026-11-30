#!/bin/bash
# 复盘修复效果 + 坐实"最初被踢的源头"。只读, 不改任何东西。
PID="$(pgrep -f 'cok console' | head -1)"
echo "PID=$PID  now=$(date '+%F %T')  启动=$(ps -o lstart= -p "$PID" | tr -s ' ')"
echo

echo "===== 1) 连接采样(5 次 x 2s): 看同一区服端口是否仍并存多条 ====="
for i in 1 2 3 4 5; do
  n=$(ss -tnp 2>/dev/null | grep "pid=$PID," | grep -v 127.0.0.1 | wc -l)
  echo "  采样$i: 到游戏服连接数=$n"
  ss -tnp 2>/dev/null | grep "pid=$PID," | grep -v 127.0.0.1 | awk '{print "      "$5}' | sort | uniq -c
  sleep 2
done
echo

echo "===== 2) 近10分钟(修复后窗口) churn 与任务 ====="
J="journalctl -u cok-console --no-pager --since -10min"
printf "  connected重连    : %s\n" "$($J | grep -c connected)"
printf "  连接被服务端关闭  : %s\n" "$($J | grep -c 连接被服务端关闭)"
printf "  成功轮询(state)  : %s\n" "$($J | grep -c '\"watch\"')"
echo "  —— 各类日常任务事件 ——"
for k in welfare dock sky score mall_auto_buy alliance assist sign autoshield; do
  printf "    %-14s %s\n" "$k" "$($J | grep -c "$k")"
done
echo

echo "===== 3) 是否有号在跑自动打怪(autoQueue / hunt_) ====="
printf "  autoQueue 命令次数: %s\n" "$($J | grep -c autoQueue)"
$J | grep -oE 'hunt_[a-z]+' | sort | uniq -c
echo

echo "===== 4) 近10分钟每个区服端口登录次数(>>1 = 该服还在churn) ====="
$J | grep '已连接' | sed 's/.*elexapp.com:\([0-9]*\).*/\1/' | sort | uniq -c | sort -rn
echo

echo "===== 5) 近2分钟原始尾巴 ====="
journalctl -u cok-console --no-pager --since -2min | tail -20
