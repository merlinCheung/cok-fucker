#!/bin/bash
# 只读: 看 cok console 进程对"游戏服"开了几条连接、是否同号多条(自踢根因)。
# 不碰游戏服, 不改任何东西。
PID="$(pgrep -f 'cok console' | head -1)"
echo "PID=$PID  now=$(date '+%F %T')"
echo
echo "===== 当前到游戏服的 TCP 连接(非 127.0.0.1) ====="
ss -tnp 2>/dev/null | grep "pid=$PID," | grep -v '127.0.0.1' | awk '{print $4" -> "$5}' | sort
echo
echo "连接总数(非回环): $(ss -tnp 2>/dev/null | grep "pid=$PID," | grep -v '127.0.0.1' | wc -l)"
echo "按对端分组计数(同一对端多条 = 可疑):"
ss -tnp 2>/dev/null | grep "pid=$PID," | grep -v '127.0.0.1' | awk '{print $5}' | sed 's/:[0-9]*$//' | sort | uniq -c | sort -rn
echo
echo "===== 3 秒后再看一次, 比对是否在churn ====="
sleep 3
ss -tnp 2>/dev/null | grep "pid=$PID," | grep -v '127.0.0.1' | awk '{print $4" -> "$5}' | sort
echo
echo "===== 引擎线程名(每个号一个 cok-web-engine-<uid>) ====="
ls /proc/$PID/task/ 2>/dev/null | while read t; do cat /proc/$PID/task/$t/comm 2>/dev/null; done | grep -i 'cok' | sort | uniq -c
echo
echo "===== 近10分钟: connected 重连次数 + 各线程(号)分布 ====="
journalctl -u cok-console --no-pager --since -10min | grep -c 'connected' | xargs echo '  connected 事件:'
journalctl -u cok-console --no-pager --since -10min | grep -c '连接被服务端关闭' | xargs echo '  连接被服务端关闭:'
echo
echo "===== 近10分钟: 哪个端口(≈哪个号)在刷 已连接 ====="
journalctl -u cok-console --no-pager --since -10min | grep '已连接' | sed 's/.*:\([0-9]*\)$/\1/' | sort | uniq -c | sort -rn | head
echo
echo "===== 近10分钟: 打怪相关事件 ====="
journalctl -u cok-console --no-pager --since -10min | grep -oE 'hunt_[a-z]+' | sort | uniq -c
