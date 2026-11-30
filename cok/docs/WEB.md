# COK 直连控制台(网页)

本地网页, 把直连能力的**监控**和**操作**都搬到浏览器里。
零新依赖(只用 Python 标准库), 复用 `cok_daemon.py` 的 watcher / extractor / 写操作实现。

---

## 启动

```bash
cd ~/workspace/me/cok

python3 cok_web.py --account-device                 # 默认 127.0.0.1:8770
python3 cok_web.py --account-device --open           # 启动后自动开浏览器
python3 cok_web.py --account-device --port 9000 \
    --webhook <URL> --webhook-type wechat            # 告警
python3 cok_web.py --account-device --persistent     # 常驻连接(实时, 但 App 会被踢)
```

启动后终端会打印带 token 的地址, 例如
`http://127.0.0.1:8770/?t=NEU_CFJaUCvx-ogmScbHKAnk`
(token 存在同目录 `.cok-web-token`, 首次访问后前端会存进 localStorage)。

| 参数 | 说明 |
|---|---|
| `--host` / `--port` | 监听地址与端口(默认 `127.0.0.1:8770`) |
| `--interval` | 轮询间隔秒(默认 **300**) |
| `--persistent` | 常驻连接; 默认是**按需短连接** |
| `--webhook` / `--webhook-type` | 告警推送(generic / wechat / dingtalk) |
| `--token` / `--no-token` | 访问鉴权(默认自动生成 token) |
| `--open` | 启动后打开浏览器 |

## ⚠️ 与 App 互斥(同账号只允许一个连接)

游戏服**同账号只允许一个连接**, 网页和 App 不能同时在线。
控制台默认走**按需短连接**: 每轮轮询连上 → 拉完数据 → **立刻断开**, 把账号还给 App。

进一步做了**让路检测**: 轮询前先看 App 是否在跑(`adb shell ps -A`),
App 在线就**整轮跳过**, 顶栏显示「App 在线, 已让出账号」。
所以可以边玩边看监控, 代价是 App 在线期间监控数据会滞后。

如果想实时监控而不玩 App, 加 `--persistent`(常驻连接, App 会被一直踢)。

### 账号锁(`cok_client.account_lock`)

同账号只允许一个连接, 所以所有对游戏服的操作都要走同一把锁:

* **跨进程** —— `flock` 跨进程生效, 网页 / 扫描脚本 / 采集脚本互斥
* **进程内可重入** —— 同**线程**嵌套取锁只加计数, 不重新 flock
  (flock 按 fd 生效, 同进程另开一个 fd 去 flock 会和自己冲突)

> ⚠️ **可重入只能按线程判定**(2026-10-25 修)。
> 计数是进程级的, 不分线程的话, 后台轮询线程会误以为自己拿到了独占权,
> 于是**和打怪线程同时连游戏服 → 服务端互踢** → 表现为打怪随机掉线
> (`连接被服务端关闭(已收 0/3 字节)`)。实测掉线间隔不规律(31 秒 ~ 176 秒),
> 一开始怀疑是服务端限流, 实际是自家人打架。
> 现在 `_LOCK_STATE` 里记了持有者的 thread id, 只有同线程才走计数,
> 别的线程老老实实去 flock —— 拿不到就抛 `AccountBusy`, 该轮跳过。

配套的三条:

| 现象 | 原因 | 处理 |
|---|---|---|
| 页面横幅误报「账号正被占用 · 当前持有: 41249 web-action」 | 网页自己的 daemon 持锁, `account_is_busy()` 把它算成外部占用 | `account_holder_info()` 记 holder 的 pid, 和本进程相同就不算 busy |
| 锁文件里留着已经不存在的占用者 | flock 释放了, 但文件里的 `pid purpose` 没清 | 释放时在**解锁之前**清空(注意 `ftruncate` 不重置 fd 偏移量, 要先 `lseek`) |
| 打怪期间顶灯显示「连接异常」 | 「账号正被占用」被写进了 `last_error` | 占用不是故障, 不写 `last_error`; 打怪时顶灯优先显示「自动打怪中」 |

排查这类问题时**先排除自家人打架**, 再怀疑服务端:
`lsof -p <网页PID> | grep cok-account` 看有没有真持有者,
再从外部进程 `flock(LOCK_EX|LOCK_NB)` 探一次 —— 拿得到就是没人真占着。

### ⚠️⚠️ 同账号开第二条连接 = **新的赢, 旧的被踢**(2026-11-16 服务器实测)

服务器上拿同一个号开两条连接, 实测:

```
A login ok key_id= 78
B login ok key_id= 88          <- 第二条连接登录成功
A ping after B login: ERR CokError 连接被服务端关闭（已收 0/3 字节）
B ping after B login: OK
```

⇒ **服务端只保留最新的一条连接**。于是任何"再连一次同账号"的动作
(轮询重连 / 页面点一下按钮 / `_ensure_client()` 发现 client 是 None 就重连)
都会把**正在跑的那条**(比如自动打怪)踢掉。

2026-11-16 服务器上的真实故障链(日志逐条对上):

| 时刻 | 事件 |
|---|---|
| 12:43:06 | 开始自动打怪(猎人自己那条连接) |
| 12:44:02 | 网页侧又连了一次同账号 → **猎人被踢** → 自动重连 |
| 12:44:07 | 网页侧**再次**连同账号 → 刚重连好的猎人又被踢 |
| 12:52:01 | 第三次被踢 → 重连次数用尽 → 「连接断开, 已自动停止」 |

⇒ **修法(三层闸门)**:

1. **协议层硬闸门**(`cok_client`): 进程内同一账号同时只允许**一条活连接**,
   第二条直接抛 `AccountBusy` —— 绝不让服务端去踢我们自己的连接。
   (连接是不是"还活着"用 `select` + `MSG_PEEK` 判: 对端已发 FIN 的算死,
   允许重连。)
2. **引擎层让路**(`cok_engine._account_connection_owner`): 猎人/扫描占着账号时,
   轮询、手动操作、重连一律跳过, 并给出"自动打怪正占着这个账号"的提示。
3. **顺序修正**: 「停止打怪」必须**先停猎人再连游戏服** —— 反过来会先建一条
   新连接, 把猎人那条踢掉(表现是"点停止 → 猎人报连接被服务端关闭")。

配套两条韧性改动:

* **重连次数 2 → 6, 且退避重试**(2/4/6/8/10/12 秒)。被踢的常见原因是
  "手机上的游戏 App 又登录了", 立刻重连只会再被踢一次; 退避等一等,
  对方的连接可能已经自己断了, 猎人就能自己活过来。
* **被踢时带诊断信息**: 这条连接活了多久 / 发了多少请求。
  * 刚连上几秒就被踢 ⇒ 一定有**别的连接**在抢(手机 App / 另一个控制台)
  * 跑了十几分钟被踢 ⇒ 更可能是服务端自己的策略或请求量限制

### ⚠️⚠️ 猎人跑完**必须关连接**, 否则网页「重连」被自己拦下(2026-11-16 线上反馈)

现场反馈: **所有连接都已经断开了, 点「重连」还是提示"账号正被占用"**。

根因: 猎人**自己跑完**(达到目标次数 / 自然结束)时, 引擎只还了跨进程账号锁,
**没关它那条连接** —— socket 还开着, 还登记在进程内的
「同账号只允许一条活连接」登记表里 ⇒ 网页想重连同一个账号时,
被**自己进程的登记表**拦下 ⇒ 报"被占用"。

修法(两条都要):

1. `emit("done"/"stopped")` 里立刻 `self._close_hunter_client()`
   —— 手动停止那条路(`_hunter_stop`)本来就会关, 漏掉的是"自己跑完"这条路。
2. 兜底: `_close_stale_hunter_client()` —— 建连接前先清掉
   "猎人已结束、但连接还挂着"的残留。**猎人还在跑时绝不能关**
   (那是它正在用的连接)。

> ⚠️ 写这类"进程内互斥"时要想清楚**谁负责释放**:
> 光有"拒绝第二条"的闸门、不管第一条什么时候死, 就会出现
> "所有人都断开了, 但谁也连不上"的死锁。

### ⚠️⚠️ flock 是**按 fd** 生效的 —— 同进程不同线程也会互相挡住(2026-11-16)

现场反馈: **所有连接都已经断开了, 点「重连」还是提示"账号正被占用"**。

上一节解决的是"猎人跑完没关连接"; 这一节是**另一个**独立原因, 而且
**只有在没有任何连接时才会出现**, 所以极易误判成"锁没释放"。

根因: `flock` 绑在 **open file description** 上, **同进程用另一个 fd 再 flock
一样会失败**。于是:

```
后台轮询线程:  with account_lock(purpose="web-poll"):   ← 拿锁做一轮同步(1~3 秒)
用户点「重连」: with account_lock(purpose="web-action"): ← 另一个 fd → 抢不到
              → AccountBusy → 页面显示「账号正被占用」
```

持有者其实就是**网页自己**的后台轮询线程, 而且是**瞬时**的(轮询一轮就还)。
所以正确做法是**退避重试**, 不是直接失败。

修法: 新增 `cok_client.account_lock_retry(timeout, purpose, key)`:

| 持有者 | 行为 | 为什么 |
|---|---|---|
| **本进程**的短时占用(`web-poll`) | 退避重试(0.3s → 1.2s 封顶), 直到拿到锁 | 它马上就还, 等一下就行 |
| **本进程**的长时独占(`auto-hunt` / `scan-world`) | **立刻**失败 + 明确提示 | 等也没用, 要先让路 |
| **别的进程** | **立刻**失败 | 不能让用户干等 |

判据是 `cok_client.holder_is_transient_self(key)`:
读锁文件里的 `pid purpose`, pid 等于本进程 = 自家人;
再按 purpose 区分"瞬时"和"长时独占"。

用到的地方:

* `Engine.action()` 的 web-action 锁(点「重连」/ 手动操作)
* `Engine._hunter_start()` 的 auto-hunt 锁(点「开始自动打怪」)

> ⚠️ `account_lock(timeout=N)` 的语义**不能改** —— `timeout=0.0` 的调用方
> (比如后台轮询)是故意"拿不到就立刻跳过本轮"的, 改了会让轮询干等。
> 所以另开一个 `account_lock_retry`, 只在"必须拿到锁才行的操作路径"上用。

### ⚠️⚠️⚠️ 平台模式的「无主运行时」= 同一个号开出两条连接(2026-11-16, 打怪被踢的真凶)

这是"开启打怪后自动停止"的**最终根因**, 前两层闸门都没堵住它。

现场(服务器日志, 15:17~15:18):

```
15:17:19  已连接 txaia-cok.elexapp.com:32181   <- 网页自己的连接(无主运行时建的引擎)
15:18:00  已连接 txaia-cok.elexapp.com:32181   <- 自动打怪的连接(同一个游戏账号!)
15:18:41  网页那条开始发请求(cmd.ping + 一堆 watcher)
15:18:42  猎人那条: 「连接被服务端关闭（已收 0/3 字节）」
```

两条连接**同时活着**。查下去有三条独立成因, 每条都要堵:

| # | 成因 | 修法 |
|---|---|---|
| 1 | `PlatformManager.get("")` = **未登录的请求**也会建运行时。它是"无主"的, 账号锁**不带 owner 前缀**, 和真正用户那个引擎的锁**是两把** ⇒ 互相看不见 | 平台模式下 owner 为空 = 没人登录 ⇒ **不建运行时**(`get()` 返回 None) |
| 2 | 无主运行时加载的是**遗留全局** `.parallel` / `.active`(**不带 owner**), 于是把 boss 的号也拉起来跑 | 1 堵住 |
| 3 | `CokClient.connect(force=True)` 原来只是**跳过**检查, 自己那条照样建 ⇒ 和别人的那条**并存** | force = **接管**: 先 `close()` 掉同账号的另一条, 再建自己的 |

> ⚠️ 关键认知: **进程内连接登记表的 key 是 `gameUid@host:port`, 不带 owner**
> ⇒ 它天然是"一个游戏账号一条连接"的全局约束。
> 所以**引擎之间**、**用户之间**只要碰同一个游戏号, 都必须在这张表上撞车。
> 锁的 owner 命名空间是给"跨进程"用的, 不能拿来当"同进程内互斥"。

连带修掉的两个小毛病:

* **锁的持有者以 flock 为准**: 持有者进程被 kill / 脚本被 `timeout` 杀掉时,
  锁早就随进程退出释放了, 但锁文件里还留着 `12345 web-poll` ——
  页面据此显示「账号正被占用 · 当前持有: 12345 web-poll」, 极具误导性。
  现在 `account_holder()` 先探一次 flock: 拿得到 = 没人占着 = 返回空。
* **平台的「未登录」请求不再有副作用**: 以前点一下登录页就会把引擎拉起来。

### ⚠️ 找不到这个等级的怪时**别空转**(2026-11-16)

服务器实测: 设了 30 级, 但世界上没有 30 级的怪 —— 旧逻辑每 2 秒发一次
`res.tile.find`, 7 分钟打了 150 次找怪请求, 既浪费又容易招来服务端掐线。

现在:

* 连续找不到 → **退避**(2 → 5 → 10 → 20 → 30 秒)
* 页面显示**服务端当前最高可打等级**(`autoQueue.levelMaxMonster`),
  设到上限时提示"你要的等级世界上可能还没刷出来"

## 账号从哪来(可以完全不插手机)

账号有两个来源, 按优先级:

| 来源 | 说明 |
|---|---|
| **设备 SharedPreferences** | 最新最准。`cok_account.load_account()` 从 App 的 prefs 读 pfId / gameUid / deviceId / uuid / signCode / buildCode / host / port |
| **内置 ACCOUNT** | `cok_client.ACCOUNT` —— 从线上登录请求复原的凭据。**signCode 是由 APK 签名证书静态派生的**(`md5(hex(java_hashcode(certDER)) + "." + certDER.hex())`), 所以**不依赖设备也能登录** |

2026-10-25 实测: 手机完全没插(adb 扫不到), 用内置凭据直连游戏服
**登录成功**, 7 项监控 + 25 个队列 + 体力全部正常拉到。

设备读不到时页面顶部会显示「当前使用内置凭据」横幅, 数据照常可用;
设备插回来后点一次「立即刷新」会自动优先用设备里的最新账号。

> ⚠️ 设备读账号时 **`load_account()` 不抛异常, 只返回空/残缺 dict**
> (adb 的报错文本里没有 SharedPreferences XML)。
> 所以必须自己校验必需字段, 否则会拿着空账号去连游戏服,
> 报成极具误导性的"连接被服务端关闭"。

> ⚠️ `cok_web.py` 的 `--host/--port` 是**网页监听地址**,
> 游戏服地址用 `--game-host/--game-port`(默认 `txaia-cok.elexapp.com:32231`)。
> 早期两者混用, 导致控制台连自己 —— 设备账号自带 host 才掩盖住这个问题。

## 多账号(账号库)

页头右上角的账号下拉框可以随时切换账号; 旁边三个按钮:
`⏻` 后台运行(不在看这个号也继续轮询/守护) / `＋` 从手机添加 / `－` 删除。

### 账号库长什么样

```
protocol/
  accounts/
    <gameUid>.json      每个账号一份凭据(完整凭据, 不是残缺片段)
    .active             当前选中的账号 id(纯文本一行)
  data/
    <gameUid>/          该账号自己的运行时数据(坐标索引 / 扫描历史 / 导出表)
```

账号 id 一律用 **gameUid**(服务端唯一), 不用显示名 —— 显示名可以重名/改名。
每个账号的数据目录互相隔离, 换号不会覆盖上一个号的坐标索引。

### 命令行

```bash
cd protocol
python3 cok_accounts.py ls                 # 列出账号库(带 * 的是当前)
python3 cok_accounts.py add --label 小号一  # 从设备读当前账号入库
python3 cok_accounts.py use <uid-guopan> # 切换当前账号
python3 cok_accounts.py rm  <uid-guopan> # 删除
python3 cok_accounts.py label <uid-guopan> "果盘包"
```

`add --from <文件路径>` 可以从一份 JSON 凭据文件入库。

### 从手机添加(多个渠道包)

手机装了几个渠道客户端就有几个号。「＋」按钮会**一次把设备上所有 COK 包
的账号都加进来**(不需要一个个点), 加完在下拉框里选。

```bash
python3 cok_account.py --list                      # 列出设备上的 COK 包
python3 cok_account.py -p com.hcg.cok.nearme.gamecenter   # 读某个包的账号
```

### 🔑 用果盘账号密码登录(纯 PC, 不用手机/root/模拟器)

顶部账号徽章上的 **🔑** 按钮 → 填果盘账号 + 密码 → 提交。**不需要任何安卓环境**。

三跳(2026-10-29 全部实测通过):

| 跳 | 做什么 | 产物 |
|---|---|---|
| 1 | 果盘 HTTP(`userapi.guopan.cn/gamesdk/140514`, XXTEA+protobuf): 取 salt → `MD5(salt+密码)` → 登录 | **pfId**(如 `ewanqf:<platformToken>`) |
| 2 | 游戏服 HTTP `gameservice/getserverlist.php`(**按 pfId 解析角色**, 与设备 uuid 无关) | **gameUid / 账号 uuid / 区服 / buildCode / 角色名** |
| 3 | 组装凭据 → 账号库 | 页面下拉里直接切过去用 |

> **关键结论**: 拿到 `pfId` 就等于拿到该账号的**全部**游戏服凭据 ——
> 游戏服会主动把正确的 `uuid` 发给你(所以 uuid 绑的是**账号**不是设备),
> `deviceId` 可以随便填。⇒ **接管"别人在别的设备玩过的旧号"是可行的**。

命令行同样可用:

```bash
# 账号密码 -> 完整可直连凭据(写文件)
python3 cok_channel_login.py <果盘账号> <密码> --make-account /tmp/acct.json

# 顺便入库(归属某个用户名)
python3 cok_channel_login.py <果盘账号> <密码> --make-account --save --label 小号A --owner alice

# 只验证协议(离线回放抓包, 不需要账号/网络)
python3 cok_channel_login.py --selftest
```

工具:

| 文件 | 作用 |
|---|---|
| `cok_channel_login.py` | 果盘渠道协议(XXTEA+protobuf)+ 小号命令族(subcmd 25/37/39/43) |
| `cok_gamesvc.py` | `getserverlist.php` 客户端(**sig 算法**) |
| `test_pfid_rebuild.py` | 回归: 每个号能否**只凭 pfId** 重建凭据并登录 |

> ⚠️ nearme/OPPO 渠道的 pfId 仍拿不到(OPPO SDK 原生 + 风控), 只能用**账号密码**的果盘渠道;
> 果盘账号已经玩过 COK 的号可以直接接管, **没玩过的**需要先在游戏里开号。

### ⚠️ 坑四: 脱敏占位符会把模块**整个打死**(2026-11-12)

页面报 **「渠道登录模块未加载(cok_channel_login.py 缺失或导入失败)」** 时,
**不要去查 APK 里文件在不在** —— 文件在, 是**文件本身有问题**。

