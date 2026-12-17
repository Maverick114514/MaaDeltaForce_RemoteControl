# 本地模式启动/退出与远端 Agent 接管 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 一是完善本地游戏客户端模式（`--controller native`）下由外层循环负责启动三角洲行动、长等待时安全退出、到点重新启动并继续原任务；二是增加远端 Agent 模式，本地项目通过内网穿透/组网向远端电脑上的本项目 Agent 发送受控指令包，由远端 Agent 以同一套本地模式执行并回报状态/日志，本地 GUI 能把远端回执显示到现有任务状态和日志界面，不再依赖远程桌面软件窗口截图。

**Architecture:** 本地模式下，外层循环 `maa_runner.py` 拥有操作系统级动作（拉起启动器、Alt+F4、重新启动、重新绑定控制器）；`BlackSiteCraftOrchestrator` 只做等待决策，用新增的 `lifecycle_mode="local"` 区分本地模式，通过 `last_sleep_request` 请求外层循环执行“退出+休眠+唤醒”，不直接调用 Win32。通过窗口绑定复用现有本地截图/控制链路，不依赖模拟桌面鼠标完成游戏内操作。

远端模式采用“指令包”而不是远程桌面窗口：远端电脑常驻一个 Agent 进程，只在配对令牌校验通过后接受 `start_job` / `stop_job` / `get_status` / `get_logs` / `ping` 等有限命令；Agent 在自身交互式桌面会话内启动 `maa_runner.py --controller native`，复用阶段 A 的启动、退出、休眠与唤醒逻辑。每条指令都有带同一 `request_id` 的 JSON 回执；本地控制 CLI 和本地 GUI 的远端任务模式都通过轮询 `get_status`/`get_logs` 接收回执并更新显示，Agent 不做服务器推送，也不回传屏幕。传输为带 Bearer Token 的 HTTP(S) JSON；本项目不实现 NAT 穿透，部署时使用 Tailscale、ZeroTier、frp 或 SSH 隧道等方式暴露 Agent 端点。

**Tech Stack:** Python 3.11、MaaFramework（截屏/OCR/控制器）、ctypes Win32 API（进程身份、前台校验、SendInput）、PySide6 设置页、unittest；远端 Agent 只使用标准库 `http.server`、`urllib.request`、`ssl`、`subprocess` 实现 HTTP(S) JSON 指令包，不新增第三方依赖。

**Spec:** 本文档「背景与已确认约束」「远端 Agent 模式（指令包）」；仓库目前没有独立的本地模式或远端 Agent 设计文档。

## 背景与已确认约束

- 本计划包含两个阶段：阶段 A 为本地模式（原生窗口 + 本地游戏客户端），阶段 B 为远端 Agent 模式（指令包 + 本地 GUI 的单个远端端点模式）。远程桌面软件窗口控制不在本计划内。
- 不写死游戏安装路径或远程软件；启动器由用户配置，游戏窗口沿用现有 `UnrealWindow` + 标题匹配 `三角洲行动` 的规则。
- 启动分两段：先启动用户配置的启动器，再识别并点击一次启动器的开始按钮，最后等待游戏窗口出现。只启动官方启动器，不拼接游戏可执行文件或启动参数。
- 退出采用 Alt+F4 语义：仅当原游戏窗口在前台时，通过 SendInput 发送 Alt+F4。不降级为 `PostMessage`，不调用 `TerminateProcess`/`taskkill` 强杀，不关闭启动器。
- 原始游戏进程身份由 `(pid, creation_time)` 判定，不能只比 PID，避免 PID 复用导致误判“游戏还活着”。
- 退出失败（拿不到前台、未退出、超时、确认按钮无法唯一识别）时保持游戏在线等待完整 `wait_sec`，不反复尝试退出或重启，不清空游戏进度。该轮结束由外层循环重新绑定后继续。
- 本地模式的长等待只由外层循环执行；不需要退出时（等待短于阈值、关闭自动退出、外层循环不接管），调度动作内部直接在线等待并继续下一轮，不发送云游戏保活/悬停输入。
- 云游戏（`cloud` / `cdp`）现有退游、关闭外壳、重连和重试逻辑保持不变；不复用“关闭 WebView 外壳”来处理本地游戏。
- 启动器界面文案可能随版本变化：开始按钮文案和退出确认文案做成配置；默认值只用于减少配置量。识别不到时安全失败，不盲点。
- 任务中停止本地客户端不会自动退游；只有处于“已退游休眠”阶段时，停止会直接结束且不重新启动游戏。启动/退出轮询期间不响应停止，最长等待各自超时。
- 不新增第三方依赖；保持 Python 3.11 可运行，Windows 专用实现只在 Windows 上执行。

远端 Agent 模式的已确认约束：

- 远端只接收**指令包**，不回传屏幕视频、不注入远程桌面软件窗口、不模拟远控软件的鼠标键盘。指令包让 Agent 在远端启动受控任务，Agent 回报任务状态和日志。
- Agent 必须运行在远端电脑**已登录且已解锁的交互式桌面会话**中，不能装成 Session 0 的 Windows 服务；否则游戏窗口、截图和 SendInput 都无法正常工作。
- Agent 只允许启动/查询/停止本项目的 runner，不提供任意 shell、任意文件读写、任意路径或任意可执行文件入口；命令、任务名、参数都走白名单校验。
- 远端电脑上的游戏启动/退出完全沿用阶段 A 的本地模式：Agent 只负责拉起 `maa_runner.py --controller native`，由 runner 的本地生命周期管理启动器、游戏窗口和 Alt+F4。Agent 不直接操作游戏窗口，也不直接结束游戏进程。
- Agent 只允许单任务并发：已有任务在运行时拒绝新的 `start_job`，不排队，避免多个 runner 争抢同一桌面、键鼠和游戏窗口。
- 配对令牌只从环境变量 `DFMAA_AGENT_TOKEN` 读取（两端一致），不写入 `user_config.yaml`、不写日志、不进入错误消息。Agent 默认只监听 `127.0.0.1`；监听非回环地址时必须配置 TLS 证书和私钥，远程访问通过加密的隧道/组网或 HTTPS 暴露。
- 本项目不实现 NAT 穿透、内网打洞，也不管理或探测穿透隧道；用户自行完成穿透，只需把穿透后可访问的目标 IP/端口（或隧道入口地址）作为本地控制端的 `--url`。Agent 只监听配置的地址，不假设自己安装在某个固定路径。
- 每条 `start_job` 都携带**任务配置快照**：任务入口、运行选项，以及本地可移植的任务配置（`tech`、`work`、`medical`、`armor` 四个制造队列和 `auto_exit_cloud_on_wait`、`cloud_exit_min_wait`、`cloud_wake_lead_seconds`、`cloud_keepalive_interval`、`stash_full_retry_interval`、`notify_webhook_url`）。这些字段由两端共用的协议模块解析和校验；远端把快照合并到自己的基础配置上，生成这次任务的独立有效配置交给 runner。`local_launcher_path`/其他 `local_*` 与 `remote_agent_*` 是机器相关配置，不随指令包发送，远端继续使用自己的值；`config.yaml` 是随代码发布的物品目录/坐标，不属于用户任务配置，两端保持同一代码版本。v1 只下发配置，不把远端运行后的队列变化回写本地。
- 远端回执是前端显示的唯一来源：`start_job` 先返回 `job_id`/`state` 回执，随后用 `get_status` 取任务状态、用 `get_logs` 取带递增序号的日志。本地 GUI 在专用工作线程内发起这些调用，不阻塞界面线程；显示远端任务状态、失败原因、实时日志与“远端失联”提示。v1 不传输屏幕截图、不轮询远端 `benches/profit_plan` 等本地状态文件；界面不得把本机预览或本地文件状态显示成远端状态。远端失联时任务可能仍在运行，界面不能把它显示成已停止；GUI 关闭或取消监视也不停止远端任务。

## 流程设计

### 1. 启动并进入任务（外层循环启动阶段）

1. 用户选择本地模式并填写 `local_game_exe_path`（必填，游戏客户端主程序，用于校验窗口所属进程的可执行文件）和 `local_launcher_path`（可选，用于启动游戏）。只接管实际进程可执行文件路径与 `local_game_exe_path` 匹配的游戏窗口；未配置或不匹配时明确报错，不猜测接管。
2. 外层循环按可自动启动的任务类型（复用 `AUTO_LAUNCH_TASKS`）判断是否启用本地生命周期；`--no-auto-launch`、`--dry-run`、`--test-image` 不自动启动。
3. 调用 `LocalGameSession.ensure_running()`：
   - 已存在唯一符合条件的游戏窗口：直接采用，不启动启动器，也不点击任何东西。
   - 没有游戏窗口且没有配置启动器路径：抛出 `LocalGameError`，提示配置启动器；不进入任务。
   - 没有游戏窗口且有路径：先查找是否已有同路径的启动器窗口，有则直接复用；没有才用 `CreateProcessW` 启动启动器。等待启动器窗口就绪后，在轮询周期内用 OCR 查找唯一命中的开始按钮并点击一次；等待游戏窗口出现，最多 `local_launch_timeout_seconds`。
4. 记录并绑定游戏窗口的 `hwnd + pid + creation_time + exe_path`，由 `create_controller(..., native_hwnd=...)` 绑定到该窗口；不使用“桌面坐标在前台找游戏”的旧绑定方式作为本地主路径。
5. 启动超时或需要点击但按钮不唯一时抛出明确错误，外层循环打印原因并返回 1；启动器保持运行，不自动重试。

### 2. 任务结束后的等待决策（调度动作）

`BlackSiteCraftOrchestrator` 在每轮结束拿到 `wait_sec`（现有公式：最早完成时间 + 30 秒缓冲）后：

- 本地模式且满足：`loop`、未触发停止、`auto_exit_cloud_on_wait` 为真、`runner_handles_shell_sleep` 为真、`wait_sec >= cloud_exit_min_wait`（默认 600 秒）：
  - 不实际退游，只设置 `last_sleep_request = {action: "exit_game_and_sleep", wait_sec, sleep_sec, wake_lead, cycle_idx}`。
  - `sleep_sec = max(30, wait_sec - wake_lead)`，`wake_lead` 复用 `cloud_wake_lead_seconds`（默认 150 秒）。
  - 本轮动作成功返回，外层循环立即接手退游和休眠。
- 不满足上面的条件：调用 `_sleep_online(context, wait_sec)` 原地等待并继续内部循环。该等待不发送任何鼠标/键盘保活输入。
- 本地模式触发 `SecurityVerifyRequiredError`：若外层循环接管且允许自动退出，设置 `{action: "exit_game_and_stop", reason, cycle_idx}` 后失败返回；否则直接失败返回，不设置请求。
- 本地模式普通异常（截图失败、绑定失效等）：直接失败返回，不设置 `rebind_shell_and_retry`，避免把本地窗口当云游戏外壳重连。
- 云游戏分支维持现有行为：`close_shell_and_sleep`、`close_shell_and_stop`、`rebind_shell_and_retry` 的触发条件和载荷不变。

### 3. 到点退游、休眠、唤醒（外层循环）

外层循环收到本地请求后，在任务 `job.wait()` 已结束、没有 Maa 任务在跑的时段执行 OS 动作：

1. `exit_game_and_sleep`：
   - `LocalGameSession.exit_game()` 通过后台后端找到当前游戏；已不存在则视为成功且不操作。
   - 将目标窗口恢复到前台并校验 `GetForegroundWindow() == hwnd`；校验失败则不发送任何键，返回失败。
   - 用 SendInput 发送一次 Alt+F4（按下 Alt、按下 F4、抬起 F4、抬起 Alt）。
   - 在 `local_exit_timeout_seconds` 内轮询原始进程是否退出。超过 `exit_confirm_delay_sec`（默认 3 秒）仍存活时，用 OCR 找唯一匹配 `local_exit_confirm_texts` 的确认按钮并点击一次；0 个或多个命中直接判失败，不盲点。
   - 只有原始进程（同一 PID 且同一创建时间）确认退出才算成功；超时返回失败，不做强杀。
   - 成功：休眠 `sleep_sec` 秒，每秒检查停止信号；到点再次 `ensure_running()` 启动游戏，成功后返回 `WOKE`。若启动失败，抛错，外层循环打印并返回 1。
   - 失败：保持游戏在线，休眠完整 `wait_sec`，跳过启动步骤，返回 `KEPT_ONLINE`。
   - 休眠期间收到停止信号：返回 `STOPPED`，不重新启动游戏（即使它刚刚被退出）。
2. 外层循环收到 `WOKE` 或 `KEPT_ONLINE` 后重新绑定控制器（重新读取 `LocalGameSession.current` 的 hwnd；`KEPT_ONLINE` 时也重绑，防止残留控制器状态），然后进入下一轮 `post_task`。
3. `exit_game_and_stop`：尽力执行一次 `exit_game()`（无论成功失败），打印安全验证中止提示并返回 1。
4. 云游戏请求继续由原有 `close_cloud_shell_windows`、外壳重连等代码处理。两条分支按 `lifecycle_mode` 明确分开，不共用本地/云游戏的关闭函数。

### 4. 远端 Agent 执行（阶段 B：指令包）

1. 远端部署：在远端电脑**已登录且已解锁的交互式桌面会话**中运行 `python remote_agent.py`。Agent 读取 `user_config.yaml` 中的监听配置和环境变量 `DFMAA_AGENT_TOKEN` 中的配对令牌，监听 HTTP(S) 端点；用户通过 Tailscale、ZeroTier、frp 或 SSH 隧道等已有通道让本地能够访问该端点。Agent 不实现穿透和打洞。
2. 本地控制：本地可用 `python remote_ctl.py --url <url> --token-env DFMAA_AGENT_TOKEN ping|start|status|logs|stop` 发送指令，也可在本地 GUI 设置“远端 Agent”运行方式后从现有仪表盘启动/停止任务（只支持一个远端端点）。两条入口共用协议模块的 `build_start_payload(user_config, ...)`，读取本地 `user_config.yaml` 中可移植的任务配置，加上任务名、`env`、等级、`profit`、`loop`、`no_auto_exit`、`no_auto_launch`、`dry_run` 等白名单选项，生成带 `config_version` 和 `task_config` 快照的 `start_job` 指令包；拿到 `job_id` 后立即返回，后续用 `status`、`logs` 轮询。
3. Agent 收到 `start_job`：校验协议版本、Bearer Token、JSON 大小、白名单选项和 `task_config`（键集合、版本、类型、范围）；如果上一任务仍在运行则返回 `job_conflict`，不排队；否则生成 `job_id`，按 `request_id` 记录幂等结果。启动前读取远端自己的 `user_config.yaml` 作为基础配置，把 `task_config` 合并覆盖到其上（保留远端机器相关的 `local_*`、`remote_agent_*` 键），写入本次任务独立的 `user_config.yaml` 快照，并在 `subprocess.Popen` 的环境里设置 `DFMAA_USER_CONFIG=<该快照路径>`，用 `[sys.executable, "maa_runner.py", "--env", env, "--controller", "native", "--task", task, ...]` 启动 runner。`--keepalive` 由快照里的 `cloud_keepalive_interval` 生成；runner 的配置读取代码在导入时优先使用 `DFMAA_USER_CONFIG`。runner 在独立进程组中运行，stdout/stderr 合并读入有上限的环形日志缓冲区，任务状态置为 `running`。
4. Agent 收到 `stop_job`：向 runner 进程组发送优雅停止信号（`CTRL_BREAK_EVENT`；runner 的信号列表需补上 `SIGBREAK`），状态置为 `stopping`。等待 15 秒仍未退出时，只对**本次启动的 runner 子进程句柄**调用 `terminate()` 并标记 `stopped`。Agent 不结束游戏、启动器、反作弊服务，也不按进程名批量结束。
5. runner 退出后 Agent 记录 `succeeded`（退出码 0）或 `failed`（非 0 或启动失败）；`get_status` 返回当前/最近一次任务，`get_logs` 按递增 `seq` 返回环形缓冲区中的日志（支持 `since_seq` 增量游标）；任务结束（无论成功、失败还是停止）后都可以接受新的 `start_job`。
6. 任务运行期间，游戏启动、退出、休眠、唤醒全部由 runner 的阶段 A 逻辑完成（例如长等待时退游并在到点前唤醒）。Agent 只需保持 runner 进程并收集日志；本地轮询能看到任务持续 `running`，不需要保持远程桌面连接，也不传输屏幕画面。
7. Agent 崩溃或重启：启动时读取持久化的当前任务记录 `debug/remote_agent/state.json`，用 `(runner_pid, runner_create_time)` 校验旧 runner 是否仍是同一个进程。仍存活则恢复 `running` 状态，仍允许 `ping`/`status`/`logs`/`stop`，新 `start_job` 返回冲突，不能重复启动；已退出则把旧任务标记为失败/中断并回到可接受新任务。旧日志若已丢失，`get_logs` 明确返回 `logs_available: false`，不能假装日志完整；恢复出来的任务无法再发 `CTRL_BREAK_EVENT` 时，`stop_job` 只能在 `(pid, create_time)` 校验通过后通过进程句柄强制结束这一个 runner，不触碰游戏和启动器。
8. 本地客户端不自动重试 `start_job`：网络超时可能表示“指令已执行但响应丢失”。重发必须复用同一个 `request_id`，由 Agent 幂等返回同一个 `job_id`；生成新 `request_id` 再发会变成两次启动，客户端和 CLI 都不得这样做。
9. 本地 GUI 远端模式（回执消费）：`start_maa_task` 在 `gui_settings.json` 的 `run_mode == "remote"` 时走远端分支，不启动本地 `QProcess`。它校验 `remote_agent_url`、从环境变量 `DFMAA_AGENT_TOKEN` 读取令牌，用 `build_start_payload` 生成同一份指令包，把网络操作全部交给 `RemoteTaskWorker(QThread)`：线程先调用 `start_job`，随后每 1.5 秒调用 `get_status`，并用 `RemoteLogCursor` 调 `get_logs(since_seq=...)` 只取新增日志。worker 用 Qt 信号把 `started_job`/`status_received`/`logs_received`/`finished`/`failed`/`connection_lost`/`connection_restored` 发回主线程；`AppState` 只更新界面状态和通过现有日志信号显示日志，不调用 `_on_proc_finished` 刷新本机文件状态。
10. GUI 停止与失联：点击停止时调用 `worker.request_stop()`，由 worker 线程调用 `stop_job` 并轮询到终态；不调用 `QProcess.terminate()/kill()`，不直接结束任何本机或远端游戏进程。连续 3 次网络/超时/5xx 失败后发 `connection_lost`，界面显示“远端失联，任务可能仍在运行”，worker 继续每 5 秒重试，恢复后发 `connection_restored` 并继续增量拉日志；认证/协议类 4xx 错误发 `failed` 并停止轮询，同样不能谎报任务已停止。关闭 GUI 或“停止监视”只结束本地轮询，不发送 `stop_job`，不改变远端任务。

