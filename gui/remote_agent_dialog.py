from __future__ import annotations

import os
import secrets
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    ComboBox,
    FluentIcon,
    LineEdit,
    PasswordLineEdit,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SmoothMode,
    SpinBox,
    StrongBodyLabel,
    SubtitleLabel,
    SwitchButton,
    isDarkTheme,
)

from agent.remote_protocol import DEFAULT_TASK_CONFIG
from gui.remote_connectivity import RemoteConnectivityResult, RemoteConnectivityWorker
from gui.theme import surface_palette

DEPT_TITLES = {
    "tech": "技术中心队列",
    "work": "工作台队列",
    "medical": "医疗中心队列",
    "armor": "防具台队列",
}
TASK_KIND_LABELS = [
    "无人值守循环（按规划模式）",
    "单次收菜并制造",
    "仅扫描状态（Dry-Run）",
    "自动进入特勤处",
]
PLAN_MODE_LABELS = ["联机最高时薪（实时行情）", "静态队列（user_config）"]
ENV_LABELS = ["prod（生产后台）", "dev（调试 CDP 9229）"]
LEVEL_VALUES = ["all", "1", "2", "3"]
LEVEL_LABELS = ["全部", "档位 1", "档位 2", "档位 3"]


def generate_remote_token() -> str:
    """生成 URL 安全的 256 位随机令牌（43 个字符），满足远端令牌长度要求。"""
    return secrets.token_urlsafe(32)


def format_queue_text(entries: Any) -> str:
    """把队列配置格式化为一行一个“物品 | 数量”。"""
    if not isinstance(entries, (list, tuple)):
        return ""
    lines: list[str] = []
    for row in entries:
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            lines.append(f"{row[0]} | {row[1]}")
    return "\n".join(lines)


