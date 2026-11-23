# 手机 COK 渠道账号 → 账号库：一键抓取 (落成经验)

一句话：手机连电脑 + 开 USB 调试 + root，一条 `make pull` 把当前登录的所有 COK 渠道账号抽进账号库，不需要密码，不顶号。

## 前提条件

1. 手机已 root（`su` 可用）
2. 手机开启 USB 调试，电脑已信任
3. `adb` 在 PATH 里，或设 `ADB` 环境变量（Mac 上可用 `adb devices` 看到设备）
4. 游戏账号已在手机上登录过（游戏可在前台或后台）

## 一条命令

```bash
cd /Users/a1234/workspace/me/cok

# 抓所有 COK 渠道包，入库到 boss 名下（推荐）
make pull --owner boss

# 只导出看看，不入库
make pull --no-save

# 只抓指定包（可重复 -p）
make pull -p com.hcg.cok.nearme.gamecenter

# JSON 输出（给上层程序消费）
make pull --json
```

等价原命令：
```bash
python3 -m cok pull-device --owner boss
```

## 抓什么 / 存什么

从设备读取的文件（全部只读，不修改）：

| 文件 | 取的字段 | 用途 |
|---|---|---|
| `Cocos2dxPrefsFile.xml` | `platformUid` / `game_uid` / `account_uuid` / `device_uid` / `buildcode` / `theSignCode` / `account_ip` / `account_port` / `account_zone` / `original_account_*` | 平台身份 + 游戏身份（权威来源） |
| `COK_GAMEUID.xml` | `GAMEUID` / `game_uid` | gameUid 兜底 |
| `com.nearme.gamecenter.open.xml` | `gcsdk_tag_local_role_info` (`roleid`, `roleName`) | 渠道角色名，`roleid` 兜底平台 token |

存入 `cok/data/accounts/<gameUid>.json`，字段与现有账号库完全一致（`pfId`, `platformToken`, `gameUid`, `uuid`, `deviceId`, `buildCode`, `signCode`, `host`, `port`, `zn`, `roleName`, `label`），公共字段（`baseActiveKey` / `signCode` / `device_info` 等）由 `cok_accounts.save_account` 的 `template_account()` 自动补齐。

## pfId 推导（重要）

`pfId` 优先级：
1. `platformUid`（形如 `nearme:g1372797742670953701`）→ 直接当 `pfId`
2. 否则用 `roleid` + 包名渠道段拼成 `ewanqf:<roleid>`
3. 否则留空 `渠道段:`（后续登录时再 `probe_pf` 实测）

**pf 字段由服务端校验**，2026-10-29 实测填错直接 E002。本脚本**不自动登录实测 pf**（避免顶掉手机连接），pf 候选由包名推导存入 `pfCandidates`，等 PC 上真正登录时再 `probe_pf` 确定。

## 上一个号也能抓

游戏切过号后 `original_account_game_uid` / `original_account_uuid` / `original_account_ip` 还留在 prefs 里，会一起被抽出来（`kind=previous`），无需密码就能恢复历史号。

## 注意事项

- **同账号只允许一个连接**：手机游戏在线时 PC 连会被服务端主动关。抓取本身只读 prefs，不连游戏服，不会顶号。
- **owner 隔离**：平台模式下每个号归属一个用户名，不传 `--owner` 时归属为空，网页控制台里看不到该用户号；建议固定 `--owner boss`。
- **已存在的号**：`save_account` 会合并（新值覆盖旧值，空字符串不会盖掉已有真值），重复抓取是安全的。
- **没找到包**：检查 `adb devices` 能否看到手机，以及 `pm list packages` 里是否有 `com.hcg.cok.*`。

## 关联代码

- `cok/core/cok_pull_device.py` — 实现（`extract_one` / `pull`）
- `cok/__main__.py` — `pull-device` 子命令
- `cok/core/cok_accounts.py` — `save_account` / `template_account` / `probe_pf`
- `cok/core/cok_account.py` — `pf_candidates` / `load_account`（包名 → 渠道 / pf 推导）
