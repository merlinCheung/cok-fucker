#!/usr/bin/env python3
"""一键从真机抓取 COK 渠道账号并入库。

把"手机当凭据载体, PC 当大脑"这一步固化成命令:
手机里**当前登录**的 COK 渠道账号(OPPO / 果盘 / 小七 / …) 都能
在 PC 上一条命令抽出来, 补全公共字段后写进账号库。

数据来源(全部从游戏自己的 SharedPreferences 读, 不需要密码):
    /data/data/<包名>/shared_prefs/
        Cocos2dxPrefsFile.xml        → platformUid / game_uid / account_uuid /
                                        device_uid / buildcode / theSignCode /
                                        account_ip / account_port / account_zone
        com.nearme.gamecenter.open.xml → roleName (roleid == platformToken 时)
        COK_GAMEUID.xml               → 备用 gameUid

处理流程:
    1) `adb devices` 选第一台在线设备(支持 -s <serial> 指定)
    2) `pm list packages` 列出所有 COK 渠道包
    3) 对每个包:
        a. 读 Cocos2dxPrefsFile.xml →  current account
        b. 读 COK_GAMEUID.xml  →  gameUid 备用
        c. 读 open.xml  →  roleName
        d. 如果有 original_account_game_uid →  上一个账号(也抽出来)
    4) 用 cok_accounts.save_account 入库(公共字段由模板自动补)
    5) 打印每个号的入库结果

用法:
    python3 cok_pull_device.py                       # 抓所有包的所有号
    python3 cok_pull_device.py -p com.hcg.cok.nearme.gamecenter
    python3 cok_pull_device.py --serial 3e61bd21
    python3 cok_pull_device.py --no-save             # 只导出不入库
    python3 cok_pull_device.py --json                # JSON 输出
    python3 cok_pull_device.py --owner boss          # 指定 owner

依赖:
    - adb 在 PATH 里, 或者设 ADB 环境变量
    - 手机已 root (su 可用) 且打开 USB 调试
    - 手机上已登录目标 COK 账号(游戏在跑或切到后台都行)

设计要点:
    * 不调用 cok_emu_login 的"输密码登录"流程 —— 我们只**抽**已有的凭据,
      不会顶掉手机连接, 不需要密码, 不会触发游戏服同账号互踢。
    * 公共字段(baseActiveKey / device_info 等)由 cok_accounts.save_account
      走 template_account() 自动补, 调用方不需要关心。
    * pf 候选由 cok_account.pf_candidates() 从包名推导, 留给 probe_pf
      在真正登录时实测(默认不自动 probe, 避免顶号)。
"""
# --- 包自举: 让本文件既能 `python3 cok/core/xxx.py` 直接跑, 也能被平铺 import ---
import os as _os
import sys as _sys

_PKG_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _os.path.isdir(_PKG_ROOT) and _PKG_ROOT not in _sys.path:
    _sys.path.insert(0, _PKG_ROOT)
_CORE = _os.path.join(_PKG_ROOT, "core")
if _os.path.isdir(_CORE) and _CORE not in _sys.path:
    _sys.path.insert(0, _CORE)

import argparse
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

ADB = os.environ.get("ADB", "")
if not ADB:
    for cand in (
        os.path.join(os.environ.get("ANDROID_SDK", os.path.expanduser("~/Library/Android/sdk")),
                     "platform-tools", "adb"),
        "/usr/local/bin/adb",
        "/opt/homebrew/bin/adb",
        "adb",
    ):
        if os.path.basename(cand) == "adb" and (
            os.path.isfile(cand) or subprocess.run(
                ["which", cand], capture_output=True, text=True).returncode == 0
        ):
            ADB = cand
            break

#: COK 渠道包匹配: com.hcg.cok.<渠道>.<包后缀> 或 com.hcg.cok.<渠道>
PKG_PATTERN = re.compile(r"^com\.hcg\.cok\.[a-z0-9_]+(\.[a-z0-9_]+)?$")


def adb(*args, serial=None, timeout=30, check=False):
    cmd = [ADB]
    if serial:
        cmd += ["-s", serial]
    cmd += list(args)
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError("adb %s 失败: %s" % (" ".join(args), p.stderr.strip()))
    return p.stdout.replace("\r", "")