#### 指令包契约（v1）

所有请求为 `POST /v1/commands`，`Content-Type: application/json; charset=utf-8`，请求体不超过 64 KiB，带 `Authorization: Bearer <token>`：

```json
{
  "version": 1,
  "request_id": "uuid4",
  "command": "start_job",
  "payload": {}
}
```

成功响应统一为：

```json
{
  "version": 1,
  "request_id": "uuid4",
  "ok": true,
  "result": {}
}
```

失败响应统一为 `{"version":1,"request_id":"...","ok":false,"error":{"code":"...","message":"..."}}`。每条回执的 `request_id` 与请求一致；回执只对应当前请求，Agent 不主动推送。认证失败返回 HTTP 401 且不泄漏细节；请求过大返回 413；`start_job` 冲突返回 409。客户端把 HTTP 错误和非 2xx 统一转成带 `code`/`message` 的本地异常，不把原始响应或令牌拼进日志。

| command | payload | result |
|---|---|---|
| `ping` | `{}` | `{"device_name": "...", "busy": false, "state": "idle"}` |
| `start_job` | `task`、`env`、`level`、布尔开关、`config_version`、`task_config`（完整结构与校验见下） | `{"job_id": "...", "state": "running"}` |
| `get_status` | `{}` | `{"state": "idle|running|stopping|succeeded|failed|stopped", "busy": false, "job": null 或 {"job_id","task","env","started_at","finished_at","exit_code","error"}}` |
| `get_logs` | `{"tail": 200}` 或 `{"since_seq": 17, "tail": 200}` | `{"job_id": "...", "lines": [{"seq": 18, "text": "..."}], "next_seq": 19, "truncated": false, "logs_available": true}` |
| `stop_job` | `{}` | `{"state": "idle|stopping|stopped|succeeded|failed"}`；没有运行中的任务时是幂等的，返回当前状态 |

`get_logs` 的 `lines` 始终是 `{"seq": <正整数>, "text": "..."}` 对象列表；`seq` 在同一 `job_id` 内严格递增，`next_seq` 是调用方下一次 `since_seq` 应传的值（无新行时等于传入的 `since_seq`）。带 `since_seq` 时只返回编号大于它的行，最多 `tail` 行；游标早于缓冲中最早一行或缓冲区曾丢行时 `truncated=true`，前端应提示日志不完整但继续用返回的 `next_seq` 拉取。`logs_available=false` 时 `lines=[]` 且 `next_seq` 原样回显请求的 `since_seq`（未传时为最早可用值 1），前端显示“远端日志不可用”，不要推进本地游标，也不能把空日志当作没有输出。不带 `since_seq` 的 `tail` 查询用于 CLI，返回末尾 `tail` 行。

`start_job` 完整载荷示例（本地 `user_config.yaml` 中四个队列与自动化参数随包发送；示例值来自当前模板，队列可被本地配置覆盖）：

```json
{
  "task": "BlackSiteCraftLoopEntry",
  "env": "prod",
  "level": "all",
  "profit": false,
  "loop": true,
  "no_auto_exit": false,
  "no_auto_launch": false,
  "dry_run": false,
  "config_version": 1,
  "task_config": {
    "tech": [["3/7可调倍率狙击镜", -1]],
    "work": [["9x39mm BP", -1]],
    "medical": [["战地医疗箱", -1]],
    "armor": [["精英防弹背心", -1]],
    "auto_exit_cloud_on_wait": true,
    "cloud_exit_min_wait": 600,
    "cloud_wake_lead_seconds": 150,
    "cloud_keepalive_interval": 180,
    "stash_full_retry_interval": 1800,
    "notify_webhook_url": ""
  }
}
```

`start_job` 白名单与 runner 参数映射：

- `task` 只能取 `EnterBlackSiteEntry`、`BlackSiteAutoCraftEntry`、`BlackSiteCraftLoopEntry`、`BlackSiteProfitCraftEntry`、`BlackSiteProfitLoopEntry`（与本地模式兼容的自动启动任务）；未知任务返回 `invalid_request`，不执行。
- `env` 只能为 `prod` 或 `dev`；`level` 只能为 `all`、`1`、`2`、`3`；`profit`、`loop`、`no_auto_exit`、`no_auto_launch`、`dry_run` 为布尔值且按需转为 `--profit`/`--loop`/`--no-auto-exit`/`--no-auto-launch`/`--dry-run`。
- `config_version` 必须等于 `CONFIG_SCHEMA_VERSION`（1），否则返回 `unsupported_version`。`task_config` 必须是对象，键集合必须**恰好等于** `TASK_CONFIG_KEYS` 的 10 个键；缺键、未知键都返回 `invalid_request`，避免不同版本的配置被静默忽略。
- `task_config` 的值校验：`tech`/`work`/`medical`/`armor` 各为列表（可为空），每项是 `[物品名, 数量]` 两元素列表，物品名为 1–128 字符的非空字符串，数量为整数且 `>= -1`（`-1` 表示无限制造），每部门最多 200 项；`auto_exit_cloud_on_wait` 为布尔值；`cloud_exit_min_wait`、`cloud_wake_lead_seconds`、`cloud_keepalive_interval` 为 `0..86400` 的整数；`stash_full_retry_interval` 为 `1..86400` 的整数；`notify_webhook_url` 为长度不超过 2048 的字符串且只能为空或 `http://`/`https://` 地址。整个请求体仍受 64 KiB 上限约束。
- 本地构造快照时用共享的 `DEFAULT_TASK_CONFIG` 补齐本地缺失的键，再只取出 `TASK_CONFIG_KEYS`；因此远端总是收到完整、可解析的 10 键对象。`extract_local_task_config` 不会把 `local_*`、`remote_agent_*` 等机器相关键放进 `task_config`。
- 远端解析出 `task_config` 后调用共享的 `merge_effective_user_config(远端基础配置, task_config)`，覆盖上述 10 个键并保留远端基础配置里的其他键（尤其 `local_launcher_path` 等启动/退出参数）；合并结果写入 `state_dir/jobs/<job_id>/user_config.yaml`，该文件是本次 runner 进程的 `DFMAA_USER_CONFIG`。队列扣减、利润方案同步等写入也落在该快照文件，不修改远端基础 `user_config.yaml`，也不回写本地配置。
- `--controller native` 由 Agent 固定传入；`--keepalive` 从 `task_config.cloud_keepalive_interval` 取值。协议不接受控制器类型、可执行文件路径、启动器路径、截图路径、端口、日志路径、额外命令行参数或额外的配置键。远端启动器路径只来自远端自己基础 `user_config.yaml`。
- `agent/craft_service.py` 在导入时把 `USER_CONFIG_PATH` 解析为 `DFMAA_USER_CONFIG` 环境变量指定的文件（未设置时保持仓库根目录的 `user_config.yaml`）；`load_user_config`、`consume_queue_item` 及 `profit_service` 导入的同一常量随之生效。Agent 在启动 runner 的子进程环境里设置该变量，不改变 Agent 自身读取基础配置的路径。
- runner 子进程的环境继承 Agent 环境，并设置 `PYTHONUTF8=1`、`PYTHONUNBUFFERED=1`、`DFMAA_USER_CONFIG=<任务快照路径>`，工作目录为仓库根目录（由 `remote_agent.py` 所在目录解析，不来自请求）。
- 同一 `request_id` 的 `start_job` 不产生第二次执行：一次 Agent 运行期间保留最近 100 条请求的幂等结果（内存中有界 LRU）；Agent 重启后状态文件只能识别最近一次任务的 `request_id`，更早的编号不保证幂等。调用方只在同一次提交的超时重试中复用原编号，不跨重启依赖旧编号。

## 配置项

| 配置键 | 默认值 | 说明 |
|---|---|---|
| `local_game_exe_path` | `""` | 必填，游戏客户端主程序 `.exe` 路径。只用于校验窗口所属进程的实际可执行文件，不直接启动它。未配置时本地绑定/截图预览/退出均报错。 |
| `local_launcher_path` | `""` | 启动器 `.exe` 的绝对路径。留空且游戏未运行时启动失败；游戏已运行且通过可执行文件校验但留空时只接管现有游戏，不自动退游。 |
| `local_launch_timeout_seconds` | `180` | 启动器启动后等待游戏窗口出现的最长时间。 |
| `local_exit_timeout_seconds` | `30` | 发送 Alt+F4 后等待原游戏进程退出的最长时间。 |
| `local_launcher_start_texts` | `["启动游戏", "开始游戏", "进入游戏"]` | 启动器开始按钮文案列表；接受 YAML 列表或单个字符串。 |
| `local_exit_confirm_texts` | `["确认退出"]` | 退出确认按钮文案列表；找不到时安全失败并保持游戏在线。 |
| `auto_exit_cloud_on_wait` | `true` | 复用现有键：本地和云游戏都表示“长等待时自动退出”。 |
| `cloud_exit_min_wait` | `600` | 复用现有键：达到该秒数才考虑自动退出。 |
| `cloud_wake_lead_seconds` | `150` | 复用现有键：本地和云游戏都在预计完成前这么多秒开始唤醒。 |
| `remote_agent_host` | `127.0.0.1` | 远端 Agent 的监听地址；非回环地址必须同时配置 TLS 证书和私钥，否则 Agent 拒绝启动。 |
| `remote_agent_port` | `8765` | 远端 Agent 的监听端口。 |
| `remote_agent_tls_cert` | `""` | 远端 Agent 的 PEM 证书路径；与 `remote_agent_tls_key` 必须同时为空或同时非空。 |
| `remote_agent_tls_key` | `""` | 远端 Agent 的 PEM 私钥路径；不写入日志。 |
| 环境变量 `DFMAA_AGENT_TOKEN` | 无默认值 | 本地控制端、GUI 远端模式和远端 Agent 共享的配对令牌；至少 24 个字符，缺失或过短时 Agent 拒绝启动，CLI/GUI 在发请求前报错。 |
| GUI `run_mode`（`gui_settings.json`） | `local` | `local` 使用现有本地/云游戏 QProcess 流程；`remote` 让现有任务启动按钮改走 `RemoteTaskWorker`，不启动本地 runner。 |
| GUI `remote_agent_url`（`gui_settings.json`） | `""` | 本地 GUI 远端模式连接的 Agent URL（通常为穿透后的地址）；由 `RemoteAgentClient` 校验，必须是 HTTPS 或回环 HTTP。 |
| GUI `remote_agent_ca_file`（`gui_settings.json`） | `""` | 本地 GUI 远端模式可选的自签名/私有 CA 文件路径；不发送给远端、不写入日志。 |

`local_launcher_path` 写入 `user_config.yaml` 模板与设置页，其余项也在模板中给出默认值；设置页新增启动器路径选择器，并在“远端 Agent”分组增加 `run_mode`、`remote_agent_url`、`remote_agent_ca_file`，超时和识别文案留在 YAML 中供排障时调整。远端 Agent 的监听配置只放在远端 `user_config.yaml`，令牌只放环境变量，均不写入配置或仓库；GUI 不提供令牌输入框，只提示启动前设置 `DFMAA_AGENT_TOKEN`。本地 CLI 用 `--url`、`--token-env`、`--ca-file`（可选，用于自签名证书）传入连接信息；`remote_ctl` 的 URL/令牌参数与 GUI 设置互不替代。

远端正向任务下发的 `task_config`（`config_version: 1`）包含以下 10 个可移植键，远端对键集合和值做严格校验：

| 任务配置键 | 默认值 | 说明/校验 |
|---|---|---|
| `tech` / `work` / `medical` / `armor` | 当前模板分别为 `[[3/7可调倍率狙击镜, -1]]`、`[[9x39mm BP, -1]]`、`[[战地医疗箱, -1]]`、`[[精英防弹背心, -1]]`；协议缺省为空列表 | 每项 `[物品名, 数量]`，名称 1–128 字符，数量为 `>= -1` 的整数（`-1` 为无限），每部门最多 200 项。 |
| `auto_exit_cloud_on_wait` | `true` | 布尔值；本地与远端任务的长等待是否自动退游。 |
| `cloud_exit_min_wait` | `600` | `0..86400` 的整数秒。 |
| `cloud_wake_lead_seconds` | `150` | `0..86400` 的整数秒。 |
| `cloud_keepalive_interval` | `180` | `0..86400` 的整数秒；同时用于生成 runner 的 `--keepalive`。 |
| `stash_full_retry_interval` | `1800` | `1..86400` 的整数秒。 |
| `notify_webhook_url` | `""` | 不超过 2048 字符；只能为空或带非空主机的 `http://`/`https://` 地址。 |

任务选择与运行参数（`task`、`env`、`level`、`profit`、`loop`、`no_auto_exit`、`no_auto_launch`、`dry_run`）在 `start_job` 顶层，不放进 `task_config`；`request_id`、`config_version` 与 `task_config` 的格式由协议层统一校验。`config.yaml` 中的物品目录和坐标随代码一起发布，不随指令包发送。

## 文件与职责

