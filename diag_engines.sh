#!/bin/bash
# 只读: 搞清楚"连接为什么一直被踢" + "福利有没有跑"。重点查:
#   1) 进程里有几个引擎线程, 是不是同一个号开了两个引擎(自踢根因)
#   2) 13:35 重启之后, 每个号的连接/轮询/福利 到底怎样
# 不碰游戏服, 不改任何东西。
PID="$(pgrep -f 'cok console' | head -1)"
echo "PID=$PID  now=$(date '+%F %T')"
echo "进程启动: $(ps -o lstart= -p "$PID")"
echo

echo "===== 1) 引擎线程(每个号一个 cok-web-engine-<uid>) ====="
for t in /proc/$PID/task/*; do
  c="$(tr -d '\0' < "$t/comm" 2>/dev/null)"
  case "$c" in cok-web-engine*) echo "  tid=$(basename "$t")  comm=$c";; esac
done
echo "  (如果同一个号出现两行 = 重复引擎 = 自踢根因)"
echo

echo "===== 2) 当前到游戏服的连接(非回环), 采样 3 次 ====="
for i in 1 2 3; do
  echo "  --- 采样 $i ---"
  ss -tnp 2>/dev/null | grep "pid=$PID," | grep -v '127.0.0.1' \
    | awk '{print "    "$4" -> "$5}' | sort
  sleep 2
done
echo

echo "===== 3) 近10分钟(覆盖13:35重启后): 关键事件计数 ====="
J="journalctl -u cok-console --no-pager --since -10min"
printf "  connected重连   : %s\n" "$($J | grep -c 'connected')"
printf "  连接被服务端关闭 : %s\n" "$($J | grep -c '连接被服务端关闭')"
printf "  成功轮询(state) : %s\n" "$($J | grep -c '\"watch\"')"
printf "  福利相关        : %s\n" "$($J | grep -c 'welfare')"
printf "  港口相关        : %s\n" "$($J | grep -c 'dock')"
printf "  打怪相关        : %s\n" "$($J | grep -c 'hunt_')"
echo

echo "===== 4) 近10分钟 每个 gameUid 登录了几次(>1=该号在被反复重连) ====="
# 登录行不带 uid, 但 connected 事件带 key_id; 用"已连接 host:port"按端口粗分
$J | grep '已连接' | sed 's/.*elexapp.com:\([0-9]*\).*/\1/' | sort | uniq -c | sort -rn
echo

echo "===== 5) 近2分钟原始日志(看一轮轮询能走多远) ====="
journalctl -u cok-console --no-pager --since -2min | tail -30
