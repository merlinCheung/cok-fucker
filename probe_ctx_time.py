#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""决定性实验: 引擎 ctx() 算出来的"游戏服时间"是不是比真实时间快了 8 小时。
不碰游戏服、不改任何东西。
"""
import os
import sys
import time

for cand in ("/root/cok-deploy/cok/core",
             os.path.join(os.path.dirname(os.path.abspath(__file__)), "cok", "core")):
    if os.path.isdir(cand):
        sys.path.insert(0, cand)
        break

now = time.time()
print("真实 UTC      :", time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(now)))
print("系统本地时间  :", time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(now)))
print("tzname        :", time.tzname, " altzone/h =", -time.altzone/3600 if time.daylight else -time.timezone/3600)

# 复刻 Daemon.ctx() 的算法: localtime(now + 8*3600)
lt = time.localtime(now + 8 * 3600)
print("ctx() 算的'游戏服时间' :", time.strftime("%Y-%m-%d %H:%M:%S", lt),
      " 小时=", lt.tm_hour)
print("ctx() 算的'今天'日期   :", time.strftime("%Y-%m-%d", lt))

# 修复后的算法: gmtime(now + 8*3600) —— 不受服务器时区影响
gt = time.gmtime(now + 8 * 3600)
print("修复后 gmtime 游戏服时间:", time.strftime("%Y-%m-%d %H:%M:%S", gt),
      " 小时=", gt.tm_hour)

real_bj = time.localtime(now)  # 系统已是 CST 的话, 这就是真实北京时间
print("真实北京时间(系统)     :", time.strftime("%Y-%m-%d %H:%M:%S", real_bj),
      " 小时=", real_bj.tm_hour)

print("\n[修复校验] gmtime 版 %s 真实北京时间"
      % ("== (正确!)" if gt.tm_hour == real_bj.tm_hour else "!= (仍不对)"))

diff_h = (lt.tm_hour - real_bj.tm_hour) % 24
print("\n引擎时间比真实系统时间快 %d 小时" % diff_h)
print("08:00 购买闸门判定: 引擎认为现在 %02d:%02d, %s"
      % (lt.tm_hour, lt.tm_min,
         "已过08:00=放行购买" if (lt.tm_hour*60+lt.tm_min) >= 480 else "未到08:00=跳过购买(!!)"))