| 文件 | 动作 | 职责 |
|---|---|---|
| `agent/local_game.py` | 新建 | `LocalGameConfig`、`TrackedGame`、`TextHit`/`TextLocator` 协议、`Win32Backend`、`LocalGameSession`、`LocalWaitOutcome`、`handle_local_wait`。不导入 Maa，便于用假后端做单测；不包含任何强杀调用的代码。 |
| `agent/win32_process.py` | 新建 | 不依赖窗口句柄的 Win32 进程身份与按身份结束：`get_process_identity`、`terminate_process_if_identity`。仅供 runner 进程管理使用，不用于游戏退出。 |
| `agent/launcher_ocr.py` | 新建 | `MaaTextLocator` 自有 Resource/Tasker 做全窗口 OCR；纯函数 `hits_from_ocr(...)` 将 Maa OCR 结果转成 `TextHit`。 |
| `agent/actions.py` | 修改 | 解析 `lifecycle_mode`，新增本地等待决策、`_sleep_online`，本地安全中止请求；保持云分支不变。 |
| `agent/craft_service.py` | 修改 | `USER_CONFIG_PATH` 支持 `DFMAA_USER_CONFIG` 环境变量覆盖，默认仍指向仓库根目录的 `user_config.yaml`；供远端 runner 使用任务配置快照。 |
| `maa_runner.py` | 修改 | `plan_lifecycle`、本地会话创建、初始启动、请求处理、重绑、本地请求动作分派；抽出 `install_stop_signal_handlers` 并让 runner 响应 `SIGBREAK` 以支持远端优雅停止。 |
| `gui/pages/settings.py` | 修改 | 新增“本地游戏启动器”路径行和文件选择、自动退出说明；新增“远端 Agent”分组（运行方式、URL、CA 文件，令牌只提示环境变量）；加载/保存 `local_launcher_path` 与 GUI 远端设置。 |
| `gui/pages/dashboard.py` | 修改 | 在远端运行方式下显示远端任务状态、失联/终态提示和“远端模式不传屏幕”标识；不把本机预览/截图当作远端画面。 |
| `gui/state.py` | 修改 | 新增 `remote_status_changed`/`remote_connection_changed` 信号；`start_maa_task`/`stop_maa_task` 在 `run_mode=="remote"` 时改用 `RemoteTaskWorker`，把远端日志接入现有日志信号和 `_parse_log_line`，不调用本地 `QProcess` 与 `_on_proc_finished` 的磁盘刷新；新增 `cancel_remote_monitoring()`。 |
| `gui/main_window.py` | 修改 | 托盘退出/窗口关闭时，远端任务改调 `state.cancel_remote_monitoring()`（不发送 `stop_job`），本地/云任务仍调用 `stop_maa_task()`。 |
| `gui/remote_task.py` | 新建 | `RemoteTaskWorker(QThread)`：在工作线程执行 `start_job`、状态轮询、基于 `since_seq` 的日志拉取、`stop_job`、失联重试；`create_remote_client(gui_settings, env=...)` 负责校验 URL/令牌/CA；`format_remote_status` 负责不把失联/未知显示成已停止。只依赖 `RemoteAgentClient` 和 QtCore，不创建窗口。 |
| `tests/test_remote_frontend.py` | 新建 | 假客户端下验证远端 worker 的回执处理、日志游标/去重、终态、停止、失联与恢复、认证错误；验证客户端配置读取不泄漏令牌以及状态文案映射。 |
| `user_config.yaml` | 修改 | 新增本地模式默认键。 |
| `README.md` | 修改 | 本地模式启动/退出说明、远端 Agent 部署/指令包/配置快照/本地 GUI 远端模式与回执显示、已知限制。 |
| `tests/test_local_game.py` | 新建 | 配置解析、窗口接管、启动器 OCR 流程、退出、前台校验、进程身份、确认按钮、超时。 |
| `tests/test_launcher_ocr.py` | 新建 | OCR 结果到 `TextHit` 的过滤与坐标字段（不启动 Maa）。 |
| `tests/test_orchestrator_regressions.py` | 修改 | 本地等待请求、在线等待、无接管不退出、安全中止、普通异常不重连；保留云回归。 |
| `tests/test_local_runner.py` | 新建 | `handle_local_wait` 三种结果与启动失败、`plan_lifecycle` 各种开关组合。 |
| `agent/remote_protocol.py` | 新建 | 协议版本、命令/任务/参数白名单、任务配置快照 schema（`extract_local_task_config`、`validate_task_config`、`merge_effective_user_config`、`build_start_payload`）、`request_id` 校验、runner argv 构造、错误码与 JSON 序列化；不导入 Win32、不启动进程。 |
| `agent/remote_agent.py` | 新建 | `JobManager`（单任务、幂等、任务配置快照落盘与 `DFMAA_USER_CONFIG` 注入、带递增 `seq` 的日志环形缓冲、`since_seq` 增量查询、停止、状态持久化）、Bearer 认证、HTTP 处理器与 `ThreadingHTTPServer`、TLS 与绑定安全校验、启动入口 `main`。 |
| `agent/remote_client.py` | 新建 | `RemoteAgentClient`（标准库 `urllib.request`）：设置超时、Bearer 头、TLS CA、解析响应、把 HTTP/协议错误映射成 `RemoteAgentError`；`RemoteLogCursor` 用 `since_seq` 去重并处理日志截断。 |
| `remote_agent.py` | 新建 | 远端电脑上的启动入口：解析监听参数/读取 `user_config.yaml` 与令牌，启动 `agent.remote_agent` 服务。 |
| `remote_ctl.py` | 新建 | 本地控制 CLI：`ping`、`start`、`status`、`logs`、`stop`；`start` 读取本地 `user_config.yaml` 并复用共享的 `build_start_payload` 生成任务配置快照；只调用 `RemoteAgentClient`，不直接启动 runner。 |
| `tests/test_remote_protocol.py` | 新建 | schema/版本/大小/未知命令、任务与参数白名单、任务配置快照提取/校验/合并、argv 映射、request_id 校验。 |
| `tests/test_remote_config_snapshot.py` | 新建 | 通过独立 Python 子进程验证 `DFMAA_USER_CONFIG` 生效、队列扣减只修改快照文件不修改仓库 `user_config.yaml`。 |
| `tests/test_remote_agent.py` | 新建 | JobManager 状态机、单任务冲突、幂等、日志上限、停止/超时、重启恢复、进程身份；HTTP 认证与往返。 |
| `tests/test_win32_process.py` | 新建 | 进程身份读取；创建时间不同或打不开进程时不得结束进程；不访问真实进程。 |
| `tests/test_remote_client.py` | 新建 | 客户端请求头、URL/TLS、错误映射、`get_logs(since_seq=...)` 与 `RemoteLogCursor` 的去重/截断、无新 request_id 的自动重试边界、CLI 参数到指令包的映射。 |
| `tests/test_remote_runner_signal.py` | 新建 | `install_stop_signal_handlers` 在提供这些信号的平台上注册 `SIGINT`/`SIGTERM`/`SIGBREAK`。 |

## 接口契约

```python
# agent/local_game.py
@dataclass(frozen=True)
class LocalGameConfig:
    launcher_path: Path | None = None
    launch_timeout_sec: float = 180.0
    exit_timeout_sec: float = 30.0
    exit_confirm_delay_sec: float = 3.0
    launcher_start_labels: tuple[str, ...] = ("启动游戏", "开始游戏", "进入游戏")
    exit_confirm_labels: tuple[str, ...] = ("确认退出",)
    poll_interval_sec: float = 0.5

@dataclass(frozen=True)
class TrackedGame:
    hwnd: int
    pid: int
    create_time: int
    exe_path: str

    def matches_process(self, pid: int, create_time: int) -> bool:
        return self.pid == pid and self.create_time == create_time

@dataclass(frozen=True)
class TextHit:
    text: str
    x: int
    y: int
    width: int
    height: int
    image_width: int
    image_height: int
    score: float

class TextLocator(Protocol):
    def locate(self, hwnd: int, labels: Sequence[str]) -> list[TextHit]: ...

class LocalGameError(RuntimeError): ...

class Win32Backend:
    def find_game_windows(self) -> list[TrackedGame]: ...
    def process_alive(self, target: TrackedGame) -> bool: ...   # pid + creation_time
    def start_process(self, path: Path) -> int: ...             # 返回启动器 pid
    def find_launcher_window(self, path: Path, launched_pid: int | None = None) -> int | None: ...
    def ensure_foreground(self, hwnd: int) -> bool: ...         # 恢复最小化并校验前台
    def send_alt_f4(self) -> None: ...
    def click_hit(self, hwnd: int, hit: TextHit) -> bool: ...

class LocalGameSession:
    def __init__(
        self,
        config: LocalGameConfig,
        *,
        text_locator: TextLocator | None = None,
        backend: Win32Backend | None = None,
    ) -> None: ...
    @property
    def current(self) -> TrackedGame | None: ...
    def ensure_running(self) -> TrackedGame: ...
    def exit_game(self) -> bool: ...
    def is_current_alive(self) -> bool: ...

class LocalWaitOutcome(Enum):
    WOKE = "woke"
    KEPT_ONLINE = "kept_online"
    STOPPED = "stopped"

def handle_local_wait(
    request: Mapping[str, Any],
    session: LocalGameSession,
    stop_check: Callable[[], bool],
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
    log_fn: Callable[[str], None] = print,
) -> LocalWaitOutcome: ...
```

```python
# agent/launcher_ocr.py
def hits_from_ocr(
    results: Sequence[Any],
    labels: Sequence[str],
    image_size: tuple[int, int],
) -> list[TextHit]:
    """只保留规范化文本与某个标签完全相等的 OCR 结果。"""

class MaaTextLocator:
    def __init__(self, bundle_root: Path) -> None: ...  # 首次 locate 时懒加载自有 Resource/Tasker
    def locate(self, hwnd: int, labels: Sequence[str]) -> list[TextHit]: ...
```

```python
# maa_runner.py 模块级，便于测试
@dataclass(frozen=True)
class LifecyclePlan:
    mode: str                       # "local" | "cloud"
    local_auto_launch: bool         # 是否调用 LocalGameSession.ensure_running
    runner_handles_lifecycle: bool  # 是否读取并执行 last_sleep_request
    allow_wait_exit: bool           # 传给调度动作，允许长等待退游

def plan_lifecycle(
    ctrl_mode: str,
    *,
    auto_launch_task: bool,
    is_craft_task: bool,
    is_loop: bool,
    dry_run: bool,
    test_image: bool,
    no_auto_exit: bool,
    no_auto_launch: bool,
    launcher_path: str,
) -> LifecyclePlan: ...
```

`plan_lifecycle` 规则：

- `mode = "local"` 当且仅当 `ctrl_mode == "native"`，否则 `"cloud"`。
- `local_auto_launch = mode == "local" and auto_launch_task and not dry_run and not test_image and not no_auto_launch`。
- `runner_handles_lifecycle`：
  - 云：`is_craft_task and is_loop and not dry_run and not test_image`（与原 `runner_managed_cloud_loop` 一致）。
  - 本地：在云条件上再加 `local_auto_launch and bool(launcher_path.strip())`（没有启动器就无法自动唤醒，因此不允许退游）。
- `allow_wait_exit = runner_handles_lifecycle and not no_auto_exit`。
- 本地没有配置启动器路径但游戏已经在运行时：`local_auto_launch` 仍为真，调用 `ensure_running()` 后接管现有游戏；`allow_wait_exit` 为假，任务在线跑完，不退出也不丢失游戏状态。游戏未运行则在启动阶段明确报错。

请求载荷：

| action | 来源 | 字段 | 外层循环行为 |
|---|---|---|---|
| `exit_game_and_sleep` | 本地调度 | `wait_sec`, `sleep_sec`, `wake_lead`, `cycle_idx` | 尝试退游；成功则睡 `sleep_sec` 后启动并重绑，失败则睡 `wait_sec` 后重绑继续 |
| `exit_game_and_stop` | 本地安全验证 | `reason`, `cycle_idx` | 尽力退游后返回 1 |
| `close_shell_and_sleep` | 云调度 | 不变 | 原云逻辑不变 |
| `close_shell_and_stop` | 云安全验证 | 不变 | 原云逻辑不变 |
| `rebind_shell_and_retry` | 云普通异常 | 不变 | 原云逻辑不变 |

### 远端 Agent 接口（阶段 B）

```python
# agent/remote_protocol.py
PROTOCOL_VERSION = 1
CONFIG_SCHEMA_VERSION = 1
MAX_BODY_BYTES = 64 * 1024
ALLOWED_TASKS = frozenset({
    "EnterBlackSiteEntry",
    "BlackSiteAutoCraftEntry",
    "BlackSiteCraftLoopEntry",
    "BlackSiteProfitCraftEntry",
    "BlackSiteProfitLoopEntry",
})
ALLOWED_ENVS = frozenset({"prod", "dev"})
ALLOWED_LEVELS = frozenset({"all", "1", "2", "3"})
ALLOWED_COMMANDS = frozenset({"ping", "start_job", "get_status", "get_logs", "stop_job"})
TASK_CONFIG_KEYS = frozenset({
    "tech", "work", "medical", "armor",
    "auto_exit_cloud_on_wait", "cloud_exit_min_wait", "cloud_wake_lead_seconds",
    "cloud_keepalive_interval", "stash_full_retry_interval", "notify_webhook_url",
})
DEFAULT_TASK_CONFIG = {
    "tech": [], "work": [], "medical": [], "armor": [],
    "auto_exit_cloud_on_wait": True,
    "cloud_exit_min_wait": 600,
    "cloud_wake_lead_seconds": 150,
    "cloud_keepalive_interval": 180,
    "stash_full_retry_interval": 1800,
    "notify_webhook_url": "",
}

class RemoteProtocolError(ValueError):
    code: str      # invalid_request / unknown_command / unsupported_version / request_too_large / job_conflict / not_found / agent_config_error
    message: str
    def __init__(self, code: str, message: str = "") -> None: ...

def parse_request(raw_body: bytes) -> dict[str, Any]: ...
def extract_local_task_config(user_config: Mapping[str, Any]) -> dict[str, Any]: ...
def validate_task_config(task_config: Mapping[str, Any]) -> dict[str, Any]: ...
def merge_effective_user_config(base: Mapping[str, Any], task_config: Mapping[str, Any]) -> dict[str, Any]: ...
def validate_start_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """返回规范化 payload：补齐布尔默认值，task_config 为完整校验后的 10 键对象。"""
def build_start_payload(
    user_config: Mapping[str, Any],
    *,
    task: str,
    env: str = "prod",
    level: str = "all",
    profit: bool = False,
    loop: bool = False,
    no_auto_exit: bool = False,
    no_auto_launch: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """CLI 与 GUI 共用：从本地 user_config 提取并校验 task_config，返回完整 start_job payload。"""
def build_runner_argv(python_exe: str, runner_path: str, payload: Mapping[str, Any]) -> list[str]: ...
```

```python
# agent/remote_agent.py
class JobManager:
    def __init__(
        self,
        project_root: Path,
        *,
        state_dir: Path,
        user_config_path: Path | None = None,
        popen_factory: Callable[..., subprocess.Popen[str]] = subprocess.Popen,
        stop_grace_sec: float = 15.0,
        log_limit: int = 500,
        clock: Callable[[], float] = time.time,
        process_identity: Callable[[int], tuple[int, str] | None] | None = None,
        terminate_process: Callable[[int, int], bool] | None = None,
    ) -> None: ...
    def start(self, request_id: str, payload: Mapping[str, Any]) -> dict[str, Any]: ...
    def status(self) -> dict[str, Any]: ...
    def logs(self, tail: int = 200, *, since_seq: int | None = None) -> dict[str, Any]: ...
    def stop(self) -> dict[str, Any]: ...
    def recover(self) -> None: ...

class RemoteAgentServer:
    def __init__(self, config: RemoteAgentConfig, job_manager: JobManager, *, token: str) -> None: ...
    def serve_forever(self) -> None: ...
    def shutdown(self) -> None: ...

def validate_agent_bind(host: str, cert_path: str, key_path: str) -> None: ...
```

- `JobManager` 对状态和幂等缓存加同一把锁；`start()` 在锁内检查 `busy`、写任务记录并启动子进程，启动失败也要落成 `failed` 而不是留下 `running`。`stop()` 不在持锁状态下等待整个优雅停止窗口；可用后台线程执行计时和 `terminate()`，HTTP 请求本身尽快返回，后续 `status` 轮询结果。
- `JobManager` 的 `user_config_path` 默认是 `project_root / "user_config.yaml"`。每次真正启动新任务前重新读取该文件作为**远端基础配置**，调用 `merge_effective_user_config` 用请求里的 `task_config` 覆盖 10 个可移植键，然后原子写入 `state_dir/jobs/<job_id>/user_config.yaml`；`Popen` 环境里设置 `DFMAA_USER_CONFIG=<该快照的绝对路径>`，并传入 `--keepalive <cloud_keepalive_interval>`。基础配置不存在、YAML 不是对象或快照写入失败时抛 `RemoteProtocolError("agent_config_error")`，不启动 runner，错误信息不包含文件内容；HTTP 层映射为 500。远端基础配置里的机器相关键（`local_*`、`remote_agent_*`）只保留在快照供 runner 使用，不会出现在响应里。
- `process_identity(pid)` 返回 `(creation_time, exe_path)` 或 `None`，由 `agent.win32_process.get_process_identity` 提供（`OpenProcess + GetProcessTimes + QueryFullProcessImageName`，不依赖 `TrackedGame.hwnd`，`Win32Backend.process_alive` 也改为复用它）；`recover()` 只有在 `(pid, creation_time)` 都匹配当前状态文件时才认为旧 runner 仍存活，不能只看 PID。`terminate_process(pid, expected_create_time)` 先校验身份，再结束该 runner（`agent.win32_process.terminate_process_if_identity`），只用于 Agent 重启后没有原 `Popen` 句柄的恢复任务；正常启动的子进程仍先走优雅信号。
- `RemoteAgentConfig` 从 `user_config.yaml` 读取 `remote_agent_host/port/tls_cert/tls_key`；令牌由 `remote_agent.py` 从 `DFMAA_AGENT_TOKEN` 读取并以参数注入 `RemoteAgentServer`，不写进配置文件或 `RemoteAgentConfig.__repr__`。`validate_agent_bind` 拒绝非回环地址缺少证书/私钥、证书和私钥只配一个、以及过短令牌；证书存在时用 `ssl.SSLContext` 创建 TLS 监听。
- HTTP 处理器只解析 `POST /v1/commands`；除请求体大小、JSON 结构、Bearer Token 和协议校验外不读取任何请求字段作为路径/命令。认证用 `hmac.compare_digest`，401 响应不包含“令牌错误位置”等信息。
- 服务退出或任务结束时正确 `join` 日志读取线程，关闭管道；子进程的 stdout/stderr 不能被父进程阻塞写满。停止超时只 `terminate()` 自己启动的 `Popen` 对象，不得按 PID 查找其他进程。

```python
# agent/remote_client.py
class RemoteAgentError(RuntimeError):
    code: str
    message: str
    status: int | None
    def __init__(self, code: str, message: str, status: int | None = None) -> None: ...

class RemoteAgentClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        ca_file: str | None = None,
        timeout: float = 10.0,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None: ...
    def ping(self) -> dict[str, Any]: ...
    def start_job(self, payload: Mapping[str, Any], *, request_id: str | None = None) -> dict[str, Any]: ...
    def get_status(self) -> dict[str, Any]: ...
    def get_logs(self, tail: int = 200, *, since_seq: int | None = None) -> dict[str, Any]: ...
    def stop_job(self) -> dict[str, Any]: ...

class RemoteLogCursor:
    job_id: str | None
    next_seq: int | None
    truncated: bool
    logs_available: bool
    def __init__(self, job_id: str | None = None) -> None: ...
    def consume(self, page: Mapping[str, Any]) -> list[str]: ...
```

