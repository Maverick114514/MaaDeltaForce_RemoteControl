<!-- markdownlint-disable MD028 MD029 MD033 MD041 -->
<div align="center">
  <img alt="MaaDeltaForce LOGO" src="./resource/image/brand/maadf-logo-512.png" width="240" height="240" />

# MaaDeltaForce

  <p align="center">
    <em>✨《三角洲行动》特勤处后台自动化小助手 ✨</em>
    <br />
    <br />
    <a href="https://github.com/quensol/MaaDeltaForce/releases/latest"><strong>下载最新版</strong></a>
    ·
    <a href="./CHANGELOG.md">更新日志</a>
    ·
    <a href="https://github.com/quensol/MaaDeltaForce/issues">反馈 Bug / 提建议</a>
  </p>

  <p align="center">
    <img alt="Platform" src="https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D7?style=flat-square&logo=windows" />
    <img alt="Language" src="https://img.shields.io/badge/Language-Python%203.11%20%2F%20Pipeline-3776AB?style=flat-square&logo=python&logoColor=white" />
    <a href="https://github.com/quensol/MaaDeltaForce/blob/main/LICENSE"><img alt="License" src="https://img.shields.io/github/license/quensol/MaaDeltaForce?style=flat-square" /></a>
    <br />
    <a href="https://maafw.com/" target="_blank"><img alt="MaaFramework" src="https://raw.githubusercontent.com/MaaXYZ/MaaFramework/refs/heads/main/docs/static/maafw.svg" /></a>
    <a href="https://github.com/quensol/MaaDeltaForce/releases/latest"><img alt="Release" src="https://img.shields.io/github/v/release/quensol/MaaDeltaForce?style=flat-square&label=release&color=0B8A68" /></a>
    <a href="https://github.com/quensol/MaaDeltaForce/releases"><img alt="Downloads" src="https://img.shields.io/github/downloads/quensol/MaaDeltaForce/total?style=flat-square&color=0B8A68" /></a>
    <br />
    <img alt="Commit Activity" src="https://img.shields.io/github/commit-activity/m/quensol/MaaDeltaForce?style=flat-square&color=darkgreen" />
    <a href="https://github.com/quensol/MaaDeltaForce/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/quensol/MaaDeltaForce?style=flat-square&logo=github&color=darkgreen" /></a>
  </p>

基于 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 强力驱动！  
免装游戏本体 · 720p 后台云游戏收菜 · 实时最高时薪制造 · 开源免费 🎉

</div>