2026-11-12 的真因: 公开仓库脱敏时把 `signCode` 占位符写成了**没闭合的字符串**

```python
"signCode": "<果盘渠道公共 signCode(32 位 hex)>,   # ← 少一个右引号
```

→ `SyntaxError: EOL while scanning string literal`
→ `import cok_channel_login` **整个模块导不进来**
→ `cok_web.py` 的 `except Exception: channel = None` 把异常**静默吞掉**
→ **PC 和安卓一起挂**, 而且只给一句"模块未加载", 完全查不到哪一行炸了。

现在改成三件事一起做:

1. **错误信息带真实原因**: `cok_web.CHANNEL_IMPORT_REASON` 保留 traceback,
   页面直接显示 `SyntaxError: ...`, 不用再猜。
2. **占位符当假值处理**: `cok_accounts.is_placeholder()` 认出 `<...>` 形态,
   `template_account()` 一律**清空**它 —— 占位符不是凭据, 拿它发包,
   服务端会丢弃所有加密指令(表现是"登录成功但界面全空")。
3. **公共字段从账号库/缓存取真值**: `baseActiveKey` 是协议级公共字段
   (实测所有账号同值), 真值来源优先级:
   **本地缓存 `data/public-fields.json` → 账号库 → 模板**(模板里是占位符, 不可用)。
   学到真值就写进缓存, 账号删了也不丢。

### ⚠️ 渠道 `signCode` 不能写死(渠道包会换证书)

`signCode = md5(hashCode(certDER) + "." + hex(certDER))`, 只跟**渠道包的签名证书**有关。
实测 66手游包(`com.hcg.cok.ewanqf.guopan`)**2026-11-10 更新后证书就换了**,
`signCode` 从 `76ea103d...` 变成 `84869a86...` —— 写死的值一过期就登不上。

所以 `CHANNEL_TEMPLATE["signCode"]` 留空, 运行时由
`cok_channel_login._resolve_sign_code(packageName, fallback, pf)` 从账号库取真值,
取值顺序 **同 packageName → 同 pf 渠道 → 任意账号(兜底)**(同档内按入库时间取最新)。
取到的是哪一档会记进账号的 `signCodeSource` 字段, 排查时一眼可见。

⚠ **空 signCode 会把账号判成"凭据不完整", 直接连不上** —— 所以兜底那一档也要给,
不能"找不到就算了"。

⚠ 配套的坑: `cok_accounts.save_account()` 合并时, **空字符串不能覆盖已有真值**。
渠道导入的账号带着模板里的空 signCode, 一旦覆盖掉账号库里同渠道号的真值,
后面再导入新号就再也取不到真值了(2026-11-12 真机踩过)。

服务端对 `signCode` **不严格校验**(装的是新证书、账号里留的是旧证书值, 照样在线跑命令),
但 `baseActiveKey` 缺了是真会出事, 两者别混为一谈。

### ⚠️「渠道登录请求失败: list_identities() got an unexpected keyword argument 'with_role'」(2026-11-16 修)

网页端点「渠道账号密码登录」**必失败**, 报:

```
失败·渠道登录请求失败: list_identities() got an unexpected keyword argument 'with_role'
```

根因: `cok_channel_login.py` 里 `list_identities` **定义了两遍** ——

* 前面(约 1038 行)是完整版 `(res, verbose=False, with_role=True)`,
  `with_role` 决定要不要顺带去游戏服解析角色;
* 后面「多渠道统一入口」那节又写了个精简版 `(res, verbose=False)`。

Python 里**后定义的直接盖掉先定义的**, 而 `channel_login_list_small()` 一直在调
`list_identities(res, verbose=verbose, with_role=with_role)` → 必然 TypeError。

这个坑阴在三个地方:

1. **不报错**: 重复定义是合法语法, import 正常, pyflakes 一般也不报
2. **本地测不出来**: 炸点在"登录成功之后列小号"这一步, 只有真连上渠道服务器
   才走得到 —— 所以本地不点一次「渠道登录」就完全发现不了
3. **报错文案完全不像代码问题**: 看着像"渠道接口改版了", 实际是自己的函数被盖了

⇒ 修法: 删掉重复定义(只留带 `with_role` 的完整版)。另加**静态回归**
`cok/tests/test_channel_shadow.py`: 用 AST 扫 `core/` 下所有模块, 不允许出现
同名顶层定义; 再**打桩**真走一遍"登录 → 列小号 → 带角色", 保证这条路径没断。

> 💡 通用启发: 同一模块里出现"同名函数"就是事故隐患 ——
> 后写的会**静默盖掉**先写的, 只在跑到那条路径时才以"某个参数不认识了"的形式爆出来。
> 加一条 AST 静态检查比靠人肉 review 靠谱。

### ⚠️ 账号列表里混进 `<uid>.items.json`(背包缓存)

账号目录里除了 `<gameUid>.json`, 还放着 `<gameUid>.items.json`(背包缓存)。
早期版本把它当账号列进了下拉框, 用户能看到一堆 `xxx.items` 垃圾条目。
`list_accounts()` / `stored_accounts()` 现在都跳过 `.items.json`。

### ⚠️ 安卓 APK 必须**自带**真值, 否则"直接装 APK"就是坏的(2026-11-12)

公开仓库里 `cok_client.ACCOUNT` 的 `baseActiveKey` 是脱敏占位符 `<baseActiveKey>`,
`signCode` 是空串 —— 真值不能进 git 仓库(仓库是公开的)。

但别人**直接安装打包好的 APK** 时, 设备上既没有账号库, 也没有手工塞进去的
`data/public-fields.json` / `sign-codes.json`, 于是:

* `signCode` 空 → 加号被判「凭据不完整(缺 signCode)」, **根本加不进去**
* `baseActiveKey` 空 → 服务端丢弃所有加密指令 → **「登录成功但界面全空」**

**解法: 构建期把真值烘焙进 APK**(`android-app/app/build.gradle`):

| 产物 | 内容 | 来源 |
|---|---|---|
| `cok_client.py` 的 `ACCOUNT` | 真 `baseActiveKey` | `data/public-fields.json` |
| `cok_seed.json` | `public_fields` + `sign_codes` | 同上 + `data/sign-codes.json` |

真值来源是**本地 gitignored 缓存**, 只进**构建产物**, git 仓库里永远没有:

```
cok/data/public-fields.json   # 优先
android-app/local-seed/public-fields.json            # 备选(发给要自己打包的人)
```

`sign-codes.json` 没有时, 构建脚本会**从账号库现派生**(同 packageName 取最新入库的,
因为渠道包换证书后 signCode 会变)。

种子缺失 / `baseActiveKey` 是占位符 / `sign_codes` 为空 → **构建直接失败**,
不会产出一个"表面装得上、实际全空"的坏 APK。

**运行时取值优先级**(数字小的赢):

| 字段 | 顺序 |
|---|---|
| 公共字段 `baseActiveKey` 等 | 账号库 → 本地缓存 `public-fields.json` → **APK 种子 `cok_seed.json`** → 模板 |
| 渠道 `signCode` | 同包账号 → 同渠道账号 → 其它账号 → 本地缓存 → **APK 种子** → 空 |

后两档(`cok_accounts.apk_seed_fields()` / `apk_seed_sign_codes()`)是安卓端专属,
桌面端没有 `cok_seed.json` 就返回 `{}`, 不影响任何逻辑。

⚠ 设备端 `data/` 是**只读**的 APK assets 时不能写 —— 安卓端 `COK_DATA_ROOT` 指向
`files/cok/data`(可写), 种子是从 APK assets **读**的, 不是往那儿写。

### ⚠️ 用 root push 文件进 App 私有目录, 会**抢走 `files` 目录属主**(2026-11-12)

用 `su` 直接 `adb push` 到 `/data/data/<pkg>/files/...`, 中间目录会被创建成 `root:root`,
App 自己就写不进去了 —— 症状是 **App 启动就白屏**:

```
java.io.IOException: Failed to create /data/user/0/com.cok.console/files/chaquopy/bootstrap-native/arm64-v8a
```

Chaquopy 解压 native bootstrap 失败 → **整个 Python 侧起不来** → 内嵌服务端口不开。
看起来像"Chaquopy 首次初始化很慢", 其实早就死了。

修法(push 完**必须**跟一条):

```bash
adb shell "su -c 'chown -R u0_a386:u0_a386 /data/data/com.cok.console/files; chmod 700 .../files'"
```

口诀: **App 起不来先看 `files` 目录属主**, 别等 Chaquopy "慢慢初始化"。

### ⚠️ 坑一: JSON 存盘会丢 SFS 整数类型(踩了就一个号都登不上)

`gmLogin` 和 `device_info` 里的数字是 **`TypedInt(INT)`**, 而 `TypedInt` 是
`int` 的子类 —— **JSON 存盘会把它退化成裸 int**。再读回来时 SFS 编码改成
"按值大小选最小类型":

| 字段 | 应该是 | JSON 往返后变成 |
|---|---|---|
| `gmLogin` = 0 | INT (0x04) | BYTE (0x02) |
| `device_info.screen_h` = 2577 | INT (0x04) | SHORT (0x03) |

服务端对登录参数类型敏感, **类型一错就直接拒登**。症状很好认:

* 登录响应的 `id` 是**数字**(684 / 690 / 737 …), 而不是 `<前缀>_<密钥ID>` 字符串
* 紧接着一个 `init.error` 推送, 连接被服务端关掉
* 响应 params 只有 `{rs, zn, un, pi:0, rl:[], id:<数字>}}` —— 没有版本数据、没有玩家数据

> 注意: `id` 的数字是**全局递增的连接计数**, 不是错误码, 别拿它当错误码查。

修法(三处都补了, 任意入口进来都对):

| 位置 | 做什么 |
|---|---|
| `cok_sfs.restore_typed_fields()` | 按模板把整数字段贴回 `TypedInt`(递归处理 `device_info`) |
| `cok_client.CokClient.__init__()` | 合并账号后统一补类型 —— **所有账号来源都过这里** |
| `cok_accounts.get_account()` | 账号库读出来的凭据补类型 |

回归测试: `python3 test_account_types.py`

### ⚠️ 坑二: 平台身份要读 `platformUid`, 不是 `open.xml` 的 roleid

同一台手机上多个渠道包各有各的号, 平台身份写在
`Cocos2dxPrefsFile.xml` 的 **`platformUid`** 里:

```
com.hcg.cok.nearme.gamecenter -> nearme:g<platformToken>
com.hcg.cok.ewanqf.guopan     -> ewanqf:<platformToken>
```

而渠道 SDK 的 `com.nearme.gamecenter.open.xml` 里的
`gcsdk_tag_local_role_info.roleid` 可能是**上一个角色的残留**
(nearme 包里它指向内置凭据那个号), 拿它登录会被拒。

包名与渠道字段的对应(设备 libgame.so 字符串 + 实测登录验证):

```
pf   = "cn_" + <渠道段>          com.hcg.cok.<渠道>.<包名> 的第 4 段
pfId = <渠道段> + ":" + platformToken
```

### 账号库现在的 3 个号(2026-10-27 实测全部可登录)

### ⚠️ 坑三: `platformToken` 为空是合法的, 别当成"账号不完整"(2026-10-31)

果盘/ewanqf 渠道的账号库里 **`platformToken` 是空的**(pfId 里已经带了渠道 token)。
它曾被算进"账号必需字段", 于是引擎判定账号不完整 → **静默改用内置账号** →
手机上明明选了 A 号, 实际跑的是 B 号(安卓端踩过: UI 显示国服号, 实际在跑主号)。

现在:

* `ACCOUNT_REQUIRED` = `pfId / gameUid / deviceId / uuid / signCode / host / port`
  —— **不含** `platformToken`
* 账号库里有号但凭据不全时 → **直接报错**, 不再偷偷换号
* 运行时文件(`automation-history.json` / `map-index.json`)统一写在
  `accounts.DATA_ROOT` 下, 不再回退到模块目录(安卓端那会写进只读的 assets)

| 显示名 | gameUid | 渠道 | 备注 |
|---|---|---|---|
| 主号(元气少女李逵) | `<uid-main>` | nearme | 内置凭据, 不依赖手机 |
| 果盘包(鸭皇) | `<uid-guopan>` | nearme | 手机上的海尔果盘包 |
| 果盘国服(ʚAndreaɞ) | `<uid-guopan-intl>` | ewanqf | 手机上的果盘国服包 |

> `accounts/` 里存着凭据(signCode / 平台 token / uuid), 已加进 `.gitignore`, **别提交**。

## 页面功能

**顶部全局概览条**(点任意一块直接跳到对应卡片)

| 块 | 显示 | 颜色含义 |
|---|---|---|
| 待办 | 还没处理的事件数 | 黄=有 1~3 件, 红=3 件以上, 绿=0 件(整块高亮) |
| 今日签到 | 已签 / 未签 | 绿/黄 |
| 体力 | 当前 / 上限 | 黄=≤10 |
| 自动打怪 | 运行中 / 停止 | 绿/灰 |
| 港口 | 待领船数 | 黄=有待领, 绿=无待领 |
| 队列 | 进行中队列数 | 蓝 |
| 保护罩 | 剩余时长 | 绿=有罩, 黄=无罩 |
| 任务奖励 | 可领奖励总数 | 黄=有, 绿=已清 |

**「今日待办」卡**(操作区第一张, 占满两列)

按**真实状态**汇总今天该做的事, 每条右侧有直达按钮:

* 今日还没签到 → 「去签到」
* 有 N 个任务奖励可领(日常/周/领主) → 「去领取」
* 港口有 N 条船的奖励没领 → 「去领取」
* 福利中心有 N 项可领(每日好礼 / 龙之馈赠) → 「去领取」
* N 个队列可以加速 → 「去加速」(跳到加速卡)
* 保护罩还剩多久 / 当前没有保护罩 → 「去开罩」
* 体力偏低 → 「看打怪」

已完成的项目用 ✓ 灰色显示, 让人一眼看到"还剩什么"。

**操作区**

* **领地辅助 · 一键完成**(`assist-onekey`): 对应游戏内「领地辅助(CityAssist)」面板的批量操作
  * 收取资源 → `build.collect {uuid:"u1;u2;…"}`(秘银矿场/伐木场/铁矿场/农田, 建筑实例 uuid)
  * 收取科研石 → `sagatower.collect {uuid:"u1;u2"}`(科研工坊)
  * 文明要塞一键采集 → `civilizationCastle.oneKeyCollect`(无参)
  * 建筑类型取自 `build.info` 的 `building` 数组: `building` 字段 = `<类型id>;<等级>`;
    新城市系统 `building` 为空时从 `star_building_new`(`<类型id*10+星级>`)反推。
  * 收取只把**已积累的**结算入库, 不消耗道具, 未产完的不会被提前结算;
    `build.collect` 对未知 uuid 宽容(只回资源快照), 多发不会误伤。
* 每日签到 / 领取奖励(带已领记忆与上限, 与 daemon 同一套逻辑)
* **建造 / 训练队列加速**(`queue.ccd`): 选队列 + 选加速道具 + 数量, 或用金币
* **保护罩**(`onekeybuff.use`): 选槽位 + 是否覆盖旧罩; 可开启「被攻击自动开罩」
* **港口**(`newBoat` 族): 船表 + 一键领取 + 一键分派 + 自动开关
* **福利中心**(`everydayexchange` + `userpayreward`): 每日好礼 / 龙之馈赠 + 自动领取
* **联盟**(`al.*` 族, 2026-10-30 加): 科技树 / 捐献面板 / 任务板 / 使命 / 商店
  * 后端模块 `cok_alliance.py`, 快照字段 `alliance`, 操作 `action=alliance`
  * **只读**: `science.data.init`(联盟科技树 65 项) / `al.science.fresh`(捐献三档面板)
    / `al.task.get.available` + `al.task.get.published` + `al.task.record`(任务板)
    / `al.mission.show`(使命 + 5 天联盟签到) / `al.donate.rank.today`(捐献排行)
    / `al.donate.res.info`(联盟资源池) / `al.shop.show`(联盟商店) / `al.showhelp`
  * **写**(页面显式点击, 不做自动):
    `al.task.accept {taskUid}`(接任务) / `al.task.award {taskUid}`(领奖)
    / `al.callhelp {queueId, qType}`(请求帮助) / `al.helpall`(帮助全体)
    / `al.science.donate {scienceId, option}`(捐献科技)
  * 读取有 60 秒节流(`ALLIANCE_MIN_INTERVAL`), 避免拖慢每轮轮询
  * 捐献有前置检查: 目标科技进度已满(已是"可研究状态", E100126)时**不发命令**,
    直接提示原因, 免得只回一个没头没脑的 E000000
  * ⚠⚠ **`al.science.donate` 的 `scienceId`/`option` 必须显式发成 SFS INT(0x04)**
    (2026-11-30 定位并修复): 裸 python int 会被编成 BYTE(0x02), 服务端解析
    参数失败 → 一律 `E000000`("参数类型/结构错", 不是"账号被拒")。
    修好后真服正向验证通过(进度 +40/+260), 线上每轮捐成 6~8 次。
    详见 ALLIANCE.md「捐献已正向验证」。
  * **联盟自动捐献**(开关 `allianceDonate`, 2026-11-26 重写 / **2026-11-30 修好**):
    **轮转**给**所有**没攒满进度的联盟科技捐(不再只盯"在研"那一个 —— 科技树里
    每个科技都有独立进度条, 客户端每个格子都有捐献按钮); 单个科技被拒只停这个
    科技、换下一个; 撞上冷却(`E100160`)才停整轮; 一轮最多碰 12 个科技
    (保护共享连接)。只发 `al.science.donate` 一条命令, 绝不碰
    `al.science.research`(花金币重置研究)和 `al.targetscience.set`(改捐献目标)
    档位模式 `allianceDonateTier` = random/cheapest/low/mid/high,
    单轮上限 `allianceDonateMax` 默认 20 次
    ⚠ `option` 是 **1-based**(低=1/中=2/高=3, 2026-11-30 真捐验证), 见 ALLIANCE.md
  * **联盟自动签到**(`allianceSignIn`): 每天领一次。领奖命令是
    **`alliance.signIn.reward`(无参)** —— 注意不是 `signIn.reward`(那个回 102192
    "功能未开启")。状态从 `al.mission.show` 的 `alliance_sign_in.signInReward_state` 读。
  * **一键完成自动执行**(`assistAuto`): 定时跑游戏内「一键完成」面板(CityAssist)
    里的**无损项** —— 资源收取 / 科研工坊 / 文明结晶 / 宝石挖掘(免费次数内);
    试炼、招募、转盘、献祭这些**要烧金币道具体力, 故意不自动**。
    节流 `assistAutoInterval` 默认 1800 秒。面板 13 项的清单与状态在
    「一键完成」卡里能看到。
  * 详细协议口径见 `ALLIANCE.md`
* **一键完成**(`assist-onekey` / 自动规则 `assistAuto`): 游戏内那个「一键完成」面板的
  13 项清单与状态(见 `ASSIST.md`)。只自动跑**无损**的三项(资源收取/科研工坊/文明结晶),
  试炼招募转盘献祭那些**烧金币道具体力, 故意不自动**。