- `RemoteAgentClient` 只允许 `https://`，以及主机为 `localhost`/`127.0.0.1`/`::1` 的 `http://`（用于 SSH/隧道入口）；`ca_file` 走 `ssl.create_default_context(cafile=...)` 并校验证书与主机名，禁止 `ssl.CERT_NONE`。每个方法生成新的 `request_id`，但 `start_job(..., request_id=...)` 允许调用方复用重试编号；客户端自身不自动重试。
- `RemoteLogCursor` 只接受 `{lines:[{seq,text}], next_seq, truncated, logs_available, job_id}` 形式的分页：`next_seq` 的初值为 `None`（首次取日志时不传 `since_seq`），成功后为下一次请求的 `since_seq`；首次 `consume` 以当前 `job_id` 建游标，遇到不同 `job_id` 自动重置；只返回尚未消费的文本行，忽略重复 `seq`（按已消费的最大 `seq` 去重，不只比较服务器返回的 `next_seq`），无新行时返回 `[]` 并保留已有 `next_seq`；`truncated=true` 时给出可判定状态供前端提示“日志不完整”，游标仍按返回的 `next_seq` 前进以避免同一个截断页被无限重拉；`logs_available=false` 时给出不可用状态并将游标保持在原值，不消费空页。它不做任何网络请求，便于在 Task 8 独立测试。
- `JobManager.logs()` 在锁内把每个日志行与自增 `seq` 配对保存（`deque(maxlen=log_limit)`），返回对象列表而不是裸字符串；不带 `since_seq` 返回最后 `tail` 行；带 `since_seq` 返回 `seq > since_seq` 的前 `tail` 行，游标早于最早缓冲行时 `truncated=true`，无新行时 `next_seq == since_seq`。日志丢失/恢复任务的 `logs_available=false` 时返回空 `lines`，不伪造空日志记录。
- `remote_ctl.py` 的 `--token-env` 默认 `DFMAA_AGENT_TOKEN`，从环境变量取令牌；`--url` 必填；`start` 额外接受 `--request-id`，并在提交前把最终 `request_id` 打到 stderr，网络失败时用户可用同一编号重试。CLI 的 `start` 成功只打印 `job_id`/`state`，`status`/`logs` 打印结构化结果（`logs` 打印每行的 `text`），`stop` 打印目标状态；不打印令牌、原始 HTTP 响应体或远端配置。CLI 的 `logs` 不需要增量游标，直接用不带 `since_seq` 的尾部查询。
- `maa_runner.py` 的 `install_stop_signal_handlers(on_stop)` 模块级函数替换原内联注册：遍历 `("SIGINT", "SIGTERM", "SIGBREAK")`，在平台提供某信号且当前在主线程时注册；`main()` 传入由 `make_runner_stop_callback` 生成的回调（置位 `stop_requested`，若 Tasker 已存在则调用其 `post_stop()` 请求停止当前任务）。Agent 用 `CREATE_NEW_PROCESS_GROUP` 启动 runner，再通过 `CTRL_BREAK_EVENT` 触发 `SIGBREAK`。

## 审查重点（实现后逐条核对）

- **开关隔离：** `--no-auto-launch`、`--dry-run`、`--test-image`、不接管外层循环、未配置启动器路径时，本地调度不得发出退游请求；对应测试在 `tests/test_local_runner.py` 和 `tests/test_orchestrator_regressions.py`。
- **前台安全：** 目标窗口无法成为前台时不得发送 Alt+F4；对应测试 `test_exit_aborts_without_keys_when_foreground_cannot_be_acquired`。
- **进程身份：** 同一 PID 但创建时间不同的新进程不得被当作原游戏存活；对应 `TrackedGame.matches_process` 测试与 `Win32Backend` 的创建时间读取。
- **退出失败安全降级：** 超时、确认按钮缺失/不唯一时不得强杀、不得触发唤醒重启；必须转在线等待 `wait_sec`；对应退出测试与 `handle_local_wait` 失败分支测试。
- **停止与唤醒失败：** 退游后休眠期间收到停止信号不得重新启动；唤醒启动失败必须返回 1 并打印原因；对应 `handle_local_wait` 测试与外层循环处理。
- **云回归：** 现有 `test_runner_managed_sleep_and_security_stop_handoffs` 不改断言仍通过；新增本地请求不能落入云分支。
- **远端入口收敛：** `start_job` 只接受白名单任务、`prod/dev`、`all/1/2/3`、布尔开关、`config_version` 和键集合恰为 `TASK_CONFIG_KEYS` 的 `task_config`；不接受任意任务名、可执行路径、启动器路径、控制器类型、脚本或额外 runner 参数。未知字段/未知命令必须拒绝，对应 `tests/test_remote_protocol.py`。
- **鉴权与传输：** 缺失或错误 Bearer Token 一律 401，且响应/日志不泄漏令牌；请求超过 64 KiB 返回 413；非回环监听没有同时配置证书和私钥时拒绝启动；客户端拒绝非回环明文 HTTP，也不关闭证书校验。对应协议、服务与客户端测试。
- **单任务与幂等：** 运行中收到不同的 `start_job` 返回 409 且不启动第二个 runner；相同 `request_id` 重发返回原 `job_id`，即使任务已结束也不重跑；客户端超时不得自动生成新 `request_id` 重试。
- **停止边界：** 正常运行时 `stop_job` 只向本次 runner 子进程组发 `CTRL_BREAK_EVENT`，超时只 `terminate()` 自己持有的 `Popen`；Agent 重启后恢复出来的任务，只有在 `(pid, create_time)` 校验通过后才允许通过该 runner 的进程句柄强制结束它。任何路径都不按 PID/进程名结束游戏、启动器或反作弊，也不把“停止 runner”写成“停止游戏”。
- **状态恢复：** `recover()` 只有在 PID 与创建时间都匹配时才恢复 `running` 并阻止新任务；旧 runner 已死则标记中断并允许新任务；日志丢失时 `logs_available` 为 `false`，不能把空日志伪装成完整日志。
- **不泄漏/不阻塞：** 日志环形缓冲有上限，子进程管道被持续读取；`stop_job` 的 HTTP 响应不等待整个 15 秒优雅停止窗口（由后台线程计时）；异常路径必须清理日志线程和管道。
- **任务配置下发：** `start` 传来的 10 个任务键必须在远端被严格校验并写入独立快照；远端 `local_*`/`remote_agent_*` 不被覆盖，基础 `user_config.yaml` 不被修改，队列变化不回写本地；`DFMAA_USER_CONFIG` 只影响 runner 的 `user_config` 读取，不改变 `config.yaml`；缺失/非法配置不得启动 runner。对应 `tests/test_remote_protocol.py`、`tests/test_remote_agent.py`、`tests/test_remote_config_snapshot.py` 与 `tests/test_remote_client.py`。
- **回执与日志序号：** 每条响应保留请求的 `request_id`，Agent 不主动推送；`get_logs` 的 `lines` 为带严格递增 `seq` 的对象，`since_seq` 只返回新增行、无新行不丢失游标、游标过期标 `truncated`、日志不可用时不推进游标；CLI 打印文本行而非对象。对应 `tests/test_remote_agent.py`、`tests/test_remote_client.py`。
- **GUI 远端回执显示：** 远端模式只能通过 `RemoteTaskWorker` 更新状态/日志并进行网络调用，不启动本地 `QProcess`、不调用 `_on_proc_finished` 刷新本地文件、不展示本机截图为远端状态；只有远端确认 `stopped` 才显示“已停止”，失联/4xx/协议错误不得显示“已停止”或“已完成”；`job_finished` 终态前先补齐最终日志；关闭 GUI 或停止监视不发送 `stop_job`；本地/云模式行为不变。对应 `tests/test_remote_frontend.py` 和人工验收。

## 任务

### Task 1: 本地游戏对象与安全退出

**Files:**
- Create: `agent/local_game.py`
- Create: `tests/test_local_game.py`

**Interfaces:**
- Produces: `LocalGameConfig`、`TrackedGame.matches_process`、`TextHit`、`TextLocator`、`LocalGameError`、`Win32Backend`、`LocalGameSession.current` / `is_current_alive()` / `exit_game()`。
- `LocalGameSession.exit_game()` 的行为固定为：无当前目标时尝试 `find_game_windows()`，恰好一个则接管；进程已退出返回 `True`；否则前台校验 → SendInput Alt+F4 → 轮询原始进程 → 可选唯一确认按钮 → 成功清空 `current` 并返回 `True`；任何失败返回 `False`，绝不强制结束进程。

- [ ] 写失败测试 `tests/test_local_game.py`。使用 `backend = Mock(spec=Win32Backend)`、假 `text_locator`，并把 `agent.local_game.time.sleep` 替换为空函数，至少覆盖：
  - `test_tracked_game_rejects_reused_pid`：`TrackedGame(hwnd=1, pid=42, create_time=100, exe_path="x").matches_process(42, 101)` 为 `False`，同 `(42, 100)` 为 `True`。
  - `test_exit_is_noop_when_game_already_gone`：`current` 的目标 `process_alive` 返回 `False`，`exit_game()` 返回 `True`，`send_alt_f4` 未被调用。
  - `test_exit_aborts_without_keys_when_foreground_cannot_be_acquired`：`ensure_foreground.return_value=False`，`exit_game()` 返回 `False`，`send_alt_f4.assert_not_called()`。
  - `test_exit_sends_alt_f4_once_and_waits_for_original_process`：`ensure_foreground=True`，`process_alive.side_effect=[True, False]`，成功后 `send_alt_f4.assert_called_once_with()` 且 `session.current is None`。
  - `test_exit_timeout_returns_false_without_force_kill`：`process_alive` 始终 `True`、无确认文案命中，`exit_timeout_sec` 调小，返回 `False`；`exit_game()` 源码不得存在 `TerminateProcess`/`taskkill` 路径。
  - `test_exit_confirmation_clicks_unique_hit` 与 `test_exit_confirmation_ambiguous_hit_does_not_click`：`exit_confirm_delay_sec=0`、`process_alive.side_effect=[True, False]`；唯一命中时调用 `click_hit` 一次并成功，多个命中或 0 个命中时不点击且返回 `False`。
- [ ] 运行 `python -X utf8 -m unittest discover -s tests -p "test_local_game.py" -v`，确认因模块/方法缺失而失败。
- [ ] 实现 `agent/local_game.py` 的以上部分。ctypes 调用封装在 `Win32Backend` 内，导入模块时不要访问 `ctypes.windll`；`process_alive` 必须通过 `OpenProcess` + `GetProcessTimes` 比较创建时间。Alt+F4 用 SendInput 四个事件实现。`exit_game` 在 `exit_timeout_sec` 到期后最后检查一次 `process_alive`，仍存活则返回 `False`。
- [ ] 再次运行该测试文件全部通过；运行 `python -m py_compile agent/local_game.py`。
- [ ] 提交：`git add agent/local_game.py tests/test_local_game.py && git commit -m "feat: add safe local game process exit"`。

### Task 2: 启动器启动与 OCR 定位

**Files:**
- Create: `agent/launcher_ocr.py`
- Create: `tests/test_launcher_ocr.py`
- Modify: `agent/local_game.py`
- Modify: `tests/test_local_game.py`

**Interfaces:**
- Produces: `hits_from_ocr`、`MaaTextLocator(bundle_root)`、`LocalGameConfig.from_user_config(cfg)`、`LocalGameSession.ensure_running()`。
- 新增 `tests/test_launcher_ocr.py` 不加载真实 Maa 资源：构造带 `text`、`box` 字段的结果对象和 `image_size=(1280, 720)`，断言只保留规范化后精确等于标签的结果，`x/y/width/height` 来自 OCR 框，`image_width/image_height` 来自截图尺寸。
- 扩展 `tests/test_local_game.py`：
  - `test_config_parses_local_keys_and_string_labels`：`LocalGameConfig.from_user_config({"local_launcher_path": "C:/DF/launcher.exe", "local_launch_timeout_seconds": "90", "local_exit_timeout_seconds": 15, "local_launcher_start_texts": "启动", "local_exit_confirm_texts": ["确认退出"]})` 得到对应字段；缺省键使用默认值。
  - `test_ensure_running_adopts_existing_game_without_launcher`：`find_game_windows` 返回唯一游戏时直接返回，`start_process` 未调用。
  - `test_ensure_running_requires_launcher_path_when_game_missing`：无窗口、路径为空时抛出含“启动器”的 `LocalGameError`，不调用 `start_process`。
  - `test_ensure_running_starts_launcher_and_clicks_unique_start_label_once`：`find_game_windows.side_effect=[[], [game]]`，`find_launcher_window.side_effect=[None, launcher_hwnd]`，`start_process.return_value=111`；断言 `start_process` 一次；`locator.locate` 返回唯一命中后 `click_hit` 只调用一次；之后返回 `game` 并设置 `current`。
  - `test_ensure_running_reuses_existing_launcher_window`：`find_game_windows.side_effect=[[], [game]]`，`find_launcher_window.return_value=launcher_hwnd`；不调用 `start_process`，但仍对复用的启动器窗口 OCR 并点击唯一开始按钮。
  - `test_ensure_running_ambiguous_start_label_raises_without_click`：`locator.locate` 返回两个命中，抛 `LocalGameError` 且 `click_hit` 未调用。
  - `test_ensure_running_launch_timeout_leaves_launcher_running`：`find_game_windows` 始终为空，`launch_timeout_sec` 调小，抛含“超时”的 `LocalGameError`；`Win32Backend` 接口不存在结束进程的方法，也没有任何强杀调用。
- [ ] 先写上述测试并运行 `python -X utf8 -m unittest discover -s tests -p "test_local_game.py" -v` 与 `-p "test_launcher_ocr.py" -v`，确认失败。
- [ ] 实现 `agent/launcher_ocr.py`：`MaaTextLocator` 首次使用时用与主程序相同的 `resource` bundle 创建**自有** `Resource`/`Tasker`，以 `DXGI_DesktopDup_Window` 截取窗口全图，用 `recognition: "OCR"`、`roi: [0, 0, 0, 0]` 的临时流水线运行一次，拿到 `all_results` 后交给 `hits_from_ocr`；失败返回空列表并打印原因。该定位器只在外层循环初始启动和请求处理阶段调用，绝不在主 Tasker 正在 `post_task` 时调用。
- [ ] 实现 `LocalGameConfig.from_user_config` 与 `ensure_running()`：
  - 已有唯一游戏窗口时采用；有多个游戏窗口时报错，不猜测。
  - 无游戏时检查 `launcher_path` 存在且为文件，先调用 `find_launcher_window(path)` 复用已有启动器窗口；没有才调用 `start_process`，并轮询启动器窗口（匹配同路径进程或本次启动的 PID）。
  - 找到启动器窗口后先 `ensure_foreground`，再 OCR 开始按钮；0 个命中继续轮询到总超时，多个命中立即抛 `LocalGameError`；唯一命中先 `click_hit` 一次，然后只等待游戏窗口出现，不再重复点击。
  - 游戏窗口沿用现有 `UnrealWindow` 类名与 `三角洲行动` 标题匹配，并通过 `TrackedGame` 记录完整身份。
  - `click_hit` 将 720p OCR 框中心映射到 `GetClientRect` + `ClientToScreen`，并在点击前重新校验目标窗口在前台。
- [ ] 运行上述两个测试文件全部通过；运行 `python -m py_compile agent/local_game.py agent/launcher_ocr.py`。
- [ ] 提交：`git add agent/local_game.py agent/launcher_ocr.py tests/test_local_game.py tests/test_launcher_ocr.py && git commit -m "feat: launch local game through configured launcher"`。

### Task 3: 调度动作的本地等待与安全中止

**Files:**
- Modify: `agent/actions.py`
- Modify: `tests/test_orchestrator_regressions.py`

**Interfaces:**
- 调度动作从 `custom_action_param` 读取 `lifecycle_mode`（缺省 `"cloud"`，仅 `"local"` 特殊处理）与 `runner_handles_shell_sleep`（缺省 `False`）。现有 `auto_exit_cloud_on_wait`、`cloud_exit_min_wait`、`cloud_wake_lead_seconds` 继续生效。
- 新增 `BlackSiteCraftOrchestrator._sleep_online(self, context: Context, total_sec: int) -> None`：按秒循环 `time.sleep(1)` 并检查 `context.tasker.stopping`，不调用 `_hover` 或云保活逻辑。
- 本地请求只使用 `exit_game_and_sleep`、`exit_game_and_stop`；云分支原有代码尽量原样保留。

