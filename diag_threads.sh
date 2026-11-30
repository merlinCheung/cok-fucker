#!/bin/bash
# 只读定位: cok console 进程里每个线程(comm)现在卡在哪个内核调用(wchan)。
# 不装任何东西, 不动服务。重点看名字带 361541086002219 的轮询线程。
PID="$(pgrep -f 'cok console' | head -1)"
echo "PID=$PID  now=$(date '+%F %T')"
echo "进程已运行: $(ps -o etime= -p "$PID" | tr -d ' ')"
echo
echo "== 线程 comm / wchan / state =="
printf "%-10s %-34s %-22s %s\n" TID COMM WCHAN ST
for t in /proc/$PID/task/*; do
  tid="$(basename "$t")"
  comm="$(cat "$t/comm" 2>/dev/null)"
  wchan="$(cat "$t/wchan" 2>/dev/null)"
  st="$(awk '{print $3}' "$t/stat" 2>/dev/null)"
  printf "%-10s %-34s %-22s %s\n" "$tid" "$comm" "$wchan" "$st"
done
echo
# ⚠️ Linux 线程名(comm)最多 15 字符, "cok-web-engine-" 刚好占满 ⇒ uid 被截掉,
#    无法按 uid 区分。所以把**所有** cok-web-engine- 线程的内核栈都打出来。
echo "== 所有 cok-web-engine- 线程的内核栈(定位死等位置) =="
for t in /proc/$PID/task/*; do
  comm="$(cat "$t/comm" 2>/dev/null)"
  case "$comm" in
    cok-web-engine*|cok-bag*|cok-initial*)
      tid="$(basename "$t")"
      wchan="$(cat "$t/wchan" 2>/dev/null)"
      echo "--- TID $tid ($comm)  wchan=$wchan ---"
      cat "$t/stack" 2>/dev/null || echo "(无权限读 stack)"
      ;;
  esac
done
echo
echo "== 本进程到游戏服的 TCP 连接(非 127.0.0.1) =="
ss -tnp 2>/dev/null | grep "pid=$PID" | grep -v '127.0.0.1' || echo "(没有到外部的连接)"