* **打野怪**(`autoQueue` 族): 体力剩余 + 野怪等级下拉 + 等级范围 + 部队编成 + 开/停
* **告警**: 选载荷格式、填 URL、发测试

**监控区**(8 张卡, 状态变化才更新)

每日签到 / 周任务 / 可领日常任务 / 领主任务 / 主线任务 / 联盟 Boss / 进行中的队列 / 功能概览

**事件流**: 连接、状态变化、签到、领奖、加速、开罩、告警、异常, 全部实时显示。

## 管理后台(`/admin`, 平台模式)

多用户部署(`--platform`)时管理员有一个**独立页面**: `/admin`。
单用户模式没有这个概念, 访问会拿到 404。

**为什么单独一页, 而不是在主控制台里塞面板**:
主控制台是"一个账号的操作台", 管理后台是"全平台的监控与运维" ——
两者信息密度、操作对象、刷新节奏都不同。塞在一起的结果是两边都裁剪:
面板只能放一张表、不能排序、看不了用户和邀请码。
**同一份能力只实现一次**, 入口在主控制台顶栏(手机/内嵌)与侧栏(桌面)。

| 分区 | 内容 |
|---|---|
| 监控 | 8 格 KPI + 全平台账号表(搜索 / 按用户 / 按状态筛 / 8 列排序 / 10 秒自动刷新) |
| 用户 | 每个用户的角色、状态、注册与最近登录、名下账号数; 封禁 / 设管理员 / 删除 |
| 邀请码 | 码、创建人、被谁用掉、创建时间、状态; 生成新码 |
| 审计日志 | 按 uid 过滤、最近 100~1000 条 |
| 系统与运维 | 运行时(时间/Python/数据目录/有号在跑的用户数/在线用户/保护罩) + 单账号后台开关 + 接口自检 |

只读接口(打开页面就拉的 4 个)**全部只读内存态**:
打开管理页**不会**对每个号发游戏服请求 —— 那等于替管理员把全平台的号踢下线。
唯一会连游戏服的动作是「启动后台」, 它是管理员明确点下去的。

```
GET  /admin                     管理页(未登录→登录页, 非管理员→403, 单用户→404)
GET  /api/admin/overview        概览(KPI 与账号表同一个口径: 它是快照的薄聚合层)
GET  /api/admin/accounts        全平台账号状态(只读内存, 30 秒缓存)
GET  /api/admin/users           用户列表
GET  /api/admin/invites         邀请码
GET  /api/audit?uid=&limit=     审计日志
POST /api/admin/account-action  {key,on,uid}  开/关某个账号的后台运行
POST /api/admin/ban              {username,banned}
POST /api/admin/role             {username,role}
POST /api/admin/delete-user      {username}
POST /api/admin/invite-new       {username}
```

**页面自身的四条硬约定**(改这个页面时别破):

1. **一个接口失败不能拖垮整页**。4 个概览接口各自兜底, 失败的只在顶栏
   显示"哪个接口 + 为什么", 其余块照常显示 —— 早先是一个 `Promise.all`
   包一个 try, 任一 500 就让五块面板一起停在旧数据上。
2. **筛选必须和表格里看到的那一列对齐**。状态筛选按后端 `status` 走,
   因为状态列就是这么渲染的; "数据陈旧"是附加属性, 看 `summary.stale`
   而不是 `status`(掉线+陈旧的号会被漏掉)。
3. **未托管 ≠ 空闲**。`none` = 没引擎、没人看过; `idle` = 有引擎但没在后台跑。
   混成一个会让"空闲"筛选捞出一堆压根没跑过的号。
4. **`/api/admin/overview` 不许自己算 KPI**。它复用 `_admin_accounts_snapshot`,
   否则"表里 6 行、卡片说 2 个在跑"这种不一致迟早出现(`test_platform.py` 有断言钉住)。

## 页面交互约定(2026-10-25 重做)

这一版把三个老毛病一次性解决了, 行为约定如下:

### 1. 设置刷新后不丢 —— 设置存在**后端**

设置落在同目录 `web-settings.json`, **不是**浏览器 localStorage。
所以刷新页面、换浏览器、换电脑都还在。

| 设置项 | 作用 |
|---|---|
| `autoSign` | 每轮轮询顺带签到 |
| `autoShield` | 被攻击自动开罩 |
| `cover` | 开罩时覆盖旧罩 |
| `autoPoll` | 关掉后网页**完全不再连游戏服**, 只等手动「立即刷新」 |
| `hookType` / `hookURL` | 告警载荷格式与地址 |
| `lvLow` / `lvHigh` | 野怪等级范围(服务端是「下限;上限」) |
| `format` / `perType` | 部队编成与每兵种派出数 |
| `huntNum` / `huntMax` | 自建打怪循环的每只兵数与总只数上限 |

写入带**序号守卫**: 前端连续输入会并发 POST, 迟到的旧值不会覆盖新值。
等级范围会**归一化**: 下限调到 4 而上限还是 1 时, 上限自动跟到 4
(不会把你刚输入的值压回去), 页面不会出现 `[4] - [1]` 这种非法区间。

### 2. 按钮点了没反应 —— 三处一起修

* **「立即刷新」原来只读缓存**(按需模式下要等最多 5 分钟)。
  现在后端 `action:"refresh-now"` 会**真的触发一轮轮询**, 点完立刻出数。
* **页面被轮询堵死**: 早先 `_poll_once()` / `action()` 和 `snapshot()`
  共用同一把锁, 而轮询全程持锁做网络 I/O —— 只要有一轮在跑,
  `/api/state` 就整个卡住(最长 60 秒), 页面看着就是「没反应」。
  现在锁拆成两把: `op_lock`(串行化对游戏服的操作) + `lock`(只保护内存, 毫秒级),
  **页面在任何时候都能读**。纯本地动作(保存设置 / 发测试)连 `op_lock` 都不进,
  不会被慢轮询拖住。
* **失败被吞掉**: 按钮统一走 `busy()` 包装(禁用 + spinner + 完成后恢复),
  异常会被转成可见反馈。每个操作区有**持久结果条**(带时间戳, 刷新后仍在),
  校验失败(没选队列 / 没填 URL / 下限大于上限)也写进去, 不只是弹一下就消失的 toast。

### 3. 状态一眼可见

* 顶栏: 连接状态灯 + **最后刷新时间(绝对+相对)** + 服务器日期 + 金币 + 连接模式
* **顶部横幅**: 设备没连上 / 连接异常时, 直接把原因和处理办法摆出来
* 监控卡片空态会说明**为什么没数据**(连接异常 / App 在线让路 / 等待首轮轮询)

### 设备掉线不再要重启控制台

账号来自设备 SharedPreferences。设备拔了线, 控制台**照常启动**:
启动时提示读不到账号, 页面横幅显示「设备未连接」并列出缺哪些字段,
**设备插回来后点一次「立即刷新」就自动恢复**, 不用重启服务。

## 界面体验优化(2026-10-25 第二轮)

第一轮解决的是"能不能用"(设置丢失 / 按钮没反应 / 状态看不见),
这一轮解决的是"用起来顺不顺"。

### 1. 全局概览条 —— 一眼看清现在该做什么

原来打开页面第一眼是**一排操作按钮**, 得自己判断该点哪个。
现在 header 下面是一排概览块(待办 / 签到 / 体力 / 自动打怪 / 港口 / 队列 / 保护罩 / 任务奖励),
每块显示**当前真实数值**并用颜色表达紧急度(黄=要处理, 绿=没问题, 红=积压多)。
点任意一块直接**滚动+高亮**到对应卡片。

### 2. 「今日待办」卡 —— 把散落的事收拢

原来"今天要做什么"要从 8 张监控卡里自己拼(签到状态在第一张、
任务奖励在第三张、港口在操作区)。现在一张卡按真实状态汇总,
每条右侧带**直达按钮**: 「去签到」「去领取」「去加速」「去开罩」「看打怪」。
已完成的项目用 ✓ 置灰, 一眼看到"还剩什么"。

汇总口径:
* 签到: `states.dailySign['今日已签']`
* 任务奖励: 日常(`可领日常任务`) + 周(`周任务可领奖励`) + 领主(`可领奖励`)
* 港口: `dock.rewardable`(只算 `state=3 且 type!=0` 的船)
* 加速: `queues` 里 `running` 的队列数
* 保护罩: `shield.end_ms` 减去当前时间
* 体力: 优先用 `hunter.stamina`(打怪时轮询读不到体力)

### 3. 卡片可折叠 + 状态记忆

页面有 14 张卡, 一屏放不下。现在每张卡右上角有折叠按钮(悬停显示),
折叠状态存 `localStorage` 的 `cokFolded`, **刷新/换浏览器都保留**。
折叠后标题右侧显示**摘要**(如「今日已签」「还剩 5 时 51 分」「4 个进行中」),
不展开也知道大概情况。

监控卡的折叠摘要同样生效, 且**折叠按钮的 ＋/－ 状态会自动同步**。

### 4. 消除闪烁

页面每 5 秒刷新一次, 原来每次都把 8 张监控卡 `innerHTML` 全量重写 ——
用户正要点按钮时卡片就换了。改成**内容签名去重**:
只有关键状态真的变了才重绘, 否则整块不动。

### 5. 事件区可筛选

原来只能看全部。工具条支持: 全部 / 异常 / 警告 / 连接 / 状态,
另有「清空」(只清显示, 后端历史还在)和「高度」(280/420/620 三档循环)。

### 6. 键盘快捷键

| 键 | 作用 |
|---|---|
| `R` | 立即刷新 |
| `S` | 签到 |
| `C` | 一键领奖 |
| `D` | 港口一键领取 |
| `F` | 折叠/展开全部卡片 |
| `?` | 显示快捷键面板 |
| `Esc` | 关掉面板 |

输入框/下拉里**不劫持按键**, `Ctrl/Cmd/Alt` 组合也不拦。

### 7. 其他细节

* 数字加**千分位**(金币 37,225 而不是 37225)
* 监控卡里的「可领周奖励 / 可领奖励」标签**可点**, 直接跳到能领奖的卡片
* `:focus-visible` 焦点环, 键盘操作看得见焦点
* 窄屏(≤900px)概览条改成**横向滚动**而不是堆成一大坨
* 窄屏(≤640px)表格横向滚动, 不撑破布局

## 玩家坐标查询 —— 道具路径(兜底)

输入玩家名字, 查出他在世界地图上的坐标(X / Y)。
**这条路径消耗「坐标侦查」道具**, 现在只作 `world.get` 批量接口失败后的兜底
(见下一节)。首选路线是 `world.get`, 零消耗。

### 协议链路

来源客户端 `game/Spy/PlayerSearchView.lua` + `PlayerSearchListView.lua`:

| 步骤 | 命令 | 说明 |
|---|---|---|
| 1 | `search.player.spy {userName, item}` | 返回候选玩家列表 `[{name, uid}, ...]` |
| 2 | `search.player.spy {userName, item, uid}` | 再发一次, 这次返回带 `location`(**地图点位 index**) |
| 3 | 本地换算 | index → (x, y) |

⚠️ **第 2 步是"选中玩家后用同一个命令再查一次"** —— 第一次只给 uid,
选中后才回 location(客户端 `PlayerSearchListView:getDataCallBack`)。

### 坐标换算

`WorldController::getPointByPoint` 的反函数, 与 `cok_hunt.point_index` 必须互逆:

```
index = x + 1 + int(1201 * y)
x     = (index - 1) % 1201
y     = (index - 1) // 1201
```

世界 x 方向格数 1201 来自 `login.dataconfig` 的 `worldmap_map.k1`。
实现见 `cok_locate.index_to_point` / `cok_hunt.point_index`。

### 侦察道具(item)

| item | 名称 | 用途 |
|---|---|---|
| **212054** | 坐标侦查 | ✅ 目标: 返回 location |
| 212055 | 战争守护侦查 | 返回保护罩信息(不是坐标) |

⚠️ **坐标侦查会消耗道具** —— 这是游戏本身的机制(服务端扣「坐标侦查」道具),
不是网页的限制。

💡 **但现在不需要它了**: `world.get` 批量接口(见下一节)能零消耗拿到坐标,
网页优先走那条路, 道具路径只作最后兜底。

### 实测结论(2026-10-25 区服 2223)

```
search.player.spy {userName:"测试"}                 -> E000000  (item 必填)
search.player.spy {userName:"测试", item:""}        -> E000000
search.player.spy {userName:"测试", item:"0"}       -> E000000
search.player.spy {userName:"测试", item:"1"}       -> E000000
search.player.spy {userName:"测试", item:"212054"}  -> E100165  ← 道具数量不足
search.player.spy {userName:"测试", item:"212055"}  -> E100165
```

**结论: 命令存在、参数被正确识别、只是账号没有「坐标侦查」道具。**
(命令 `search.player.spy` 甚至不在静态反编译出的命令目录里 —— 目录不能当白名单用。)

**错误码语义**(设备 text_zh_CN.ini 实测):

| 错误码 | 含义 |
|---|---|
| `E100165` | **道具数量不足** ← 没有坐标侦查道具 |
| `E000000` | 参数无效(命令名存在, 但参数不对) |
| `E000004` | 无效参数 |
| `E100047` | 体力不足, 不能发起攻击 |
| `102192` | 功能未开启, 敬请期待 |

### 怎么拿到「坐标侦查」道具

* **游戏内**: 背包里点「坐标侦查」道具会直接打开搜索界面
  (客户端 `JumpPageController.lua:165` / `gameCommonFunc.lua:17` 都走这条)
* 配置表里 `ItemSpec id=20024306` → `item=212054`, `price=3000`, `add=150`
  (3000 钻石 / 150 活动积分) —— 属于「道具商店」类商品, 不在 `mall 101/103/106/108/117/127` 这几个通用商城里

### 页面用法

* 输入玩家名字 → 回车或点「查坐标」
* 结果显示 `坐标 X · Y` + 点位 index, 可一键复制
* **同名玩家**会列出全部候选, 点名字切换
* 快捷键 `L` 跳到这张卡
* 第一次请求就带回坐标时**不会再发第二次** —— 每次请求服务端都可能扣道具, 发两次就白费一个

## 玩家坐标查询(按名字找人) —— `world.get` 批量接口

这是**不用「坐标侦查」道具**的坐标查询路线。

### 关键协议(2026-10-25 抓客户端流量得到)

游戏客户端滑动世界地图时用的是 **`world.get`**:

```
world.get { x: INT, y: INT, type: INT, serverId: INT, timeStamp: INT }
```

→ 服务端返回**以 (x,y) 为中心的一整片区域**(实测约 24×24 格)的全部地块,
其中**直接带玩家名和坐标**。

返回结构(实测):

```
{
  timeStamp, x, y, section, serverId, moveCityTime,
  collectLine: [ 行军/采集线 ],
  m:          [ 地图对象 ],
  points:     [ "<JSON 字符串数组>" ]   ← 地块数组, 是**字符串**, 要二次 json.loads
}
```

`points` 每个地块:

| 字段 | 含义 |
|---|---|
| `i` | 坐标 index |
| `uid` | 玩家 uid |
| `o` | 玩家名字 |
| `t` | 地块类型(实测 1=玩家城, 3=资源点, 9/1003=其他) |
| `l` | 等级 |

### 两个必须注意的坑

1. **参数类型必须显式 INT** —— Python 的 `int` 会被编码成 BYTE(0x02),
   服务端要 INT(0x04)。传错类型 → `E000000`。
   实现见 `cok_map._I()`。
2. **覆盖半径约 24 格** —— 相对中心 x −12~+11, y −13~+11。
   步进必须 ≤ 半径, 否则会漏格子(实现用 `STEP=12`)。

### 成本实测

| 指标 | 实测 |
|---|---|
| 单次请求 | **0.17 秒**, 返回 25~100 个地块 |
| 消耗 | **零**(不耗道具/资源/体力) |
| 扫 120×120 格 | 36 次请求 / **7.6 秒** / 新增 33 名玩家 |
| 扫全图 1201×1201 | 约 10000 次请求 ≈ **30 分钟** |

对比逐格 `world.get.detail`(144 万次 ≈ 57 小时)—— **快 100 倍以上**。

### 实现

* `cok_map.py` —— 扫描器 + 本地索引(`map-index.json`)
  * `fetch_area(client, x, y)` —— 拉一片区域
  * `scan_area(...)` —— 步进覆盖, 落盘索引, 支持**断点续扫**(`max_requests`)
  * `find_players(index, keyword)` —— 本地按名字/uid 模糊查
  * 扫描时**自动记录自己的坐标**(`meta.self_point`), 换账号/迁城都不会失效
* 后端 action `locate {name, op:"query"|"scan", radius?}`
  * 优先查**本地索引**(零消耗零连接)
  * 没有 → `op:"scan"` 现场扫描建索引
  * 还没有 → 走道具路径(`search.player.spy`, 消耗道具, 最后兜底)
* 页面卡片「玩家坐标」: 输入名字 → 显示坐标 + 等级, 可一键复制; 同名列出全部候选

### 索引文件

`map-index.json`:

```json
{
  "players": {
    "<uid-main>": {"name":"元气少女李逵","index":1118663,
                        "x":531,"y":931,"level":30,"seen_at":1792925385}
  },
  "meta": {"updated_at":1792925385,"total_players":176,
           "self_point":{"x":531,"y":931,"at":1792925385}}
}
```

### 配套工具(逆向用)

`~/workspace/me/cok/frida/` 下:

| 文件 | 作用 |
|---|---|
| `capture_wire.js` | hook libc write/send, 只取**明文 SFS 帧**(首字节 0x80) |
| `decode_capture.py` | 解析抓包 → 命令名 + 解密 params |
| `find_str_xref.py` | 在 .text 里找字符串的引用(ADRP+ADD/LDR) |

**命令名在 `p.c`, params 在 `p.p.params`** —— 之前一直抓不到命令名,
是因为 xor 引擎只拿到 params, 而 write/send 抓到的是 TLS 密文;
游戏协议走**明文 TCP**, 靠帧首字节 0x80 区分。

## 全图扫描 + Excel 导出

### 扫描脚本 `scan_world.py`

```bash
cd ~/workspace/me/cok

python3 scan_world.py                    # 扫全图(1201×1201, 约 10201 次请求)
python3 scan_world.py --radius 100       # 只扫自己周围 100 格
python3 scan_world.py --max-requests 200 # 只扫 200 次(试跑)
python3 scan_world.py --resume           # 从断点继续
python3 scan_world.py --out other.json   # 换索引文件
```

特点:

* **独立进程** —— 控制台重启不影响扫描
* **断点续扫** —— 进度写在索引 `meta`, 中断后 `--resume` 接着扫
* **实时落盘** —— 扫描中也能查到已扫到的玩家
* **账号锁** —— 全程持有跨进程账号锁, 不会和 App / 网页控制台互踢
* **自动定位自己** —— 扫描时顺带记录 `meta.self_point`(不写死坐标, 迁城也准)