- [ ] 在 `tests/test_orchestrator_regressions.py` 新增以下测试：
  - `test_local_wait_requests_runner_exit_and_wake`：`_run_one_cycle` 返回 `([3600], set(), set())`；参数 `{"loop": true, "dry_run": false, "runner_handles_shell_sleep": true, "auto_exit_cloud_on_wait": true, "lifecycle_mode": "local", "cycle_idx": 1}`；`run()` 成功后断言 `last_sleep_request["action"] == "exit_game_and_sleep"`、`wait_sec == 3630`、`sleep_sec == 3480`、`wake_lead == 150`、`cycle_idx == 1`。
  - `test_local_below_threshold_sleeps_online_and_continues`：`_run_one_cycle` 返回 `([300], set(), set())`；把 `_sleep_online` 设为 `Mock(side_effect=lambda *_: setattr(self.context.tasker, "stopping", True))`；断言 `run()` 成功、`last_sleep_request is None`、`_sleep_online` 以 `(self.context, 330)` 调用一次且 `_hover` 未被调用。
  - `test_local_without_runner_lifecycle_never_exits`：同样的长等待（3600），但 `runner_handles_shell_sleep: false`；断言 `last_sleep_request is None` 且 `_sleep_online` 以 `wait_sec=3630` 调用一次（测试中在其副作用里置停止，避免继续循环）。
  - `test_local_security_verify_requests_exit_and_stop`：`_run_one_cycle` 抛 `SecurityVerifyRequiredError("G.T.I. SECURITY")`，参数为 local + `runner_handles_shell_sleep: true` + `auto_exit_cloud_on_wait: true` + `loop: true`；断言 `run().success is False` 且请求动作为 `exit_game_and_stop`。
  - `test_local_cycle_exception_fails_without_rebind`：`_run_one_cycle` 抛 `RuntimeError`，参数为 local + 接管循环；断言 `run().success is False` 且 `last_sleep_request is None`（不能出现 `rebind_shell_and_retry`）。
- [ ] 运行 `python -X utf8 -m unittest discover -s tests -p "test_orchestrator_regressions.py" -v`，确认新增测试失败、现有测试仍通过。
- [ ] 修改 `agent/actions.py` 的等待段：
  - 本地：长等待且 `auto_exit_on_wait and runner_handles` 时设置 `exit_game_and_sleep` 请求（`sleep_sec = max(30, wait_sec - wake_lead)`）并返回成功；否则调用 `_sleep_online` 后 `continue`。
  - 云：保持现有 `_exit_cloud_game_for_wait` / `_sleep_while_exited` / `_sleep_with_keepalive` 分支和请求载荷不变。
  - 安全验证异常：本地且 `loop and auto_exit_on_wait and runner_handles` 时设置 `exit_game_and_stop`，理由沿用现有 capture 文案；否则不设置请求。云分支保持原逻辑。
  - 普通异常：仅云模式允许设置 `rebind_shell_and_retry`；本地模式直接失败返回。
- [ ] 重跑 Orchestrator 回归测试全部通过；确认没有在 `agent/actions.py` 导入 `agent.local_game` 或调用 Win32。
- [ ] 提交：`git add agent/actions.py tests/test_orchestrator_regressions.py && git commit -m "feat: hand local sleep lifecycle to runner"`。

### Task 4: 外层循环接管退游/唤醒

**Files:**
- Modify: `agent/local_game.py`
- Modify: `maa_runner.py`
- Create: `tests/test_local_runner.py`

**Interfaces:**
- `agent/local_game.py` 新增 `LocalWaitOutcome` 与 `handle_local_wait(...)`（签名见上）。它按 `request["wait_sec"]`、`request["sleep_sec"]` 执行：先检查停止；`exit_game()` 为真则按秒休眠 `sleep_sec`（每步查停止），再查停止，之后 `ensure_running()` 返回 `WOKE`；`exit_game()` 为假（包括内部抛出普通异常被记录的情况）则按秒休眠 `wait_sec` 并返回 `KEPT_ONLINE`；休眠中停止返回 `STOPPED`。`ensure_running()` 抛出的 `LocalGameError` 不吞掉，让外层循环返回 1。
- `maa_runner.py` 模块级新增 `LifecyclePlan` 与 `plan_lifecycle(...)`；`create_controller(args, *, native_hwnd: int | None = None)` 接受显式对局窗口，本地生命周期启动后用该 hwnd 创建原生控制器。
- 外层循环使用 `plan.mode` 写入 `lifecycle_mode`，用 `plan.runner_handles_lifecycle` 写入 `runner_handles_shell_sleep`；`auto_exit_cloud_on_wait` 仅在 `plan.allow_wait_exit` 为真时保持启用，否则显式写入 `False`。
- 外层循环读取 `req` 的条件从 `runner_managed_cloud_loop` 改为 `plan.runner_handles_lifecycle`；云请求分支不改行为；新增 `exit_game_and_sleep` 与 `exit_game_and_stop` 分支，调用 `handle_local_wait` / `local_game.exit_game`，本地启动或唤醒失败打印原因后返回 1。

- [ ] 新建 `tests/test_local_runner.py`，至少包含：
  - `test_handle_local_wait_wakes_after_sleeping_sleep_sec`：session 的 `exit_game=True`、`ensure_running` 返回新游戏；注入 `sleep_fn=Mock()`，`stop_check=lambda: False`；断言返回 `WOKE`、`sum(call.args[0] for call in sleep_fn.call_args_list) == 480`、`ensure_running` 调用一次。
  - `test_handle_local_wait_keeps_online_on_exit_failure`：`exit_game=False`；断言 `KEPT_ONLINE`、总休眠 `630`、`ensure_running` 未调用。
  - `test_handle_local_wait_stops_without_launch_after_exit`：`exit_game=True`，`sleep_fn` 将停止标志置真（或 `stop_check` 序列在后段返回真）；断言 `STOPPED` 且 `ensure_running` 未调用。
  - `test_handle_local_wait_propagates_wake_launch_error`：`ensure_running` 抛 `LocalGameError("启动失败")`；断言异常原样抛出。
  - `test_plan_lifecycle_native_loop_enables_local_owns`：native、craft loop、启动器路径非空、无禁用参数 → `mode=="local"`、`local_auto_launch`/`runner_handles_lifecycle`/`allow_wait_exit` 均为真。
  - `test_plan_lifecycle_honors_disable_switches`：分别验证 `no_auto_launch=True` → 全部本地接管为假；`launcher_path=""` → `local_auto_launch=True` 但接管/退游为假；`dry_run=True` 或 `test_image=True` → 不启动不接管；`no_auto_exit=True` → 启动与接管为真但 `allow_wait_exit=False`；`ctrl_mode="cloud"` → `mode=="cloud"` 且 `local_auto_launch=False`。
- [ ] 运行 `python -X utf8 -m unittest discover -s tests -p "test_local_runner.py" -v`，确认失败。
- [ ] 实现 `handle_local_wait`（使用 1 秒步长注入 `sleep_fn` 和 `stop_check`，不要直接睡整段）与 `plan_lifecycle`。`handle_local_wait` 捕获 `exit_game()` 的普通异常并记录为退出失败，但不捕获 `ensure_running()` 的错误。
- [ ] 修改 `maa_runner.py`：
  - 在读取配置后计算 `plan = plan_lifecycle(...)`；`auto_launch_task = args.task in AUTO_LAUNCH_TASKS`（同时保留现有具体任务分派）。
  - 在 Resource 加载完成、初始 `_connect_and_bind` 之前，如 `plan.local_auto_launch` 则创建 `MaaTextLocator(PROJECT_ROOT / "resource")`、`LocalGameConfig.from_user_config(get_user_config(resource))` 和 `LocalGameSession`，调用 `ensure_running()`；`LocalGameError` 打印后返回 1。初始原生控制器使用 `local_game.current.hwnd`。
  - `_build_override` 使用 `plan` 的字段，不再用 `ctrl_mode == "native"` 直接关闭所有自动退游；`cap_param` 增加 `lifecycle_mode`。
  - 外层循环 `req` 读取条件使用 `plan.runner_handles_lifecycle`。`exit_game_and_sleep` 分支：`outcome = handle_local_wait(...)`；`STOPPED` 返回 0；否则调用 `_connect_and_bind` 重绑后 `continue`；`LocalGameError` 打印并返回 1。`exit_game_and_stop` 分支：调用 `local_game.exit_game()`（忽略其返回值），打印中止提示并返回 1。云分支保持原有代码。
  - 注意：`_connect_and_bind` 要读取最新的 `local_game.current.hwnd`，不能闭包捕获首次的 hwnd。
- [ ] 运行 `tests/test_local_runner.py`、`tests/test_orchestrator_regressions.py` 及全量 `python -X utf8 -m unittest discover -s tests -v`。
- [ ] 提交：`git add agent/local_game.py maa_runner.py tests/test_local_runner.py && git commit -m "feat: run local launch and wake lifecycle in runner"`。

### Task 5: 配置、设置页与文档

**Files:**
- Modify: `user_config.yaml`
- Modify: `gui/pages/settings.py`
- Modify: `README.md`

**Interfaces:**
- `user_config.yaml` 增加 `local_launcher_path: ""`、`local_launch_timeout_seconds: 180`、`local_exit_timeout_seconds: 30`、`local_launcher_start_texts` 与 `local_exit_confirm_texts` 默认列表；保留现有云等待键不动。
- 设置页新增 `edit_local_launcher`（`QLineEdit`，只读或可编辑均可）和浏览按钮，通过 `QFileDialog.getOpenFileName(self, "选择本地游戏启动器", ..., "可执行文件 (*.exe);;所有文件 (*)")` 选择文件；`_load_values` 读取 `ucfg.get("local_launcher_path", "")`，`_flush_user_config` 保存 `local_launcher_path`；文本变化走现有 `_schedule_user_cfg_save`，编辑结束走 `_flush_user_config`。
- 设置页自动退出选项的标题/说明改为同时适用于云游戏和本地模式，明确本地模式依赖已配置的启动器路径并在到点前自动重新启动。
- `README.md` 增加“本地模式启动与退出”小节：启动器路径示例、完整配置项、初始启动/长等待退游/到点唤醒流程、启动器更新/登录/游戏安全校验弹窗不自动处理、Alt+F4 失败和停止任务的限制。

- [ ] 修改 `user_config.yaml` 与 `gui/pages/settings.py`；`settings.py` 的加载、信号连接、保存三处都要覆盖新字段，不能只加控件不保存。
- [ ] 在设置页手动把发布版控制器切到“本地游戏客户端”，选择一个 `.exe`，关闭并重新打开设置页确认路径仍在；检查保存后的 `user_config.yaml` 含 `local_launcher_path`。
- [ ] 在 README 增加配置示例并解释 `local_launcher_path` 留空的行为；运行 `python -m py_compile gui/pages/settings.py` 和 `python -X utf8 tools/ci_verify.py --mode ci`。
- [ ] 提交：`git add user_config.yaml gui/pages/settings.py README.md && git commit -m "feat: expose local launcher configuration in GUI"`。

### Task 6: 指令包协议、任务配置校验与 runner 优雅停止

**Files:**
- Create: `agent/remote_protocol.py`
- Create: `tests/test_remote_protocol.py`
- Create: `tests/test_remote_config_snapshot.py`
- Create: `tests/test_remote_runner_signal.py`
- Modify: `maa_runner.py`
- Modify: `agent/craft_service.py`

**Interfaces:**
- Produces: `PROTOCOL_VERSION = 1`、`CONFIG_SCHEMA_VERSION = 1`、`MAX_BODY_BYTES = 64 * 1024`、`ALLOWED_TASKS`/`ALLOWED_ENVS`/`ALLOWED_LEVELS`/`ALLOWED_COMMANDS`、`TASK_CONFIG_KEYS`、`DEFAULT_TASK_CONFIG`、`RemoteProtocolError`（带 `.code`/`.message`）。
- Produces: `parse_request(raw_body: bytes) -> dict[str, Any]`；`extract_local_task_config(user_config: Mapping[str, Any]) -> dict[str, Any]`（用 `DEFAULT_TASK_CONFIG` 补齐缺失键，只保留 10 个 `TASK_CONFIG_KEYS`，再调用 `validate_task_config`；本地配置非法时抛 `RemoteProtocolError("invalid_request")`）；`validate_task_config(task_config: Mapping[str, Any]) -> dict[str, Any]`（要求键集合恰好等于 `TASK_CONFIG_KEYS`，校验类型/范围后返回规范化副本）；`merge_effective_user_config(base: Mapping[str, Any], task_config: Mapping[str, Any]) -> dict[str, Any]`（返回新对象，保留 `base` 其他键并覆盖 10 个任务键）；`validate_start_payload(payload: Mapping[str, Any]) -> dict[str, Any]`（返回带默认值、只含白名单字段的规范化 payload，其中 `task_config` 必须完整提供）；`build_start_payload(user_config: Mapping[str, Any], *, task: str, env: str = "prod", level: str = "all", profit: bool = False, loop: bool = False, no_auto_exit: bool = False, no_auto_launch: bool = False, dry_run: bool = False) -> dict[str, Any]`（CLI 与 GUI 共用，提取 `task_config` 并补齐 `config_version` 后走 `validate_start_payload`，只返回白名单字段，不接收机器配置）；`build_runner_argv(python_exe: str, runner_path: str, payload: Mapping[str, Any]) -> list[str]`。
- `agent/craft_service.py` 的 `USER_CONFIG_PATH` 在模块导入时由 `DFMAA_USER_CONFIG` 环境变量决定（非空时 `Path(value).expanduser().resolve()`），否则保持 `PROJECT_ROOT / "user_config.yaml"`；`load_user_config`、`consume_queue_item` 的默认路径以及 `profit_service` 导入的同一常量随之生效。不得把 `DFMAA_USER_CONFIG` 的使用范围扩大到 `config.yaml`（`CONFIG_PATH` 仍是仓库根目录的静态物品目录）。
- Produces: `maa_runner.install_stop_signal_handlers(on_stop: Callable[[], None]) -> None`；在平台提供对应信号且当前为主线程时注册 `SIGINT`、`SIGTERM`、`SIGBREAK`，任一信号被触发时调用 `on_stop`。
- Produces: `maa_runner.make_runner_stop_callback(set_stop_requested: Callable[[], None], get_tasker: Callable[[], Any | None]) -> Callable[[], None]`；返回的回调先置位停止标志，再在 Tasker 已创建时调用其 `post_stop()` 请求停止当前 Maa 任务，保证运行中的任务能被远端 `CTRL_BREAK_EVENT` 及时终止，而不是等到当前任务自然结束。
- `parse_request` 的顶层只接受 `version`、`request_id`、`command`、`payload` 四个键；`request_id` 为 1–64 个 ASCII 字母、数字或 `._-`；版本不是 1、命令不在白名单、字段多余、payload 不是对象、请求体超过上限都抛 `RemoteProtocolError`。`request_too_large` 由 HTTP 层转成 413，`invalid_request`/`unsupported_version`/`unknown_command` 转成 400。

- [ ] 新建 `tests/test_remote_protocol.py`，至少覆盖：
  - `test_parse_request_accepts_valid_envelope`：合法请求返回原 `request_id`、命令和 payload。
  - `test_parse_request_rejects_bad_version_command_and_extra_fields`：版本 2、`reboot` 命令、额外顶层键都失败且错误码正确。
  - `test_parse_request_rejects_oversize_body_and_bad_request_id`：`MAX_BODY_BYTES + 1` 字节、空编号、含空格/换行的编号都失败。
  - `test_start_payload_rejects_unknown_task_extra_field_bad_env_level_and_non_bool_flags`：`LocalShellEntry`、额外键、`env="release"`、`level="4"`、`loop=1` 全部拒绝。
  - `test_start_payload_fills_defaults_and_accepts_all_business_flags`：只给 `task`、`config_version=1` 和完整的 `task_config` 时得到 `env=prod`、`level=all`、其余布尔为 `False`；全部白名单开关能正确规范化；另断言缺少 `task_config` 或 `config_version` 时拒绝。
  - `test_extract_local_task_config_strips_machine_keys_and_fills_defaults`：本地对象同时含 `local_launcher_path`、`remote_agent_port`、四个队列和部分自动化键，提取结果恰好是 10 个 `TASK_CONFIG_KEYS`，缺失项取 `DEFAULT_TASK_CONFIG`，机器相关键一个都不出现。
  - `test_validate_task_config_requires_exact_keys_and_rejects_bad_values`：任务配置缺键、多键、非对象、`auto_exit_cloud_on_wait=1` 这类非布尔值、队列项不是二元组、物品名为空/超长、数量小于 -1 或非整数、每个部门 201 项、超范围时间、`notify_webhook_url` 使用 `file://` 或超长都抛带正确 `.code` 的 `RemoteProtocolError`；另断言 `validate_start_payload` 在 `config_version=2` 时抛 `unsupported_version`。
  - `test_merge_effective_user_config_keeps_remote_launcher_and_overrides_task_values`：远端基础配置含 `local_launcher_path`、`local_launch_timeout_seconds`、`remote_agent_port` 和旧队列；合并后这 10 个任务键来自请求，远端的 `local_*`/`remote_agent_*` 及未知的其他基础键保留，且入参对象未被修改。
  - `test_extract_local_task_config_rejects_invalid_local_values`：本地队列项非法、时间为负或 `notify_webhook_url` 非 http(s) 时，CLI 在发送前就得到 `RemoteProtocolError("invalid_request")`。
  - `test_build_start_payload_shared_by_cli_and_gui_fills_task_config`：只传部分本地配置与 `task=BlackSiteCraftLoopEntry`、`level=2`、`loop=True`、`dry_run=True`，断言结果包含 `config_version=1`、完整 10 键 `task_config`（缺失键用默认值）、不出现 `local_*`/`remote_agent_*`，并等价于用同一份参数调用 `validate_start_payload` 的结果；再断言传入其他任务、非法 `level` 或非布尔开关时抛 `RemoteProtocolError`。
  - `test_build_runner_argv_only_uses_whitelisted_flags_and_native_controller`：断言含 `--controller native`、`-X utf8`、正确的 `--task/--env/--level`、来自 `task_config.cloud_keepalive_interval` 的 `--keepalive`，`profit/loop/no_auto_exit/no_auto_launch/dry_run` 只在为真时出现；没有任何路径、端口、控制器或额外参数来自请求。
  - 新建 `tests/test_remote_config_snapshot.py`：用 `subprocess.run([sys.executable, "-X", "utf8", "-c", ...], env={... "DFMAA_USER_CONFIG": str(临时文件)})` 启动独立解释器（必须新进程，因为 `USER_CONFIG_PATH` 在导入时决定），断言 `agent.craft_service.USER_CONFIG_PATH` 与 `agent.profit_service.USER_CONFIG_PATH` 都等于该临时文件，`load_user_config()` 读到的是快照内容，`consume_queue_item` 只扣减快照副本且仓库根目录 `user_config.yaml` 的字节不变；另起未设置 `DFMAA_USER_CONFIG` 的子进程断言路径回到仓库默认值。测试不使用真实游戏和网络。