def sh(cmd, serial=None, timeout=30, check=False):
    """在设备上跑 shell, 自动包 su -c (root 读 /data/data)。"""
    # 用 json.dumps 转义引号, 避免命令拼接出错
    return adb("shell", "su -c %s" % json.dumps(cmd), serial=serial,
               timeout=timeout, check=check)


def list_devices():
    """返回在线设备 serial 列表。"""
    out = adb("devices", timeout=10)
    devices = []
    for line in out.splitlines()[1:]:
        if "\tdevice" in line or line.strip().endswith("device"):
            serial = line.split()[0]
            if serial and serial != "List":
                devices.append(serial)
    return devices


def list_cok_packages(serial=None):
    """列出设备上所有 COK 渠道包。"""
    out = adb("shell", "pm list packages", serial=serial, timeout=20)
    pkgs = []
    for line in out.splitlines():
        line = line.strip()
        if not line.startswith("package:"):
            continue
        pkg = line.split(":", 1)[1].strip()
        if PKG_PATTERN.match(pkg):
            pkgs.append(pkg)
    return pkgs


def _channel_of(pkg):
    """从包名推渠道段: com.hcg.cok.<渠道>.<包> -> <渠道>"""
    parts = (pkg or "").split(".")
    if len(parts) >= 4 and parts[0] == "com" and parts[1] == "hcg":
        return parts[3]
    if len(parts) >= 3 and parts[0] == "com" and parts[1] == "hcg":
        return parts[2]
    return "nearme"


def _pf_candidates(pkg):
    """pf 候选(包名推导)。真正的 pf 要靠 probe_pf 实测。"""
    chan = _channel_of(pkg)
    parts = (pkg or "").split(".")
    seg = parts[3] if len(parts) >= 4 else chan
    out = []
    for c in ("cn_%s" % chan, chan, "cn_%s" % seg, seg,
              "cn1", "cn_cn1", "elextech", "cn_elextech"):
        if c and c not in out:
            out.append(c)
    return out


def _pf_of(pkg):
    """该包实际使用的 pf 值。

    大多数渠道是 "cn_<渠道段>"(nearme -> cn_nearme, ewanqf -> cn_ewanqf),
    但**官方 cn1 包是个例外**: 它自己的 LoginCommand 里 pf 就是 "cn1"
    (真机 trace: `pf: cn1`), 不是 "cn_cn1"。
    """
    chan = _channel_of(pkg)
    if chan == "cn1":
        return "cn1"
    return "cn_" + chan


def read_prefs(pkg, name, serial=None):
    return sh("cat /data/data/%s/shared_prefs/%s" % (pkg, name), serial=serial)


def parse_xml_strings(text):
    """解析 SharedPreferences XML 里的 <string name="k">v</string> / <int .../>"""
    out = {}
    if not text:
        return out
    for m in re.finditer(r'<string name="([^"]+)">(.*?)</string>', text, re.S):
        k, v = m.group(1), m.group(2)
        v = (v.replace("&quot;", '"').replace("&amp;", "&")
              .replace("&lt;", "<").replace("&gt;", ">")
              .replace("&apos;", "'").replace("&#39;", "'"))
        out[k] = v
    for m in re.finditer(r'<int name="([^"]+)" value="([^"]*)"', text):
        out[m.group(1)] = m.group(2)
    for m in re.finditer(r'<long name="([^"]+)" value="([^"]*)"', text):
        out[m.group(1)] = m.group(2)
    for m in re.finditer(r'<boolean name="([^"]+)" value="([^"]*)"', text):
        out[m.group(1)] = m.group(2)
    return out


def _parse_role_info(openxml):
    """从 com.nearme.gamecenter.open.xml 解出 roleName / roleid。"""
    if not openxml:
        return {}
    m = re.search(
        r'<string name="gcsdk_tag_local_role_info">(.*?)</string>',
        openxml, re.S)
    if not m:
        return {}
    raw = m.group(1)
    try:
        return json.loads(raw.replace("&quot;", '"'))
    except Exception:  # noqa: BLE001
        return {}


