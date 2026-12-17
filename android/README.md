# DFMAA 远端控制 Android App

一个独立的 Android 控制端，用来通过手机控制远端电脑上的 DFMAA Remote Agent，不需要在手机上看远程桌面画面。它和桌面 GUI、`remote_ctl.py` 使用同一套 `/v1/commands` 指令协议。

- 纯 Java + Android Framework 实现，不依赖 AndroidX / Compose / 第三方 JSON、HTTP 或网络库。
- 最低 Android 8.0（minSdk 26），compileSdk / targetSdk 36。
- 应用 ID：`com.dfmaa.remote`；版本：`1.0.0`。启动图标使用原项目品牌 Logo（`resource/image/brand/maadf-logo-512.png`），包含传统 PNG 图标与 Android 自适应图标。

## 功能

| 页面 | 能力 |
| --- | --- |
| 控制 | 查看当前任务配置摘要；启动任务；停止任务（发送 `stop_job` 并等待远端终态确认）；刷新状态；查看启动/停止/终态回执 |
| 连接 | 配置 Agent URL、证书指纹（推荐，可「读取并核对」）或可选 CA 证书；「首次配对」自动获取并加密保存凭据；兼容手动令牌；测试连接（`ping`） |
| 任务 | 选择任务类型、规划/队列模式、运行环境、收益档位，编辑全部 10 项任务配置 |
| 日志 | 按任务选择日志，按 `seq` 增量拉取并追加显示，自动刷新（页面位于后台或关闭时停止轮询） |

### 任务类型映射

| App 中的选择 | 发送的 `task` | 备注 |
| --- | --- | --- |
| 无人值守循环 + 规划模式 | `BlackSiteProfitLoopEntry` | 对应桌面端收益规划循环 |
| 无人值守循环 + 队列模式 | `BlackSiteCraftLoopEntry` | 对应桌面端队列循环 |
| 单次制造 + 规划模式 | `BlackSiteProfitCraftEntry` | |
| 单次制造 + 队列模式 | `BlackSiteAutoCraftEntry` | |
| 仅识别状态 (Dry-Run) | 按规划/队列映射到单次入口 | 额外发送 `dry_run: true` |
| 自动进入特勤处 | `EnterBlackSiteEntry` | 单次导航，不进入制造循环 |

发送的指令带 `config_version: 1` 与 `task_config`（四个队列 + 退游、保活、满仓重试、Webhook）。`profit` / `loop` / `no_auto_exit` / `no_auto_launch` 固定发送 `false`，由任务入口名决定循环/规划行为；环境只允许 `prod` / `dev`，档位只允许 `all` / `1` / `2` / `3`。

### 任务配置

- `tech` / `work` / `medical` / `armor`：每行“物品名称 | 数量”，也支持 `｜`、制表符、`,`、`，` 作为分隔符；行内以 `#` 开头会被忽略。数量 `-1` 表示不限，范围 `-1~1000000`，每个队列最多 200 项。
- 等待时自动退游：`auto_exit_cloud_on_wait`（默认开启）。
- 数值范围：退游阈值 `0~86400` 秒，唤醒提前量 `0~86400` 秒，保活间隔 `30~1800` 秒，满仓重试间隔 `60~7200` 秒。
- Webhook：留空或合法的 `http/https` URL（≤2048 字符），由远端 runner 发送。

任务配置与连接设置都保存在手机本机；启动任务时会再次校验并作为一次任务快照发给远端，不会修改远端基础配置。

## 安全说明