**实测速率**: 第 1 次请求约 **70 秒**(服务端初始化地图缓存), 之后每次 **0.17 秒**。
页面上会实时显示 `扫描中 1760/10201 次请求`。

**实测全图跑完**(2026-10-25, 区服 2223):

| 项 | 实测值 |
|---|---|
| 请求数 | **10201** 次 |
| 耗时 | **31 分 8 秒** |
| 扫描地块 | 751860 |
| 返回玩家条目 | 58918(去重后) |
| 索引条目 | **21279**(其中真实玩家 **1715**, NPC 19564) |
| 自己的坐标 | 自动记录为 (1023, 460) |

> ⚠️ 扫描完必须把 `meta.scanning` 写回 `false`, 否则页面会一直显示"扫描中"。
> 这个收尾由 `cok_map.scan_area` 的 `finally` 统一负责(正常走完 / 提前收工 /
> 异常中断三条路径都覆盖), 状态字段的 owner 只有它一个。

### ⚠️⚠️ 步长必须 ≤ 覆盖区直径(否则会漏, 而且漏得很隐蔽)

`world.get` 的**实际覆盖区实测只有 ±12 格**:

| 请求中心 | 地块 | 带 uid 的点 | dx 偏移 | dy 偏移 |
|---|---|---|---|---|
| (531, 931) | 69 | 10 | −12 ~ +8 | −3 ~ +9 |
| (600, 900) | 79 | 9 | −12 ~ +10 | −6 ~ +7 |
| (300, 600) | 80 | 2 | −1 | −9 ~ +6 |

**步长 20 > 覆盖直径 21 时**(边界擦边), 玩家的城会被**视野边界截断** ——
响应里根本不会出现他, 只留下边界处的零散条目。
实测: 用步长 20 扫完, 「元气少女李逵」只被观测到 **1 次**而且是错的 (107,898);
改用步长 12 再扫, 同一个 uid 被正确观测到 **2 次**, 坐标回到 (531,931) ✓

**所以步长只能是 12**(= `cok_map.STEP` 的默认值)。别为了"省请求"调大它 ——
请求省下来的代价是整张表的坐标错位, 而且**看起来很正常**(没有报错)。

### ⚠️⚠️ 坐标为什么会错: **响应与请求错位**(2026-10-25 定案)

这是 2026-10-25 踩到的最大的坑, **务必先看这段再用坐标**。

**先说结论: 不是导出 bug, 不是解析 bug, 也不是服务端重排地图。**
根因是**响应错位** —— 扫描时拿到的响应属于**别的请求中心**。

**机制(完整链条)**:

1. `cok_client.call` 在**超时后自动重发**同一条命令(`retries=1`)
2. 迟到的旧响应**命令名相同**, 被重发的那次当成自己的响应**认领**
3. 真正的新响应滞留在 socket 缓冲区, 被**下一个**请求读走
4. **错位从此开始并持续传染** —— 之后每个请求都读到上一个请求的响应
5. 于是扫描时中心 (288,840) 的响应里出现了别处玩家的坐标(包括"自己"的 (724,979))
6. 最后覆盖进索引的那个值就是错的 → **91% 的玩家坐标是坏的**,
   而 **9% 恰好是对的**(它们只被覆盖过一次, 没等到第二次覆盖)

**实测证据链(全部可复现)**:

| 检验 | 结果 |
|---|---|
| `world.get` 响应字段 | 含 **x/y 回显**(`_cok_, collectLine, m, moveCityTime, points, section, serverId, timeStamp, x, y`) |
| 真实覆盖区 | 中心 **x −12 ~ +8**(很小) → 索引里远到全图的坐标必然是拿了别的中心 |
| 同一 uid 一次出现次数 | **1 次**(排除"玩家有多个城点") |
| 解码模式 | `mode=val`, 完整消费缓冲区(排除解码错乱) |
| 同中心连查两次 | 结果**完全一致** → 服务端稳定 |
| `res.tile.find`(找最近的怪) 连查 3 次 | 全部贴着玩家真实位置 → **服务端位置数据稳定** |
| 新旧两次全图索引对比 | 91% 坐标变了、9% 没变、**整体分布不变**、错位样本偏移**铺满全图** |

> 我一开始误判成"服务端重排地图" —— 是**用户否定**后才查实的。
> 教训: 「服务端把数据改了」和「我拿错了数据」必须分开验证,
> 手段是**换个不依赖该接口的独立来源交叉验证**(这里用的是 `res.tile.find`)。

**修复(四层, 都在 `cok_map.fetch_area` / `cok_client`)**:

1. `client.call(..., retries=0)` —— **禁用 call 内部自动重发**(错位就是它引起的)
2. 每次重试/异常前先 `client.drain()` 清空 socket —— 不让迟到响应被认领
3. **响应回显校验** —— 响应的 x/y 必须等于请求中心, 不符就丢弃 + 清空 + 重发
4. **越界点过滤 + 众数投票** —— 合并时剔掉离中心过远的点; 坐标取多次观测的
   **众数**而不是"最后一次覆盖"

**页面「查玩家」的实时校验**(2026-10-25 加): 命中本地索引后, 再用一次 `world.get`
(0.17 秒)查那个坐标现在还是不是他:

* 还是他 → 返回**服务端给的最新值**(`source=index+verified`)
* 已经不是他 → 索引坐标作废, 自动降级到**现场扫描**

### 一键全图重扫 + 扫描历史(2026-10-25 加)

> ⚠️ **扫描只在页面上手动点「一键全图重扫」才开始**。没有任何自动扫描 ——
> 页面加载不会扫, 后台不会扫, 定时器不会扫, 控制台重启也不会扫。
> 早先有个"守候配额、恢复了自动开扫"的脚本(`wait_and_scan.py`), **已删除**;
> 同理还有一个"扫完自动复核/导出/开打怪"的脚本(`after_scan.py`), 也已删除。
> 坐标表要更新, 就自己点那个按钮。

「玩家坐标」卡里:

* **一键全图重扫** —— 点一下就在**独立进程**里后台跑全图扫描
  (关掉网页也继续; 进度条实时显示 `请求数/总请求`)
* **停止扫描** —— 发 SIGTERM, 扫描器保存断点后退出(之后可续扫)
* **步长选择** —— 12 / **20(推荐)** / 26。覆盖区只有 21 格宽, 步长 20
  请求数 3721, 比步长 12 的 10201 **少 2.7 倍**
* **扫描历史** —— 每次扫描一行: 开始时间 / 状态 / 请求数 / 玩家数(真人) /
  **健康指标** / 耗时

**健康指标是判断"这批数据能不能信"的关键**:

| 指标 | 含义 |
|---|---|
| **错位** | 响应与请求中心对不上(已被丢弃重发)。**应该接近 0** |
| **越界** | 落在覆盖区外的点被剔除。**大 = 当次响应有噪声** |
| **失败** | 请求直接被服务端拒(常见于触发限流) |

对应 API(都带 `?t=<token>`):

```
GET  /api/scan/status    扫描状态: 在不在跑 / 进度 / 健康指标
GET  /api/scan/history   扫描历史(最近的在前)
POST /api/scan/start     {step, radius, maxRequests} 启动
POST /api/scan/stop      停止(保存断点)
```

**续扫规则**: 只有「上次是**全图**扫描且被中断」才自动 `--resume` ——
小范围扫描的断点落在地图一角, 全图扫描接着它扫会漏掉一大片。

### ⚠️ 平台模式下「一键扫全图」的两个坑(2026-11-15 修)

服务器部署是**平台模式**(`--platform`), 账号按 owner 隔离。这带来两个
**只有平台模式才会犯**的错, 症状都是"点了没反应":

1. **账号 key ≠ 锁 key**
   账号库里的 key 是**纯 gameUid**(`accounts/351542128002216.json`),
   而平台模式下账号锁的 key 是 **`owner/gameUid`**(`u-xxx/351542128002216`)。
   早先 `_scan_start` 把**锁 key** 当账号 key 传给了扫描器, 扫描器去账号库
   找不到人 → **进程秒退**(日志: `账号库里没有 u-xxx/351542128002216`)
   → 页面却回了"扫描已启动" → 看着像点了没反应。
   ⇒ 现在 `_scan_start` 分开传两个 key:
   `--account-key <纯 gameUid>`(取凭据/定数据目录) +
   `--lock-key <owner/gameUid>`(跨进程互斥, 必须和网页锁同一把)。

2. **扫描期间网页必须把账号连接让出去**
   同账号只允许**一条**连接。网页这边若还挂着常驻连接(开了自动开罩就会
   自动切常驻), 扫描器再连一次就是双连接 → 服务端互踢 →
   被踢的那条永远等不到响应, 扫描卡在第一个请求上(页面同样像"没反应")。
   ⇒ 现在 `_scan_start` 会先关掉网页的连接, 且推送监听在
   **锁的持有者写着 `scan-world`** 期间不再戳/不再重连。

> 🔍 排查这类"扫描不动"最快的三条:
> ```bash
> tail -20 cok/data/<gameUid>/scan.log          # 扫描进程自己的日志
> cat  cok/data/.cok-account-<owner>_<uid>.lock  # 谁占着账号(purpose 写在里面)
> ss -tnp | grep 32181                           # 谁还连着游戏服(该有几个连接)
> ```
> 锁文件里的持有者字符串(`381913 scan-world`)就是"扫描占着账号"的权威判据 ——
> 比 `_scan_status()["running"]` 可靠: 后者依赖索引里的 `meta.scanning`,
> 而索引要等第一次进度落盘才写, 扫描刚起来的几十秒里它一直是 False。

**⚠️ `连接被服务端关闭(已收 0/3 字节)` = 同账号有第二个连接, 不是配额**:
手机上的游戏 App 在线时, 扫描器这条连接会被服务端主动关掉。
**看到这个报错第一件事是查同账号是不是有第二个连接**:

```bash
adb shell "ps -A | grep -E 'cok|hcg|gamecenter'"
```

`scan_world.py` 现在会先 `am force-stop com.hcg.cok.nearme.gamecenter`
(`--keep-app` 可以跳过)。网页的「自动打怪」也是这么做的 —— 扫描器以前漏了
这步, 害我一度误判成"服务端有配额"。

**另外两条真实机制(别混淆)**:

* **每条连接的第一条业务请求会被服务端丢弃** —— 这是协议行为。预热用两次
  `cmd.ping` **挡不住**(实测 ping 之后第一条 `world.get` 照样被丢),
  正确做法是**重试**; 而且**重试必须换新的 `timeStamp`**, 否则服务端当成
  重复请求继续丢, 会一直卡到超时。
* **一条连接可以无限次连发 `world.get`**(实测连发 15 次全成功)——
  所以**不存在"请求次数配额"**。


一次请求就能判断坐标有效性, 比盲目重扫 30 分钟划算得多。

### Excel 导出 `cok_excel.py`

⚠️ **零新依赖**: 只用 Python 标准库手写 xlsx(xlsx 就是 zip + XML)。
环境里装了 openpyxl/xlsxwriter 也**不使用** —— 保持"复制即跑"。

三张表:

| 表 | 内容 |
|---|---|
| **玩家坐标** | UID / 名字 / **类型** / X / Y / 点位index / 等级 / 首次发现时间(按名字排序) |
| **区域分布** | 按 50×50 格聚类: 区块范围 / 总数 / 其中玩家数 / 最高等级玩家 —— 一眼看出玩家集中在哪 |
| **扫描信息** | 真实玩家数 / NPC 数 / 索引条目数 / 更新时间 / 扫描状态 / 断点 / 自己的坐标 / 导出时间 |

### ⚠️ 索引里混着 NPC, 要能过滤

`world.get` 返回的"玩家城"里, **绝大多数是 NPC/怪物城**, 名字形如
`Empire01a8c#2223` —— **以 `#<数字>` 结尾**。

实测(全图扫完): 总条目 21279 里, **真实玩家只有 1715**, 其余 19564 个是 NPC。

判别规则(`cok_excel.is_npc()` = 名字匹配 `#\d+$`)经过全量核验:
19281 条以 `#<数字>` 结尾(判 NPC), 15 条含 `#` 但尾部不是数字(是玩家的装饰名,
如 `#  VALET#` / `Korosh#@#` / `荧#火`), 1669 条不含 `#` —— 抽查均为
装饰性个性化玩家名, **没有 NPC 命名族漏判**。

> ⚠️ 判别只能用「尾部 `#<数字>`」, **不能**用「名字含 `#`」——
> `Jack #yessar` 这类真人玩家名会被误杀。

所以:
* 表格里加了**「类型」列**(玩家 / NPC)
* 网页上默认勾选「**只导真实玩家**」(`?players=1`)
* 命令行 `python3 export_excel.py --real-only`

判别规则集中在 `cok_excel.is_npc()`, 避免各处重复判断。

**用法**:

```bash
python3 export_excel.py                    # 导出到 cok-players.xlsx(全量)
python3 export_excel.py --real-only        # 只导真实玩家
python3 export_excel.py --csv --top 20     # 顺便导 CSV + 打印最热闹的 20 个区域
```

**网页**: 「玩家坐标」卡「导出 Excel」按钮 → 直接下载
(`GET /api/export`, `?players=1` 只导真人)。概览条的「查玩家」块显示索引人数,
卡片内显示扫描进度。

## 离线预览(不连游戏服, 不占账号)

改版式 / 演示界面时用假数据预览:

```bash
python3 preview_web.py --port 8771
# 打开 http://127.0.0.1:8771/?t=<token>
```

`preview_web.py` 复用真正的 `cok_web.Engine` + `cok_webui.html`,
只把 daemon 换成假数据源, 因此**前端渲染路径和线上完全一致**。

管理页也能预览(默认就是管理员身份):

```bash
python3 cok/tools/preview_web.py --port 8811 --no-token --mock-dock --mock-hunt
# 控制台 http://127.0.0.1:8811/      管理后台 http://127.0.0.1:8811/admin
```

⚠ 预览要换掉**两个** `platform`: `Handler.platform` 和模块级 `cok_web.platform`。
只换前者的话 `/api/admin/users`、`/api/admin/invites` 会走进
`if platform is None: return {"ok":true,"users":[]}` —— 页面看着一切正常,
但用户表和邀请码永远是空的(`recent_audit` 缺失更直接: 响应断连,
页面只显示"查询失败: Failed to fetch")。概览则**不造假**, 直接跑真实现,
这样预览里看到的 KPI 口径和线上一致。

## ⚠️ SFS 编码的两个坑(2026-10-25 修复)

### 1. 数组 count 必须是 2 字节

`cok_sfs.py` 的编码器原来用 `struct.pack(">I", len(x))`(4 字节),
但**服务端解码用的是 2 字节**(`read_value` 里 `n = r.u16()`)。
→ 凡是带数组参数的命令, 服务端解析时**协议错位**, 表现为「命令无响应 / 超时 30 秒」。

实测修复前后:

| 命令 | 修复前 | 修复后 |
|---|---|---|
| `world.get {points:[...]}` | 30 秒超时 | 0.2 秒返回业务错误码 |
| `get.user.info.multi {uids:[...]}` | 30 秒超时 | 0.2 秒返回 E000000 |

### 2. 整数参数要显式指定类型

Python 的 `int` 会被编码成 **BYTE(0x02)**(0~255) 或 SHORT,
但服务端要 **INT(0x04)**。`world.get` 的 `x/y/type/serverId/timeStamp` 全是 INT,
传普通 int 会回 `E000000`。

```python
from cok_sfs import TypedInt, SFS_INT
params = {"x": TypedInt(531, SFS_INT), "y": TypedInt(931, SFS_INT), ...}
```

`cok_map._I()` 是这个转换的封装。

## 并发回归测试

```bash
python3 test_web_concurrency.py
```

覆盖: 轮询期间页面不被堵死 / 保存设置不阻塞 / 设置落盘 / 乱序写入被挡 /
snapshot 带出 settings / 等级范围归一化 / 游戏服写操作仍互斥 / 设备未连接时不乱连。

## 中文名映射(页面不显示代号)

后端在 `id-names.json` 里维护 id → 中文名, **翻译完再下发**, 页面只拿中文。
(snapshot 从 2.5MB 降到 ~13KB, 因为不再下发全表)

| 映射表 | 条数 | 来源 | 页面上的效果 |
|---|---|---|---|
| `item_names` | 76882 | 客户端配置 `database.local.xml` 的 `ItemSpec.name` → 文本 id | 道具「5分钟加速」、建筑「行军帐篷 位置26」 |
| `queue_types` | 39 | `gameConst.lua` 的 `QueueType` 注释 | 队列「步兵 / 弓兵 / 骑兵 / 车兵」 |
| `overview_types` | 15 | `OverviewTypeDefine.lua` 的 `Type` 注释 | 功能概览「地下炼金工厂 / 炼金工坊 / 皇家角斗场」 |
| `task_names` | 225 | `assets/local/luaxml/luaxml_lord_task.lua` | 领主任务「占领2级伐木场。」 |
| `story_tasks` / `story_chapters` | 122 / 10 | `story_setting` / `story_group` 配置组 | 主线任务「城堡升到2级」、章节「第一章 · 扫除魔军」 |
| `luaxml_names` | 5094 | 其余 `luaxml_*.lua` | 备用 |
| `reward_names` | 77796 | 文本库里的纯数字 id | 奖励「攻打?次联盟BOSS」 |

三个容易踩的点:

1. **`ItemSpec.name` 是复合的** `模板文本id|填充文本id`。
   200201 的 name = `9200330|9200319` → 模板「{0}加速」+ 填充「5分钟」= **「5分钟加速」**。
   只取第一段会得到「{0}加速」。
2. **两版文本库要合并**, 且**占位符版不覆盖具体版**。
   APK 内置的是旧版(具体值「5分钟加速」), 设备上的 `files/text_zh_CN.ini` 是新版
   (退化成「{0}加速」)。合并规则: 旧版有具体值就保留。
3. **主线任务的 `{0}` 用 `target` 填充**, 不是删掉。
   33101001 = 「城堡升到{0}级」+ target=2 → 「城堡升到2级」。
   删掉会得到读不通的「城堡升到级」; 没有可填值时保留成「?」(如「攻打?次联盟BOSS」)。

### 重新生成映射表

```bash
# 1) 拉设备上的新版文本库(新版更全, 旧值由 APK 内置文本兜底)
adb shell "su -c 'cat /data/data/com.hcg.cok.nearme.gamecenter/files/text_zh_CN.ini'" \
    > protocol/id-names-src/text_zh_CN.device.ini

# 2) 生成(需要 /tmp/database.local.xml, 即客户端配置)
python3 ~/workspace/me/cok/frida/gen_id_names.py \
    --device-text protocol/id-names-src/text_zh_CN.device.ini
```

`gen_id_names.py` 自行从
`database.local.xml` / `gameConst.lua` / `OverviewTypeDefine.lua` / `assets/local/luaxml/*.lua`
解析, 改客户端配置后重跑即可。


## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/state` | 全部状态快照(连接/日期/金币/各 watcher 状态/队列/道具/事件/**设置**/地图索引概况) |
| GET | `/api/export` | **下载地图索引的 Excel**(xlsx, 三张表) |
| POST | `/api/action` | 见下 |

`action` 参数:

| action | 参数 | 是否连游戏服 | 说明 |
|---|---|---|---|
| `sign` / `claim` | — | 是 | 签到 / 领奖 |
| `speedup` | `{uuid, itemUuid, count}` 或 `{uuid, gold:true, qtype:N}` | 是 | 道具 / 金币加速 |
| `shield` | `{slot:N, coverOld:0\|1}` | 是 | 开保护罩 |
| `shieldslots` | — | 是 | 查槽位(按需, 不进轮询) |
| `queues` | — | 是 | 队列快照 |
| `reconnect` | — | 是 | 强制重连 |
| `autoshield` | `{enabled:true\|false}` | 否 | 被攻击自动开罩开关 |
| `hunt` | `{op:"set-level"\|"set-format"\|"on"\|"off"\|"find"\|"army", ...}` | 是 | 打野怪写操作 |
| `hunt` | `{op:"auto-start"\|"auto-stop", ...}` | 是 | 自建打怪循环 |
| **`hunt`** | `{op:"rally-state", force?:true}` | 是 | **巨型狮鹫 + 集结只读快照**(4 档时长/已知 boss/我的集结)。`force=true` 一次多扫 24 个采样点 |
| **`hunt`** | `{op:"rally-start", index?:N, level?:N, slot:1..4, num:N}` | 是 | **发起集结**(真实扣体力 20 + 兵)。不给 `index` 就自动挑一只**没有**集结的目标 |
| **`refresh-now`** | — | 是 | **立刻触发一轮轮询**(不是读缓存) |
| **`locate`** | `{name, uid?, op?:"query"\|"scan", radius?}` | 是 | **按玩家名字查地图坐标**(优先查本地索引; `op:"scan"` 用 world.get 扫区域建索引, 零消耗) |
| **`set-setting`** | `{key, value, seq}` | 否 | 保存设置(落盘, 带序号守卫) |
| **`hook-test`** | `{url, type}` | 否 | 发一条测试告警 |

`set-setting` 的 `seq` 是**单调递增序号**: 前端连续输入会并发 POST,
后端用序号挡住迟到的旧值, 不会把新值盖掉。
`set-setting` / `hook-test` 是**纯本地动作**, 不进游戏服操作锁 ——
所以慢轮询期间点它们也不会卡。

## 打野怪(体力 / 野怪等级)

对应客户端的「**自动打怪**」模块(`game/autoQueue/`),命令族全部直连实测通过。

| 操作 | 命令 | 参数 | 实测结果 |
|---|---|---|---|
| 读体力 | `autoQueue.status` | `status:INT` | 返回 `stamina` + `lastStaminaTime` |
| 读设置 | `autoQueue.data` | 无 | `lv` / `format` / `autoCount` / `force` / `status` |
| 最高怪等级 | `autoQueue.levelMaxMonster` | 无 | `maxLevel`(实测 30) |
| 设等级范围 | `autoQueue.save` | `lv:"下限;上限"` | ✅ 实测 `1;3` |
| 设编队(**槽位索引**) | `autoQueue.save` | `format:"1"` 或 `"1;2;3"` | ✅ 实测: 写 `"1"` 读回来还是 `"1"`, 服务端**原样存储** |
| 开 / 停 | `autoQueue.status` | `status:1/0` | 关 ✅ / 开 ❌(见下) |
| 找野怪坐标 | `res.tile.find` | `type:6, level:N, NoRecord:1` | ✅ 实测返回 x/y |
| 部队清单 | `world.user.march` | 无 | ✅ 101 个兵种(id/free/speed/load/attack) |
| **出征打野怪** | `world.march` | `point/type/soldiers/marchKey/...` | ✅ **实测成功, 体力 -9** |

> ⚠️ **`autoQueue.save` 的 `format` 只能写**编队槽位索引**(`"1"` / `"1;2;3"`),
> **绝不能写编成串**(`"107110,50|107012,50|…"`)。
> 游戏客户端存的就是索引(客户端 `AutoQueueController:updateFormat()` →
> `autoQueueInfo.format = atoi(formats[index])`), 服务端原样存储。
> 写编成串会把**游戏里「自动打怪」面板的设置写坏**: 客户端读回后
> `atoi("107110,50|…")` = 107110, 超过编队数(11) → 被**直接丢弃** → 面板显示空。
> (本工具旧版干过这事, 2026-10-27 已修: `set-format` 只接受索引, 写编成串直接报错拒绝)

### 自动打怪(网页自带循环, 不需要周卡)

网页的「自建自动打怪循环」走的是**手动出征**(`world.march` type=6), 所以
**不需要「自动打怪周卡」, 也不碰服务端那个功能**(页面上已把周卡入口移除)。

### ⚠️ 「停止打怪」必须在抢账号锁**之前**执行(2026-11-12 修)

**症状**: 打怪进行中点「停止打怪」→ 一直报
「账号正被占用(同账号只允许一个连接)」, **停止按钮完全失灵**。

**根因**(自己等自己):

```
打怪线程  ──持有──►  跨进程账号锁 (flock)
停止请求  ──也要──►  同一把锁  ✗ 拿不到
```

* 打怪在 `_hunter_start` 里 `account_lock(purpose="auto-hunt")` 拿锁, **一直持有到打怪结束**
* 而 `action()` 对**所有**操作都先 `account_lock(purpose="web-action")`
* `account_lock` 的**可重入判定按 thread id** —— 停止请求是**另一个线程**,
  不算 nested ⇒ 真去 flock ⇒ **同进程另一个 fd 也会冲突**(EAGAIN) ⇒ `AccountBusy`

**修法**: 「停止打怪」这个操作**先于账号锁执行** ——
先把猎人停掉(它自己会把锁还回去), 再走正常流程拿锁回读体力:

```python
if act == "hunt" and body.get("op") == "auto-stop":
    result = self._hunter_stop(refresh=False)   # 停线程 + 关连接 + 还锁
    # 锁已还回去 -> 现在才能正常拿锁, 把网页连接接回来并回读体力
    with account_lock(timeout=2.0, purpose="web-action", key=lk):
        self._ensure_client(); self._hunt_state()
```

⚠️ `_hunter_stop()` 里的顺序也必须是:
**停线程 → 关猎人连接 → 先释放锁 → 再回读体力**(回读要连游戏服, 放最后)。

* 回归: `test_web_hunt_stop.py`(6 项)—— 回退修复会复现出**一模一样**的
  「账号正被占用(同账号只允许一个连接); web-action」
* PC 网页 + 安卓 App 都走这条路径(`action=hunt, op=auto-stop`), 一处修复两端生效

### 自动喝体力药水(2026-11-10 实测)

自动打怪卡片上多了一个开关「**体力不足自动喝体力药水**」(PC 网页 + 安卓 App 都有)。
打开后, 体力不够时控制台会**自己用背包里的体力药水**, 不用手动点。

**药水道具 id**(客户端道具表 `para` 字段 = 恢复的体力点数):

| 道具 id | 恢复体力 |
|---|---|
| `200380` | +10 |
| `200381` | +50 |
| `200382` | +100 |

**使用命令**(真服实测):

```jsonc
{ "uuid": "<道具实例 uuid, 32 位 hex>", "num": <SFS INT> }
```

* `uuid` 是**道具实例 id**, 不是模板 id —— 传 `"200381"` → `E000000`
* `num` **必须编码成 SFS INT**(`TypedInt(n, SFS_INT)`), 传普通 int → `E000000`
* 实例没了 → `E100166`(没有该道具); 数量不够 → `E100165`(道具数量不足)
* 实测: `item.use` 响应 `{"itemId":"200380","itemEffectObj":{"stamina":300},"count":1}`, 体力真的涨

**道具实例 uuid 从哪来 —— `login.init` 拉背包**(详见下面「背包」章)。
`login.init` 响应里 `items` 数组就是完整背包, 每条带 `itemId` / `count` / `uuid`。
药水是**堆叠**的(一个实例 `count=N`), 实例 uuid 在 count 用完前稳定 ⇒ **拉一次缓存起来能长期用**。

**流程**:

1. 开怪前先读缓存 `accounts/<uid>.items.json` 里的药水实例
2. 缓存里没有 → **自动拉一次背包**(`login.init`, 40~50 秒, 因为响应有 95 万字节)
   → 拉到后立刻喝
3. 拉过还没有 → 说明背包里确实没有药水, 提示「背包里没有体力药水」, **不再重复拉**
   (否则每次体力不足都白等 40 秒)
4. 喝完把缓存里的 `count` 减一; 减到 0 就丢掉这个 uuid, 下次重新拉

**喝药失败不算打怪失败** —— 不计入 `fails`(那是打怪计数),
只在 note 里写明原因。`E100166` 说明实例失效, 直接丢掉这个 uuid 等下次重学。

**手动拉背包**: 卡上有个「同步体力药水」按钮(约 45 秒),
拉完下方会显示「已抓到实例: 200380(+10体力 ×1)、200381(+50体力 ×133) · 每瓶 +50 体力」。
安卓端在「操作」页 → 展开「自动打怪」卡片 → 同样的开关 + 「同步体力药水」按钮。

> ⚠️ 服务端**自己**也有代喝药功能(`autoQueue.save {saveItems:"200380;1|200381;2"}`),
> 但 `autoQueue.status {status:1}` 需要「自动打怪周卡」(客户端 k2=766437),
> 4 个账号全部 `E000000` ⇒ **这条路放弃**, 控制台走自己发 `item.use`。

### 多队并行

* **并行队伍数**可设 1~8 队(默认 4)
* **每队绑定一个互不相同的兵种** —— 这是判定准确的关键:
  出发时记下该兵种 `army[].march` 的基线, 之后该兵种外勤数回到基线
  就说明这支队回来了。各队兵种不同, 彼此不会干扰。
  ⚠️ 这条已作废(2026-11-09): 现在**同一种兵可以开多队**, 判回改用
  **行军 uuid**(见下), 不再靠兵种基线。
* **并发数随体力自动收缩**: 体力是**按怪**消耗的(并行 N 队 = N 倍消耗速度),
  而体力恢复只有约 1 点 / 130 秒。所以每派一队前都重新算"体力够不够再派一队",
  体力不够就少派, 不会派出打不动的队。
* **体力不足不算失败**(2026-10-25 修): 服务端回 `E100047` = "体力不足, 不能发起攻击"
  (设备文本表实测)。这是**正常等待**, 不是出错:
  * 不计入 `fails` —— 否则计数全是噪音(修之前出现过 `kills=9 / fails=124`,
    那 124 次"失败"其实只是没体力)
  * **不再白跑找怪** —— 体力不够时直接跳过, 不发 `find_monster` 请求(纯浪费往返)
  * 立刻停止本轮派队, 等下一轮恢复
* 本地体力读数与服务端判断偶尔有出入(本地说够、服务端说不够),
  所以两条路都要拦: 本地预检 + 服务端 `E100047` 兜底。

### 一次出征带多个兵种(混编) + 同兵种连续/并行出征

2026-11-09 按用户要求重做, 协议规则全部**真服实测**过:

| 能力 | 说明 | 实测 |
|---|---|---|
| **一次出征多个兵种** | 一支队 = 一个「编成」, 可带 1~4 种兵 | 标准+标准 ✅ / 活动+活动 ✅ |
| **跨类混编被拒** | 活动限定兵种(8 位 id) + 普通兵种(6 位 `107xxx`) → `E000000` | ❌ 服务端拒绝 |
| **同兵种并行多队** | 同一种兵可以同时开多队出征 | ✅ uuid 各不相同 |
| **同兵种连续出征** | 一队回来后可以**再次**出征 | ✅ 66 秒连打 2 只 |

* **混编只在同类里做**: `cok_hunt._army_class()` 把兵种分成
  `std`(6 位 `107xxx`) / `act`(其它), 编排时只补同类兵种。
* **marchKey 的多兵种拼接顺序 = 兵种 id 字典序升序**:
  服务端自己按 key 升序遍历 `soldiers` 校验 marchKey,
  所以写错顺序 / 写错内容 → `E000000`(实测: 倒序拼、原始顺序拼都失败)。
* **`soldiers` 的数量必须编码成 SFS `INT`**(不是 BYTE) —— 压成 BYTE 会被拒。
* **判回靠行军 uuid**: 每次出征服务端在 `$_monitor_log_$.uuid` 里给一个 uuid,
  这个 uuid 从 `world.user.march` 的 `m` 列表里消失 = 这支部队到家了。
  混编队整队共用一个 uuid, 外勤数 = 各兵种外勤数之和。
* **判回后清空 uuid** → 同一队可以连续再出征(不清空的话, 一派出就被判"已回来")。
* **一轮可派多队**(上限 4 队/轮 + 并发上限 + 体力约束) —— 之前 `if launched: break`
  会把打怪串行化成一次只派一队。

**页面上的「每队兵种」**(1~4, 默认 1):
1 = 每队只用一种兵(旧行为); 2+ = 每队最多带 N 种兵(混编)。
存在 `web-settings.json` 的 `huntMix`, 安卓端同名。

队伍进度里, 混编队的「数量」列会按兵种拆开显示(`遗迹天使巨像 50 + 血鸦残虐弩手 50`)。

### 打怪击杀计入「任务达成明细」

* 自动打怪的**累计击杀数**按**增量**记进任务达成明细, kind = `hunt_kills`,
  面板标签 = 「打怪击杀」。
* **只记累计数, 不记明细**(用户 2026-11-09 明确选的): `detail` 留空,
  面板上只显示「打怪击杀 N」, 不展开每只怪的条目。
* 增量记账(`_record_hunt_kills`): 只有比上次多出来的部分才算新击杀,
  否则每轮 tick 都加一次会暴涨。重新开一轮打怪时计数从 0 重新开始。

### ⚠️ 找怪次数 —— **SVIP 无限**, 非 VIP 每天 6 次(2026-11-11/12 实测 + 修崩溃)

**找怪坐标靠 `res.tile.find {type:6, level:N}`**, 每派一队消耗一次「今日找怪次数」。

| 账号类型 | 每日次数 | 客户端提示 |
|---|---|---|
| **SVIP** | **无限** | 113230「激活VIP可以无限制」 |
| 普通 | 6 次 | 113228「今日剩余使用次数不足, 激活VIP可以无限制」 |

次数**按天重置**(实测次日 `world.resSearchCount` 归 0)。

**服务端把次数放在 `login.init` 的 `world` 段**:

```
login.init -> world.maxSearchCount  = 6    # 每日上限
           -> world.resSearchCount  = 0    # 已用次数
```

⚠️⚠️ **`maxSearchCount` 对 SVIP 账号也照样下发 6** —— 它**不代表**这个号实际的上限!
**绝不能拿它当拦截阈值**: 2026-11-12 就因为拿它硬拦, 把 SVIP 号打几轮就卡成
「今日找怪次数已用完, 还剩 xxx 秒冷却」(用户实测反馈)。
⇒ **服务端才是唯一权威**: 只有它真的返回空坐标才算次数用完。
本地计数只用来**显示**「今日已用 N 次」。

**服务端"没找到"的两种空形态**(客户端 Lua
`game/command/IFFindResTileCmd.lua:handleReceive` 明确区分):

| 服务端返回 | 含义 | 客户端提示 |
|---|---|---|
| **x / y 字段缺失(None)** | **今日找怪次数用完** | 113228 |
| **x == -1 / y == -1** | 世界上没有这个等级的怪 | 113229 |

两种都**没有 errorCode**, 所以**不能只看 errorCode 判断成功**。

**⚠️ 之前的崩溃(已修)**:
这两种「空」之前一律被当成成功(`ok=True, x=None, y=None`),
后面 `point_index(None, None)` 里 `int(None)` 直接抛

```
TypeError: int() argument must be a string, a bytes-like object or a real number, not 'NoneType'
```

→ 自动打怪每轮都崩 → 连续 5 次异常 → **自动停止**(安卓端提示
「异常: int() argument ... not 'NoneType'」, 5 支队伍全卡在「待命」)。

**现在的行为**:

* `find_monster` 把两种「空」分类成 `SEARCH_LIMIT` / `NO_TARGET`, 都**不算打怪失败**
  (不进 `fails`)
* `point_index` 对 `None`/非法值返回 0 而不是抛异常
* **不做任何本地次数拦截**(SVIP 号必须能一直打); 本地计数只显示在
  队伍进度里的「今日已用 N 次」
* 服务端真的回 `SEARCH_LIMIT`(只可能发生在非 VIP 号)→ **直接停止**并说明
  「今日找怪次数已用完(非 VIP 每天 6 次, 每日重置; SVIP 无限)。已停止, 明天再来」
  (不再做倒计时冷却 —— 次数按天重置, 倒计时毫无意义)
* 打怪循环的异常处理会把 **traceback 记进 `state["traceback"]`** 并打印到控制台,
  以后再出这类错能直接定位到行(之前只有一行 `str(e)`, 只能靠猜)
* 回归: `test_hunt_find.py`(10 项, 含「本地计数永不拦截」用例) + 原 5 组测试全绿

**⇒ SVIP 号的实际限制**: 没有次数限制, 只有**体力**(每队 9 点)和**服务器节流**
(`res.tile.find` 连续太多次会被节流, 所以一轮最多派 `MAX_LAUNCH_PER_ROUND`=4 队)。


### 队伍编成(不用手填 id)

「队伍编成」是**下拉选择**: 每队一行 = 兵种下拉 + 数量。
下拉数据来自 `world.user.march`, 带**中文名**和**可用数量**
(中文名从 `id-names.json` 取, 复合名 `{{名|名|...}}` 会清洗成第一个)。

⚠️ 活动限定兵种(8 位 id)也能参与编排 —— 但**不能和普通兵种混编**
(服务端回 `E000000`), 所以混编时只会在同类里补(见上面的「混编」段)。

编成保存在**后端设置**(`web-settings.json` 的 `squadSpec`),
刷新页面 / 换浏览器都不丢。

> ⚠️ **网页的自动打怪不写游戏设置**: 网页自己用 `world.march` 出征
> (不经过游戏的自动打怪队列), 因此**不会**动 `autoQueue.format`。
> 网页侧有独立的编队(按 gameUid 分桶, 见下), 跟游戏里的编队互不干扰。

### 编队预设(11 个, 对齐游戏)

游戏里最多能预设 **11 个编队**(客户端 `CommonLib/commonBaseFunc.lua`
`GgetFormationCount()`: 基础 5 个 + SVIP/特效加成, 上限 12), 网页这边也做 11 个槽位。

**只保留游戏里的编队设置, 手动编排已隐藏**(2026-10-27 定的):