- [ ] 新建 `tests/test_remote_runner_signal.py`：用 `unittest.mock.patch.object(maa_runner.signal, "signal")` 捕获注册的回调，在平台支持时断言 `SIGINT`、`SIGTERM`、`SIGBREAK` 都被注册；调用注册的 handler 会调用传入的 `on_stop`。没有 `SIGBREAK` 的平台跳过该信号的断言。另测 `make_runner_stop_callback`：Tasker 为 `None` 时只置位；Tasker 存在时置位并调用假 Tasker 的 `post_stop()` 一次。
- [ ] 运行 `python -X utf8 -m unittest discover -s tests -p "test_remote_protocol.py" -v`、`-p "test_remote_config_snapshot.py" -v` 与 `-p "test_remote_runner_signal.py" -v`，确认新增用例按预期失败（缺少模块/函数，或 `DFMAA_USER_CONFIG` 路径断言失败）。
- [ ] 实现 `agent/remote_protocol.py`，只依赖标准库；错误对象不要拼接完整请求体或任何可能包含令牌的字符串。配置校验使用显式类型判断（`isinstance(x, bool)` 先于整数检查，拒绝 `True`/`False` 冒充整数），物品名只做长度/非空校验、不做路径解释，`notify_webhook_url` 只用 `urllib.parse.urlsplit` 检查 scheme 为 `http`/`https` 且有非空 `netloc`。`extract_local_task_config` 先合并 `DEFAULT_TASK_CONFIG` 再校验，不能把任意未知键带进结果。`build_start_payload` 只从传入的本地配置提取任务键，不接受 URL、令牌、路径、端口等机器字段；`build_runner_argv` 固定生成 `[python_exe, "-X", "utf8", runner_path, "--env", env, "--controller", "native", "--task", task, "--level", level, "--keepalive", str(task_config["cloud_keepalive_interval"]), ...]`。
- [ ] 修改 `agent/craft_service.py`：在文件顶部 import `os`，把 `USER_CONFIG_PATH` 改为 `Path(os.environ["DFMAA_USER_CONFIG"]).expanduser().resolve() if os.environ.get("DFMAA_USER_CONFIG") else PROJECT_ROOT / "user_config.yaml"`；不改动 `CONFIG_PATH`、`PROJECT_ROOT` 和函数签名。确认没有别的模块在自己的导入时缓存旧的 `USER_CONFIG_PATH`（`profit_service` 已从 `craft_service` 导入该常量）。
- [ ] 重构 `maa_runner.py` 的信号注册：把现有的内联 `signal.signal` 循环替换为 `install_stop_signal_handlers(...)`；把 `tasker` 在 `main` 中提前初始化为 `None`，信号回调由 `make_runner_stop_callback` 生成，置位原 `stop_requested` 并在 Tasker 创建后调用其 `post_stop()`。Agent 的 `CTRL_BREAK_EVENT` 由 Windows 的 `SIGBREAK` 处理；这样只停止当前任务，不改变信号触发前/后的启动与游戏进程状态。
- [ ] 重跑 `test_remote_protocol.py`、`test_remote_config_snapshot.py`、`test_remote_runner_signal.py`、现有 `tests/test_local_runner.py` 与 `tests/test_orchestrator_regressions.py`；运行 `python -m py_compile agent/remote_protocol.py maa_runner.py agent/craft_service.py`。
- [ ] 提交：`git add agent/remote_protocol.py agent/craft_service.py maa_runner.py tests/test_remote_protocol.py tests/test_remote_config_snapshot.py tests/test_remote_runner_signal.py && git commit -m "feat: define remote agent command protocol and config snapshot"`。

### Task 7: 远端 Agent 的 JobManager、HTTP 服务与安全边界

**Files:**
- Create: `agent/remote_agent.py`
- Create: `agent/win32_process.py`
- Modify: `agent/local_game.py`
- Create: `remote_agent.py`
- Create: `tests/test_remote_agent.py`
- Create: `tests/test_win32_process.py`

**Interfaces:**
- `agent/win32_process.py` 提供 `get_process_identity(pid: int) -> tuple[int, str] | None`（返回 `(creation_time, exe_path)`）与 `terminate_process_if_identity(pid: int, expected_create_time: int) -> bool`（只在创建时间匹配时结束该进程，找不到/不匹配/权限不足返回 `False`）。模块不依赖 `TrackedGame.hwnd`，导入时不访问 `ctypes.windll`；内部后端方法可被测试替换。`terminate_process_if_identity` 只供 Agent 结束自己启动的 runner，不用于游戏退出。`Win32Backend.process_alive` 改为复用 `get_process_identity`，仍以 `(pid, creation_time)` 判定游戏进程，行为不变。
- `agent/remote_agent.py` 提供：
  - `RemoteAgentConfig(host="127.0.0.1", port=8765, tls_cert="", tls_key="")`（dataclass，字段可与用户配置键一一映射；`__repr__` 不包含令牌，因为令牌不在该对象中）。
  - `validate_agent_bind(host: str, cert_path: str, key_path: str) -> None`：非回环且缺少证书或私钥、证书/私钥只配一个、端口不在 1–65535、主机为空时抛 `ValueError`；回环允许无 TLS。
  - `JobManager`：构造参数见接口契约（`project_root`、`state_dir`、`user_config_path=None`、`popen_factory`、`stop_grace_sec=15.0`、`log_limit=500`、`clock=time.time`、`process_identity=None`、`terminate_process=None`），有 `start(request_id, payload) -> dict`、`status() -> dict`、`logs(tail=200, *, since_seq: int | None = None) -> dict`、`stop() -> dict`、`recover() -> None`。状态集合为 `idle`、`running`、`stopping`、`succeeded`、`failed`、`stopped`；`busy` 只对 `running`/`stopping` 为真。`start` 在真正启动前读取 `user_config_path`（默认仓库根 `user_config.yaml`），把请求的 `task_config` 合并覆盖后写入 `state_dir/jobs/<job_id>/user_config.yaml`（临时文件 + `os.replace`），并把该绝对路径通过 `DFMAA_USER_CONFIG` 传给 runner；快照内容不写进 `state.json`、日志、状态响应或异常文本。
  - `RemoteAgentServer(config, job_manager, *, token)`：构造时绑定 `ThreadingHTTPServer`（`port=0` 时应能从 `.port` 读到实际端口），校验令牌长度 ≥ 24、`validate_agent_bind` 和 TLS 上下文（证书存在时 `ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain`）；提供 `serve_forever()`、`shutdown()` 和 `port`。只处理 `POST /v1/commands`，其他路径返回 404；所有响应都是 JSON，日志不记录 Authorization 头和请求体。
- `remote_agent.py` 是远端启动入口：`main(argv=None) -> int`，支持 `--config`（默认仓库根目录的 `user_config.yaml`）和 `--state-dir`（默认 `debug/remote_agent`）；从配置文件读取 `remote_agent_*` 四个键，从环境变量 `DFMAA_AGENT_TOKEN` 读取令牌，创建 `JobManager`（传入 `user_config_path=config_path.resolve()`）并调用 `recover()`，再创建并启动 `RemoteAgentServer`。缺少/过短令牌、监听配置不合法、无法绑定端口时打印明确错误并返回 1，不创建半初始化服务；启动成功只打印监听地址和状态目录，不打印令牌；收到 `KeyboardInterrupt` 时 `shutdown()` 并以 0 退出。该入口不改变进程工作目录，runner 的仓库根目录从该文件的 `__file__` 解析。
- `start()` 的 `Popen` 参数必须包含：`cwd=project_root`、继承环境并设置 `PYTHONUTF8=1`/`PYTHONUNBUFFERED=1`/`DFMAA_USER_CONFIG=<任务快照绝对路径>`、stdout/stderr 合并为文本管道；Windows 上带 `CREATE_NEW_PROCESS_GROUP`。`--keepalive` 使用 `payload["task_config"]["cloud_keepalive_interval"]`，与写入快照的值一致。正常停止用 `proc.send_signal(stop_signal)`（Windows 为 `CTRL_BREAK_EVENT`，测试可注入等价常量），等待 `stop_grace_sec` 后仍未退出才对**该 `Popen` 对象**调用 `terminate()` 并等待；不调用 `kill()`，不按 PID 查找其他进程。
- 幂等：同一 `request_id` 的 `start_job` 返回原 `job_id`/结果且不再启动；不同的 `request_id` 在 `busy` 时抛 `job_conflict`。内存中的幂等缓存是最近 100 条的有界 LRU；状态文件只保存最近一次任务，因此 Agent 重启后仅能识别最近一次任务的 `request_id`，更早的编号不保证幂等。HTTP handler 收到幂等命中时应返回记录的结果（含已结束任务的原 `job_id`），不要按当前状态重新生成。
- 日志：每条 runner 的 stdout/stderr 行在锁内配对一个正整数 `seq`（每个 `job_id` 从 1 递增）后进入 `deque(maxlen=log_limit)`；读取线程持续消费直到 EOF，另有一个等待线程在进程退出后完成状态迁移并关掉日志资源。`logs()` 返回 `lines`（`{"seq": int, "text": str}` 列表）、`next_seq`、`truncated`（调用方游标早于缓冲中最早一行，或缓冲曾经丢行）、`logs_available`；`tail` 被限制在 `1..log_limit`。不带 `since_seq` 时返回末尾 `tail` 行并令 `next_seq` 为最后返回行的 `seq+1`（无行时为 1）；带 `since_seq` 时只返回 `seq > since_seq` 的前 `tail` 行，无新行时 `next_seq == since_seq`。无论是否有新行，响应都包含当前 `job_id`（未知/空为 `None`）。停止请求到达后，等待线程必须把用户停止的任务记为 `stopped`，而不是按非零退出码记成 `failed`。
- 持久化：`state_dir/state.json` 用临时文件 + `os.replace` 原子写入，只记录当前/最近任务（`job_id`、`request_id`、`task`、`env`、`runner_pid`、`runner_create_time`、`state`、`started_at`、`finished_at`、`exit_code`、`error`），不记录令牌、完整日志或证书私钥。`recover()`：
  - 旧状态是 `running`/`stopping`，且 `process_identity(pid)` 返回同一个 `(created_time, exe)` → 状态恢复 `running`、`logs_available=False`，启动一个轮询线程监视该身份；此时 `busy=True`，新 `start_job` 冲突。
  - 旧 runner 已不存在或身份不匹配 → 旧任务置 `failed`，`error` 说明 Agent 重启时任务已不在运行；回落到可接受新任务。
  - 恢复任务执行 `stop()` 时没有原 `Popen`，先确认身份仍匹配，再调用注入的 `terminate_process(pid, create_time)`（默认 `agent.win32_process.terminate_process_if_identity`）结束该 runner；不得按 PID 结束其他进程。
- 鉴权：`RemoteAgentServer` 用 `hmac.compare_digest` 比较 `Authorization: Bearer <token>` 和构造时传入的令牌；缺失/错误一律 401；401 响应体只有通用错误码和说明。HTTP 请求体超过 `MAX_BODY_BYTES`（在读取前检查 `Content-Length`，并限制实际读取量）返回 413。

- [ ] 新建 `tests/test_remote_agent.py`。用临时目录 `state_dir`、可注入的假 `Popen`（有 `pid`、`stdout` 可迭代行、`poll()`、`send_signal()`、`terminate()`、`wait()`）和假 `process_identity`/`terminate_process`，至少覆盖：
  - `test_start_launches_runner_with_native_controller_and_whitelisted_args`：`popen_factory` 被调用一次，断言命令含 `--controller native`、规范化 payload 和来自 `task_config.cloud_keepalive_interval` 的 `--keepalive`、工作目录是项目根、环境含 UTF-8 变量和 `DFMAA_USER_CONFIG` 快照路径；Windows 上带新进程组标志。
  - `test_start_writes_task_snapshot_from_remote_base_and_request_config`：临时 `state_dir` 与临时基础配置文件（含 `local_launcher_path: "C:/remote/launcher.exe"`、`local_exit_timeout_seconds: 17`、`remote_agent_port: 9999` 和旧队列）下调用 `start`，请求的 `task_config` 带不同队列、`cloud_keepalive_interval`、`notify_webhook_url`；断言快照文件存在且 YAML 中 10 个任务键等于请求值，`local_launcher_path`/`local_exit_timeout_seconds`/`remote_agent_port` 仍是远端值，传给 `Popen` 的 `DFMAA_USER_CONFIG` 等于该快照的绝对路径，`--keepalive` 等于请求的间隔，基础配置文件字节未改变。
  - `test_task_snapshots_are_isolated_between_jobs`：先后两次启动不同请求配置的任务，断言各自的 `jobs/<job_id>/user_config.yaml` 保留自己的队列，后一任务不修改前一任务快照；状态响应和 `state.json` 不含 `task_config` 或 webhook 地址。
  - `test_start_rejects_missing_or_malformed_base_config_without_spawn`：基础配置文件不存在、为空对象/非映射或 YAML 损坏时，`start` 抛 `RemoteProtocolError("agent_config_error")`，`popen_factory` 不被调用，`busy` 保持为假；异常文本不含基础配置内容。
  - `test_start_rejects_second_job_while_busy`：运行中第二次不同 `request_id` 的 start 抛 `RemoteProtocolError("job_conflict")`，`popen_factory` 只调用一次。
  - `test_duplicate_request_id_returns_same_job_without_spawn`：同一 `request_id` 连续调用两次，返回同一 `job_id` 且只启动一次；任务进入终态后再次提交同一 `request_id` 也不重跑。
  - `test_job_transitions_to_succeeded_and_failed_by_exit_code`：假进程分别以 0 和非 0 结束，`status()` 到 `succeeded`/`failed`，记录 `exit_code`。
  - `test_logs_are_bounded_and_report_truncation`：`log_limit=3`，读入 5 行，`lines` 是带递增 `seq` 的对象且只保留最后 3 行，带旧 `since_seq` 游标时 `truncated=True`；`tail` 越界被截断。
  - `test_logs_since_seq_returns_only_new_lines_and_reports_gaps`：先后写入日志，第一次取尾页得到 `next_seq`；用该游标取无新行页返回空 `lines` 且不丢游标；写入 2 行后只返回这 2 行且 `seq` 严格递增；用早于缓冲最早行的游标得到 `truncated=True` 和新游标；`logs_available=False`（恢复任务）时 `lines=[]` 且不推进游标。
  - `test_stop_sends_graceful_signal_then_terminates_only_owned_child`：假进程收到停止信号后不退出，缩短 `stop_grace_sec`，断言先 `send_signal` 后 `terminate()`，状态最终为 `stopped`，没有调用不存在的全局 kill。
  - `test_recover_busy_for_alive_matching_runner`：状态文件中是 `running`，`process_identity` 返回匹配身份，`recover()` 后 `busy` 为真、`logs_available=False`、新 start 冲突；`stop()` 调用 `terminate_process(pid, create_time)`，身份不匹配时不调用。
  - `test_recover_marks_old_job_failed_when_runner_identity_mismatches`：同 PID 但不同创建时间或进程不存在时，`recover()` 后旧任务失败、`busy=False`、新 start 可以启动。
  - `test_validate_bind_requires_tls_when_not_loopback`：`127.0.0.1` 无 TLS 通过；`0.0.0.0`/局域网地址无证书或只配一半证书/私钥时抛 `ValueError`。
  - HTTP 往返测试：起一个绑定 `127.0.0.1:0` 的真实 `RemoteAgentServer`（可注入假 manager 或假 `Popen`），无令牌/错令牌 `ping` 为 401；正确令牌 `ping` 为 200 且 JSON 结构正确；未知路径 404；超过上限的请求体为 413；构造时拒绝过短令牌。
  - `test_main_refuses_missing_or_short_token`：用临时 `user_config.yaml` 和空/过短的环境变量调用 `remote_agent.main`，断言返回 1，且没有创建监听服务。