def parse_queue_text(text: str) -> list[list[Any]]:
    """解析队列文本；空行忽略，非法行抛出带行号的可读错误。"""
    entries: list[list[Any]] = []
    for lineno, raw in enumerate(str(text or "").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        for sep in ("|", "｜", "\t", ",", "，"):
            if sep in line:
                name, qty_text = line.rsplit(sep, 1)
                break
        else:
            raise ValueError(f"第 {lineno} 行缺少分隔符，请使用“物品名称 | 数量”")
        name = name.strip()
        if not name:
            raise ValueError(f"第 {lineno} 行缺少物品名称")
        try:
            qty = int(qty_text.strip())
        except (TypeError, ValueError):
            raise ValueError(f"第 {lineno} 行数量必须是整数（-1 表示无限）") from None
        if qty < -1 or qty > 1_000_000:
            raise ValueError(f"第 {lineno} 行数量超出范围（-1 或 0~1000000）")
        entries.append([name, qty])
    if len(entries) > 200:
        raise ValueError("队列最多 200 项")
    return entries


class _RemoteSettingRow(QWidget):
    """轻量设置行：无卡片背景、悬停动画或自定义绘制，减少滚动与重排开销。"""

    def __init__(self, title: str, desc: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAutoFillBackground(False)
        self.h_layout = QHBoxLayout(self)
        self.h_layout.setContentsMargins(4, 6, 4, 6)
        self.h_layout.setSpacing(12)
        left = QVBoxLayout()
        left.setSpacing(1)
        self.title_lbl = StrongBodyLabel(title, self)
        self.desc_lbl = CaptionLabel(desc, self)
        self.desc_lbl.setWordWrap(True)
        left.addWidget(self.title_lbl)
        left.addWidget(self.desc_lbl)
        self.h_layout.addLayout(left, 1)

    def add_control(self, widget: QWidget) -> None:
        self.h_layout.addWidget(widget)


class RemoteAgentDialog(QDialog):
    """远端 Agent 配置、启动与启动回执弹窗。

    使用普通不透明 QDialog，而不是 MessageBoxBase：后者会创建全屏透明遮罩窗口，
    并在 showEvent 里给整个全屏窗口挂 QGraphicsOpacityEffect 淡入动画；对含长滚动
    表单的大弹窗来说，滚动/悬停时合成与重绘开销很高，容易明显掉帧。
    """

    def __init__(self, state: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self.widget = self
        self.setObjectName("remoteAgentDialog")
        self.setWindowTitle("远端 Agent")
        self.setModal(True)
        self._test_worker: RemoteConnectivityWorker | None = None
        self._closing = False
        self._rendered_receipts_text = ""

        self._build_ui()
        self._populate_from_state()
        self._connect_signals()
        self._refresh_token_status()
        self._refresh_receipts()
        self._refresh_start_button()

    # ---------- UI ----------

    def _build_ui(self) -> None:
        self.viewLayout = QVBoxLayout(self)
        self.viewLayout.setContentsMargins(24, 20, 24, 0)
        self.viewLayout.setSpacing(10)

        title = SubtitleLabel("远端 Agent", self.widget)
        subtitle = CaptionLabel(
            "配置会保存到本机（gui_settings.json 与 user_config.yaml 的任务配置项），"
            "启动时随指令包下发；令牌只保存在当前进程环境变量。",
            self.widget,
        )
        subtitle.setWordWrap(True)
        self.viewLayout.addWidget(title)
        self.viewLayout.addWidget(subtitle)

        self.notice_lbl = CaptionLabel("", self.widget)
        self.notice_lbl.setWordWrap(True)
        self.notice_lbl.setVisible(False)
        self.viewLayout.addWidget(self.notice_lbl)

        self.scroll = ScrollArea(self.widget)
        self.scroll.setObjectName("remoteAgentScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # 用带 objectName 的选择器限定透明样式，避免把 background: transparent
        # 级联给全部输入框/按钮，导致每个控件都额外做透明合成。
        self.scroll.setStyleSheet(
            "QScrollArea#remoteAgentScroll { background: transparent; border: none; }"
        )
        # 禁用 QFluentWidgets 的平滑滚动动画：弹窗内容较多，滚轮直接滚动
        # 不再依赖逐帧动画驱动，低帧率环境也不会出现“滚不动/粘手”。
        self.scroll.setSmoothMode(SmoothMode.NO_SMOOTH, Qt.Orientation.Vertical)
        content = QWidget(self.scroll)
        # QWidget 默认不填充背景，内容容器无需挂样式表；避免样式级联到全部子控件。
        content.setAutoFillBackground(False)
        form = QVBoxLayout(content)
        form.setContentsMargins(0, 0, 10, 0)
        form.setSpacing(8)

        form.addWidget(StrongBodyLabel("远端连接", content))
        self.edit_url = LineEdit(content)
        self.edit_url.setPlaceholderText("例如 https://远端地址:8765 或 http://127.0.0.1:8765")
        self.edit_url.setMinimumWidth(360)
        form.addWidget(
            self._row(
                "远端 Agent URL",
                "内网穿透后的入口地址；非回环地址必须使用 HTTPS。",
                self.edit_url,
                content,
            )
        )

        self.edit_ca = LineEdit(content)
        self.edit_ca.setPlaceholderText("可选：自签名证书的 CA PEM 文件路径")
        self.edit_ca.setMinimumWidth(300)
        self.btn_browse_ca = PushButton(FluentIcon.FOLDER, "浏览", content)
        self.btn_browse_ca.clicked.connect(self._browse_ca)
        ca_row = QWidget(content)
        ca_layout = QHBoxLayout(ca_row)
        ca_layout.setContentsMargins(0, 0, 0, 0)
        ca_layout.setSpacing(6)
        ca_layout.addWidget(self.edit_ca, 1)
        ca_layout.addWidget(self.btn_browse_ca)
        form.addWidget(
            self._row("根证书（可选）", "访问使用自签名证书的 HTTPS Agent 时填写。", ca_row, content)
        )

        token_box = QWidget(content)
        token_layout = QHBoxLayout(token_box)
        token_layout.setContentsMargins(0, 0, 0, 0)
        token_layout.setSpacing(6)
        self.edit_token = PasswordLineEdit(token_box)
        self.edit_token.setPlaceholderText("输入 DFMAA_AGENT_TOKEN（至少 24 位）")
        self.edit_token.setFixedWidth(210)
        self.btn_generate_token = PushButton(FluentIcon.SYNC, "随机生成", token_box)
        self.btn_generate_token.setToolTip("生成 43 位随机令牌并填入输入框")
        self.btn_generate_token.clicked.connect(self._generate_token_clicked)
        self.btn_apply_token = PushButton("应用令牌", token_box)
        self.btn_apply_token.clicked.connect(lambda: self._apply_token_clicked())
        token_layout.addWidget(self.edit_token)
        token_layout.addWidget(self.btn_generate_token)
        token_layout.addWidget(self.btn_apply_token)
        form.addWidget(
            self._row(
                "远端令牌",
                "与远端 Agent 的 DFMAA_AGENT_TOKEN 相同；只写入当前进程环境变量。",
                token_box,
                content,
            )
        )
        self.token_status_lbl = CaptionLabel("", content)
        form.addWidget(self.token_status_lbl)

        self.btn_test = PushButton(FluentIcon.CONNECT, "测试连通性", content)
        self.btn_test.clicked.connect(self._test_connection)
        self.test_lbl = CaptionLabel("尚未测试", content)
        self.test_lbl.setWordWrap(True)
        test_box = QWidget(content)
        test_layout = QHBoxLayout(test_box)
        test_layout.setContentsMargins(0, 0, 0, 0)
        test_layout.setSpacing(8)
        test_layout.addWidget(self.btn_test)
        test_layout.addWidget(self.test_lbl, 1)
        form.addWidget(
            self._row("连通性", "发送 ping，只验证地址、证书、令牌和忙闲状态。", test_box, content)
        )

        form.addWidget(StrongBodyLabel("远端任务选项", content))
        self.combo_task = ComboBox(content)
        self.combo_task.addItems(TASK_KIND_LABELS)
        self.combo_task.setMinimumWidth(250)
        form.addWidget(
            self._row("任务类型", "选择远端要执行的任务。", self.combo_task, content)
        )

        self.combo_plan = ComboBox(content)
        self.combo_plan.addItems(PLAN_MODE_LABELS)
        self.combo_plan.setMinimumWidth(250)
        form.addWidget(
            self._row("规划模式", "联机模式实时计算最优时薪；静态模式使用下方队列。", self.combo_plan, content)
        )

        self.combo_env = ComboBox(content)
        self.combo_env.addItems(ENV_LABELS)
        self.combo_env.setMinimumWidth(200)
        form.addWidget(self._row("运行环境", "prod 为正式后台；dev 仅开发调试使用。", self.combo_env, content))

        self.combo_level = ComboBox(content)
        self.combo_level.addItems(LEVEL_LABELS)
        self.combo_level.setFixedWidth(110)
        form.addWidget(self._row("收益档位", "传给 runner 的 --level 参数。", self.combo_level, content))

        form.addWidget(StrongBodyLabel("任务配置（随指令包下发）", content))
        self.sw_auto_exit = SwitchButton(content)
        self.sw_auto_exit.setOnText("开启")
        self.sw_auto_exit.setOffText("关闭")
        self.sw_auto_exit.setFixedWidth(80)
        form.addWidget(
            self._row(
                "等待时自动退出游戏",
                "对应 auto_exit_cloud_on_wait；等待较长时自动退游，到点前唤醒。",
                self.sw_auto_exit,
                content,
            )
        )

        self.spin_exit_min = self._spin(content, 0, 86400, 30)
        form.addWidget(self._row("退出最小等待（秒）", "对应 cloud_exit_min_wait。", self.spin_exit_min, content))
        self.spin_wake_lead = self._spin(content, 0, 86400, 30)
        form.addWidget(self._row("唤醒提前量（秒）", "对应 cloud_wake_lead_seconds。", self.spin_wake_lead, content))
        self.spin_keepalive = self._spin(content, 30, 1800, 30)
        form.addWidget(
            self._row("保活间隔（秒）", "对应 cloud_keepalive_interval，范围 30~1800。", self.spin_keepalive, content)
        )
        self.spin_stash_retry = self._spin(content, 60, 7200, 60)
        form.addWidget(
            self._row(
                "满仓复检间隔（秒）",
                "对应 stash_full_retry_interval，范围 60~7200。",
                self.spin_stash_retry,
                content,
            )
        )

        self.edit_webhook = LineEdit(content)
        self.edit_webhook.setPlaceholderText("可选：http/https Webhook 地址")
        self.edit_webhook.setMinimumWidth(340)
        form.addWidget(
            self._row("任务通知 Webhook", "对应 notify_webhook_url；留空表示不发通知。", self.edit_webhook, content)
        )

        self.queue_edits: dict[str, QPlainTextEdit] = {}
        for dep, title_text in DEPT_TITLES.items():
            edit = QPlainTextEdit(content)
            edit.setPlaceholderText("每行一个：物品名称 | 数量（-1 表示无限）")
            edit.setFixedHeight(66)
            edit.setMinimumWidth(340)
            self.queue_edits[dep] = edit
            form.addWidget(self._row(title_text, "对应任务配置中的 " + dep + " 队列。", edit, content))
        form.addStretch(1)
        self.scroll.setWidget(content)
        self.viewLayout.addWidget(self.scroll, 1)

        receipt_header = QHBoxLayout()
        receipt_header.addWidget(StrongBodyLabel("远端回执", self.widget))
        receipt_header.addStretch(1)
        receipt_header.addWidget(CaptionLabel("保留最近 100 条启动回执", self.widget))
        self.viewLayout.addLayout(receipt_header)

        self.receipt_view = QPlainTextEdit(self.widget)
        self.receipt_view.setReadOnly(True)
        self.receipt_view.setFixedHeight(96)
        self.receipt_view.setPlaceholderText("暂无远端回执")
        self.viewLayout.addWidget(self.receipt_view)

        footer = QFrame(self)
        footer.setObjectName("buttonGroup")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(0, 10, 0, 16)
        footer_layout.setSpacing(12)
        self.yesButton = PrimaryPushButton("启动远端任务", footer)
        self.cancelButton = PushButton("关闭", footer)
        self.yesButton.setMinimumHeight(34)
        self.cancelButton.setMinimumHeight(34)
        self.yesButton.clicked.connect(self._on_start_clicked)
        self.cancelButton.clicked.connect(self.reject)
        footer_layout.addWidget(self.yesButton, 1)
        footer_layout.addWidget(self.cancelButton, 1)
        self.viewLayout.addWidget(footer)

        win = QApplication.primaryScreen().availableGeometry() if QApplication.primaryScreen() else None
        width = 860 if win is None else max(760, min(860, win.width() - 80))
        height = 760 if win is None else max(600, min(760, win.height() - 80))
        # 固定尺寸：避免拖动窗口时对 20 多行含自动换行说明的布局反复重算。
        self.setFixedSize(width, height)

        # 用 QPalette 而不是给整个 QDialog 设置样式表：避免数百个子控件在创建和
        # 显示时反复进行样式表匹配/重新 polish。
        bg = "#14181E" if isDarkTheme() else "#F3F6FA"
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(bg))
        self.setPalette(palette)
        self.setAutoFillBackground(True)

    def _row(self, title: str, desc: str, control: QWidget, parent: QWidget) -> QWidget:
        row = _RemoteSettingRow(title, desc, parent)
        row.add_control(control)
        return row

    def _spin(self, parent: QWidget, low: int, high: int, step: int) -> SpinBox:
        spin = SpinBox(parent)
        spin.setRange(low, high)
        spin.setSingleStep(step)
        spin.setFixedWidth(130)
        return spin

    def _set_notice(self, text: str, error: bool = False) -> None:
        value = str(text or "").strip()
        self.notice_lbl.setText(value)
        self.notice_lbl.setVisible(bool(value))
        color = "#F87171" if error else surface_palette()["muted"]
        self.notice_lbl.setStyleSheet(f"color: {color};")

    def _populate_from_state(self) -> None:
        settings = getattr(self.state, "gui_settings", {}) or {}
        ucfg = self.state.get_user_config() or {}

        self.edit_url.setText(str(settings.get("remote_agent_url", "") or ""))
        self.edit_ca.setText(str(settings.get("remote_agent_ca_file", "") or ""))

        plan_mode = str(settings.get("plan_mode", "profit"))
        self.combo_plan.setCurrentIndex(0 if plan_mode == "profit" else 1)

        env = str(settings.get("env", "prod"))
        self.combo_env.setCurrentIndex(1 if env == "dev" else 0)
        if bool(getattr(self.state, "is_release_mode", False)):
            self.combo_env.setCurrentIndex(0)
            self.combo_env.setEnabled(False)

        level = str(settings.get("profit_level", "all"))
        self.combo_level.setCurrentIndex(LEVEL_VALUES.index(level) if level in LEVEL_VALUES else 0)

        def raw(key: str) -> Any:
            value = ucfg.get(key, DEFAULT_TASK_CONFIG[key])
            return DEFAULT_TASK_CONFIG[key] if value is None else value

        self.sw_auto_exit.setChecked(bool(raw("auto_exit_cloud_on_wait")))
        self.spin_exit_min.setValue(int(raw("cloud_exit_min_wait")))
        self.spin_wake_lead.setValue(int(raw("cloud_wake_lead_seconds")))
        self.spin_keepalive.setValue(int(raw("cloud_keepalive_interval")))
        self.spin_stash_retry.setValue(int(raw("stash_full_retry_interval")))
        self.edit_webhook.setText(str(raw("notify_webhook_url") or ""))
        for dep, edit in self.queue_edits.items():
            edit.setPlainText(format_queue_text(raw(dep)))

    def _connect_signals(self) -> None:
        receipts_sig = getattr(self.state, "remote_receipts_changed", None)
        if receipts_sig is not None:
            receipts_sig.connect(self._refresh_receipts)
        # state._set_remote_status 每次都会同时发 remote_receipts_changed；
        # 不再额外订阅 remote_status_changed，避免每条回执刷新两次文本框。
        task_sig = getattr(self.state, "task_state_changed", None)
        if task_sig is not None:
            task_sig.connect(lambda _running, _label: self._refresh_start_button())

    # ---------- 令牌 / 连通性 ----------

    def _refresh_token_status(self) -> None:
        token = os.environ.get("DFMAA_AGENT_TOKEN", "").strip()
        if not token:
            text, color = "当前进程未设置 DFMAA_AGENT_TOKEN", "#F59E0B"
        elif len(token) < 24:
            text, color = "当前进程令牌长度不足 24 位", "#F87171"
        else:
            text, color = "当前进程已设置令牌（不显示内容）", "#34D399"
        self.token_status_lbl.setText(text)
        self.token_status_lbl.setStyleSheet(f"color: {color};")

    def apply_pending_token(self) -> bool:
        raw = self.edit_token.text().strip()
        if not raw:
            return True
        if len(raw) < 24:
            self._set_notice("远端令牌至少需要 24 个字符，未应用。", True)
            return False
        os.environ["DFMAA_AGENT_TOKEN"] = raw
        self.edit_token.clear()
        self._refresh_token_status()
        self._set_notice("令牌已应用到当前进程环境变量（不会写入配置文件或日志）。")
        return True

    def _generate_token_clicked(self) -> None:
        self.edit_token.setText(generate_remote_token())
        self._set_notice(
            "已生成随机令牌并填入输入框。点击「应用令牌」或「启动远端任务」后生效；"
            "还需在远端 Agent 机器上设置同一个 DFMAA_AGENT_TOKEN。"
        )

    def _apply_token_clicked(self) -> None:
        raw = self.edit_token.text().strip()
        if not raw:
            self._set_notice("请先在令牌输入框填写至少 24 位令牌。", True)
            return
        self.apply_pending_token()

    def _browse_ca(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 CA 证书", self.edit_ca.text().strip() or "", "证书文件 (*.pem *.crt *.cer);;所有文件 (*)"
        )
        if path:
            self.edit_ca.setText(path)

    def _save_connection_fields(self) -> dict[str, Any]:
        updates = {
            "run_mode": "remote",
            "remote_agent_url": self.edit_url.text().strip(),
            "remote_agent_ca_file": self.edit_ca.text().strip(),
        }
        self.state.save_gui_settings(updates)
        return updates

    def _test_connection(self) -> None:
        if self._test_worker is not None and self._test_worker.isRunning():
            return
        if not self.apply_pending_token():
            return
        try:
            self._save_connection_fields()
        except Exception as exc:
            self._set_notice(f"保存连接配置失败：{exc}", True)
            return
        self.btn_test.setEnabled(False)
        self.test_lbl.setStyleSheet(f"color: {surface_palette()['muted']};")
        self.test_lbl.setText("正在测试连接…")
        worker = RemoteConnectivityWorker(dict(self.state.gui_settings), parent=self)
        self._test_worker = worker
        worker.result_ready.connect(self._on_test_result)
        worker.finished.connect(self._on_test_finished)
        worker.start()

    def _on_test_result(self, result: RemoteConnectivityResult) -> None:
        if self._closing:
            return
        color = "#34D399" if result.ok else "#F87171"
        self.test_lbl.setStyleSheet(f"color: {color};")
        self.test_lbl.setText(result.message)

    def _on_test_finished(self) -> None:
        self._test_worker = None
        if not self._closing:
            self.btn_test.setEnabled(True)

    def _shutdown_test_worker(self) -> None:
        worker = self._test_worker
        self._test_worker = None
        if worker is None:
            return
        for signal_name, slot in (
            ("result_ready", self._on_test_result),
            ("finished", self._on_test_finished),
        ):
            sig = getattr(worker, signal_name, None)
            if sig is not None:
                try:
                    sig.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
        try:
            if worker.isRunning():
                worker.wait()
        except RuntimeError:
            pass

    # ---------- 启动 / 回执 ----------

    def _collect_task_config(self) -> dict[str, Any] | None:
        try:
            task_config: dict[str, Any] = {
                "tech": parse_queue_text(self.queue_edits["tech"].toPlainText()),
                "work": parse_queue_text(self.queue_edits["work"].toPlainText()),
                "medical": parse_queue_text(self.queue_edits["medical"].toPlainText()),
                "armor": parse_queue_text(self.queue_edits["armor"].toPlainText()),
                "auto_exit_cloud_on_wait": bool(self.sw_auto_exit.isChecked()),
                "cloud_exit_min_wait": int(self.spin_exit_min.value()),
                "cloud_wake_lead_seconds": int(self.spin_wake_lead.value()),
                "cloud_keepalive_interval": int(self.spin_keepalive.value()),
                "stash_full_retry_interval": int(self.spin_stash_retry.value()),
                "notify_webhook_url": self.edit_webhook.text().strip(),
            }
        except ValueError as exc:
            self._set_notice(str(exc), True)
            return None
        webhook = task_config["notify_webhook_url"]
        if webhook and not (webhook.startswith("http://") or webhook.startswith("https://")):
            self._set_notice("Webhook 地址只支持 http:// 或 https://", True)
            return None
        return task_config

    def _task_choice(self) -> tuple[str, str, bool]:
        kind = self.combo_task.currentIndex()
        is_profit = self.combo_plan.currentIndex() == 0
        if kind == 3:
            return "EnterBlackSiteEntry", "自动进入特勤处", False
        if kind == 0:
            task = "BlackSiteProfitLoopEntry" if is_profit else "BlackSiteCraftLoopEntry"
            label = "联机最高时薪循环挂机" if is_profit else "静态队列循环挂机"
            return task, label, False
        task = "BlackSiteProfitCraftEntry" if is_profit else "BlackSiteAutoCraftEntry"
        if kind == 2:
            return task, "仅识别状态 (Dry-Run)", True
        label = "单次联机收菜与制造" if is_profit else "单次静态队列制造"
        return task, label, False

    def _on_start_clicked(self) -> None:
        if bool(getattr(self.state, "is_running", False)):
            self._set_notice("当前有任务正在运行，请等待完成或先停止本机任务。", True)
            self._refresh_start_button()
            return
        if not self.apply_pending_token():
            return
        task_config = self._collect_task_config()
        if task_config is None:
            return
        env_name = "dev" if self.combo_env.currentIndex() == 1 else "prod"
        if bool(getattr(self.state, "is_release_mode", False)):
            env_name = "prod"
        level = LEVEL_VALUES[self.combo_level.currentIndex()]
        gui_updates = {
            "run_mode": "remote",
            "remote_agent_url": self.edit_url.text().strip(),
            "remote_agent_ca_file": self.edit_ca.text().strip(),
            "plan_mode": "profit" if self.combo_plan.currentIndex() == 0 else "queue",
            "env": env_name,
            "profit_level": level,
        }
        try:
            self.state.save_gui_settings(gui_updates)
            self.state.save_user_config_fields(task_config)
        except Exception as exc:
            self._set_notice(f"保存配置失败：{exc}", True)
            return
        task, label, dry_run = self._task_choice()
        self._set_notice(f"配置已保存，正在向远端下发：{label}", False)
        try:
            self.state.start_maa_task(task, label, dry_run=dry_run)
        except Exception as exc:
            self._set_notice(f"启动远端任务失败：{exc}", True)
        self._refresh_start_button()

    def _refresh_start_button(self) -> None:
        running = bool(getattr(self.state, "is_running", False))
        self.yesButton.setEnabled(not running)
        self.cancelButton.setEnabled(True)

    def _refresh_receipts(self) -> None:
        receipts = getattr(self.state, "remote_receipts", None)
        lines = [str(x) for x in receipts] if isinstance(receipts, list) else []
        text = "\n".join(lines)
        if text == self._rendered_receipts_text:
            return
        self._rendered_receipts_text = text
        self.receipt_view.setPlainText(text)
        cursor = self.receipt_view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.receipt_view.setTextCursor(cursor)

    # ---------- 关闭 ----------

    def reject(self) -> None:
        self._closing = True
        self._shutdown_test_worker()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._closing = True
        self._shutdown_test_worker()
        super().closeEvent(event)