> [!Caution]
> 本项目**完全免费开源**，请务必仅从 [GitHub Releases](https://github.com/quensol/MaaDeltaForce/releases) 等官方渠道下载（每个版本均提供 `SHA256SUMS.txt` 校验文件）。切勿轻信任何二次打包、收费代售或第三方网盘来源，谨防捆绑木马或使用过期版本。

> [!Tip]
> 本项目正处于持续迭代中，内置**一键增量自动更新**与**软件内脱敏反馈**功能：
>
> - 遇到识别异常或功能建议，可直接在软件侧边栏点击「反馈」一键提交（自动脱敏、国内直连、无需 GitHub 账号），也可以前往 [GitHub Issues](https://github.com/quensol/MaaDeltaForce/issues) 反馈；
> - 欢迎各路大佬提交 PR，一起把 MaaDeltaForce 做得更稳、更好用！

---

## ✨ 功能一览

- ☁️ **免装本体 · 真后台运行不抢键鼠**
  - 内置轻量 720p 腾讯 START 云游戏外壳（Edge WebView2），通过 Win32 `PrintWindow` 后台抓帧 + `PostMessage` 后台交互运行；
  - 无需安装几十 GB 的游戏本体，公司电脑或轻薄本也能直接收菜，挂机时正常办公、刷剧、打别的游戏互不干扰；
  - 严格隔离 `DeltaForce CloudShell` 窗口标题，与 MaaEnd 等其他云游戏助手同时运行时互不冲突。
- 🚀 **全流程自动进特勤处**
  - 启动任务时自动拉起/连接 START 云游戏窗口，自动处理启动、加载、排队、进入烽火地带、跳过活动弹窗与 3D 备战室，直达特勤处制造页面。
- 📈 **联机实时最高时薪 & 自动顺延**
  - 接入 [moligod.com](https://moligod.com/) 实时特勤处制造行情，自动计算 **技术中心 / 工作台 / 制药台 / 防具台** 每小时净利最高的产品，完整适配新版「一键补齐清单」自动开造；
  - 遇到未解锁、等级不足或市场买不到的条目时自动持久化排除并顺延下一个备选；同时支持自定义静态制造队列。
- ⏱️ **无人值守循环 & 自动退游省时长**
  - 开启「无人值守循环」后，4 个工作台造完只要距离下次收菜超过设定阈值（默认 `10 分钟`），自动通过 `Shift+Tab` 安全退出云游戏释放云游戏时长；
  - 快完工前（默认提前 `2.5 分钟`）自动重连上线收菜，轻松实现一天三收且不心疼云游戏时长；倒计时按绝对时间戳持久化，重启或休眠恢复后依旧准确。
- 🛡️ **零仓库售卖 & 满仓安全保护**
  - 软件**不包含任何进入仓库和售卖物品的逻辑**；
  - 领取产物时实时监测瞬时「仓库空间不足」提示，遇到爆仓只会自动跳过满仓工作台并继续其余部门，同时支持本地告警与飞书 / 钉钉 / 通用 Webhook 推送提醒手动清仓。
- 🖥️ **Windows 11 Fluent 桌面控制台**
  - 基于 `PySide6-Fluent-Widgets` 构建，提供总览仪表盘、4 制造台实时倒计时、4 档实时画面预览（最高 `每 1/3 秒` 进程内毫秒级抓帧，零写盘）、实时收益榜、可视化队列编辑器、面向普通用户的可读中文日志与系统托盘驻留。
- 🧭 **新手引导 · 秒级增量热更 · 一键脱敏反馈**
  - 首次启动自带 6 步聚光灯新手引导（设置页可随时重看）；
  - 内置自动更新，便携版优先下载约 **500 KB** 增量热更包原地热替换并保留全部配置与云游戏登录态，强制 SHA-256 校验，自动适配本机代理与国内加速镜像；
  - 内置一键问题反馈，上传或导出前自动抹除游戏 `CNUID` 水印、Windows 用户名、本机路径、Webhook/Token 密钥与聊天文本，绝不打包登录态缓存。

---

## 🚀 食用指南（快速开始）

### 方式一：直接使用发布版（推荐普通用户）

无需安装 Python，无需配置任何环境，解压即用：

1. 前往 [GitHub Releases](https://github.com/quensol/MaaDeltaForce/releases/latest) 下载最新版本：
   - **便携版（推荐）**：`DeltaForceMaa-vX.Y.Z-win64-portable.zip`，解压到任意无中文/权限限制目录后双击 **`DeltaForceMaa.exe`**；
   - **安装版**：`DeltaForceMaa-Setup-vX.Y.Z.exe`，按向导安装即可。
2. 首次启动会弹出 6 步新手引导，按提示点击「启动云游戏外壳」，在弹出的 720p 腾讯 START 云游戏窗口中登录你的游戏账号（登录态会自动保存在本地）。
3. 回到控制台点击「**启动无人值守循环**」或「**单次收菜并制造**」即可全自动运行。

### 💡 运行环境要求

- **操作系统**：Windows 10 / Windows 11（64 位）
- **运行组件**：系统自带 Microsoft Edge WebView2 Runtime（Win10/11 默认已安装）
- **账号要求**：拥有腾讯 START 云游戏《三角洲行动》国服登录资格

---

## ❓ 常见问题

<details>
<summary><strong>🤔 找不到怎么启动 / 可以直接 git clone 跑吗？</strong></summary>

普通用户请直接前往 [Releases](https://github.com/quensol/MaaDeltaForce/releases/latest) 下载打包好的便携版 `.zip` 或安装包 `.exe`，解压后双击 `DeltaForceMaa.exe` 即可；仅在需要参与开发或自行构建时再克隆源码仓库。

</details>

<details>
<summary><strong>🛡️ 软件会动我的仓库或者卖东西吗？</strong></summary>

**不会。** 本项目只操作特勤处制造页面，代码中不包含任何进入仓库、整理或售卖物品的逻辑。若仓库已满，程序会自动识别提示、跳过满仓的工作台并发送提醒，由你本人上线手动清仓。

</details>

<details>
<summary><strong>⏱️ 为什么制造完后云游戏自己退出了？</strong></summary>

这是「无人值守循环」的**省时长保护机制**。当 4 个工作台都在制造中且距离最早完工超过 10 分钟时，软件会自动通过 `Shift+Tab` 安全退出云游戏释放时长，并在快完工前提前 2.5 分钟自动重连上线收菜。触发阈值和提前量均可在设置页按需调整。

</details>

<details>
<summary><strong>🐛 遇到卡住、识别不准或 Bug 怎么反馈？</strong></summary>

请直接点击软件侧边栏底部的「**反馈**」（或日志页右上角的「**反馈问题**」），简述现象后点击提交即可：
- 支持直传云端反馈服务（国内直连，无需注册 GitHub 账号）；
- 也可选择本地导出脱敏诊断 `.zip` 后附在 [GitHub Issues](https://github.com/quensol/MaaDeltaForce/issues) 中；
- 提交前会自动对截图 `CNUID` 水印、本机路径、用户名与 Webhook 密钥进行脱敏处理。

</details>

---

## 🖥️ 本地模式启动与退出

本地模式（`--controller native` / 设置页选择「本地游戏客户端」）可以接管已经运行的游戏窗口，也可以在任务开始、到点唤醒时自动启动游戏。它不会假设游戏客户端支持 CLI，而是运行你配置的**游戏启动器**（例如官网下载的启动器 `.exe`），由启动器负责登录态、更新与反作弊；游戏窗口出现后再绑定 `UnrealWindow`（标题含「三角洲行动」）。

### 配置

```yaml
# user_config.yaml
local_game_exe_path: "C:/path/to/DeltaForceClient-Win64-Shipping.exe"  # 必填：只校验游戏进程，不会直接启动它
local_launcher_path: "C:/Program Files/DF/launcher.exe"           # 留空 = 不自动启动，只接管已运行窗口
local_launch_timeout_seconds: 180                                 # 等待启动器/游戏的超时
local_exit_timeout_seconds: 30                                    # Alt+F4 后等待进程退出的超时
local_launcher_start_texts: ["启动游戏", "开始游戏", "进入游戏"]
local_launcher_login_texts: ["登录已失效", "登录失效", "重新登录", "登录", "扫码登录", "扫码", "请登录", "账号登录", "QQ登录", "微信登录"]
local_exit_confirm_texts: ["确认退出"]
```

设置页「自动化与控制器 → 本地游戏启动器 / 本地游戏可执行文件」可分别选择 `.exe` 并自动保存到 `user_config.yaml`。`local_game_exe_path` 必须指向三角洲客户端主程序；本地模式在接管窗口、绑定控制器、退出和重新唤醒前，都会核对窗口所属进程的实际可执行文件路径。未配置或路径不匹配时不会接管该窗口。已知客户端主程序文件名为 `DeltaForceClient-Win64-Shipping.exe`；若配置的可执行文件名不是它，只打印警告（设置页也会显示警告），仍按该路径严格校验进程，不会仅因文件名不同而拒绝。

> **权限提示**：本地模式推荐直接以管理员身份运行 DFMAA（GUI 或 `maa_runner.py`）。三角洲启动器依赖管理员权限，DFMAA 已提权时启动启动器不会再弹 UAC；DFMAA 未提权时 Windows 会在每次启动启动器时弹出 UAC，取消则启动失败。设置页的「本地游戏启动器」卡片会显示当前是否已以管理员身份运行。

### 流程

1. **初始启动**：已有唯一且可执行文件路径与 `local_game_exe_path` 一致的游戏窗口则直接接管；没有匹配的游戏时启动启动器（已有启动器窗口则复用，不重复拉起），在启动器窗口上 OCR 查找唯一的 `local_launcher_start_texts` 文案并点击一次，然后等待可执行文件路径匹配的游戏窗口出现。
2. **长等待退游**：无人值守循环中距下次收菜 ≥ `cloud_exit_min_wait` 且开启「等待期间自动退出游戏」时，把游戏窗口切到前台，校验 `GetForegroundWindow` 为该窗口后用 `SendInput` 发送 Alt+F4（等价手动 Alt+F4）；出现唯一 `local_exit_confirm_texts` 文案时点击确认。不会使用 `TerminateProcess`/`taskkill`，超时则报告失败并保持游戏在线。
3. **到点唤醒**：休眠到下次收菜前 `cloud_wake_lead_seconds` 时重新执行启动流程，游戏窗口出现并重新绑定后继续原任务。
4. **停止任务**：休眠中收到停止信号不会重新拉起游戏；运行中停止只停止 Maa 任务，不会强制关闭游戏。安全验证异常会请求退出并停止任务，需要人工完成验证。
5. **与原有任务接轨**：在设置页选择「本地游戏客户端」后，总览中的「启动任务 / 进入黑区 / 开始循环」等原有任务入口保持不变，由 runner 先完成本地启动/接管，再把原生游戏窗口绑定给原有 MAA Pipeline、收益方案和制造循环；长等待退游、到点唤醒、安全验证退游沿用原请求协议。总览里的「启动云游戏外壳」「退出云游戏」属于云游戏外壳专属流程，本地模式下会禁用，不应在本地模式使用。

### 限制

- 启动器的账号登录、更新提示、渠道选择、游戏安全验证等弹窗**不会自动处理**；遇到无法识别的弹窗时请在启动器/游戏内手动完成，或调整 `local_launcher_start_texts`。
- 启动器处于登录界面时（OCR 识别到 `local_launcher_login_texts` 中的关键词，默认包含“登录”/“扫码”），本地启动会在等待开始按钮的超时后停止，区分提示“需要登录”或“登录已失效”，不会盲目点击或继续重试；完成登录后再次启动任务即可。旧配置的关键词列表没有“登录”时会自动补上，不要求手动更新配置。
- 本地模式不会绕过 Windows UAC：未以管理员身份运行 DFMAA 时，启动需要管理员的启动器会由系统弹出 UAC 确认；代理程序无法也不应自动点击安全桌面。若要避免每次启动都确认 UAC，请以管理员身份运行 DFMAA。
- OCR 仅在启动器上查找明确的开始文案；多个命中时不会猜测点击。
- 本地模式只记录可执行文件路径与 `local_game_exe_path` 匹配的游戏窗口所属进程的 PID、创建时间、可执行文件路径和窗口句柄；不追踪启动器父子进程关系，也不结束启动器、反作弊服务或其他进程。
- 必须配置 `local_game_exe_path`；未配置或窗口所属进程路径不匹配时会明确报错，不会猜测接管。文件名不是 `DeltaForceClient-Win64-Shipping.exe` 只会警告、不会直接拒绝。若同时配置了 `local_launcher_path`，启动器拉起游戏后也必须出现匹配 `local_game_exe_path` 的窗口才会绑定。
- 若 `local_launcher_path` 留空或使用 `--no-auto-launch`，本地模式只接管已运行且通过可执行文件校验的游戏，等待期间保持在线（不会发送云游戏保活 hover）。
- 使用 `--no-auto-exit` 可禁用长等待自动退游。

---

## 🌐 远端 Agent（指令包）

当游戏运行在家里另一台 Windows 电脑上时，不需要截取远程桌面画面，也不需要在本项目里实现 NAT 穿透：远端运行一个常驻的 **Agent**，本地 GUI 或 `remote_ctl.py` 通过加密隧道（例如 SSH 端口转发、Tailscale 等组网工具）把受控的 JSON 指令包发给它。Agent 只接受白名单任务参数，并在远端启动 `maa_runner.py --controller native`，由远端 runner 负责启动器 OCR、游戏窗口绑定、Alt+F4 退游与到点唤醒。

```text
本地 GUI / remote_ctl.py
        │  HTTPS（或经 SSH/Tailscale 隧道转发的回环 HTTP）
        ▼
远端 remote_agent.py（指令包鉴权 + 任务快照 + 日志/状态回执）
        ▼
远端 maa_runner.py --controller native
        ▼
远端启动器（OCR 点击开始）→ 三角洲行动游戏窗口
```

- **桌面会话要求**：Agent 必须运行在远端**已登录并解锁的交互式桌面会话**中，不能作为 Windows 服务运行；否则启动器/游戏无法出现在可交互桌面上。
- **远端启动器配置**：远端 `user_config.yaml` 必须配置 `local_game_exe_path`（游戏客户端主程序路径，用于校验进程）以及 `local_launcher_path`，Agent 才能启动游戏；启动器留空时只能接管远端已经运行且通过可执行文件校验的游戏窗口。`local_*` 是机器相关配置，不在任务配置快照里，由远端自己的 `user_config.yaml` 提供。游戏启动、退出、唤醒只由远端 runner 完成，Agent 只管理本次 runner 子进程。
- **不传屏幕**：任务运行期间不传屏幕、不做远程桌面控制、不回传远端 `benches/`、`profit_plan` 等文件。首版不包含“远程桌面软件窗口截图”模式。
- **版本一致**：`config.yaml` 是随代码发布的物品目录，不随指令包发送；本地与远端需使用同一版本的代码与配置目录。

### 1. 启动远端 Agent

在远端仓库根目录启动即可，**不再需要手工设置 `DFMAA_AGENT_TOKEN`**：

```powershell
# PowerShell
.\.venv\Scripts\python.exe remote_agent.py
# 可选：指定配置文件与任务快照目录
# .\.venv\Scripts\python.exe remote_agent.py --config .\user_config.yaml --state-dir .\debug\remote_agent
```

```bash
# bash
.venv/bin/python remote_agent.py
```

- 首次启动时 Agent 会在状态目录自动生成主令牌并保存到 `<state_dir>/agent_token.txt`（默认状态目录为 `debug/remote_agent`），后续复用同一文件；启动日志只提示文件路径，不打印令牌。客户端日常无需接触这个文件，首次连接使用**自动配对**（见下文）。
- 仍兼容旧版环境变量 `DFMAA_AGENT_TOKEN`（至少 24 个字符，设置了就优先使用）；若设置为空或短于 24 个字符，Agent 拒绝启动。客户端凭据同样不写入 `user_config.yaml`、命令行参数、日志或响应。
- 自动配对流程：客户端发起配对请求并显示 8 位配对码（如 `ABCD-EFGH`），远端 Agent 控制台打印请求方地址、设备名与配对码，须由你在交互式终端核对后输入 `y` 允许；允许后 Agent 为该设备签发独立客户端令牌（服务端只保存令牌 SHA-256 哈希，位于状态目录 `clients.json`）。非交互式终端（服务或重定向输入）默认拒绝配对请求。删除对应令牌文件并重启 Agent 可撤销旧凭据。
- 监听设置位于远端 `user_config.yaml`：

```yaml
remote_agent_host: "127.0.0.1"   # 回环：证书留空时使用 HTTP（配合 SSH 隧道）；监听非回环地址时自动生成自签 HTTPS
remote_agent_port: 8765
remote_agent_tls_cert: ""        # 留空：非回环监听首次启动自动生成自签证书；回环监听保持 HTTP
remote_agent_tls_key: ""         # 自定义证书：证书与私钥必须同时填写
```

- 证书/私钥留空时：回环监听（`127.0.0.1` / `localhost`）保留 HTTP，兼容原有 SSH 隧道用法；监听非回环地址（例如 `0.0.0.0`、局域网 IP、Tailscale IP）时，Agent 会在状态目录的 `identity/` 下首次生成 RSA-2048 自签证书 `agent.crt` / `agent.key`，以后复用同一张证书，并在启动日志打印 `TLS 证书指纹（SHA-256）：...`，客户端首次连接时核对并固定这个指纹即可（类似 SSH 的首次信任）。回环监听若也想使用 TLS，或想使用自定义证书，同时填写 `remote_agent_tls_cert` 与 `remote_agent_tls_key`，只需填一个会拒绝启动。
- 证书和私钥只存在远端本机；请备份状态目录中的 `identity/`，删除后重新生成会改变指纹，所有客户端都需要重新核对。**没有加密隧道时不要把 Agent 端口直接暴露到公网**；非回环监听必须使用 HTTPS。可以保持回环监听，用 SSH 隧道或 Tailscale 等提供加密入口：

```bash
# SSH 本地端口转发：在本机执行，之后本地访问 http://127.0.0.1:8765
ssh -N -L 8765:127.0.0.1:8765 user@remote-host
```

使用 Tailscale 时，可通过 `tailscale serve` 以 HTTPS 暴露仅自己 tailnet 可访问的入口，或使用 Tailscale SSH 建立隧道（参考 [Tailscale Serve](https://tailscale.com/kb/1242/tailscale-serve) 与 [Tailscale SSH](https://tailscale.com/kb/1193/tailscale-ssh)）。经隧道访问时，本地 `--url` 填隧道后的地址，而不是远端内网 IP。

### 2. 使用 `remote_ctl.py` 控制

`--url` 必填，全局选项写在子命令之前。日常使用**首次配对一次**即可，之后凭据由系统凭据库安全保存（Linux 无 DPAPI 时使用本机主密钥加密文件）；不再需要手工设置环境变量：

```powershell
# 读取 Agent 证书指纹（无需令牌，也不会发送令牌）
.\.venv\Scripts\python.exe remote_ctl.py --url https://127.0.0.1:8765 fingerprint

# 首次配对（--fingerprint 建议先用上一步读取的值）
.\.venv\Scripts\python.exe remote_ctl.py --url https://127.0.0.1:8765 `
    --fingerprint "AB:CD:..." pair --device-name my-pc
# 终端会显示 8 位配对码；到远端 Agent 控制台核对后输入 y，成功后本机保存凭据

# 核对后固定指纹连接（也支持 sha256: 前缀，或 64 位无分隔十六进制）
.\.venv\Scripts\python.exe remote_ctl.py --url https://127.0.0.1:8765 `
    --fingerprint "AB:CD:..." ping

# 检查连通性（使用系统 CA 或 --ca-file 时）
.\.venv\Scripts\python.exe remote_ctl.py --url http://127.0.0.1:8765 ping

# 下发任务（默认读取仓库根目录 user_config.yaml，可用 --config 指定）
.\.venv\Scripts\python.exe remote_ctl.py --url http://127.0.0.1:8765 start `
    --task BlackSiteCraftLoopEntry --env prod --level all --loop `
    --request-id my-task-001

# 查看状态、日志与停止
.\.venv\Scripts\python.exe remote_ctl.py --url http://127.0.0.1:8765 status
.\.venv\Scripts\python.exe remote_ctl.py --url http://127.0.0.1:8765 logs --tail 200
.\.venv\Scripts\python.exe remote_ctl.py --url http://127.0.0.1:8765 stop
```

- 其他常用参数：`--credential-file` 指定凭据文件路径（测试/多环境用；默认保存到当前用户凭据库）；`--token-env` 指定旧版令牌环境变量名（默认 `DFMAA_AGENT_TOKEN`，仍兼容且优先于已保存凭据）；`--fingerprint` 固定 Agent 证书 SHA-256 指纹（推荐，首次信任用 `fingerprint` 子命令读取并与 Agent 启动日志核对）；`--ca-file` 指定自签名证书的 CA 文件（高级，与 `--fingerprint` 二选一）；`--timeout` 请求超时秒数（默认 10）。`pair` 会对当前 URL 发起一次配对请求，成功后凭据按 URL 保存；其他命令在未设置环境变量时读取已保存凭据，没有凭据则提示先配对。`fingerprint` 子命令只做不发送任何 HTTP 数据/令牌的 TLS 握手来读取证书指纹，失败返回非 0。`start` 还接受 `--no-auto-exit`、`--no-auto-launch`、`--dry-run`、`--profit` 等白名单开关，完整列表见 `remote_ctl.py --help`。
- **幂等重试**：`start` 会在发送前把最终 `request_id` 输出到 stderr。网络超时等不确定失败时，使用同一编号重试不会重复启动任务：

```powershell
.\.venv\Scripts\python.exe remote_ctl.py --url http://127.0.0.1:8765 start --request-id my-task-001
```

- `stop` 只请求停止**本次 runner 子进程**（先发送 CTRL_BREAK_EVENT，等待 15 秒仍未退出才对本次子进程执行 terminate），不会按进程名结束游戏、启动器或反作弊服务，也不等于关闭游戏或退出登录。长等待期间的退游/唤醒仍沿用远端 `user_config.yaml` 中的本地模式配置。

### 3. 本地任务配置如何下发

`remote_ctl.py start` 默认读取**本地**仓库根目录的 `user_config.yaml`（`--config` 可覆盖路径；该路径本身不会进入指令包），只提取以下 10 个任务配置键作为 `task_config`：

```yaml
tech:
work:
medical:
armor:
auto_exit_cloud_on_wait:
cloud_exit_min_wait:
cloud_wake_lead_seconds:
cloud_keepalive_interval:
stash_full_retry_interval:
notify_webhook_url:
```

指令包同时携带 `config_version: 1`；任务入口、环境、等级和布尔运行选项来自 CLI 参数。远端收到后：

1. 严格校验任务配置的键集合、类型与范围；
2. 用请求里的 `task_config` 覆盖远端**基础配置**中的同名键，保留远端自己的 `local_*`、`remote_agent_*` 等机器相关配置；
3. 写入本次任务独立的快照 `debug/remote_agent/jobs/<job_id>/user_config.yaml`，并通过环境变量 `DFMAA_USER_CONFIG` 交给 runner；
4. 不修改远端的基础 `user_config.yaml`，也不把结果回写本地；`config.yaml` 不发送也不合并。

因此队列变化只影响本次任务快照。`status`/`logs` 不返回快照内容；需要清理历史快照时，停止 Agent 后删除 `debug/remote_agent/jobs` 即可。

### 4. 本地 GUI 使用远端 Agent

在仪表盘「特勤处自动化控制台」点击 **远端 agent** 按钮，可打开重新设计的「远端 Agent 控制台」弹窗。弹窗采用左侧分区导航（连接设置 / 任务选项 / 自动化 / 制造队列），底部固定显示执行回执与「启动远端任务」「关闭」按钮。各区域功能如下：

- **连接设置**：填写 Agent URL、证书指纹（推荐）、根证书 CA 文件（可选高级项）。首次连接自签 Agent 时点击「读取指纹」，程序通过不发送令牌的 TLS 握手读取证书 SHA-256 指纹，弹出核对框（显示 URL、读取到的指纹以及是否与已保存指纹不同）；点「信任并填入」后点「保存连接设置」固定该指纹。选择 CA 文件会清空指纹，证书指纹与根证书只能二选一。日常连接点击「首次配对」：程序生成 8 位配对码并发送请求，请到远端 Agent 控制台核对设备名与配对码后输入 `y` 允许；成功后客户端令牌保存到系统凭据库（Linux 无 DPAPI 时使用本机主密钥加密文件），之后无需再填令牌。「测试连通性」发送 `ping` 并显示设备名、忙闲、耗时或具体错误；「保存连接设置」校验 URL（非回环地址必须使用 HTTPS）并把运行方式、URL、证书指纹或 CA 保存到本机，**不会启动任务**。每个分区会显示「有未保存的修改」或「已保存到本机」。
- **任务选项**：选择任务类型（无人值守循环 / 单次收菜制造 / Dry-Run / 自动进入特勤处）、规划模式（联机最高时薪 / 静态队列）、运行环境（prod / dev）与收益档位。任务类型会保存为 `remote_task_kind`（0 循环、1 单次、2 Dry-Run、3 进入特勤处）。
- **自动化与制造队列**：修改等待时自动退游、退游阈值、唤醒提前量、保活间隔、满仓复检间隔、Webhook，以及四个制造队列。
- **保存任务设置**：只校验并保存任务选项、自动化参数与四个制造队列（共 10 项任务配置），**不会向远端下发任务**。任务类型、规划模式、环境、档位也会一并保存到本机。
- **启动远端任务**：会先应用令牌、保存当前连接设置与任务设置，再向远端下发；启动期间按钮禁用，底部「执行回执」固定显示最近 100 条启动回执。

自动配对成功后客户端令牌保存到系统凭据库，不写入 `gui_settings.json`、日志或界面回执；连接状态行显示「本机已保存凭据」。高级兼容：仍可展开/填入手动令牌（「随机生成」生成 43 位 URL 安全随机令牌，仅应用到当前进程环境变量 `DFMAA_AGENT_TOKEN`，需与远端相同），环境变量优先于已保存凭据。也可在 GUI 设置页的「远端 Agent」分组中修改运行方式、URL、证书指纹与 CA（设置页同样可用「读取并核对」完成首次指纹确认）。启动 GUI 前无需再设置令牌：

```powershell
.\.venv\Scripts\python.exe gui_app.py
```

- 远端模式下，任务按钮会下发同一份任务配置快照。GUI 的远端回执只回答两件事：**启动失败时的错误**，以及**任务是否已成功开始运行**（“远端正在连接…”“远端已成功开始运行”“远端启动失败：…”）。“成功开始”以远端 runner 真正进入任务循环为准：runner 须先完成本地启动器/窗口绑定并打印启动标记 `[DFMAA] STARTED`，Agent 才能在回执中标记 `started`；仅进程创建成功不算成功。客户端令牌来自手动环境变量（若设置）或本机凭据库中的配对凭据，不写入 `gui_settings.json`、磁盘明文或日志。
- GUI 不显示远端日志、任务进度或最终结果，也不持续轮询。确认成功开始后本机恢复空闲；需要查看日志/状态或停止任务，请使用 `remote_ctl.py --url ... logs`、`status`、`stop`（`remote_ctl.py ... start` 启动时也会返回 `job_id`）。若远端仍在运行，GUI 再次启动会收到远端的“忙碌”错误。Agent 的 `get_status` 响应新增 `started` 布尔值（`job.started` 同步），供脚本判断真实启动。
- 在远端模式下点击“测试连通性”仍会向 `/v1/commands` 发送 `ping`，显示设备名、忙闲、耗时或具体错误，不会启动任务。
- 弹窗底部的「执行回执」与主页面的「远端执行结果」卡片显示最近 100 条启动回执（带时间戳）：包括启动成功、启动失败错误，以及取消等待、超时等提示。结果卡片始终显示在首页；全局停止任务后，已发出的启动请求仍可能继续，需用 `remote_ctl.py stop` 处理。
- 弹窗顶部显示连接状态徽标（尚未测试 / 测试中… / 已连接 / 连接失败）和当前分区的结果提示；修改 URL、证书指纹、CA、令牌等连接字段后徽标会回到「尚未测试」。若修改后未点击「保存连接设置」「保存任务设置」「测试连通性」或「启动远端任务」就关闭弹窗，修改不会写入本机。
- 固定证书指纹后，客户端只信任该指纹对应的证书，不依赖系统 CA 或域名匹配；远端更换证书（例如删除并重新生成 `identity/`）后连接会报「远端证书指纹不匹配」并停止，需要重新读取、与 Agent 日志核对并保存新指纹。指纹保存在本机 `gui_settings.json` 的 `remote_agent_fingerprint`，不写入日志。
- 等待启动确认期间点击停止或关闭 GUI，只会取消本机的等待并结束界面上的运行指示，**不会撤回已发出的启动请求**；远端任务可能随后成功开始或报错。远端成功回执之后，关闭 GUI 也不影响远端任务。
- 认证失败、协议错误或远端明确返回失败时显示“远端启动失败：…”，并恢复界面空闲。启动等待默认 300 秒超时，超时同样按启动失败显示；远端可能仍在启动，需用 `remote_ctl.py status/logs` 确认。
- 远端模式不使用本机的 `controller`、`cdp_port` 与屏幕预览，也不读取或回传远端收益/工作台文件；仪表盘不显示本机截图预览，并禁用本机云游戏外壳、退出云游戏与刷新本机截图按钮。切回“本地 / 云游戏”后恢复原有本机流程。
### 5. 安全与边界

- 不要在没有加密隧道的情况下把 `remote_agent_port` 暴露到公网；非回环监听必须启用 HTTPS（自动生成自签证书或自定义证书），回环监听可保留 HTTP 供 SSH 隧道使用。客户端拒绝非回环明文 HTTP。
- 推荐客户端固定 Agent 证书指纹（首次使用需人工与 Agent 启动日志核对；只信任该指纹，不依赖 CA/域名）；`--ca-file` 与 `--fingerprint` 二选一。证书指纹读取（`fingerprint` 子命令 / GUI「读取指纹」/ Android「读取并核对」）只做 TLS 握手，不发送令牌或任何请求体。私钥只留在远端状态目录，不要对外分享。
- 认证使用自动配对：首次连接须由远端 Agent 控制台的用户输入 `y` 明确允许，之后客户端持有独立令牌（服务端仅存哈希）。不要在公网上开放 Agent 端口，并保持首次配对时的人工确认；主令牌文件 `agent_token.txt` 与客户端凭据文件都只留在各自本机，不要分享。`DFMAA_AGENT_TOKEN` 仍可用作旧版/自动化兼容。
- Agent 只允许启动白名单任务入口，不接受任意命令、可执行路径、脚本、控制器类型或额外 runner 参数。
- 运行中同一时间只接受一个任务；不同的 `request_id` 在忙碌时返回冲突，不启动第二个 runner。
- 远程桌面软件窗口模式、多设备批量管理、服务器主动推送与离线队列不在本计划范围内。

### 6. Android 控制端

仓库的 [android/](android/README.md) 目录提供一个独立的 Android App（纯 Java + Android Framework，minSdk 26），通过同一套 `/v1/commands` 协议控制远端 Agent，方便在手机上查看状态/日志、启动任务和停止任务。它不传输远程桌面画面，也不在本机运行游戏。

- App 内可配置 Agent URL、证书指纹（推荐）、令牌与可选 CA 证书；令牌使用 Android Keystore 加密保存。**非回环地址必须使用 HTTPS**（推荐 Tailscale HTTPS 或远端 Agent 自带 TLS）。首次连接自签 Agent 时点击「读取并核对」：App 只做不发送令牌的 TLS 握手读取证书 SHA-256 指纹，经确认后保存；也可继续导入 CA PEM（与指纹二选一，选 CA 会清空指纹）。
- 控制页支持启动/停止/刷新和启动回执；任务页可编辑与桌面端相同的 10 项任务配置；日志页按 `seq` 增量读取。
- 启动请求在超时/5xx 等不确定失败后会保留 `request_id` 与 payload，重试时复用同一个 `request_id` 实现幂等；放弃本机记录不会停止远端任务。
- App 只在前台轮询，不包含后台服务或推送通知；关闭 App 不会停止远端任务。构建与完整使用说明见 [android/README.md](android/README.md)。

---

## ⚠️ 免责声明与风险提示

> [!Note]
> 本软件为第三方自动化工具，仅通过视觉识别与窗口消息模拟常规点击交互，用于简化《三角洲行动》特勤处的重复性收菜与制造操作。本软件**不会**读取或修改游戏内存、文件与网络封包，亦不包含任何局内战斗辅助功能。
>
> 本项目遵循 [MIT License](./LICENSE) 完全开源、免费，仅供个人学习与技术交流使用，请勿用于任何商业或营利性用途。

> [!Caution]
> 使用任何第三方自动化脚本工具均可能触发游戏运营商用户协议中的相关限制条款。**请在充分了解潜在风险的前提下自行决定是否使用，因使用本软件所产生的任何账号异常、收益损失或其他后果均由使用者自行承担，与本项目及开发者无关。**

---

## 💻 开发者指南

如果你想从源码运行、二次开发或自行构建 Windows 便携包，可以展开下方说明：

<details>
<summary><strong>展开：源码运行、打包构建与目录结构</strong></summary>

### 1. 源码开发环境运行

需要 Python 3.11（推荐使用 [uv](https://github.com/astral-sh/uv) 管理虚拟环境）：

```powershell
# 创建 Python 3.11 虚拟环境并安装依赖
uv venv .venv --python 3.11
uv pip install --python .venv\Scripts\python.exe -r requirements.txt

# 启动桌面 GUI
.\.venv\Scripts\python.exe gui_app.py
# 或直接双击根目录 start_gui.bat
```

### 2. 一键构建 Windows 免依赖便携包 & 增量热更包

需要已安装 `uv` 与 MinGW-w64（`gcc` / `windres`）：

```powershell
.\.venv\Scripts\python.exe -X utf8 tools\build_release.py --version 1.0.2
```

产物输出至 `release\` 目录，包含完整便携包 `DeltaForceMaa-vX.Y.Z-win64-portable.zip` 与轻量增量热更包 `DeltaForceMaa-vX.Y.Z-app-update.zip`。如需构建标准安装包，可使用 Inno Setup 6 编译 [DeltaForceMaa.iss](tools/installer/DeltaForceMaa.iss)。

### 3. 项目目录结构

```text
├── gui_app.py                  # Windows 11 Fluent GUI 主入口
├── maa_runner.py               # MaaFramework 命令行任务运行器
├── launch_cloud_shell.py       # WebView2 云游戏外壳启动器（支持 prod/dev 隔离）
├── remote_agent.py             # 远端 Agent 入口（受控指令包服务）
├── remote_ctl.py               # 远端 Agent 控制 CLI
├── capture_screen.py           # 后台截图与 PP-OCRv6 坐标诊断工具
├── cdp_controller.py           # CDP 远程调试控制器（dev 环境使用）
├── fetch_crafting_profits.py   # moligod.com 特勤处实时行情拉取模块
├── interface.json              # MaaFramework ProjectInterface V2 清单
├── config.yaml                 # 特勤处物品词典、基础坐标与匹配阈值
├── user_config.yaml            # 静态制造队列、保活/退游与满仓通知配置
├── CHANGELOG.md                # 语义化版本更新日志（自动联动 Release Notes）
├── agent/                      # MaaFramework CustomAction、自动更新与脱敏反馈模块
├── gui/                        # PySide6-Fluent-Widgets 桌面界面、新手引导与弹窗
├── resource/                   # Pipeline JSON、PP-OCRv6 模型、模板与品牌图标
├── cloud-shell/                # WebView2 云游戏外壳程序与注入脚本
├── cloudflare/                 # Cloudflare Worker + R2 脱敏反馈服务端
├── android/                    # 独立 Android 远端控制 App（Java + Android SDK）
├── config/                     # MaaFramework 全局选项与排除清单
├── scripts/                    # 开发调试用辅助脚本
└── tools/                      # 便携包构建、Release Notes 生成与 Inno Setup 脚本
```

</details>

---

## ❤️ 致谢

### 开源项目与数据源

- [**MaaFramework**](https://github.com/MaaXYZ/MaaFramework) — 基于图像识别的跨平台自动化黑盒测试框架
- [**DeltaForceSS**](https://github.com/yi-zelin/DeltaForceSS) — 让我萌生了做一个更方便的特勤处自动化项目的念头，基础物品清单设计也深受启发（本项目已基于 MaaFramework 独立重写全部代码）
- [**MaaEnd**](https://github.com/MaaEnd/MaaEnd) — 使用云游戏进行后台自动化的思路来源于此
- [**PySide6-Fluent-Widgets**](https://github.com/zhiyiYo/PySide6-Fluent-Widgets) — 精美的 Windows 11 Fluent Design Qt 组件库
- [**PaddleOCR**](https://github.com/PaddlePaddle/PaddleOCR) — 高精度 PP-OCRv6 文字识别模型
- [**moligod.com**](https://moligod.com/) — 提供《三角洲行动》特勤处制造实时行情快照数据

### 贡献者

感谢所有参与开发、测试与反馈问题的朋友们！

[![Contributors](https://contrib.rocks/image?repo=quensol/MaaDeltaForce)](https://github.com/quensol/MaaDeltaForce/graphs/contributors)

---

## 🧾 开源协议

本项目基于 [MIT License](./LICENSE) 开源。

---

## ⭐ Star History

如果 MaaDeltaForce 帮你彻底告别了定闹钟收菜的折磨，不妨点个右上角的 **Star** 支持一下！⭐

<a href="https://www.star-history.com/?repos=quensol%2FMaaDeltaForce&type=date&legend=top-left">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=quensol/MaaDeltaForce&type=date&theme=dark&legend=top-left" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=quensol/MaaDeltaForce&type=date&legend=top-left" />
    <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=quensol/MaaDeltaForce&type=date&legend=top-left" />
  </picture>
</a>
