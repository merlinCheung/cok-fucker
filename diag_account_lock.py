#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""线上账号锁活体诊断: 以 flock 实测为准, 不信锁文件里的 pid 文本。

用法: python3 diag_account_lock.py [data_dir]
默认 data_dir = /root/cok-deploy/cok/data
"""
import errno
import fcntl
import glob
import os
import subprocess
import sys
import time


def flock_held(path):
    """这把锁现在是不是真的被别人占着? 以 flock 为准。

    返回 (held, note):
      held=True  -> 真有活进程持有 (非阻塞 LOCK_EX 拿不到)
      held=False -> 没人真占 (文件里即便写着 pid 也是残留)
    """
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as e:
        return None, "open 失败: %s" % e
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False, "空闲(flock 可立即获得)"
        except OSError as e:
            if e.errno in (errno.EACCES, errno.EAGAIN):
                return True, "被占用(flock 拿不到)"
            return None, "flock 异常: %s" % e
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def read_holder(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            raw = " ".join(f.read().split("\0")).strip()
        return raw or "(空)"
    except Exception as e:  # noqa: BLE001
        return "(读不出: %s)" % e


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError as e:
        return e.errno != errno.ESRCH


def main():
    data_dir = sys.argv[1] if len(sys.argv) > 1 else "/root/cok-deploy/cok/data"
    print("=" * 72)
    print("账号锁活体诊断  data_dir=%s  now=%s" % (
        data_dir, time.strftime("%Y-%m-%d %H:%M:%S")))
    print("=" * 72)

    locks = sorted(glob.glob(os.path.join(data_dir, ".cok-account-*.lock")))
    bare = os.path.join(data_dir, ".cok-account.lock")
    if os.path.exists(bare):
        locks.append(bare)
    if not locks:
        print("没找到任何锁文件 (%s/.cok-account-*.lock)" % data_dir)
    for p in locks:
        held, note = flock_held(p)
        holder = read_holder(p)
        tag = {True: "占用中", False: "空闲", None: "未知"}[held]
        print("\n[%s] %s" % (tag, os.path.basename(p)))
        print("    flock : %s" % note)
        print("    文件内容: %s" % holder)
        parts = holder.split()
        if parts and parts[0].isdigit():
            pid = int(parts[0])
            alive = pid_alive(pid)
            print("    文件记的 pid=%d -> 进程%s" % (
                pid, "还活着" if alive else "已经不在了(残留文本)"))
            if held and not alive:
                print("    ⚠️ flock 显示被占用, 但文件里的 pid 已不在 ->"
                      " 持有者是**另一个**活进程, 或锁被别的 fd 握着")
            if (not held) and alive:
                print("    ℹ️ flock 空闲, 但文件写着一个活 pid -> 残留文本,"
                      " 不影响(页面若据此报占用才是显示 bug)")

    print("\n" + "-" * 72)
    print("相关进程 (cok console / 扫描 / dump_bag):")
    try:
        out = subprocess.check_output(["ps", "-eo", "pid,etime,cmd"],
                                      text=True)
        for line in out.splitlines():
            low = line.lower()
            if ("cok" in low and ("console" in low or "scan" in low
                                  or "dump_bag" in low or "-m cok" in low)):
                print("    " + line.strip())
    except Exception as e:  # noqa: BLE001
        print("    ps 失败: %s" % e)

    print("\n" + "-" * 72)
    print("监听 8770 的进程:")
    for cmd in (["ss", "-ltnp"], ["netstat", "-ltnp"]):
        try:
            out = subprocess.check_output(cmd, text=True,
                                          stderr=subprocess.DEVNULL)
            for line in out.splitlines():
                if ":8770" in line:
                    print("    " + line.strip())
            break
        except Exception:  # noqa: BLE001
            continue
    print("=" * 72)


if __name__ == "__main__":
    main()