| 元素 | 说明 |
|---|---|
| **每队兵数** | 输入框(默认 5000)—— 每队派多少个兵 |
| **并行队伍** | 输入框(默认 4)—— 同时几队出征 |
| 兵种搭配 | **网页自动**: 每队一个「编成」, 默认 1 种兵(可开「每队兵种」到 4 种做混编), 兵种按战力从高到低挑, 数量 = `min(每队兵数, 该兵可用量)` —— 库存不够就按库存来 |
| 编队槽位(编队1~11) | **已隐藏**(2026-10-27 用户决定收回): 游戏「部队」界面的 11 个预设编队服务端不下发, 网页既读不到也用不上 |

手动那套(每队一行兵种下拉+数量、「按可用兵自动编成」、「保存编成」、「刷新兵种」)
以及编队下拉/「读游戏当前编成」/「用这个编队」都已经撤掉 —— 页面只留两个数字输入框。

> **为什么不用游戏里的编队**: 服务端 `autoQueue.format` 存的是**槽位索引**
> ("1"), 网页能读到的也只是这个索引; 编队1 里**具体是哪几个兵、各多少**
> 服务端根本不下发(init 全量 21440 字节 / 登录响应 150 字段里都没有 formation)。
> 所以"用游戏里的编队1 打怪"在协议层做不到, 只能网页自己按库存搭配。

#### 打怪流程

| 步骤 | 做什么 |
|---|---|
| 等级范围 | 目标野怪等级(下限), 「保存等级」会写回游戏的 `autoQueue.lv` |
| 每队兵数 / 并行队伍 | 页面上填, 网页自己按库存搭配兵种 |
| 「开始打怪」 | 网页自己出征(`world.march`), 不用周卡 |
| 没周卡时 | (走游戏队列的旧路径会回 `E000000`) —— 现在网页只用自建路径 |

实测(果盘国服号, 15 级野怪): 2 队各 1000 → **25 秒打 2 只**,
体力 990→900(每只 10 点)。

#### ⚠️ 坑: 重复派队会狂烧体力(2026-10-27 修)

刚派出时服务端的**行军统计还没更新**(`world.user.march` 里该兵种的 `march`
仍是 0), 这时 `march <= base_march` 成立 -> 误判"已回来" -> **立刻再派一次**
-> 疯狂重复派出。实测一次烧掉 **574 点体力(57 只怪)而 kills 计数还是 0**。

三条防线:

1. `MIN_LAUNCH_GAP = 30` —— 同一支队伍两次派出之间的最小间隔,
   派出后不足 30 秒不判"已回来"
2. `STAMINA_BURST_LIMIT = 200` / 60 秒 —— 体力掉太快就**自动停**并说明原因
   (正常 4 队并行大约 20~40 点/分钟)
3. 启动新的打怪前**先停掉旧的猎人线程** —— 否则会出现两个猎人同时打,
   同样会狂烧体力

验证: 修复后同样用 1 级怪 + 1000 兵 + 不限次数跑 110 秒 ->
打 4 只怪(kills 计数正确), 体力 288->229, 不再重复派。

#### ⚠️ 坑: 同账号只允许一个连接, 网页内部自己会互踢

游戏服**同账号只允许一个连接**。打怪时网页有三条路都想用这个账号:
轮询连接 / 推送监听(`shield_watch`) / 打怪连接。三条一起用就会互相踢,
表现是「点打怪后十几分钟没有任何动作, 最后报连接被服务端关闭」。修法:

1. 轮询跳过时返回的 note **必须带"让出账号"关键字** —— `_loop` 靠它判断
   "这轮别碰连接, 睡到下轮"。少了它就会继续走「推送监听」分支。
2. `shield_watch` 睡眠心跳: **打怪在跑时直接 return**, 绝不 ping / 重连。
3. 心跳异常后的**重连**也要拦: 打怪在跑时不重连(重连 = 踢掉打怪那条)。
4. 启动打怪时**先关掉网页自己的连接**再连打怪那条 —— 任何时刻只有一个连接。

打怪期间网页轮询会跳过(页面显示"自动打怪占用连接"), 这是设计内的让路;
代价是**自动开罩在这段时间收不到推送**(打怪占着连接, 没法同时收)。

#### ⚠️ 安卓端: 停不掉游戏 App + 被踢后没有退路(2026-11-01 修复)

安卓端点「自动打怪」立刻退出, 现场是
`hunt_start → hunt_step(stamina) → hunt_error("连接被服务端关闭(已收 0/3 字节)") → hunt_stopped`。
根因**不是**打怪循环本身(实机打怪完全正常), 是**抢账号**:

1. **停不掉游戏 App**: 桌面端靠 `adb shell am force-stop` 把游戏 App 停掉,
   安卓设备上**没有 adb** -> `stop_app()` 永远失败 -> 游戏 App 继续占着账号。
   现在安卓端改走平台钩子 `set_platform_stop_app()`:
   `ActivityManager.killBackgroundProcesses()`(权限 `KILL_BACKGROUND_PROCESSES`,
   普通权限)。两个坑:
   - **Chaquopy 17 没有 `jnius` 模块**, 也没有 `Python.getContext()`;
     只能用新 API `from com.chaquo.python import Python` +
     `Python.getInstance().getPlatform().getApplication()`。
   - **Android 11+ 包可见性**: 查不到游戏包时 `getApplicationInfo()` 抛异常,
     不能拿它当前提(否则钩子等于没接上); Manifest 里用 `<queries>` 放开。
   - 注意 `killBackgroundProcesses` 只杀 **cached(adj>=900)** 的进程;
     游戏 App 处于 adj=100(APP 态) 时杀不掉 —— 这时靠下面的重连兜底。
2. **被踢了没有退路**: 以前一收到致命断连就直接 `stopped`。
   现在 `AutoHunter` 收到致命断连会调 `on_reconnect` 重建连接
   (先再让一次路 -> 停游戏 App -> 重连), 成功就**继续打怪**。
   实测(安卓端, 游戏 App 在线占着账号):
   `hunt_error(Broken pipe) → hunt_reconnect → hunt_reconnected → 继续打怪`,
   不再是 `hunt_error → hunt_stopped`。
3. **失败要给出能照做的提示**: `stop_app()` 失败时 note 补一句
   "游戏 App 可能仍在线, 请先完全退出游戏 App 再开始打怪"。

#### ⚠️ 安卓端: 系统"冷冻"会让内嵌 Python 服务整个停摆(2026-11-01 发现)

安卓 12+ 的缓存进程冷冻器(以及 OPPO 的 Hans)会把后台的控制台 App
**冻结**(所有线程停在 `do_freezer_trap`), 于是内嵌的 HTTP 服务**完全不响应**
(TCP 能连上但不回数据)。回到前台后立刻恢复。
症状: App 切后台一段时间后再切回来, 页面请求全部超时。
后台自动化规则(自动签到/天空之境自动领奖…)在冷冻期间同样不跑。

#### ⚠️ 天空之境: 一个 UnboundLocalError 能带崩整轮刷新(2026-11-01 修复)

`_sky_tick()` 里 `reward_result` / `explore_result` 原来只在分支内赋值,
**"只开自动领奖不开自动探索"(探索默认关)时领完奖走到 `if explore_result:`
直接 UnboundLocalError** —— 而 `_sky_tick` 是被裸调的, 异常一路冒到
`_poll_locked`, 于是**后面的福利/积分/联盟/领地自动全都不跑**,
连"每日签到"都不再入账。真实服务端复现: 领奖成功 -> UnboundLocalError。

三处修复:

1. `reward_result` / `explore_result` **先初始化为 None**。
2. **领奖和记账解耦**: 领奖成功立刻调 `_record_sky_reward()`,
   记账的异常只记日志, 绝不能改写"领奖成功"这个结论。
3. 所有"顺风车"子任务改用 `_safe_tick()` 包一层, 单个失败不再带崩整轮。

`_task_stats_view()` 的 labels 里补了 `"sky_reward": "天空之境探索奖励"`,
安卓端「今日/本周/本月」面板才会显示中文名而不是原始 key。

`autoQueue.data` 实测返回:

```json
{"format": "107110,50|107012,50|107111,50|107212,50",   ← 编成(兵种id,数量|…)
 "lv": "15;16", "autoCount": 3, "force": 1, "status": 0,
 "saveItems": "", "useItems": ""}
```

#### ⚠️ 三个必须讲清楚的地方(2026-10-27 实测)

**① 读的是「自动打怪」当前编成, 不是「部队」界面的预设编队**

`autoQueue.data` 里的 `format` 是**游戏「自动打怪」面板正在用的那一支编成**,
但它的**格式取决于服务端存的是什么**, 有三种形态(实测):

| format | 形态 | 含义 |
|---|---|---|
| `""` | empty | 这个号没设过「自动打怪」的编成 |
| `"1"` / `"1;2;3"` | **index** | **游戏客户端的正常形式** —— 槽位索引, 意思就是"用游戏里的编队1" |
| `"107110,50\|107012,50\|…"` | **army** | ⚠️ **被工具写坏的格式**(见下), 游戏客户端读回后 `atoi()` 成 107110, 超过编队数(11)被**直接丢弃** -> 面板显示空 |

客户端存的是**索引**(`AutoQueueController:updateFormat()` ->
`autoQueueInfo.format = atoi(formats[index])`), 服务端**原样存储**
(实测: 写 `"1"` 读回来还是 `"1"`, 不展开成编成)。

**但「部队」界面那 11 个预设编队(编队1~11)本身读不到**: 它们在 native
`TroopsController` 里(客户端 `NewTroopsView` 用 `getFormatNameByIndex(i)` 取名),
服务端下发字段名 `army_formation` **只用于锦标赛**(`TournamentController`),
实测 **init 推送(21440 字节全量玩家数据)和登录响应(150 个字段)里都没有它**,
也没有任何命令能读出来(`formation.getData` 只是"部队界面排序设置":
uid/level/lvOrder/typeOrder/numOrder/percent; `formation.list` / `formation.info`
只回 `{"success":true}` 没有数据)。

👉 **所以"编队1 是哪几个兵、各多少"这件事, 网页做不到**。能做到的是:

* **游戏自己用编队1 打**(网页点「用这个编队」把索引写回游戏, 然后开游戏里的
  自动打怪) —— 需要「自动打怪周卡」
* **网页自己打**, 用**可派兵种**自动编排(见下) —— 不需要周卡

**② 页面不显示兵种/数量**

游戏「部队」界面的 11 个预设编队**内容**(兵种+数量)服务端不下发, 所以
**网页既不显示、也不让用户填** —— 用户只需要在下拉里选"用哪个编队"。
「可派兵种」那一块(每个兵种多少可用)也一并撤掉了。

**③ 编成按账号分桶, 不串号**

游戏里的编成是**每个账号各自**的, 所以编队预设按 gameUid 分桶存
(`web-settings.json` 的 `squadPresetsAcc`: `{gameUid: {槽位: 编成}}`),
A 号读来的编成不会出现在 B 号名下。没有分桶时才回退旧的全局 `squadPresets`。
回归测试: `python3 test_squad_isolation.py`

**③ 读的时候要标明是哪个号**

多账号下最容易出的错就是"在手机上给 A 号设了编队, 网页连着 B 号, 读出来自然是 B 的"。
所以读回的响应里带 `account` / `accountKey`, 页面也会显示
`游戏里(主号(元气少女李逵))的自动打怪设置: …`。
读到 index 时, 页面会**自动把编队下拉定位到游戏正在用的那个编队**(编队1)。

⚠ 游戏新界面的 `format` 可能是 ";" 分隔的**编队索引**(如 "3;5"), 那种解不出具体兵种
——`read_autoqueue` 会标 `indexed=true`, 页面提示"游戏里用的是编队索引, 解不出具体兵种"。

⚠ **游戏预设里的兵种, 玩家可能根本没有**: 实测游戏存的编成是
`107110,50|107012,50|107111,50|107212,50`(狮鹫突袭者/蛮族督军/天马骑士/修罗射手),
而玩家只有 狮鹫突袭者/天马骑士/杀戮骑兵/神圣骑士 → 蛮族督军、修罗射手**没有库存**。
网页里这类 id 会显示成「蛮族督军 · 可用 0」而不是被静默换成第一个兵种
(踩过这个坑: 匹配不到 option → 下拉全落到第一个选项 → 4 队全是同一个兵种 → 编成全错)。
出征时没有库存的队会自动跳过, 页面也会提示"其中 N 个兵种你没有"。

### 页面上的进度

每支队伍一行: 队号 / 兵种 / 数量 / 状态(待命·出征中·已回来) / 目标坐标 / 已打数。
「开始自动打怪」点了以后按钮变成「已开启」并禁用; 没开的时候「停止」置灰。


「自动打怪」这个**服务端功能**(`autoQueue.status {1}`)需要「自动打怪周卡」
(道具 `771836`, 状态 id `22604360`), 没周卡时服务端返回 **E000000**。
**但手动出征同样扣体力**, 所以网页自己做循环即可, 不受周卡限制:

```
找怪(res.tile.find) → 换算 index → 算 marchKey → 出征(world.march) → 等结算 → 下一只
```

`AutoHunter` 实现在 `cok_hunt.py`, 网页上点「开始自动打怪」即启动(用一条**常驻连接**,
App 会被踢下线; 写操作有二次确认)。

> **⚠️ 开自动打怪会自动 `am force-stop` 掉 App**。因为游戏服**同账号只允许一个连接**,
> App 占着账号时网页连上去会被服务端主动断开 —— 表现成"命令不被接受", 其实是互踢。
> 这个坑排查过一次, 任何"连接被服务端关闭"都该先排除它。

**坐标换算(静态反汇编得出, 已用服务端回显验证)**:
`libgame.so` 里 `WorldController::getIndexByPoint`(device 版 `0xecb8d8`):

```
index = (uint)point.x + 1 + (uint)((float)w1 * point.y)     // w1 = 1201
```

即 **`index = y*1201 + x + 1`**(y 是主维度)。
**验证**: 找 1 级怪得坐标 (504,915) → 算得 index `1099420` → 出征后服务端回显
`"dp": 1099420`, 完全一致。**marchKey 错则服务端回 E000000, 对则出征成功** ——
所以 marchKey 也是服务端校验的。

**marchKey 算法**(客户端 `AutoQueueInfo:autoMarch`):
`md5( index + "1021" + (type+1)*1000 + [兵种id, speed, load, 数量]* + 盐 )`
多兵种时拼接顺序取决于客户端 `ipairs4ScatteredT`(C++ 散列表遍历序), 未确定 ——
所以实现**只用单兵种**(顺序唯一, 可复现)。`speed`/`load` 取自 `world.user.march`。

**⚠️ `soldiers` 的数量必须显式编码成 SFS INT** —— 通用编码会把普通 Python int
压成 BYTE(0x02), 服务端回 E000000。key 是字符串(客户端 CCDictionary key 必为 string)。

**⚠️ 编成里不能混活动限定兵种**: `575xxxxx` / `40400xxx` 这类 8 位 id 与普通兵种(6 位 `107xxx`)
混编时服务端回 E000000(单独一个 575 兵种可以)。页面的「按可用兵自动编成」只挑标准兵种。

**体力实测数据(2026-10-24)**:
* 每打一只野怪扣 **9** 点体力(113→104, 108→99)
* 体力**不靠战斗胜利返还**, 只随时间恢复, 约 **1 点 / 130 秒**
* **体力上限 = 1000**(不是 100!)。服务端不下发这个字段, 它在**客户端配置表**:
  `ItemSpec id=auto_kill_monster` 的 `k4` = `1000`
  (客户端 `AutoQueueController:getStaminaLimit()` ->
  `getPropByIdGroup('data_config','auto_kill_monster','k4')`)。
  之前代码里写死 `STAMINA_MAX=100`, 于是页面显示成 "154/100" / "990/100"。
  现在从 `game-config.json` 读(可用 `COK_STAMINA_MAX` 环境变量覆盖)。

**循环判据(实测)**: 战斗结算的 push 不稳定收到(有时是
`push.general.awake.challenge.monster.lose` 这种名字), 所以**不靠 push**,
而是轮询 `world.user.march` 的 `army[].march` —— 部队在外时该值 > 0, 回来了就归零。

**端到端实测通过**:
* 直连跑 `AutoHunter`(1 级怪 / 1 兵 / 最多 2 只): 打了 2 只, 0 失败,
  中间正确出现「等部队回来(还有 1 在外)」→ `troops_out` 1→0 → 再打下一只
* 网页点「开始自动打怪」: `kills:1, fails:0`, 目标怪 (545,940) → index 1129486

**找怪只查坐标(不扣体力, 每天搜索次数有限, 实测 `maxSearchCount=6`)**。



## 巨型狮鹫 · 联盟集结(2026-11-01 / 11-02 实测)

在「打野怪」卡里多了一个 **巨型狮鹫 · 集结** 面板: 选等级 -> 选目标 -> 选集结时间 -> 发起集结。

代码在 `cok_rally.py`(独立模块, `cok_hunt.py` 继续只管体力/普通野怪)。

### 巨型狮鹫是什么

「活动怪首领」。客户端 `ItemSpec` id = `902113`(12级) / `902114`(21级) /
`902115`(30级) / `902150`(35级), `name=650066`, `boss="2"`。
地图地块类型是 `t=15`(`WorldCityType.ActBossTile`), 地块里 `t1` 就是 monsterId。

### ⚠️ 找怪: 不用 `res.tile.find`(那个每日次数有限)

* 客户端用的是 `res.tile.find {type:7, level:N}`(活动怪搜索), 但**每日次数有限**
  (用完回 `x=-1,y=-1`, 错误码 `113228` = 今日剩余使用次数不足)。
  自动打怪需要**反复**找同一个怪, 所以不能用它。
* 改用 `world.get` 读地块, **不限次**, 不消耗任何道具/资源/体力:
  ```
  world.get { x:INT, y:INT, type:INT(0), serverId:INT, timeStamp:INT }
  -> points[] 里找 {"t":15, "t1":"902113", "i":<index>, "mchp":.., "mmhp":.., "st":.., "rt":..}
  ```
  `i` 就是发起集结时用的 `point`(= `cok_map.point_to_index`)。
* ⚠️ **类型必须显式 INT**(`TypedInt(v, SFS_INT)`), 否则回 `E000000`。

### ⚠️ 巨型狮鹫是**全图分布**的(2026-11-02 实测, 推翻早先结论)

一开始以为 boss 只刷在一个小区域里(确实扫到过 137 只集中在
x 849~1175 / y 552~797)。后来**随机取 16 个点扫, 14 个点都命中**(共 18 只),
才确认是**全图都有**。那个"密集区"只是碰巧。

⇒ 所以**不需要知道出生区域**: 全图铺一张采样网格(步长 50, 24x24 = 576 个采样点),
每点一次 `world.get` 大约能碰到 1 只。目标列表靠**轮转扫描 + 注册表**慢慢补全。

### ⚠️⚠️ 服务端的两个硬限制(2026-11-02 实测, 决定了整个扫描设计)

1. **连续 `world.get` 不间隔 -> 服务端直接不响应**(客户端超时)。
   → 每次调用之间必须隔 `SCAN_INTERVAL`(0.15s)。