- [ ] 新建 `tests/test_win32_process.py`，用可注入的后端假实现覆盖：身份匹配时结束指定进程、创建时间不同时不结束、进程不存在或打不开时返回 `False`、读取身份时路径/创建时间字段正确；不访问真实进程。
- [ ] 运行 `python -X utf8 -m unittest discover -s tests -p "test_remote_agent.py" -v`、`-p "test_win32_process.py" -v` 与 `-p "test_local_game.py" -v`，确认新增测试因缺实现而失败、既有测试仍通过。
- [ ] 实现 `agent/win32_process.py` 的进程身份/按身份结束函数；`Win32Backend.process_alive` 改为调用它并重跑既有本地测试，确认行为不变。
- [ ] 实现 `agent/remote_protocol.py` 已提供的协议校验；实现 `agent/remote_agent.py` 的 `RemoteAgentConfig`、`validate_agent_bind`、`JobManager`、`RemoteAgentServer`。`JobManager.start` 在生成 `job_id` 后、调用 `Popen` 前读取 `user_config_path` 并用 `merge_effective_user_config` 写任务快照；快照目录与临时文件写入失败按 `agent_config_error` 处理；子进程环境必须复制 `os.environ` 后再设置 `DFMAA_USER_CONFIG` 等变量，不能修改父进程环境或基础配置文件。`JobManager` 用锁保护状态、幂等缓存和带 `seq` 的日志缓冲；等待线程与读取线程设为守护线程并在任务结束时 join；`stop()` 的计时和终止放到后台线程，HTTP handler 不阻塞整个 `stop_grace_sec`。`logs()` 从缓冲的 `(seq, text)` 记录生成 `get_logs` 响应；HTTP handler 的 `get_logs` 分支读取可选的整数 `since_seq`（只接受非负整数，`0` 等价于从头取当前缓冲）并传给 `JobManager.logs`。
- [ ] 增加 `RemoteAgentServer` 的 JSON handler：只允许 `POST /v1/commands`，请求体按 `Content-Length` 限制大小，只解码 UTF-8 JSON；成功/协议错误/鉴权失败/冲突/超大请求映射到约定 HTTP 状态码（`invalid_request`、`unsupported_version`、`unknown_command` 为 400，鉴权为 401，`job_conflict` 为 409，`request_too_large` 为 413，`not_found` 为 404，`agent_config_error` 为 500）；`log_message` 不输出请求头和请求体。
- [ ] 实现 `remote_agent.py` 入口：`argparse` 只增加 `--config`、`--state-dir`；用 `yaml.safe_load` 读取配置（文件不存在/空文件时给出错误），从环境变量取令牌；构造 `JobManager` → `recover()` → `RemoteAgentServer.serve_forever()`，捕获 `KeyboardInterrupt` 并关闭服务。
- [ ] 运行 `test_remote_agent.py`、`test_remote_protocol.py`、`test_remote_config_snapshot.py`、`test_win32_process.py`、`test_local_game.py` 全通过；运行 `python -m py_compile agent/local_game.py agent/win32_process.py agent/craft_service.py agent/remote_agent.py agent/remote_protocol.py remote_agent.py`。
- [ ] 提交：`git add agent/local_game.py agent/win32_process.py agent/remote_agent.py remote_agent.py tests/test_win32_process.py tests/test_remote_agent.py && git commit -m "feat: add authenticated remote agent job manager"`。

### Task 8: 本地控制端与 CLI

**Files:**
- Create: `agent/remote_client.py`
- Create: `remote_ctl.py`
- Create: `tests/test_remote_client.py`

**Interfaces:**
- `agent/remote_client.py` 提供 `RemoteAgentError`（`.code`、`.message`、`.status`）、`RemoteLogCursor(job_id: str | None = None)`（`.consume(page) -> list[str]`，规则见接口契约）和 `RemoteAgentClient(base_url, token, *, ca_file=None, timeout=10.0, ssl_context=None)`；方法 `ping()`、`start_job(payload, *, request_id=None)`、`get_status()`、`get_logs(tail=200, *, since_seq: int | None = None)`、`stop_job()` 均返回解析后的 `result` 字典，或抛 `RemoteAgentError`。
- 客户端校验 `base_url`：只接受 `https://`，或主机为 `localhost`/`127.0.0.1`/`::1` 的 `http://`；其他明文地址在构造时报错。`ca_file` 通过 `ssl.create_default_context(cafile=...)` 建立上下文，`ssl_context` 与 `ca_file` 不能同时传；不覆盖 `check_hostname`/`verify_mode`，禁止 `CERT_NONE`。
- 每个方法生成新的 `request_id` 并放进请求；`start_job(..., request_id=...)` 允许调用方复用编号。客户端不得自动重试 `start_job`，HTTP 错误、超时、连接失败都直接抛出；错误信息包含非敏感的 `request_id`（若已生成）和 `code`，不包含令牌或响应正文中的大段内容。
- `remote_ctl.py` 提供 `main(argv=None) -> int` 和可测试的 `build_start_payload(args, user_config: Mapping[str, Any]) -> dict`（委托给协议模块的 `build_start_payload(user_config, task=args.task, env=args.env, level=args.level, profit=args.profit, loop=args.loop, no_auto_exit=args.no_auto_exit, no_auto_launch=args.no_auto_launch, dry_run=args.dry_run)`，只做 CLI 参数到关键字参数的映射）；参数为 `--url`、`--token-env`（默认 `DFMAA_AGENT_TOKEN`）、`--ca-file`（可选）、`--timeout`（默认 10）、`--config`（可选，仅本地读取 `user_config.yaml`；默认仓库根目录的 `user_config.yaml`，与远端协议无关），子命令 `ping`、`start`、`status`、`logs [--tail 200]`、`stop`；`start` 接受 `--task`（默认 `BlackSiteCraftLoopEntry`）、`--env`（`prod`/`dev`）、`--level`（`all/1/2/3`）、`--profit`、`--loop`、`--no-auto-exit`、`--no-auto-launch`、`--dry-run`、`--request-id`。`build_start_payload` 返回 `{...白名单任务选项, "config_version": CONFIG_SCHEMA_VERSION, "task_config": extract_local_task_config(user_config)}`；`main` 在调用 `RemoteAgentClient` 之前用 `yaml.safe_load` 读取 `--config`，文件不存在、YAML 非映射或 `extract_local_task_config` 抛 `RemoteProtocolError` 时只在本地 stderr 报错并返回 1，不创建客户端、不发送请求。`--config` 的路径不会进入指令包。令牌只从 `--token-env` 指定的环境变量读取；缺失时报错退出，不把令牌写进命令参数、输出或配置文件。GUI 的 `controller`、`cdp_port`、`save_draw` 等本机界面偏好不发送。
- `remote_ctl.py` 在 `start` 发送前把最终 `request_id` 输出到 stderr；发送失败时提示“可用 `--request-id <原编号>` 重试”。子命令成功退出码 0，HTTP/协议/配置错误退出码 1；输出 JSON 风格结果时保证中文可读，不打印令牌、原始 HTTP 响应体或远端文件内容。

- [ ] 新建 `tests/test_remote_client.py`：
  - 用本地回环桩 HTTP 服务或 mock 的 opener 测试 `test_client_sends_bearer_header_and_parses_success`、`test_client_maps_401_409_and_network_errors_to_remote_agent_error`：请求带 `Authorization: Bearer <token>`，成功返回 `result`，错误有 `.code`/`.status`。
  - `test_client_rejects_plaintext_non_loopback_url`：`http://192.168.1.20:8765` 在构造时失败；`http://127.0.0.1:8765` 和 `https://example.test` 可构造。
  - `test_client_get_logs_sends_since_seq_and_cursor_deduplicates`：`get_logs(since_seq=7)` 的请求体含 `since_seq: 7`；`RemoteLogCursor` 依次消费尾部页、重复页、只含新行的页，断言只返回新增文本、`next_seq` 正确推进；分页带 `truncated=true` 时仍前进但标记不完整；`logs_available=false` 时不前进也不产生文本；换 `job_id` 时重置游标；响应缺字段或行不是 `{seq:int,text:str}` 时按协议错误处理。
  - `test_client_start_uses_supplied_request_id_and_does_not_auto_retry`：显式 `request_id` 被原样放入请求；模拟第一次超时，断言 opener 只被调用一次且没有第二次请求。
  - `test_cli_start_maps_only_allowed_args_to_payload`：解析 `start --task BlackSiteCraftLoopEntry --env dev --level 2 --loop --no-auto-exit --dry-run` 并把带旧队列/时间值的本地配置传入 `build_start_payload`，断言顶层只含白名单任务选项、`config_version=1`、正确布尔值，`task_config` 恰好是 10 个键并包含本地队列值，没有任何 `local_*`/`remote_agent_*` 键；`--request-id` 原样传给 `start_job`。
  - `test_cli_start_reads_local_config_file_and_sends_snapshot`：临时 `local_config.yaml` 含四个队列与自动化键、`local_launcher_path` 等机器键；用 `--config` 指向它并注入假客户端，断言 `main` 调用 `start_job` 的 payload 带这 10 个任务键且不含机器键/配置文件路径，假客户端不收到令牌以外的额外本地字段。
  - `test_cli_start_invalid_or_missing_config_fails_without_network`：`--config` 指向不存在文件、非映射 YAML 或含负数量/非 http(s) webhook 的配置时，`main` 返回 1、stderr 有可操作错误、假客户端没有被创建或调用，错误不打印完整配置内容。
  - `test_cli_reads_token_from_env_and_never_prints_it`：设置环境变量，捕获 stdout/stderr，断言令牌不出现；缺失环境变量时退出码为 1 且不创建客户端。
  - `test_cli_start_prints_request_id_before_sending`：用假客户端在 `start_job` 中抛 `RemoteAgentError`，stderr 含原 `request_id` 和重试提示，退出码 1。
  - `test_cli_logs_prints_text_lines_without_seq_wrappers`：假客户端返回 `{"lines":[{"seq":3,"text":"hello"},{"seq":4,"text":"世界"}]}`，断言 stdout 出现两行文本、不出现 `"seq"` 包装且顺序正确。
- [ ] 运行 `python -X utf8 -m unittest discover -s tests -p "test_remote_client.py" -v`，确认失败。
- [ ] 实现 `agent/remote_client.py`：用 `urllib.request.Request`/`urlopen`，设置 `Content-Type: application/json; charset=utf-8`、`Authorization`、超时；解析前校验响应是 JSON 对象且 `ok` 为布尔，非 2xx 或 `ok=false` 转成 `RemoteAgentError`；URL 用 `urllib.parse.urlsplit` 校验，不把令牌放进 query string 或日志。`get_logs` 只有传入 `since_seq` 时才在请求体放该键；`RemoteLogCursor` 按 `lines`/`next_seq`/`truncated`/`logs_available`/`job_id` 契约校验、去重和推进游标，不做网络 I/O。
- [ ] 实现 `remote_ctl.py`：argparse 只暴露白名单参数；`start` 先读取/校验本地 `--config` 并构造带 `task_config` 的 payload，再生成/确认 `request_id` 并写 stderr，最后调用客户端；`status/logs` 只打印结果字典（`logs` 只打印 `lines` 中每行的 `text`，不打印 `seq` 对象结构），不落盘；捕获 `RemoteAgentError`、`RemoteProtocolError`、`OSError`、`yaml.YAMLError`、令牌缺失和 URL 校验错误，打印可操作的中文错误后返回 1。`build_start_payload` 不读取文件、不访问网络，便于单元测试。
- [ ] 重跑 `test_remote_client.py`，再运行全量单测与 `python -m py_compile agent/remote_client.py remote_ctl.py`。
- [ ] 提交：`git add agent/remote_client.py remote_ctl.py tests/test_remote_client.py && git commit -m "feat: add remote agent client and control CLI"`。

### Task 9: 远端配置、文档与部署说明

**Files:**
- Modify: `user_config.yaml`
- Modify: `README.md`

**Interfaces:**
- `user_config.yaml` 增加 `remote_agent_host: "127.0.0.1"`、`remote_agent_port: 8765`、`remote_agent_tls_cert: ""`、`remote_agent_tls_key: ""`，并加注释说明令牌来自环境变量 `DFMAA_AGENT_TOKEN`；不加入令牌字段。
- `README.md` 新增“远端 Agent（指令包）”小节，包含：角色图/流程（本地 GUI 或 `remote_ctl.py` → 加密隧道/组网 → 远端 `remote_agent.py` → `maa_runner.py --controller native` → 启动器/游戏）、远端启动命令、令牌设置示例（PowerShell 与 bash）、监听/TLS 配置、Tailscale/SSH 隧道示例或链接、`ping/start/status/logs/stop` 命令、`--request-id` 幂等重试说明、Agent 必须运行在已登录解锁的桌面会话而非 Windows 服务、任务运行期间不传屏幕、停止只会停止 runner 而不是强制关闭游戏、长等待退游/唤醒沿用本地模式配置。明确写出：远端 `user_config.yaml` 必须像本地模式一样配置 `local_game_exe_path`（校验游戏可执行文件）和 `local_launcher_path`，Agent 才能启动游戏；游戏启动、退出、唤醒只由远端 runner 完成。
- `README.md` 新增“本地任务配置如何下发”说明：`remote_ctl.py start` 默认读取仓库根目录 `user_config.yaml`（`--config` 可覆盖），只把 `tech`/`work`/`medical`/`armor` 四个制造队列和 `auto_exit_cloud_on_wait`、`cloud_exit_min_wait`、`cloud_wake_lead_seconds`、`cloud_keepalive_interval`、`stash_full_retry_interval`、`notify_webhook_url` 共 10 个键作为 `task_config` 发送，并附 `config_version: 1`；任务入口、环境、等级和布尔运行选项来自 CLI 参数。远端用请求里的 `task_config` 覆盖远端基础配置中的同名键，保留远端 `local_*`/`remote_agent_*`，写入 `debug/remote_agent/jobs/<job_id>/user_config.yaml` 后通过 `DFMAA_USER_CONFIG` 交给 runner；`config.yaml` 是随代码发布的物品目录，不发也不合并，两端需使用同一版本。队列变化只写任务快照，不修改远端基础 `user_config.yaml`，不回写本地；`status`/`logs` 不返回快照内容，清理 `debug/remote_agent/jobs` 可删除历史快照。
- `README.md` 新增“本地 GUI 使用远端 Agent”说明：在设置页选择远端运行方式并填写隧道后的 URL/可选 CA 文件，启动前在启动 GUI 的同一终端设置 `DFMAA_AGENT_TOKEN`；令牌不写入 GUI 设置与日志。说明任务按钮、状态文字（运行中/停止中/已完成/已停止/失败）、实时日志与“远端失联，任务可能仍在运行”提示的来源和限制；远端模式不使用本机 `controller`/`cdp_port`/屏幕预览，也不读取或回传远端 `benches/profit_plan` 等文件；关闭窗口或停止监视不等于停止远端任务。说明 `get_logs` 的 `seq`/`since_seq` 增量机制和日志不完整提示。
- 文档明确：远程桌面软件窗口模式不在本计划内；若没有加密隧道，不要把 Agent 端口直接暴露到公网；非回环监听必须 TLS。

- [ ] 修改 `user_config.yaml` 与 `README.md`；核对 README 中所有命令路径、参数名与 Task 6–10 的接口一致：启动命令为 `python remote_agent.py`，本地命令为 `python remote_ctl.py --url <url> ping`、`python remote_ctl.py --url <url> --config path/to/user_config.yaml start ...` 等；配置快照示例的 10 个键、默认值、`config_version: 1` 和 Task 6 的 `TASK_CONFIG_KEYS`/`DEFAULT_TASK_CONFIG` 逐一对齐。
- [ ] 在仓库根目录运行 `python -m py_compile remote_agent.py remote_ctl.py agent/remote_agent.py agent/remote_client.py agent/remote_protocol.py`，再运行 `python -X utf8 tools/ci_verify.py --mode ci` 和全量单测。
- [ ] 提交：`git add user_config.yaml README.md && git commit -m "docs: document remote agent deployment and limits"`。

### Task 10: 本地 GUI 远端模式与回执显示

**Files:**
- Create: `gui/remote_task.py`
- Create: `tests/test_remote_frontend.py`
- Modify: `gui/state.py`
- Modify: `gui/main_window.py`
- Modify: `gui/pages/settings.py`
- Modify: `gui/pages/dashboard.py`
- Modify: `README.md`