- 推荐使用**首次配对**，不再需要手工令牌：点击「首次配对」后 App 生成 8 位配对码并发起 `pair_request`；远端 Agent 控制台会显示请求设备、地址与配对码，由用户在控制台输入 `y` 允许，随后 App 获得该设备独立令牌并加密保存。非交互式 Agent 终端默认拒绝配对。
- 仍兼容手动令牌（至少 24 个字符）；App 内可随机生成 43 位 URL 安全令牌，需要远端使用相同的 `DFMAA_AGENT_TOKEN`。
- 配对得到的令牌或手动令牌都使用 Android Keystore 中的 AES-256-GCM 密钥加密后保存在应用私有 SharedPreferences 中，不写入日志或界面回执；应用禁止系统备份（`allowBackup=false`）。
- URL 只允许 `http` / `https`，不能包含用户名密码、查询参数或片段。**非回环地址必须使用 HTTPS**；`http` 仅允许 `localhost`、`127.0.0.1`、`::1`（例如配合 `adb reverse` 或本机隧道）。推荐用 Tailscale HTTPS 或远端 Agent 自带 TLS 访问。
- 自签名证书（推荐）：首次连接点击“读取并核对”，App 只进行不发送令牌/HTTP 请求的 TLS 握手读取证书 SHA-256 指纹，弹窗显示 URL、指纹及与已保存指纹的差异；确认后保存并固定该证书（之后只信任该指纹对应的证书，不依赖域名/CA）。远端更换证书后会连接失败并提示“证书指纹不匹配”，需重新核对。
- CA 文件（高级）：也可在“连接”页选择 CA PEM 文件导入到应用私有目录，作为信任锚并校验证书链与主机名。证书指纹与 CA 二选一，选择 CA 会清空指纹字段。不支持关闭证书校验。
- App 不执行任意命令，不启动本地游戏，不采集或上传额外信息。

### 手机连到远端 Agent 的方式

- **Tailscale（推荐）**：手机和远端电脑加入同一个 tailnet，使用 `tailscale serve` 提供的 HTTPS 地址；把该地址填入 URL。或者直接使用远端 Agent 配置了 TLS 的地址。
- **SSH 隧道**：在手机上通常需要借助其他 SSH 客户端建立本地端口转发，再把 `http://127.0.0.1:<本地端口>` 填入 URL。
- 本项目不实现 NAT 穿透，也不替手机配置 VPN。

## 操作流程

1. 在远端电脑按根目录 [README](../README.md) 的“远端 Agent（指令包）”章节启动 `remote_agent.py`（无需设置令牌；首次启动会自动生成并保存主令牌）。
2. 打开 App → “连接”页填写 URL；首次连接自签 Agent 时点击“读取并核对”，对照 Agent 启动日志确认指纹后保存（也可导入 CA）→ “首次配对”，记下 App 显示的配对码并在远端 Agent 控制台核对设备名后输入 `y` 允许，App 自动加密保存凭据 → “测试连接”。（兼容：也可继续手工填写远端的环境变量令牌。）
3. “任务”页选择任务类型并编辑配置 → “保存任务配置”。
4. “控制”页点击“启动远端任务”，等待回执显示“任务已启动”和状态卡显示“运行中”。
5. “日志”页查看远端 runner 输出；需要停止时回到“控制”页点击“停止任务”，确认后等待远端进入终态。

### 启动请求的幂等与未确认状态

- 每次启动会生成一个 `request_id`，在收到明确成功或 4xx 错误之前，如果网络超时、连接失败或远端返回 5xx，App 会保存待确认的启动请求（`request_id` + 完整 payload）。
- 点击“重试启动”会复用**同一个** `request_id` 与 payload；远端 Agent 会按 `request_id` 幂等处理，不会重复启动第二个任务。
- 点击“放弃”只清除本机记录，不会向远端发送停止命令。如果任务可能已经在远端开始，请刷新状态并在需要时停止。
- App 关闭、切到后台或进程被杀不会停止远端任务，只停止本机的状态/日志轮询；重新打开后按配置自动刷新远端状态。

### 轮询与后台行为

- 任务进行中（`running` / `stopping`），控制页每 2 秒查询一次 `get_status`；日志页每 2 秒用 `since_seq` 增量读取 `get_logs`。
- App 进入后台（`onPause`）后停止网络轮询，不包含前台 Service、后台常驻或系统推送通知。因此任务在后台完成时不会弹通知，需要重新打开 App 查看。
- 日志按 `seq` 去重并合并；首次加载显示最近 500 条，点击“最近 1000 条”会清空当前显示并重新读取最近 1000 条。日志不可用或读取失败时在日志页提示。