2. **连续 `world.get` 约 70 次 -> 服务端主动断开连接**
   ("连接被服务端关闭(已收 0/3 字节)"), 之后重试全是 Broken pipe。
   → 扫描必须能**重建连接**后继续(`cok_rally.scan_bosses(on_reconnect=...)`;
   网页侧实现在 `cok_web.py:_rally_reconnect`)。

### 扫描策略(轮转 + 注册表 + 落盘)

* 平时(页面每 15 秒拉一次): 只扫 **6 个**采样点(约 4 秒), 游标往前推。
* 点「扫描」: 一次多扫 `SCAN_BATCH=24` 个点(约 17 秒)。
  **不是**全图 —— 全图 576 点要 7 分钟, 不能让人干等。
* 结果并进 `boss-registry.json`(`COK_DATA_DIR` 下), 页面重启不用重扫。
  6 小时没再见到就认为这只已经消失。
* 页面每 15 秒单独拉一次集结状态(独立定时器), **不塞进主轮询** ——
  主轮询 5 秒一次, 加几次 `world.get` 会明显拖慢刷新。

### 发起集结: `world.march {type:4, wtIndex:N}`

```
world.march {
  point:INT(index), type:INT(4),        # 4 = MarchMethodType.MethodRally
  soldiers:{armyId:INT(num)},
  generalId:"", petDragonUid:"", aormationId:"", autoQueue:0,
  marchKey:md5(...),                     # ★ 必须按 type=4 算, 不是打野怪的 type=6
  wtIndex:INT(1..4)                      # ★ 集结时长档位序号
}
-> allianceBattleTeam{ teamId, monsterId, member[], ... }
```

客户端调用链(逆向):
`MonsterTilePopView.doAttack()` -> `AllianceManager:call("openAllianceMassView")`
-> `AllianceMassTeamViewLua.onClickBtn` -> `openMarchDeploy(..., bType=MethodRally, tag=wtIndex)`
-> `gameConst.lua:1354 MarchMethodType.MethodRally = 4`。

### 集结时间(4 档)从哪来

* 客户端**只发档位序号** `wtIndex` 1..4(按钮 `m_btn1..m_btn4`),
  实际分钟数由**服务端配置**决定: `login.dataconfig` -> `dataConfig.world_rally`
  的 `k1..k4`。实测区服 2223: **k1=5 / k2=10 / k3=30 / k4=60 分钟**。
  不同区服可能不同, 所以**每次都读, 不写死**。
* **只读交叉验证**(不用再发集结就能确认服务端按配置执行):
  `alliance.team.ls` 里每支集结都有 `createTime` / `waitTime` / `marchTime`,
  单位是**毫秒**; `waitTime - createTime` 就是服务端实际执行的档位时长。
  * 实测 21 级巨型狮鹫的 3 支集结: `waitTime - createTime` = **正好 5.0 分钟**
    (= k1) -> 证明 `wtIndex=1` -> 5 分钟。
  * 实测本工具发起的 `wtIndex=2` 集结: `wait_minutes = 10.0`
    (= k2) -> 证明 `wtIndex=2` -> 10 分钟。
  * `marchTime` 是**真正出发**的时间(比 `waitTime` 晚 1~2 分钟, 集结结束后的行军)。
* 客户端显示值还会被「集结时间」作用号修正(`JIJIE_TIME=240` / `JIJIE_SUBT=416`,
  显示 = `k值*pro - subT`)。那是客户端本地显示, 服务端执行的是 k 值。

### ⚠️ 同一目标只能有一支集结

错误码 `115212` = 对同一个敌人只能创建一支队伍。
⇒ 页面把「已经有集结」的目标标成 `[已有集结]`, 自动挑目标时跳过它们。
判定必须用集结条目里的 **`targetId`(目标地块 index)**,
**不能**用 `monsterId` —— 同一个等级有几十只 boss, 用 monsterId 会把整片都标成忙。

### 联盟集结列表 `alliance.team.ls {side:1}`

返回 `list[]` + `helplist[]`。`list` 里混着**普通行军**和**集结**, 靠
`targetType=15`(= ActBossTile) 区分。每条集结的字段(2026-11-02 实测):

| 字段 | 含义 |
|---|---|
| `targetType` | 15 = 目标是活动怪首领 |
| `targetId` | **目标的地图 index**(判定"这只已有集结"用这个) |
| `monsterId` | 902113 / 902114 / 902115 / 902150 |
| `createTime` / `waitTime` / `marchTime` | **毫秒**时间戳 |
| `attackId` / `attackName` | 发起人 uid / 名字 |
| `member[]` | 参战成员(`uid` / `userId`) |

判定"是不是我的集结": `attackId == 本账号 uid`, 或 `member[].uid` /
`member[].userId == 本账号 uid`(三种都要认)。

### ⚠️ 真实副作用

发起集结会**真的**消耗: 体力 **20 点/次**(首领怪 `usePower`=20) + 士兵,
并在联盟里建一个集结(别的成员能加入)。所以:
* 做成**显式按钮**, 不塞进 `AutoHunter` 自动循环 —— 自动循环会连续撞 `115212`。
* 页面点「发起集结」前有二次确认弹窗, 写明目标/时长/兵数/代价。

### 错误码(设备 `text_zh_CN.ini` 实测)

| 码 | 含义 |
|---|---|
| `115212` | 对同一个目标只能创建一支队伍 |
| `115218` | 需要加入联盟才能使用集结功能 |
| `115219` | 队伍已经出发, 不能加入 |
| `113228` | 今日剩余使用次数不足(`res.tile.find` 用完) |
| `E100047` | 体力不足 |

### 页面用法

1. 「等级」选 12 / 21 / 30(只显示地图上实际有的等级)。
2. 「目标」选具体哪一只(带血量; 已有集结的会标出来, 默认会挑一只**没有**集结的)。
3. 「集结时间」选 4 档之一(分钟数是服务端下发的实际值)。
4. 「派兵」填数量(自动选可用兵种, 库存不够就按库存)。
5. 点「发起集结」-> 二次确认 -> 真正出征。

### 安卓端(2026-11-02 已装)

* **原生「操作」页**有同样的面板(`OperationsScreen.kt:RallyCard`),
  紧跟在「自动打怪」卡下面; **「完整高级控制台」**(WebView)里也有同一套网页面板。
* 原生侧走 `ConsoleViewModel.loadRally()` / `startRally()` ->
  `POST /api/action {action:"hunt", op:"rally-state"|"rally-start"}`。
* 集结状态**不进 `/api/state`** —— 它要发 `world.get` 拉地块, 比主轮询慢得多。
  原生侧只在进「操作」页时读一次, 之后靠卡片上的「刷新」手动更新,
  **不跟主轮询抢账号连接**。
* ⚠️ 注册表 `boss-registry.json` 是运行时文件, 安卓端必须落在 `files/cok/data`
  (不能写进只读的 assets)。`cok_rally` 默认目录用 `accounts.DATA_ROOT`,
  网页切账号时调 `cok_rally.set_data_dir(...)` 跟 `cok_map` 保持一致。

### 命令行(不依赖网页)

```bash
# 只读: 读集结状态 + 扫 boss
python3 cok_rally.py --account <uid-main>

# 发起集结(真实消耗体力 20 + 兵)
python3 cok_rally.py --account <uid-main> --start 12 --slot 3 --num 200
```

### 配套脚本

| 脚本 | 用途 |
|---|---|
| `test_rally.py` | 单元测试(53 项, 不连游戏服, 零消耗) |
| `probe_boss_zone.py` / `probe_boss_zone2.py` | 区域边界探测(带自动重连) |
| `seed_boss_registry.py` | 灌注册表 + 全图抽样打底 |
| `boss-registry.json` | 已知巨型狮鹫注册表(落盘, 页面重启不用重扫) |



## 保护罩(战争守护)

### 机制(2026-10-25 实测)

* `onekeybuff.use {type: 槽位号, coverOld: 0|1}` —— **只传槽位号**,
  开哪种规格由**槽位里放的道具**决定。
* 槽位用 `onekeybuff.save {type: 槽位号, statusList: "道具id;道具id"}` 写。
  `statusList` 格式是**分号分隔的道具 id, 不带数量**
  (见 `assets/lua_static/game/OneKeyBuff/OneKeyBuffSelectView.lua`)。
* ⚠️ **槽位为空时 `onekeybuff.use` 会静默失败**: 不报错、也不生效。
  所以网页在开罩时会**先写槽位再开罩**, 并用「有没有拿到 `shieldEndTime`」
  判断是否真的开成 —— 不能只看 errorCode。
* `onekeybuff.get` 响应:
  * 顶层 `shieldEndTime` —— **只有当前有罩时服务端才带**(毫秒时间戳)
  * `backList` —— 三个槽位, 每个的 `statusList[].itemId` 决定开哪种规格
* 保护罩规格(道具 id / 时长)由 `shield-specs.json` 给出,
  由 `~/workspace/me/cok/frida/gen_shield_specs.py` 从
  `database.local.xml` 的 goods 组生成:
  * 筛选条件 `city_buff="1"` 且 `type2="1"`
  * **时长 = `display_quantity` 的第二段**(`1|28800` = 8 小时);
    没有该字段时从道具名里解析("7天" / "30天")

| 道具 id | 名称 | 时长 |
|---|---|---|
| 212116 | 霸主战争守护1小时 | 1 小时 |
| 200410 | 战争守护8小时 | 8 小时 |
| 212146 | 帝王战争守护8小时 | 8 小时 |
| 200411 | 战争守护24小时 | 24 小时 |
| 200412 | 战争守护3天 | 72 小时 |
| 200408 | 战争守护7天 | 168 小时 |
| 36009790 | 战争守护15天 | 360 小时 |
| 200413 | 战争守护30天 | 720 小时 |

### 页面上的三个点

1. **规格下拉**: 直接选要开多久的保护罩(名字自带时长), 网页自动写槽位再开罩。
2. **槽位下拉**: 显示每个槽位当前放了什么道具 + 它的时长 + 持有数量;
   空槽位明确标「开罩会无效」。
3. **当前状态**: 「罩中 · 还剩 X · **到期 YYYY-MM-DD HH:MM**(北京时间) · 自动开罩 开/关」。

### 被攻击自动开罩

触发信号是**服务端推送**(`push.world.injured` / `push.world.cannon.injured` /
`push.world.march.fail`)。而推送只在「等待命令响应」期间才会被收到 ——
按需短连接模式下轮完就断开, **永远收不到被攻击, 自动开罩形同虚设**。

所以开启「被攻击自动开罩」时, 网页会**自动切到常驻连接**(顶栏会显示
「常驻连接(App 会被踢)」)。这是收推送的必要代价, 页面有明确提示。

#### ⚠⚠ 三个坑(2026-10-26 修: "开了自动开罩但被攻击了没开成")

1. **"开关开着"不等于"常驻连接"** —— 以前只在**页面里勾选**的那一刻切常驻;
   设置文件里已经开着 `autoShield` (或重启了控制台) → 连接仍退回短连接 →
   被攻击的推送根本收不到 → **自动开罩静默失效, 一点报错都没有**。
   现在启动时按设置强制常驻(`Engine.__init__`)。
2. **推送要等下一轮轮询才被发现** —— 推送是在"等命令响应"时从 socket 读的,
   不发命令就收不到; 常驻连接下被攻击了也要等 5 分钟才看到, 兵早被打完了。
   现在睡眠期间**每 20 秒戳一下**(`cmd.ping`), 反应时间 ~20 秒。
   `--shield-watch-interval` 可调; 页面「保护罩」卡会显示"推送监听 20s · 已 N 次"。
3. **"没报错"不等于"开成了"** —— 槽位里没有可用道具时, 服务端**不报错也不生效**
   (响应里 `deal` 是空的、没有 `shieldEndTime`)。现在开罩后会用
   `show.status.item` 复核一次, 没开成会明确报"槽位里没有可用的保护罩道具"。

#### 判定逻辑

* **罩还剩 > 5 分钟**(`--shield-refresh-before`)→ 不重复开。
  ⚠ 早先是"被攻击就续罩", 但保护罩是 **8 小时**的定时 buff, 罩还在时重复开
  只是白烧道具(用户一共就 9 个) → 改成"快到期了才续"。
* 冷却期(默认 600 秒)内不再开
* 服务端自带冷却, 冷却期内再开会被拒(文本 105163/105164)

#### 调试: 不真挨打也能验证整条链路

```bash
curl -X POST "http://127.0.0.1:8770/api/action?t=<token>" \
  -H 'Content-Type: application/json' \
  -d '{"action":"shield","op":"test-trigger"}'
```

会往推送队列里塞一条假的 `push.world.injured`, 然后走一遍
"推送 → 判定 → onekeybuff.use → 复核 → 事件"。**罩不在的时候它会真的消耗一个道具**。


## 港口(码头航海贸易 / newBoat)

### ⚠️ 命令族更正(2026-10-25 实测)

APK 里有**三套并行**的航海贸易命令族, Lua 注释都写"码头航海贸易", 但**只有一套在本区服是开着的**:

| 命令族 | 客户端 Lua | 实测结果 |
|---|---|---|
| **`newBoat.*`** | `game/NewNavigation/NewNavigationCtl.lua` | ✅ **可用**, 返回真实船表 |
| `dockTrade.*` | `game/SeaTrade/SeaTradeCtl.lua` | ❌ `errorCode=102192` |
| `nightCityDock.*` | `game/NightCity/control/NCTradeController.lua` | ❌ `errorCode=102192` |

之前"102192 = 功能未开启"的结论**是接错了命令族**。
`cok_dock.py` 现在会**自动探测**: 依次试 `newBoat` → `dockTrade` → `nightCityDock`,
取第一个服务端真正放行的; 探测到的族名会在页面上显示(「命令族 newBoat」)。

### newBoat 命令族

| 命令 | 参数 | 说明 |
|---|---|---|
| `newBoat.data` | 无 | 港口数据(ships 数组 + shipLimit) |
| `newBoat.oneKeySendShip` | 无 | **一键派遣**(所有空闲船) |
| `newBoat.oneKeyShipReward` | 无 | **一键领取**(所有可领奖的船) |
| `newBoat.sendShip` / `recallShip` / `speedUp` / `shipReward` | `{uuid}` | 单条操作 |
| `newBoat.select` | `{uuid, itemId, rewardConfigId}` | 选择载货(比 dockTrade 多一个参数) |

码头宝箱(港口活动奖励)相关:

| 来源 | 参数 | 说明 |
|---|---|---|
| `init` 推送的 `cargo` 字段 | — | **奖励物品 + 刷新时间**(唯一的明细来源) |
| `cargo.open` | 无 | 只回 `{isOpen, isDouble}`(活动开关, 没有奖励明细) |
| `cargo.reward` / `cargo.seead` | — | 领取 / 上报广告看完(**脚本不调用**, 客户端要看完广告才发) |
| 推送 `port_advertisement_status` | — | 宝箱状态变化时的推送(收到就更新) |

船只状态(`NewNavigationCtl.SHIPSTATE`, 与 `SeaTradeCtl` 一致):

| 值 | 含义 |
|---|---|
| 0 | 未解锁 |
| 1 | **空闲**(可以分派出海) |
| 2 | 贸易中(在途) |
| 3 | **可领奖** ← 定时检查就看这个 |

### 船只字段与 `type` 的含义

`newBoat.data` 实测每条船:

```
uuid / configId / itemId / count / cTime / endTime /
state / speedLimit / speedTimes / type
```

⚠️ **`type == 0` 的那条根本不是船**, 是「**码头宝箱**」(港口活动奖励位)。
客户端 `NewNavigationCell:refreshCell` 明确分流:

```lua
function NewNavigationCell:refreshCell(info, idx)
     if info.type ~= "0" then
        self:refreshBoatCell(info,idx)      -- 普通船
    else
        self:refreshTimeRewardCell(info,idx) -- 码头宝箱(奖励物品 + 刷新倒计时)
    end
end
```

客户端还用 `type != "0"` 判定"这艘船算不算真船"(可派遣/可领奖):

```lua
if v.type ~= "0" and tonumber(v.state) == SHIPSTATE.FREE then ... end
if v.type ~= "0" and tonumber(v.state) == SHIPSTATE.REWARD then ... end
```

所以 `type=0` 那一格:
* **不是**"空船"(它压根不是船), 也就**永远不是"空载"**
* 不算进 `idle` / `rewardable`(点一键分派服务端也不会动它)
* 游戏里那一格显示的是**码头宝箱**: 当前奖励物品 + 到下一次刷新的倒计时,
  领完 → 倒计时几分钟后 → 换一件新物品

### 码头宝箱的数据在哪(不在 newBoat.data 里!)

`newBoat.data` 里**没有**宝箱的奖励信息, 它在**登录后服务端下发的 `init` 推送**里:

```
init.cargo = {rewardTime, times, rewardInfo}
  rewardInfo = "goods,{itemId},{count}"   客户端 CargoRewardDialog:initView
             按逗号切: [1]=道具id [2]=数量
  rewardTime = 刷新时间(ms, 服务器时钟); <= now 表示"现在就能领"
  times      = 次数(服务端语义未明确, 只透传)
```

客户端显示逻辑(`CargoRewardDialog:updateView`):

```lua
if targetTime > now then  按钮 = 倒计时(CC_SECTOA(targetTime-now)), 不可点
else                      按钮 = "领取奖励", 可点
```

### 领取码头宝箱(`cargo.reward`)

| 命令 | 参数 | 响应 |
|---|---|---|
| `cargo.reward` | **无参**(带任何参数都回 `E100148`="您未达到领取奖励的条件") | `reward.goods[]` + `cargo`(新状态) + `isDouble` |

实测响应:

```jsonc
{
 "reward": {"goods": [{"itemId": "200343", "count": 100, "para1": "158", "para2": "5000",
                        "uuid": "70419a85..."}]},
 "cargo": {"rewardTime": 1792997576650, "times": 2, "rewardInfo": "goods,211508,3000"},
 "isDouble": 1
}
```

* `cargo` 字段 = **领取后的新状态**(新物品 + 新倒计时) → 必须写回缓存,
  否则领完页面还显示旧物品
* `cargo.seead` 回 `E000000`, **不用发**(客户端看完广告才发它, 服务端不要求)
* 服务端**不卡冷却**: `rewardTime` 还没到也能领 —— 所以脚本侧按客户端逻辑
  自己设闸(`rewardTime <= now` 才领), 否则一轮轮询就能把每日次数刷光
* 宝箱奖励是随机资源: 实测领到过 `5,000钢`×100 / `精铁`×782739 / `幸运石`×200
* `times` = 今日已领次数(实测领一次 +1)

### 网页上的行为(2026-10-26 起)

* **一键领取** = 船的奖励(`newBoat.oneKeyShipReward`) **+ 码头宝箱**(`cargo.reward`)
* **「可领时自动领」** 同上: 宝箱到时间了也会自动领
  ⚠ 服务端不卡冷却 → 脚本自己按 `rewardTime <= now` 设闸;
  实测宝箱一可领就会被下一轮轮询领走(每轮最多一次), `times` 会跟着涨