**Interfaces:**
- `gui_settings.json` 新增三个键：`run_mode`（`"local"`/`"remote"`，默认 `"local"`，未知值按 `"local"` 处理并提示）、`remote_agent_url`（默认 `""`）、`remote_agent_ca_file`（默认 `""`）；加载旧设置时补齐默认值。`DFMAA_AGENT_TOKEN` 只从环境变量读取，不存储在 GUI 设置、不写日志。
- `gui/remote_task.py` 提供 `create_remote_client(gui_settings: Mapping[str, Any], *, env: Mapping[str, str] | None = None, ssl_context=None) -> RemoteAgentClient`：校验 URL 和令牌（缺失/空白时报带中文说明的 `RemoteAgentError("client_config_error", ..., None)`），把 CA 路径传给客户端；不发起网络请求，不把令牌放进异常文本或 `repr`。
- `RemoteTaskWorker(QThread)`：构造参数 `(client, payload, *, request_id: str | None = None, poll_interval: float = 1.5, retry_interval: float = 5.0, max_consecutive_failures: int = 3, parent=None)`；信号 `started_job(str, object)`（`job_id`、首次状态）、`status_received(object)`、`logs_received(object)`（本次新增文本行列表）、`log_notice(str)`（日志不可用/不完整提示）、`job_finished(str, object)`（终态与终端状态对象）、`failed(str, bool)`（错误摘要，以及远端任务是否可能仍在运行）、`connection_lost(str)`、`connection_restored()`。`QThread.finished` 是 Qt 内建信号，不占用它；`request_stop()` 线程安全地请求停止，`cancel_monitoring()` 只结束本地轮询而不请求远端停止。所有等待集中在可替换的 `_wait(seconds)` 中，默认 `threading.Event.wait`；测试注入不睡眠实现并直接调用 `run()`。
- 单次启动的幂等：worker 在启动前生成一次 `request_id`（未传入时用 `uuid.uuid4().hex`），所有 `start_job` 重试都复用同一个编号，绝不自动生成第二个编号。`start_job` 后先调用 `get_status`/`get_logs`，即使首次回执已是终态也先拉取最终日志再发 `job_finished`。
- 轮询顺序与终态：每轮先 `get_status`，非终态时用 `RemoteLogCursor` 调 `get_logs(tail=200, since_seq=cursor.next_seq)`（`cursor.next_seq is None` 时不传 `since_seq`）并发出新增文本；状态为 `succeeded`/`failed`/`stopped` 时循环分页拉取尾部日志直到某页没有新增行或 `next_seq` 不再前进（最多 50 页，防服务端异常导致死循环），然后发 `job_finished(terminal_state, status)` 并退出循环。只有收到 `stopped` 才显示已停止；`succeeded`/`failed` 按真实终态显示；`idle` 或无法识别的状态视为协议错误。状态响应缺少 `job_id` 或与本任务 `job_id` 不一致时发 `failed`，不继续轮询。
- 停止：`request_stop()` 后若已经拿到 `job_id` 且当前非终态，调用一次 `stop_job`（传输失败可重试，4xx 按不可恢复失败处理），之后只轮询 `get_status` 直到 `stopped`/`succeeded`/`failed`；收到终态前按钮显示“正在停止，等待远端确认”，`job_finished` 只携带远端实际终态，不把本地请求当作停止成功。`start_job` 尚未返回时请求停止，则拿到 `job_id` 后立即进入上述停止流程；若启动请求失败，则发 `failed`。
- 失联与不可恢复错误：传输层异常/超时和 HTTP 5xx 是暂时故障，连续达到 `max_consecutive_failures` 次发一次 `connection_lost("远端失联，任务可能仍在运行")`，之后以 `retry_interval` 重试；任一请求成功则清零计数，若曾失联则发 `connection_restored()` 并继续用原游标增量拉日志。HTTP 4xx、响应协议错误等不可恢复错误结束本地轮询并发 `failed(message, may_be_running)`：在拿到 `job_id` 之前的启动失败为 `False`（可确定没有启动），在拿到 `job_id` 之后为 `True`（任务可能仍在运行）；两种都不发 `job_finished`、不显示“已停止”。失联/失败期间不调用 `_on_proc_finished`，不重置远端任务显示为完成。
- `gui/state.py` 新增信号 `remote_status_changed = Signal(str)`、`remote_connection_changed = Signal(bool, str)`；`is_running` 在本地 `QProcess` 运行、远端 worker 尚未结束或 `_remote_unknown` 为真（远端状态未知、放弃监视前）时为真，开始启动到终态确认之间都阻止第二个任务；新增 `_remote_worker`/`_remote_client`/`_remote_unknown` 字段但不改动现有本地 `_runner_proc` 语义。
- `start_maa_task` 远端分支：`run_mode == "remote"` 时先 `create_remote_client`，再用 `build_start_payload(self.get_user_config(), task=task_name, env=..., level=..., dry_run=dry_run)`；`profit`/`loop`/`no_auto_exit`/`no_auto_launch` 保持默认 `False`，由 runner 按任务入口名推导（与现有本地 GUI 一致）。连接 `RemoteTaskWorker` 信号到 `AppState` 槽后启动线程；不构造/启动 `QProcess`，不设置 `_runner_proc`，不使用 `controller`/`cdp_port`/`save_draw`。`stop_maa_task` 远端分支调用 `worker.request_stop()`，绝不调用 `QProcess.terminate()/kill()`。
- 显示映射：`AppState` 创建远端 worker 后立即发 `task_state_changed(True, "远端：" + task_label)` 并显示“正在连接远端…”，防止同时启动第二个任务；`started_job` 后改为“远端运行中”；`remote_status_changed` 文案至少区分“远端正在连接”“远端运行中”“远端正在停止（等待确认）”“远端任务已完成”“远端任务失败：<错误摘要>”“远端任务已停止”；收到 `job_finished` 才发 `task_state_changed(False, "")`。`connection_lost` 发 `remote_connection_changed(False, "远端失联，任务可能仍在运行")`，保留运行指示并允许在恢复后继续；`connection_restored` 发 `(True, "已重新连接远端")`。`logs_received` 的每一行通过现有 `log_received`/`_parse_log_line` 显示并产生 `log_entry_received`，不读取或刷新本地收益、排除列表、工作台、截图缓存；`log_notice` 用 `log_received` 和仪表盘提示显示“远端日志不可用/部分日志可能已丢失”。`failed(message, may_be_running)`：`False` 时显示“远端启动失败：<错误摘要>”并发 `task_state_changed(False, "")`；`True` 时显示“远端任务状态未知：<错误摘要>，任务可能仍在运行”，继续保留运行指示并用 `_remote_unknown` 标志阻止启动新任务，直到用户关闭/重启 GUI 或显式调用 `cancel_remote_monitoring()`，绝不自动改成“已停止”。
- 关闭与脱离：`gui/main_window.py` 的托盘退出和窗口关闭路径在存在远端任务时调用 `state.cancel_remote_monitoring()`（取消 worker 监视并等待线程结束，不调用 `stop_job`），在本地/云任务时保持现有 `stop_maa_task()` 行为。`AppState.cancel_remote_monitoring()` 完成后重置本地 UI 任务状态，但不改变远端任务。
- 设置页：在现有设置页新增“远端 Agent”分组；运行方式下拉（本地/云游戏、远端 Agent）决定是否启用 URL 和 CA 文件选择框；令牌提示只说明在启动 GUI 的环境设置 `DFMAA_AGENT_TOKEN`，不提供令牌输入框。保存时不联网；URL 校验在启动远端任务时进行，失败用 toast 和日志提示。
- 仪表盘：现有任务按钮和停止按钮继续使用；新增一行远端状态/连接提示标签，订阅 `remote_status_changed`、`remote_connection_changed` 和 `task_state_changed`；远端模式下显示“远端模式：不显示本机截图预览”，不把本机截图/工作台数据标成远端。失联或监视失败时保留“任务可能仍在运行”的提示，不以 toast 宣称已停止。

- [ ] 新建 `tests/test_remote_frontend.py`。使用脚本化假客户端和可直接调用 `run()` 的 `RemoteTaskWorker`（把 `_wait` 替换为空操作，记录每次等待秒数），至少覆盖：
  - `test_worker_starts_polls_status_and_emits_incremental_logs_until_success`：`start_job` 返回 `running`，状态依次 `running`→`succeeded`，`get_logs` 分页含重复页和新行；断言 `started_job`、状态更新、仅新增日志文本、最终 `job_finished("succeeded", ...)`，状态轮询间隔 `poll_interval`、重试间隔 `retry_interval`。
  - `test_worker_reuses_one_request_id_across_start_retries`：`start_job` 前两次抛连接错误、第三次成功；断言三次收到同一个 `request_id`，且没有第二个任务启动。
  - `test_worker_request_stop_waits_for_remote_terminal_state`：运行中调用 `request_stop()`，假客户端状态从 `running`→`stopping`→`stopped`；断言 `stop_job` 只调用一次、期间无 `job_finished`、最终只发 `job_finished("stopped", ...)`；另测远端实际返回 `succeeded` 时按 `succeeded` 结束，不伪造成 `stopped`。
  - `test_worker_connection_loss_reports_and_recovers_without_claiming_stopped`：前 3 次状态/日志请求超时，之后恢复；断言 `connection_lost` 只发一次、没有 `job_finished`、恢复后发 `connection_restored` 并继续拉取；用原游标，不重复旧日志。
  - `test_worker_auth_or_protocol_error_fails_without_finish_event`：`start_job` 返回 HTTP 401/400 时 `failed` 的第二个参数为 `False`；已拿到 `job_id` 后 `get_status` 返回 401/400 或响应 `job_id` 不匹配时第二个参数为 `True`；均不发 `job_finished`、不再调用后续接口、错误文本不含令牌。
  - `test_worker_log_unavailable_keeps_cursor_and_truncated_warns`：`logs_available=False` 页不产生文本且游标不前进，`truncated=True` 页推进游标并发一次提示；`RemoteLogCursor` 换 job 时重置。
  - `test_create_remote_client_validates_settings_without_leaking_token`：缺 URL/缺令牌/短令牌返回可操作错误且异常文本和 `repr` 不含令牌；设置 `run_mode="remote"` 才创建客户端，`env` 注入令牌；CA 路径正确传入且 URL 使用客户端的 HTTPS/回环校验。
  - `test_remote_status_formatting_never_renders_lost_or_unknown_as_stopped`：把各状态、失联和 `failed` 摘要送纯函数 `format_remote_status`（放在 `gui/remote_task.py`，供 `AppState`/仪表盘复用），断言只有 `stopped` 文案含“已停止”，失败/失联文案说明任务可能仍在运行。
- [ ] 运行 `python -X utf8 -m unittest discover -s tests -p "test_remote_frontend.py" -v`，确认新增测试因缺实现而失败；再运行现有 `tests/test_orchestrator_regressions.py`、`tests/test_native_maa.py`，确认本机/云模式预期不变。
- [ ] 实现 `gui/remote_task.py` 的 `create_remote_client`、`format_remote_status` 与 `RemoteTaskWorker`（QThread 只做信号转发，循环/停止/游标/重试逻辑可在测试中同步执行）；沿用 `RemoteLogCursor` 和 `RemoteAgentClient`，不复制协议常量或 URL/令牌校验逻辑。
- [ ] 修改 `gui/state.py`：给默认 `gui_settings` 加三个键并在加载时补齐；新增远端信号、worker 生命周期、远端分支的 `start_maa_task`/`stop_maa_task`/`cancel_remote_monitoring`；只在远端模式把日志送入现有显示路径，不调用 `_on_proc_finished` 的磁盘刷新。核对 `_parse_log_line` 不写本地状态文件，若其中有本地缓存/截图副作用则远端日志改走只更新文本/进度信号的显示入口。
- [ ] 修改 `gui/main_window.py` 的关闭/退出路径：远端 worker 存活时改调 `cancel_remote_monitoring()`，不调用 `stop_job`；本地/云路径仍调用 `stop_maa_task()`。修改 `gui/pages/settings.py` 添加远端分组和保存键；修改 `gui/pages/dashboard.py` 添加状态标签和远端模式提示，订阅 `AppState` 的远端信号。
- [ ] 更新 `README.md` 的 GUI 远端模式说明和验证步骤；运行 `python -m py_compile gui/remote_task.py gui/state.py gui/main_window.py gui/pages/settings.py gui/pages/dashboard.py`，运行 `test_remote_frontend.py`、现有 GUI 相关测试及全量单测。
- [ ] 人工验收（Windows 真机）：设置页选择远端模式、填 URL/CA、在终端设置令牌启动 GUI；从仪表盘启动一个 loop 任务，确认本地不产生 runner / 不显示本机截图，远端只产生一个 runner；日志随远端输出增量出现且无重复，状态显示运行中；在远端制造长等待/退游/唤醒，GUI 仍显示运行中并在恢复后继续日志；点击停止显示“等待确认”，远端状态变 `stopped` 后 GUI 才显示已停止；断网 3 次轮询后显示“远端失联，任务可能仍在运行”且远端任务未停止，恢复网络后自动重连并续传日志；认证错误时显示状态未知而非已停止；直接关闭 GUI 后远端任务继续运行。
- [ ] 提交：`git add gui/remote_task.py gui/state.py gui/main_window.py gui/pages/settings.py gui/pages/dashboard.py tests/test_remote_frontend.py README.md && git commit -m "feat: show remote agent receipts in desktop GUI"`。

## 最终验收

- [ ] 运行 `python -X utf8 -m unittest discover -s tests -v` 全部通过。
- [ ] 运行 `python -X utf8 tools/ci_verify.py --mode ci` 并确认关键模块导入、资源检查和测试通过。
- [ ] 在 Windows 真机、游戏完全关闭时以本地模式启动一个 loop 任务：确认只拉起配置的启动器，OCR 唯一命中开始按钮后点击一次，游戏窗口出现后进入原有任务；日志能看到游戏 PID/创建时间/hwnd。
- [ ] 构造一个长等待（≥ `cloud_exit_min_wait`）并开启自动退出：确认游戏在前台时收到 Alt+F4，游戏进程退出，外层循环休眠并在 `wake_lead` 到点前后重新启动启动器/游戏，重绑后继续原任务；确认启动器没有被结束。
- [ ] 用 `--no-auto-launch` 或清空 `local_launcher_path` 且只启动现有游戏，确认循环在线等待、不升级为退出请求、不调用云游戏保活 hover。
- [ ] 观察一次休眠中点击停止：确认不会在停止后重新拉起游戏；观察一次启动失败：确认返回 1 并打印明确原因，不进入无限重试。
- [ ] 在 Windows 远端、已登录且已解锁的桌面会话中启动 `python remote_agent.py`，本地经加密隧道执行 `python remote_ctl.py --url ... ping`；无令牌/错误令牌返回 401，输出和 Agent 日志都不含令牌；在非回环地址且未配置 TLS 时 Agent 拒绝启动。
- [ ] 本地 `start` 一个 `BlackSiteCraftLoopEntry`：远端只出现一个 `maa_runner.py --controller native` 进程并按阶段 A 拉起启动器；`status` 为 `running`，`logs` 能看到 runner 输出；运行中使用不同 `request_id` 再次 `start` 返回冲突，使用相同 `request_id` 重发返回同一个 `job_id`，不产生第二个 runner。
- [ ] 任务运行中执行 `stop`：runner 收到优雅停止，状态先 `stopping` 后 `stopped`；超过宽限期时只会结束这个 runner；核对 Agent 没有结束游戏、启动器或反作弊服务。任务结束后可以再次 `start`。
- [ ] 让远端 runner 进入阶段 A 的长等待退游/唤醒：远端游戏退出并在到点前重新启动，本地 `status` 在整个过程中保持 `running`，不依赖远程桌面画面；唤醒后任务继续。
- [ ] Agent 在任务运行中被重启：本地 `status` 显示 `running` 且 `logs_available=false`，`busy=true`，新 `start` 冲突；`stop` 只在身份匹配时结束旧 runner；确认同 PID 但创建时间不同的进程不会被结束；清理后新任务可以启动。
- [ ] 构造 `start` 响应超时：确认 CLI 不自动重发；用同一个 `--request-id` 重试只返回原 `job_id`，远端没有第二次启动。
- [ ] 在本地 GUI 设置页选择远端模式并填写隧道 URL（令牌只在启动 GUI 的环境变量中设置）后从仪表盘启动/停止任务：确认界面状态和日志来自远端回执、日志无重复且顺序递增，远端模式下不启动本地 runner、不显示本机截图预览、不刷新本地工作台数据；断开网络后显示“远端失联，任务可能仍在运行”且远端任务未停，恢复后自动续传日志；认证错误时显示“状态未知”而非“已停止”；关闭 GUI 后远端任务继续运行；切回本地模式后原有本地/云启动与日志行为不变。
- [ ] 本地修改四个制造队列和 `cloud_keepalive_interval` 后执行 `start`：确认远端 `status` 不含配置内容但 runner 日志显示使用了请求里的队列/保活间隔；远端 `debug/remote_agent/jobs/<job_id>/user_config.yaml` 的值与请求一致，远端基础 `user_config.yaml` 和本地 `user_config.yaml` 未被修改；若远端基础配置的 `local_launcher_path` 指向一个与本地不同的路径，远端使用的仍是自己的路径。发送缺键/错类型的 `task_config` 返回 400 且不产生 runner。

## 不在本计划内

- 远程桌面软件窗口的枚举、窗口绑定、远程桌面画面或鼠标键盘的转发/注入，以及直接用远控软件操作远端游戏。
- NAT 穿透/内网打洞、云端中继服务、账号体系、GUI 多远端设备管理/切换、服务器主动推送（WebSocket/SSE）、远端屏幕画面传输，以及让 GUI 下拉读取远端队列/利润方案文件；本计划只做一个远端端点、轮询回执和日志增量显示。
- 远端电脑的自动开机、自动登录/解锁、无人值守会话保持、Agent 自动安装或自动升级；Agent 必须由用户在一个已解锁的交互式桌面会话中启动。
- 为游戏客户端增加命令行启动参数、绕过启动器登录/更新流程。
- 自动处理启动器账号登录、更新提示、游戏安全验证弹窗；遇到安全验证仍按现有流程中止并通知。
- 修改云游戏（`cloud` / `cdp`）的启动、关闭外壳、登录态或重连行为。
- 把远端任务运行后的队列扣减/利润方案变化回写本地 `user_config.yaml`，或做多设备之间的配置同步、版本管理与冲突合并；本计划只做单向下发和远端任务级快照。
- 下发 `config.yaml` 物品目录/坐标或任何 `local_*`/`remote_agent_*` 机器相关配置；两端需使用同一代码版本。