## 构建与安装

需要：

- JDK 17（不是 Android Studio 自带的较新 JBR，除非它确实是 JDK 17）
- Android SDK Platform 36 与 Build-Tools（如 34.0.0+）
- Gradle 8.13（或兼容的 8.7+；本项目使用 AGP 8.6.0）

```bash
cd android
# 如果环境没有设置 ANDROID_HOME，可创建 local.properties：
# sdk.dir=C:/Users/<you>/AppData/Local/Android/Sdk

gradle assembleDebug
# 或同时跑静态检查
gradle lintDebug assembleDebug

# 配置发布签名后构建 release
gradle assembleRelease
```

Windows 下请确保 `JAVA_HOME` 指向 JDK 17，例如：

```powershell
$env:JAVA_HOME = "C:\path\to\jdk-17"
$env:ANDROID_HOME = "$env:LOCALAPPDATA\Android\Sdk"
cd android
gradle assembleDebug
```

产物：

```text
android/app/build/outputs/apk/debug/app-debug.apk
android/app/build/outputs/apk/release/app-release.apk
```

安装到已连接的手机/模拟器：

```bash
adb install -r android/app/build/outputs/apk/debug/app-debug.apk
adb install -r android/app/build/outputs/apk/release/app-release.apk
```

### Release 签名

`assembleRelease` 会读取被 `.gitignore` 忽略的 `android/keystore.properties`（路径相对于 `android/`）：

```properties
storeFile=keystore/dfmaa-release.jks
storePassword=你的密钥库密码
keyAlias=dfmaa
keyPassword=你的密钥密码
```

可用 JDK 17 的 `keytool` 生成自己的密钥库（请把密码换成自己的强密码，并备份好密钥库和密码）：

```bash
# 在 android/ 目录下执行
mkdir -p keystore
keytool -genkeypair -keystore keystore/dfmaa-release.jks -storetype PKCS12 \
  -alias dfmaa -keyalg RSA -keysize 4096 -validity 10000 \
  -dname "CN=DFMAA Remote, OU=Personal, O=DFMAA, L=Local, ST=Local, C=CN"
```

- 配置了 `keystore.properties` 时，`app-release.apk` 已签名，可直接安装；未配置时 Gradle 只会生成 `app-release-unsigned.apk`，它无法直接安装。
- 不要提交 `keystore.properties`、`keystore/` 或 `*.jks`；当前 `.gitignore` 已忽略这些文件。更换签名密钥后需要先卸载旧版本才能覆盖安装（debug 与 release 签名不同也不能互相覆盖）。
- 当前 release 未启用代码混淆/压缩；项目有意不引入 AndroidX 或 Play Services，方便在无 Google 服务的手机上运行。

## 网络与测试提示

- 模拟器访问宿主机上的 Agent 时，可用 `adb reverse tcp:8765 tcp:8765` 把手机的 `127.0.0.1:8765` 转发到宿主机回环端口，再在 App 中填写 `http://127.0.0.1:8765`（回环 HTTP 允许）。
- Agent 监听非回环地址时默认在状态目录 `identity/` 自动生成自签证书并在启动日志打印 SHA-256 指纹，App 可直接使用“读取并核对”固定指纹；也可自定义 Agent TLS 证书并把 CA PEM 导入 App。回环监听保留 HTTP（可配合 `adb reverse` 调试）。不要使用关闭证书校验的方式。
- 本仓库的 Android CI 未包含在 `tools/ci_verify.py` 中；本地验证命令为 `gradle lintDebug assembleDebug`，发布前可再运行 `gradle lintRelease assembleRelease`。

## 不在本 App 范围内

- 远程桌面画面或截图控制。
- 本地/云游戏模式控制、启动本机游戏。
- 多台远端 Agent 的设备列表与批量管理。
- 离线队列、系统推送通知、后台常驻服务。
- iOS 客户端。