* 领到的东西会并进卡片里的「上次领取」明细, 标注 `(码头宝箱)`
* 按钮上的计数 = 可领奖的船数 + (宝箱可领 ? 1 : 0)
* 被服务端拒(`E100148`)时**不算故障**, 不刷错误日志(只是还没到时间/次数用完)

所以网页现在这样显示(2026-10-26 起):

* 船表第一行: `码头宝箱` + `(可领取)` 或 `X 后刷新` + 奖励物品 `5,000钢 ×50`
* 卡片提示行: `... · 码头宝箱 5,000钢 ×50 · 可领取`
* 数据链路: `CokClient` 收到 `init` 推送时缓存一份(`client.init_params`),
  `cok_dock.read_cargo()` 从中取 `cargo`; 带 `cargo` 的推送会**增量覆盖**它

⚠️ 宝箱物品是**登录时的快照**: 常驻连接模式下, 如果在游戏里领了宝箱,
要等重连(或服务端推 cargo 更新)才会刷新。

### 定时检查

* 每轮轮询(默认 5 分钟)读一次港口数据
* 「可领时自动领」→ 有 `state=3 且 type!=0` 的船就一键领
* 「空闲时自动派」→ 有 `state=1 且 type!=0` 的船就一键派
* 两个开关**默认都关**, 因为一键分派会**真的派出船只**(消耗载货/资源)
* **打怪的时候也能检查**: 港口检查会**搭打怪那条连接**(同一线程、同一 socket),
  不额外开连接, 也就不会跟自动打怪互踢
* 码头宝箱**不在自动领取范围内**(它是广告/活动奖励, 客户端要看完广告才发
  `cargo.reward`, 脚本这边不碰)

### 领取结果怎么展示

一键领取**不能只说成功/失败**, 要说清**领到了什么、哪些没领到**(用户明确要求):

* 领取**前**先记下当时哪些船是"可领奖"(state=3)
* 调一键领取 → 响应 `array[i].goodsObj.{itemId, addNum, uuid}`
  (客户端读的就是这些字段, 见 `NewNavigationCtl:mergeReward`)
* 领取**后**重新读港口数据, 对比出**仍然是可领奖**的船 = 没领到的
* 页面同时给三样:
  * 结果条: `已领取 N 条` / `仍有 N 条未领取` / `领取失败: <中文原因>`
  * 卡片里的「上次领取」明细区: 逐条 `领到: 5分钟加速 ×1200` + `未领取: <船>`
  * 船表里 state=3 的行直接标 **(未领取)**
* **这份明细会持久保留**: 轮询/自动检查/手动刷新都不会把它冲掉
  (`Engine._set_dock_state` 统一处理)
* 错误码会用 `id-names.json` 的 `reward_names` 翻译成中文
  (如 `102192` → `功能未开启，敬请期待`)

### 实测数据(区服 2223, 2026-10-25 / 2026-10-26 修正)

```
newBoat.data → ships: 4 条, shipLimit: 4
  #1 state=1 type=0 —— **码头宝箱**(不是空船!)  奖励: 5,000钢 ×50
  #2 state=2 type=1 25金币 ×3                  贸易中, 剩余 ~4h53m
  #3 state=2 type=2 永夜秘典 ×2000             贸易中
  #4 state=2 type=3 引路虫·幻化 ×15            贸易中
init.cargo → {rewardTime: 1792981663685, times: 1, rewardInfo: "goods,200343,50"}
              (200343 = "5,000钢"; rewardTime 已过 → 可领取)
cargo.open → {isOpen: false, isDouble: false}   (只有活动开关, 没有奖励明细)
cargo.reward (无参) → reward.goods[0]={itemId:200343, count:100, para2:"5000"}
                      + cargo={rewardTime:+26分钟, times:2, rewardInfo:"goods,211508,3000"}
                      + isDouble:1
newBoat.oneKeyShipReward → array: []          (当时无可领奖的船)
newBoat.oneKeySendShip   → array: []          (没有可派遣的船: 唯一"空闲"那格是宝箱)
```

载货道具的中文名来自 `id-names.json` 的 `item_names`(例如 `36008371` → `25金币`)。
奖励配置表 `luaxml_new_navigation_reward` 是**运行时下发**的, 不在 APK 内,
所以货物种类名取不到, 但**道具名**能取到。

## 福利中心(日常福利 / everydayexchange + userpayreward)

两个**每天都能领**的免费奖励, 客户端源码位置:

| 福利 | 客户端 | 读 | 领 |
|---|---|---|---|
| 每日好礼 | `game/WelfareIntegrate/dailyRecharge/DailyRechargeController.lua` | `everydayexchange.data` (无参) | `everydayexchange.reward` (无参) |
| 龙之馈赠(黑龙) | `game/activity/UserReward/UserRewardController.lua` | `userpayreward.newinfo` (无参) | `userpayreward.newaccept {exchangeId, specialReward}` |

### 数据形态(实测)

```
everydayexchange.data →
  {freeRewarded: true,      ← 今天的免费奖励领了没
   freeReward: "256844", payRewarded: false, payReward: "256845",
   commonExchangeIds: "765880;765881;765882;766112"}
  ⚠ payReward 是**充值**奖励 —— 脚本不碰(要花钱)

userpayreward.newinfo →
  {currDay: 1,                                    ← 今天是周几(0=周日)
   configArray: [{exchangeId, rewardId, day, rewards:[{type,value:{num,id}}]}],
   processConfigArray: [...],
   "760359": {isBuy: true, rewardDays: "0;1", specialRewardDays: "",
              specialActivityOpen: false, process: 10, processStr: ""},   ← 黑龙
   "764116": {isBuy: false, rewardDays: "", ...}}                        ← 蓝龙(等级10+)
```

### 谁算"能领"(客户端 `UserRewardController` 的规则)

```
活动开 + 付费   → 普通 + 尊享 两份
活动开 + 没付费 → 只有普通
活动没开 + 付费 → 只有普通
活动没开 + 没付费 → 都没有
```

所以脚本的判定:

* 普通奖励 = (`isBuy` 或 `specialActivityOpen`) 且 今天不在 `rewardDays` 里
* 尊享好礼 = `isBuy` **且** `specialActivityOpen` 且 今天不在 `specialRewardDays` 里
* 黑龙 = exchangeId `760359`(客户端 `getBlackDragonId` 的兜底值);
  蓝龙 = `764116`(要主城 10 级)。**没买的龙不领**。

### 实测错误码(2026-10-26, 参数对不对靠它们验证)

| 命令 | 结果 | 说明 |
|---|---|---|
| `everydayexchange.reward` (无参) | `101312`「已领取」 | 命令名/参数对, 只是今天领过了 |
| `userpayreward.newaccept {760359, false}` | `E100171`「不满足条件」 | 参数对, 今天已领 |
| `userpayreward.newaccept {760359, true}` | `E000000` | 尊享没开 → 不发这个 |
| `userpayreward.newaccept {764116, false}` | `E100171` | 蓝龙没买 |
| `userpayreward.newaccept {760359}` (缺 specialReward) | `E000000` | **两个参数都要传** |

### 网页上的行为

* 新增「**福利中心**」卡: 每日好礼 / 龙之馈赠·黑龙 / 龙之馈赠·蓝龙 三行
  (状态 + 今天的奖励物品 + 能不能领)
* 「**可领时自动领**」开关: 每轮轮询读一次状态, 能领就领, 领完重读
* 「一键领取」按钮: 手动领当天能领的
* 「今日待办」里也会出现「福利中心有 N 项可领」

⚠ **游戏日切**: 服务端按 UTC 记天, 北京时间 **08:00** 换天 —— 每日奖励是那天 08:00 刷新的。
(页面上的"服务器日期"是服务端 UTC + 8h 算的, 跟本机时间差 8 小时, 是显示口径问题, 不影响领取)


## 背包(道具实例 uuid / 数量)

> ✅ **2026-11-10 更新**: 直连拉全背包的命令**已定位** = **`login.init`**。
> 下面这段「命令名仍未定位 / 只能靠 frida 读 App 内存」的旧结论**已作废**,
> 保留仅作历史记录。**现在不需要手机、不需要 frida、不需要 root。**

加速要的是**道具实例 uuid**(`queue.ccd` 的 `itemUUID`), 不是配置 id。

### 直连拉背包 = `login.init`(现役方案)

```bash
# 拉一次背包, 打印体力药水
python3 - <<'EOF'
from cok_client import CokClient, account_lock, apply_account_types
import cok_accounts as cas, cok_stamina
uid = "<uid-guopan-intl>"
acc = apply_account_types(dict(cas.get_account(uid)))
cl = CokClient(timeout=60, account=acc)
with account_lock(timeout=5, purpose="bag", key=uid):
    cl.connect(); cl.bin_handshake(); cl.login()
    ok, info = cok_stamina.fetch_bag(cl, uid)
    print(ok, info)
EOF
```

**协议形状**:

```
login.init  ->  {"qqq": <keyId>, "rlQW45Y": "<30 万 hex>"}
rlQW45Y     ->  XOR(会话密钥) -> zlib -> SFS 对象(133 个顶层键, 95 万字节)
其中 items = [{"itemId":"200381","count":40,"uuid":"94e0...","para1":"107","para2":"50"}, ...]
```

* `items` 就是**玩家背包**: 每条带 `itemId` / `count` / `uuid`(道具实例 id) /
  `para2`(体力值) / `useDate` / `vanishTime`
* 药水是**堆叠**的(一个实例 `count=N`), 实例 uuid 在 count 用完前**稳定**
  ⇒ **拉一次缓存起来能长期用**, 不用反复拉
* 实测背包规模: `<uid-guopan>` → 770 件; `<uid-main>` → 515 件;
  `<uid-guopan-intl>` → 685 件

**⚠️ 坑 1: 这个响应是「裸 zlib 流」** —— 服务端**不发帧长度**,
帧头 3 字节直接就是 zlib 流的开头(`78 9c …`)。
按长度字段读会读出 39936 而实际约 13 万字节, 后面**所有帧全部错位**。
⇒ `cok_client._recv_frame` 里加了 `_is_zlib_head` / `_read_zlib_stream`,
必须解到 zlib 流自然结束才算一帧。

**⚠️ 坑 2: 服务端会发 5 字节心跳帧**(`a8 00 02` + 2 字节载荷)。
当压缩帧解会抛 `zlib.error` —— 现在按心跳跳过。

**⚠️ 坑 3: 服务端丢弃新连接的首条业务请求** —— `login.init` 第一次常常超时,
**重发一次**才有响应(`retries=1`)。扫命令时用 `retries=0` 会全部超时, 结论无效。

**⚠️ 拉背包很慢(40~50 秒)** —— 响应 95 万字节。所以只在
「开了自动喝药且手上没有可用 uuid」时拉**一次**, 拉完缓存。

**缓存文件**: `accounts/<uid>.items.json`
(`{"updated": ts, "items": {"200381": {"uuid": "...", "count": 133}}}`)

### 已排除的路线(别再试)

| 路线 | 结论 |
|---|---|
| **服务端代喝药** `autoQueue.status {status:1}` | ❌ 需「自动打怪周卡」(客户端 k2=766437), 4 个账号全部 `E000000` |
| `autoQueue.status {status:0}` | ✅ 能读回 stamina, 但只是关着, 不代喝 |
| `autoQueue.data` | ✅ 可读(saveItems/useItems/status/lv/autoCount/force/format) |
| **商城买药水** `mall.info` / `mall.data` | ❌ 这 4 个号的商城(497 条商品 / `mallId:"15"` 206 件)**不卖** 200380/200381/200382; `mall.data` 换 mallId → `E000004` |
| `item.buy {id, num}` | 参数名是 **`id`**(传 `itemId` 报 `E000000`), 能返回 uuid, 但买不到体力药水 → `E000000` |
| `cemetery.get.info` | ❌ 英灵殿, 不是背包 |
| `show.status.item` | ❌ buff 状态(`statusItems`) |
| `itemcollection.data` | ❌ 收藏 |
| `push.item.having` | ⚠️ **增量通知**, 不是全量 |

**错误码速查**: `E100047`=体力不足 / `E100165`=道具数量不足 /
`E100166`=没有该道具 / `E000000`=参数错误 / `E000004`=对象不存在。

### 旧方案(frida 读 App 内存)—— 已不推荐

**数据源**: `bag-items.json` —— 由 `dump_bag.py` 采集:
客户端的道具数据在 C++ `ToolController` 里
(`getToolIdsByType(type)` 列出道具 id, `getToolInfoByIdForLua(id)` → `uuid` / `getCNT()`),
所以用 **frida attach 到 App 并注入一段 Lua** 就能读出来, 不需要猜协议命令。

```bash
# 手机上打开游戏(进主城即可, 不必点背包), 然后:
python3 dump_bag.py --launch --out bag-items.json --speedup speedup-owned.json
```

* `--launch`: App 没开时自动拉起
* 需要设备已 root 且 `/data/local/tmp/frida-server` 在跑
* **同账号只允许一个连接** —— 采集期间网页控制台要停着(App 也会被顶掉)

**历史结论(已被 `login.init` 取代)**: 当时把背包的**字段名**记成了 `useritemlist`
(静态定位: `libgame.so` 字符串表 0x2fde030, 解析函数 `0xfd9498`,
`ToolController::initGoodsGroup` 在 0xfc9700), 并且当时把 `rlQW45Y` 递归扫过一遍
只看到 `building[]`(建筑实例)、没看到 itemId —— **那次扫法漏了 `items` 这一层**,
所以才误判成「init push 里没有背包」。

**仍然有效的排查经验**:
* ⚠️ **"直连某命令被服务端踢连接" 的第一嫌疑不是协议, 是同账号双连接互踢** ——
  先 `am force-stop` 掉 App 再测, 否则会把互踢误判成"命令不被接受"
* ⚠️⚠️ **地图坐标是快照, 服务端会重排整张地图** —— 扫完的索引过一段时间
  坐标会**整体作废**(原位置换成别人)。详见上面「坐标是快照」那节
* ⚠️ **"查不到某个玩家" 先怀疑索引过期, 再怀疑协议** —— 用一次 `world.get`
  查查那个坐标现在站着谁, 一步就能定性

**元数据**(`speedup-meta.json`, 471 条) 来自 `speedup-items.json` 的分组:
`seconds`(时长秒) / `type2`(ItemSpdMenu 索引) / `label`(适用场景)。

## 故障排查：账号显示「异常」/ 命令「无响应」（2026-11-19 整理）

网页控制台上「几个账号均显示异常」有**两个互相独立**的原因，两个都要排。
只修一个，页面还是红的。

### 一、命令「无响应」⇒ 服务端把会话**降级**了（协议问题）

登录成功、心跳(`cmd.ping`)正常，但业务命令全回 0 字节 ⇒ 服务端**版本不对齐**：
对比登录响应里的 `p.p.serverVersion` 与账号的 `appVersion`。
详见《COK-游戏服协议实测报告》6.15 节。

### 二、账号「异常」/ 一直不刷新 ⇒ 引擎根本没在跑（配置问题，跟协议无关）

平台模式下引擎是**按需**建的。某个账号要真正被托管并轮询，必须同时满足：

1. 在该用户的**后台运行集**里
   - 权威：`kv(uid='owner:<用户uid>', k='parallel')`
   - 快照文件：`data/u/<safe_key(用户uid)>/.parallel`
   - ⚠️ **库优先**，只改文件不生效
2. 该账号自己的设置里 **`autoPoll` = true`
   - 权威：`account_settings` 表里 `key='acct:<gameUid>'` 的 `value`（JSON）
   - 兜底文件：`data/<gameUid>/automation-settings.json`
   - ⚠️ 同样**库优先**；老库里**不带 `acct:` 前缀**的旧行不会被读到
3. 没有 `offlineHold` / `disconnected`（用户手动按过离线 ⇒ 引擎停在离线态不连服）

任何一条不满足 ⇒ 引擎建了也不动，页面就没有数据、摘要里 `last_ok_poll` 为空 ⇒ 显示「异常」。

**服务器上怎么查**：

```bash
# 每个号的 autoPoll / offlineHold
for d in /root/cok-deploy/cok/data/*/automation-settings.json; do
  python3 -c "import json,sys;d=json.load(open(sys.argv[1]));print(sys.argv[1],d.get('autoPoll'),d.get('offlineHold'))" "$d"
done

# 库里的后台运行集(权威)
python3 - <<'PY'
import sqlite3
c=sqlite3.connect('/root/cok-deploy/cok/data/platform.db')
for r in c.execute("select uid,k,v from kv where k in ('parallel','view_key')"): print(r)
for r in c.execute("select key,substr(value,1,100) from account_settings"): print(r)
PY
```

### 三、服务重启后日志里一条 `rx cmd=` 都没有 ⇒ **没人登录**，不是故障

平台模式下引擎是**第一个登录请求**才建的（`PlatformManager.get(owner)`），
所以服务重启后没人打开页面 ⇒ 日志里只有启动那几行 ⇒ 看着像"根本没跑"。

想确认它活着，**不用知道管理员密码**：临时插一条会话打一次 `/api/state` 即可
（`sessions` 表插一行 `sid_hash=sha256(sid)`，`Cookie: cok_sid=<sid>`，用完删掉）。

⚠️ 排查时**按时间窗口看日志**：修复前留下的「命令 xxx 无响应」历史记录还在，
拿旧日志判断现状会得出错误结论。

### 四、体力药水缺失 ≠ 体力条不显示（2026-11-19 确认）

「体力不足自动喝体力药水」这个开关只决定**体力不够时能不能自动喝一瓶**，
它**不参与**体力值的读取与展示：

| 数据 | 来源 | 是否依赖药水 |
|---|---|---|
| 体力条 当前值/上限 | `autoQueue.status`（响应里 `stamina` / 上限 1000 来自 `ItemSpec auto_kill_monster.k4`） | **否** |
| 野怪等级范围 / 编成 / 并行数 | `autoQueue.data` | 否 |
| 打怪本身 | 手动 `world.march`（不依赖药水；体力不足时停在安全阈值等自然恢复） | 否 |
| 药水实例 uuid / 数量 | `login.init` 返回的 `items` 里的 `200380/200381/200382` | 是（仅决定能否自动喝药） |

前端 `renderHunt()` 只读 `hunt.stamina` / `hunt.stamina_max` 渲染体力条；
`stamina_items.known=false`（背包里没药水）**不会**让它显示成"读取失败"。
反过来，如果体力条显示"读取失败"，那是 `autoQueue.status` 这一轮没读回来，
跟药水一点关系没有 —— 别拿药水当替罪羊，去看 `hunt.error` / journalctl。

## 安全

* 默认只绑 `127.0.0.1`, 且带随机 token(`--no-token` 可关, 仅建议本机用)
* 所有写操作(签到/领奖/加速/开罩/自动打怪)前端都带**二次确认**弹窗
* 背包读取(`login.init`)是**纯只读**的, 不需要 frida / root / 手机
* 「喝体力药水」是**消耗性写操作**: 会真的扣掉背包里的药水, 且会占账号连接