def extract_one(pkg, serial=None):
    """从设备抽出一个包的全部账号(当前 + 上一个)。

    返回 list[(kind, acc)]: kind="current"|"previous", acc 是 save_account 能直接吃的凭据。
    """
    chan = _channel_of(pkg)
    cocos = parse_xml_strings(read_prefs(pkg, "Cocos2dxPrefsFile.xml", serial))
    gameuid_xml = parse_xml_strings(read_prefs(pkg, "COK_GAMEUID.xml", serial))
    open_xml = read_prefs(pkg, "com.nearme.gamecenter.open.xml", serial)
    role = _parse_role_info(open_xml)

    out = []

    # ---- 当前账号 ----
    # pfId 推断优先级:
    #   1. cocos 的 platformUid (形如 nearme:g1372...)  —— 权威
    #   2. cocos 的 original_account_uuid 里的 cok 前缀(不行)
    #   3. open.xml 的 roleid + 包名渠道段 拼成 pfId
    # 注意: pfId 是 "渠道段:token", 没有冒号的纯 token 不是 pfId
    # ⚠️ 官方 cn1 包是例外: 它**不发 pfId**(真机 LoginCommand 里 pfId 为空,
    #    身份靠 uuid + gameUid + deviceId), 所以别给它拼 "cn1:" ——
    #    拼上去服务端反而回 E002(2026-11-27 实测)。
    platform_uid = (cocos.get("platformUid") or "").strip()
    pf_id, platform_token = "", ""
    if ":" in platform_uid:
        pf_id = platform_uid
        platform_token = platform_uid.split(":", 1)[1]
    elif role.get("roleid"):
        platform_token = role["roleid"]
        pf_id = "%s:%s" % (chan, platform_token)

    game_uid = (cocos.get("game_uid") or "").strip()
    if not game_uid:
        for k in ("GAMEUID", "game_uid"):
            v = (gameuid_xml.get(k) or "").strip()
            if v and v.isdigit():
                game_uid = v
                break

    if game_uid:
        acc = {
            "packageName": pkg,
            "pf": _pf_of(pkg),
            "pfId": pf_id,
            "platformToken": platform_token,
            "pfCandidates": _pf_candidates(pkg),
            "gameUid": game_uid,
            "uuid": (cocos.get("account_uuid") or "").strip(),
            "deviceId": (cocos.get("device_uid") or "").strip(),
            "buildCode": (cocos.get("buildcode") or "").strip(),
            "signCode": (cocos.get("theSignCode") or "").strip(),
            "host": (cocos.get("account_ip") or "").strip(),
            "zn": (cocos.get("account_zone") or "").strip(),
        }
        try:
            acc["port"] = int(cocos.get("account_port") or 0) or 32231
        except ValueError:
            acc["port"] = 32231
        # roleName: roleid == platformToken 时才是当前角色的
        if role.get("roleName") and role.get("roleid") == platform_token:
            acc["roleName"] = role["roleName"]
        # 如果 pfId 没有冒号(平台没给 platformUid), 至少让 pfId 不为空字符串
        # 而是 "渠道段:token" 或 "渠道段:"
        # ⚠️ 官方 cn1 包例外: 它的 pfId 就是**空**(真机 LoginCommand 里 pfId 空白),
        #    拼 "cn1:" 会被服务端拒(E002)。留空才能登上去。
        if not pf_id and chan != "cn1":
            acc["pfId"] = "%s:" % chan
        out.append(("current", acc))

    # ---- 上一个账号(切换过角色才会有) ----
    prev_uid = (cocos.get("original_account_game_uid") or "").strip()
    if prev_uid and prev_uid != game_uid:
        prev = {
            "packageName": pkg,
            "pf": _pf_of(pkg),
            "pfCandidates": _pf_candidates(pkg),
            "gameUid": prev_uid,
            "uuid": (cocos.get("original_account_uuid") or "").strip(),
            "deviceId": (cocos.get("device_uid") or "").strip(),
            "buildCode": (cocos.get("buildcode") or "").strip(),
            "signCode": (cocos.get("theSignCode") or "").strip(),
            "host": (cocos.get("original_account_ip") or
                     cocos.get("account_ip") or "").strip(),
            "zn": (cocos.get("original_account_zone") or
                   cocos.get("account_zone") or "").strip(),
            "isPrevious": True,
        }
        try:
            prev["port"] = int(cocos.get("original_account_port")
                               or cocos.get("account_port") or 0) or 32231
        except ValueError:
            prev["port"] = 32231
        # 平台 token: 当前 platformUid 不等于 prev_uid 对应的 token, 用 roleid 兜底
        if role.get("roleid") and role.get("roleid") != platform_token:
            prev["platformToken"] = role["roleid"]
            prev["pfId"] = "%s:%s" % (chan, role["roleid"])
            if role.get("roleName"):
                prev["roleName"] = role["roleName"]
        if not prev.get("pfId") and chan != "cn1":
            prev["pfId"] = "%s:" % chan
        out.append(("previous", prev))

    return out


def pull(serial=None, packages=None, save=True, owner=None, verbose=True):
    """主流程: 抽设备 → 入库 → 返回结果。

    返回 dict: {
        "serial": str,
        "packages": [str],
        "accounts": [{"kind": "current"|"previous", "pfId":, "gameUid":,
                       "roleName":, "saved": bool, "key":, "err":}, ...],
    }
    """
    if not ADB:
        raise SystemExit("[!] 找不到 adb, 请设 ADB 环境变量或把 platform-tools 加进 PATH")
    serial = serial or (list_devices()[0] if list_devices() else None)
    if not serial:
        raise SystemExit("[!] 没有在线设备, 请插上手机或启动模拟器")

    pkgs = packages or list_cok_packages(serial)
    if not pkgs:
        raise SystemExit("[!] 设备上没找到 COK 渠道包 (com.hcg.cok.*)")

    results = {"serial": serial, "packages": pkgs, "accounts": []}
    for pkg in pkgs:
        if verbose:
            print("[*] 包: %s" % pkg)
        try:
            extracted = extract_one(pkg, serial)
        except Exception as e:  # noqa: BLE001
            if verbose:
                print("  [!] 读取失败: %s" % e)
            continue
        if not extracted:
            if verbose:
                print("  - 没找到账号凭据(没登过?)")
            continue
        for kind, acc in extracted:
            if not acc.get("gameUid"):
                continue
            label = acc.get("roleName") or acc["gameUid"]
            if verbose:
                print("  - [%s] gameUid=%s pfId=%s role=%s"
                      % (kind, acc["gameUid"], acc.get("pfId"), label))
            entry = {
                "kind": kind,
                "pfId": acc.get("pfId"),
                "gameUid": acc["gameUid"],
                "roleName": acc.get("roleName"),
                "packageName": pkg,
            }
            if save:
                try:
                    import cok_accounts
                    key = cok_accounts.save_account(
                        acc, label=label, owner=owner)
                    entry["saved"] = True
                    entry["key"] = key
                    if verbose:
                        print("    -> 已入库 %s (owner=%s)"
                              % (key, owner or "(未指定)"))
                except Exception as e:  # noqa: BLE001
                    entry["saved"] = False
                    entry["err"] = str(e)
                    if verbose:
                        print("    -> 入库失败: %s" % e)
            else:
                entry["saved"] = False
                entry["acc"] = {k: v for k, v in acc.items()
                                if k != "pfCandidates"}
            results["accounts"].append(entry)
    return results


def main():
    ap = argparse.ArgumentParser(
        description="一键从真机抓取 COK 渠道账号并入库")
    ap.add_argument("-s", "--serial", help="指定设备 serial(默认第一台在线)")
    ap.add_argument("-p", "--package", action="append",
                    help="只抓指定包(可多次); 默认所有 COK 包")
    ap.add_argument("--no-save", action="store_true",
                    help="只导出, 不写进账号库")
    ap.add_argument("--owner", help="账号归属用户名(多用户隔离)")
    ap.add_argument("--json", action="store_true", help="JSON 输出")
    args = ap.parse_args()

    res = pull(serial=args.serial, packages=args.package,
               save=not args.no_save, owner=args.owner, verbose=not args.json)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    n_saved = sum(1 for a in res["accounts"] if a.get("saved"))
    print("\n=== 汇总 ===")
    print("设备: %s" % res["serial"])
    print("包数: %d" % len(res["packages"]))
    print("账号: %d (入库 %d)" % (len(res["accounts"]), n_saved))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())