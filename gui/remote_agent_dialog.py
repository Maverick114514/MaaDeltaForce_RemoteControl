from __future__ import annotations

import os
import secrets
import socket
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPalette, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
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

from agent.remote_auth import CredentialStore
from agent.remote_client import RemoteAgentClient, generate_pair_code
from agent.remote_protocol import DEFAULT_TASK_CONFIG, validate_task_config
from agent.remote_tls import normalize_fingerprint
from gui.remote_connectivity import (
    RemoteConnectivityResult,
    RemoteConnectivityWorker,
    RemoteFingerprintWorker,
    RemotePairWorker,
)
from gui.theme import ACCENT_COLOR, badge_stylesheet, surface_palette

DEPT_TITLES = {
    "tech": "技术中心队列",
    "work": "工作台队列",
    "medical": "医疗中心队列",
    "armor": "防具台队列",
}
DEPT_DESCRIPTIONS = {
    "tech": "技术中心静态制造队列（tech）；每行“物品 | 数量”，-1 表示无限。",
    "work": "工作台静态制造队列（work）；每行“物品 | 数量”，-1 表示无限。",
    "medical": "医疗中心静态制造队列（medical）；每行“物品 | 数量”，-1 表示无限。",
    "armor": "防具台静态制造队列（armor）；每行“物品 | 数量”，-1 表示无限。",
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
NAV_ITEMS = [
    ("连接设置", "地址 · 证书 · 指纹 · 首次配对"),
    ("任务选项", "类型 · 规划 · 环境 · 档位"),
    ("自动化", "退游 · 保活 · 通知"),
    ("制造队列", "技术 · 工作台 · 医疗 · 防具"),
]
VALIDATION_TOKEN = "validation-only-not-a-secret"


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
        self.h_layout.setContentsMargins(6, 8, 6, 8)
        self.h_layout.setSpacing(18)
        left = QVBoxLayout()
        left.setSpacing(2)
        self.title_lbl = StrongBodyLabel(title, self)
        self.title_lbl.setWordWrap(True)
        self.title_lbl.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.title_lbl.setMinimumWidth(60)
        self.desc_lbl = CaptionLabel(desc, self)
        self.desc_lbl.setWordWrap(True)
        # 允许说明列在窄窗口下收缩并自动换行，而不是把内容宽度撑出视口。
        self.desc_lbl.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.desc_lbl.setMinimumWidth(60)
        left.addWidget(self.title_lbl)
        left.addWidget(self.desc_lbl)
        self.h_layout.addLayout(left, 1)

    def add_control(self, widget: QWidget) -> None:
        self.h_layout.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)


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
        self.setWindowTitle("远端 Agent 控制台")
        self.setModal(True)
        self._dark = isDarkTheme()
        self._palette = surface_palette()
        self._test_worker: RemoteConnectivityWorker | None = None
        self._fingerprint_worker: RemoteFingerprintWorker | None = None
        self._pair_worker: RemotePairWorker | None = None
        self._closing = False
        self._rendered_receipts_text = ""
        self._connection_dirty = False
        self._connection_saved = False
        self._task_dirty = False
        self._task_saved = False
        self.scroll_areas: list[ScrollArea] = []
        self.nav_buttons: list[QPushButton] = []
        self._connection_badge_kind = "idle"

        self._build_ui()
        self._set_page(0)
        self._populate_from_state()
        self._connect_signals()
        self._refresh_token_status()
        self._refresh_receipts()
        self._refresh_start_button()
        self._refresh_task_summary()
        self._update_save_state_labels()

    # ---------- UI ----------

    def _build_ui(self) -> None:
        self.viewLayout = QVBoxLayout(self)
        self.viewLayout.setContentsMargins(24, 18, 24, 0)
        self.viewLayout.setSpacing(10)

        self.viewLayout.addLayout(self._build_header())
        self.notice_lbl = CaptionLabel("", self.widget)
        self.notice_lbl.setWordWrap(True)
        self.notice_lbl.setVisible(False)
        self.viewLayout.addWidget(self.notice_lbl)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(18)
        body.addWidget(self._build_sidebar(), 0)
        body.addLayout(self._build_right_column(), 1)
        self.viewLayout.addLayout(body, 1)

        footer = QFrame(self)
        footer.setObjectName("buttonGroup")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(0, 10, 0, 14)
        footer_layout.setSpacing(10)
        self.footer_hint = CaptionLabel("启动时会先保存当前连接与任务设置", footer)
        self.footer_hint.setStyleSheet(f"color: {self._palette['muted']};")
        self.yesButton = PrimaryPushButton(FluentIcon.PLAY, "启动远端任务", footer)
        self.cancelButton = PushButton("关闭", footer)
        self.yesButton.setMinimumHeight(36)
        self.yesButton.setMinimumWidth(168)
        self.cancelButton.setMinimumHeight(36)
        self.cancelButton.setMinimumWidth(92)
        self.yesButton.clicked.connect(self._on_start_clicked)
        self.cancelButton.clicked.connect(self.reject)
        footer_layout.addWidget(self.footer_hint, 1)
        footer_layout.addWidget(self.yesButton, 0)
        footer_layout.addWidget(self.cancelButton, 0)
        self.viewLayout.addWidget(footer)

        win = QApplication.primaryScreen().availableGeometry() if QApplication.primaryScreen() else None
        width = 940 if win is None else max(760, min(940, win.width() - 80))
        height = 780 if win is None else max(620, min(780, win.height() - 80))
        # 固定尺寸：避免拖动窗口时对多行含自动换行说明的布局反复重算。
        self.setFixedSize(width, height)

        # 用 QPalette 而不是给整个 QDialog 设置样式表：避免数百个子控件在创建和
        # 显示时反复进行样式表匹配/重新 polish。
        bg = "#14181E" if self._dark else "#F3F6FA"
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(bg))
        self.setPalette(palette)
        self.setAutoFillBackground(True)

    def _build_header(self) -> QHBoxLayout:
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(12)
        accent = QFrame(self)
        accent.setFixedSize(4, 38)
        accent.setStyleSheet(
            f"background: {ACCENT_COLOR}; border-radius: 2px; border: none;"
        )
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = SubtitleLabel("远端 Agent 控制台", self)
        title.setStyleSheet("font-size: 21px; font-weight: 600;")
        subtitle = CaptionLabel(
            "通过受控指令包配置、测试并启动远端任务。URL / CA 与任务配置保存在本机，"
            "令牌只应用到当前进程。",
            self,
        )
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet(f"color: {self._palette['muted']};")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        self.connection_badge = CaptionLabel("尚未测试", self)
        self.connection_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.connection_badge.setMinimumWidth(86)
        header.addWidget(accent, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addLayout(title_box, 1)
        header.addWidget(self.connection_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self._set_connection_badge("尚未测试", "idle")
        return header

    def _build_sidebar(self) -> QWidget:
        sidebar = QWidget(self)
        sidebar.setObjectName("remoteSidebar")
        sidebar.setFixedWidth(186)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(0, 4, 0, 4)
        side_layout.setSpacing(6)
        heading = CaptionLabel("配置分区", sidebar)
        heading.setStyleSheet(f"color: {self._palette['muted']}; padding: 0 4px;")
        side_layout.addWidget(heading)

        if self._dark:
            text, hover_bg, hover_fg = "#B7C2CF", "rgba(255,255,255,0.06)", "#F3F4F6"
            checked_bg = "rgba(0,200,150,0.16)"
            checked_fg = "#8DF5E0"
            checked_border = "rgba(0,200,150,0.50)"
        else:
            text, hover_bg, hover_fg = "#4B5563", "rgba(15,23,42,0.05)", "#111827"
            checked_bg = "rgba(0,200,150,0.14)"
            checked_fg = "#065F46"
            checked_border = "rgba(0,200,150,0.45)"
        nav_qss = f"""
            QPushButton#remoteNavButton {{
                text-align: left;
                padding: 10px 13px;
                border: 1px solid transparent;
                border-radius: 8px;
                background: transparent;
                color: {text};
                font-size: 14px;
            }}
            QPushButton#remoteNavButton:hover {{
                background: {hover_bg};
                color: {hover_fg};
            }}
            QPushButton#remoteNavButton:checked {{
                background: {checked_bg};
                border: 1px solid {checked_border};
                color: {checked_fg};
                font-weight: 600;
            }}
        """
        for index, (nav_title, nav_desc) in enumerate(NAV_ITEMS):
            button = QPushButton(f"{index + 1:02d}   {nav_title}", sidebar)
            button.setObjectName("remoteNavButton")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(42)
            button.setToolTip(nav_desc)
            button.setStyleSheet(nav_qss)
            button.clicked.connect(
                lambda _checked=False, idx=index: self._set_page(idx)
            )
            self.nav_buttons.append(button)
            side_layout.addWidget(button)

        side_layout.addStretch(1)
        tip = CaptionLabel(
            "配置保存在本机\n令牌仅在当前进程生效",
            sidebar,
        )
        tip.setWordWrap(True)
        tip.setStyleSheet(f"color: {self._palette['muted']}; padding: 0 4px;")
        side_layout.addWidget(tip)
        return sidebar

    def _build_right_column(self) -> QVBoxLayout:
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(10)

        self.page_stack = QStackedWidget(self)
        self.page_stack.setObjectName("remotePageStack")
        self._connection_scroll = self._build_connection_page()
        self.scroll = self._connection_scroll
        self._task_scroll = self._build_task_page()
        self._automation_scroll = self._build_automation_page()
        self._queue_scroll = self._build_queue_page()
        for page in (
            self._connection_scroll,
            self._task_scroll,
            self._automation_scroll,
            self._queue_scroll,
        ):
            self.page_stack.addWidget(page)
        right.addWidget(self.page_stack, 1)

        self.connection_action_bar = self._build_connection_action_bar()
        right.addWidget(self.connection_action_bar, 0)
        self.task_action_bar = self._build_task_action_bar()
        right.addWidget(self.task_action_bar, 0)
        right.addWidget(self._build_receipts_panel(), 0)
        return right

    def _new_scroll_page(self) -> tuple[ScrollArea, QVBoxLayout, QWidget]:
        scroll = ScrollArea(self)
        scroll.setObjectName("remoteAgentScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # 用带 objectName 的选择器限定透明样式，避免把 background: transparent
        # 级联给全部输入框/按钮，导致每个控件都额外做透明合成。
        scroll.setStyleSheet(
            "QScrollArea#remoteAgentScroll { background: transparent; border: none; }"
        )
        # 禁用 QFluentWidgets 的平滑滚动动画：滚轮直接滚动，不依赖逐帧动画，
        # 低帧率环境也不会出现“滚不动/粘手”。
        scroll.setSmoothMode(SmoothMode.NO_SMOOTH, Qt.Orientation.Vertical)
        content = QWidget(scroll)
        # QWidget 默认不填充背景，内容容器无需挂样式表；避免样式级联到全部子控件。
        content.setAutoFillBackground(False)
        scroll.setWidget(content)
        form = QVBoxLayout(content)
        form.setContentsMargins(2, 4, 12, 6)
        form.setSpacing(2)
        self.scroll_areas.append(scroll)
        return scroll, form, content

    def _page_header(self, title: str, desc: str, parent: QWidget) -> QWidget:
        box = QWidget(parent)
        box.setAutoFillBackground(False)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(6, 2, 6, 8)
        layout.setSpacing(3)
        title_lbl = StrongBodyLabel(title, box)
        title_lbl.setStyleSheet("font-size: 16px; font-weight: 600;")
        desc_lbl = CaptionLabel(desc, box)
        desc_lbl.setWordWrap(True)
        desc_lbl.setStyleSheet(f"color: {self._palette['muted']};")
        layout.addWidget(title_lbl)
        layout.addWidget(desc_lbl)
        return box

    def _group_header(self, text: str, parent: QWidget) -> QWidget:
        label = CaptionLabel(text, parent)
        label.setStyleSheet(
            f"color: {self._palette['muted']}; font-weight: 600; padding: 8px 6px 2px 6px;"
        )
        return label

    def _divider(self, parent: QWidget) -> QFrame:
        line = QFrame(parent)
        line.setFrameShape(QFrame.Shape.NoFrame)
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {self._palette['subtle_border']}; border: none;")
        return line

    def _finish_page(self, scroll: ScrollArea, form: QVBoxLayout) -> ScrollArea:
        form.addStretch(1)
        return scroll

    def _build_connection_page(self) -> ScrollArea:
        scroll, form, content = self._new_scroll_page()
        form.addWidget(
            self._page_header(
                "连接与认证",
                "填写远端 Agent 的地址、证书指纹（推荐）与访问令牌。首次连接先读取指纹并人工核对；保存连接设置不会启动任务。",
                content,
            )
        )

        self.edit_url = LineEdit(content)
        self.edit_url.setPlaceholderText("例如 https://远端地址:8765 或 http://127.0.0.1:8765")
        self.edit_url.setMinimumWidth(350)
        form.addWidget(
            self._row(
                "远端 Agent URL",
                "内网穿透后的入口地址；非回环地址必须使用 HTTPS。",
                self.edit_url,
                content,
            )
        )

        self.edit_fingerprint = LineEdit(content)
        self.edit_fingerprint.setPlaceholderText(
            "可选：远端证书 SHA-256 指纹（如 AA:BB:CC:…）；首次连接推荐"
        )
        self.edit_fingerprint.setMinimumWidth(250)
        self.btn_fetch_fingerprint = PushButton(FluentIcon.SYNC, "读取指纹", content)
        self.btn_fetch_fingerprint.setToolTip(
            "与远端完成 TLS 握手读取证书 SHA-256 指纹（不发送令牌），核对后填入"
        )
        self.btn_fetch_fingerprint.clicked.connect(self._fetch_fingerprint)
        fp_row = QWidget(content)
        fp_layout = QHBoxLayout(fp_row)
        fp_layout.setContentsMargins(0, 0, 0, 0)
        fp_layout.setSpacing(6)
        fp_layout.addWidget(self.edit_fingerprint, 1)
        fp_layout.addWidget(self.btn_fetch_fingerprint)
        form.addWidget(
            self._row(
                "证书指纹（推荐）",
                "读取后与远端 Agent 启动终端打印的「TLS 证书指纹（SHA-256）」逐段核对并信任；之后每次连接都会固定校验该证书。",
                fp_row,
                content,
            )
        )

        self.edit_ca = LineEdit(content)
        self.edit_ca.setPlaceholderText("可选高级项：自签名证书的 CA PEM 文件路径")
        self.edit_ca.setMinimumWidth(250)
        self.btn_browse_ca = PushButton(FluentIcon.FOLDER, "浏览", content)
        self.btn_browse_ca.clicked.connect(self._browse_ca)
        ca_row = QWidget(content)
        ca_layout = QHBoxLayout(ca_row)
        ca_layout.setContentsMargins(0, 0, 0, 0)
        ca_layout.setSpacing(6)
        ca_layout.addWidget(self.edit_ca, 1)
        ca_layout.addWidget(self.btn_browse_ca)
        form.addWidget(
            self._row(
                "根证书（可选，高级）",
                "与证书指纹二选一；已有可信 CA 时才需要使用。",
                ca_row,
                content,
            )
        )

        token_box = QWidget(content)
        token_layout = QHBoxLayout(token_box)
        token_layout.setContentsMargins(0, 0, 0, 0)
        token_layout.setSpacing(6)
        self.edit_token = PasswordLineEdit(token_box)
        self.edit_token.setPlaceholderText("可选旧版令牌（至少 24 位）")
        self.edit_token.setMinimumWidth(130)
        self.edit_token.setMaximumWidth(180)
        self.btn_generate_token = PushButton(FluentIcon.SYNC, "随机生成", token_box)
        self.btn_generate_token.setToolTip("可选旧版用法：生成 43 位随机令牌并填入输入框")
        self.btn_generate_token.clicked.connect(self._generate_token_clicked)
        self.btn_apply_token = PushButton("应用令牌", token_box)
        self.btn_apply_token.clicked.connect(lambda: self._apply_token_clicked())
        token_layout.addWidget(self.edit_token)
        token_layout.addWidget(self.btn_generate_token)
        token_layout.addWidget(self.btn_apply_token)
        form.addWidget(
            self._row(
                "手动令牌（可选）",
                "保留给旧版远端 Agent 兼容；推荐直接使用下方「首次配对」，无需设置 DFMAA_AGENT_TOKEN。",
                token_box,
                content,
            )
        )
        self.token_status_lbl = CaptionLabel("", content)
        self.token_status_lbl.setWordWrap(True)
        token_status_wrap = QWidget(content)
        token_status_layout = QVBoxLayout(token_status_wrap)
        token_status_layout.setContentsMargins(6, 0, 6, 4)
        token_status_layout.addWidget(self.token_status_lbl)
        form.addWidget(token_status_wrap)

        pair_row = QWidget(content)
        pair_layout = QHBoxLayout(pair_row)
        pair_layout.setContentsMargins(0, 0, 0, 0)
        pair_layout.setSpacing(6)
        self.pair_status_lbl = CaptionLabel("尚未配对", pair_row)
        self.pair_status_lbl.setWordWrap(True)
        self.btn_pair = PushButton("首次配对", pair_row)
        self.btn_pair.setToolTip("生成配对码；在远端 Agent 控制台确认后自动保存本机凭据")
        self.btn_pair.clicked.connect(self._pair_clicked)
        pair_layout.addWidget(self.pair_status_lbl, 1)
        pair_layout.addWidget(self.btn_pair)
        form.addWidget(
            self._row(
                "首次配对",
                "点击后记住配对码，在远端 Agent 控制台核对相同配对码并按 y 允许；成功后令牌安全保存在本机，后续无需再输入。",
                pair_row,
                content,
            )
        )
        return self._finish_page(scroll, form)

    def _build_task_page(self) -> ScrollArea:
        scroll, form, content = self._new_scroll_page()
        form.addWidget(
            self._page_header(
                "任务选项",
                "决定远端执行哪一类任务，以及运行时使用的规划模式、环境与档位。保存不会启动任务。",
                content,
            )
        )
        self.combo_task = ComboBox(content)
        self.combo_task.addItems(TASK_KIND_LABELS)
        self.combo_task.setMinimumWidth(280)
        form.addWidget(
            self._row("任务类型", "选择远端要执行的任务。", self.combo_task, content)
        )

        self.combo_plan = ComboBox(content)
        self.combo_plan.addItems(PLAN_MODE_LABELS)
        self.combo_plan.setMinimumWidth(280)
        form.addWidget(
            self._row("规划模式", "联机模式实时计算最优时薪；静态模式使用制造队列配置。", self.combo_plan, content)
        )

        self.combo_env = ComboBox(content)
        self.combo_env.addItems(ENV_LABELS)
        self.combo_env.setMinimumWidth(220)
        form.addWidget(self._row("运行环境", "prod 为正式后台；dev 仅开发调试使用。", self.combo_env, content))

        self.combo_level = ComboBox(content)
        self.combo_level.addItems(LEVEL_LABELS)
        self.combo_level.setFixedWidth(130)
        form.addWidget(self._row("收益档位", "传给 runner 的 --level 参数。", self.combo_level, content))

        divider = self._divider(content)
        form.addSpacing(6)
        form.addWidget(divider)
        form.addSpacing(6)
        self.task_summary_lbl = CaptionLabel("", content)
        self.task_summary_lbl.setWordWrap(True)
        self.task_summary_lbl.setStyleSheet(
            f"color: {self._accent_text_color()}; font-weight: 600; padding: 4px 6px;"
        )
        form.addWidget(self.task_summary_lbl)
        hint = CaptionLabel(
            "「保存任务设置」只写入本机配置；要现在执行，请点击右下角「启动远端任务」。",
            content,
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {self._palette['muted']}; padding: 0 6px;")
        form.addWidget(hint)
        return self._finish_page(scroll, form)

    def _build_automation_page(self) -> ScrollArea:
        scroll, form, content = self._new_scroll_page()
        form.addWidget(
            self._page_header(
                "自动化与等待",
                "设置任务等待时的退游/唤醒策略、保活心跳、满仓复检与通知。",
                content,
            )
        )
        form.addWidget(self._group_header("退游与唤醒", content))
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

        form.addSpacing(4)
        form.addWidget(self._divider(content))
        form.addWidget(self._group_header("保活与通知", content))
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
        self.edit_webhook.setMinimumWidth(350)
        form.addWidget(
            self._row("任务通知 Webhook", "对应 notify_webhook_url；留空表示不发通知。", self.edit_webhook, content)
        )
        return self._finish_page(scroll, form)

    def _build_queue_page(self) -> ScrollArea:
        scroll, form, content = self._new_scroll_page()
        form.addWidget(
            self._page_header(
                "制造队列",
                "静态队列模式下各制造台要制造的物品。每行一个“物品名称 | 数量”，-1 表示无限，最多 200 项。",
                content,
            )
        )
        self.queue_edits: dict[str, QPlainTextEdit] = {}
        for dep, title_text in DEPT_TITLES.items():
            edit = QPlainTextEdit(content)
            edit.setPlaceholderText("每行一个：物品名称 | 数量（-1 表示无限）")
            edit.setFixedHeight(70)
            edit.setMinimumWidth(340)
            self.queue_edits[dep] = edit
            form.addWidget(self._row(title_text, DEPT_DESCRIPTIONS[dep], edit, content))
        return self._finish_page(scroll, form)

    def _build_connection_action_bar(self) -> QWidget:
        bar = QWidget(self)
        bar.setObjectName("remoteConnectionBar")
        layout = QVBoxLayout(bar)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.conn_save_state_lbl = CaptionLabel("", bar)
        self.btn_save_connection = PrimaryPushButton(FluentIcon.SAVE, "保存连接设置", bar)
        self.btn_test = PushButton(FluentIcon.CONNECT, "测试连通性", bar)
        self.btn_save_connection.setToolTip("保存 URL、证书指纹/CA 到本机，并切换到远端模式；不会启动任务")
        self.btn_save_connection.clicked.connect(self._on_save_connection_clicked)
        self.btn_test.clicked.connect(self._test_connection)
        row.addWidget(self.conn_save_state_lbl, 1)
        row.addWidget(self.btn_test, 0)
        row.addWidget(self.btn_save_connection, 0)
        layout.addLayout(row)
        self.test_lbl = CaptionLabel("尚未测试", bar)
        self.test_lbl.setWordWrap(True)
        self.test_lbl.setStyleSheet(f"color: {self._palette['muted']};")
        layout.addWidget(self.test_lbl)
        return bar

    def _build_task_action_bar(self) -> QWidget:
        bar = QWidget(self)
        bar.setObjectName("remoteTaskBar")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.task_save_state_lbl = CaptionLabel("", bar)
        self.btn_save_task = PrimaryPushButton(FluentIcon.SAVE, "保存任务设置", bar)
        self.btn_save_task.setToolTip("只保存任务选项、自动化参数与制造队列到本机，不会启动任务")
        self.btn_save_task.clicked.connect(self._on_save_task_clicked)
        layout.addWidget(self.task_save_state_lbl, 1)
        layout.addWidget(self.btn_save_task, 0)
        return bar

    def _build_receipts_panel(self) -> QFrame:
        panel = QFrame(self)
        panel.setObjectName("remoteReceiptsPanel")
        panel_bg = "#10151B" if self._dark else "#FFFFFF"
        border = self._palette["subtle_border"]
        panel.setStyleSheet(
            f"QFrame#remoteReceiptsPanel {{ background: {panel_bg}; "
            f"border: 1px solid {border}; border-radius: 10px; }}"
        )
        panel.setFixedHeight(126)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.addWidget(StrongBodyLabel("执行回执", panel))
        header.addStretch(1)
        receipt_hint = CaptionLabel("最近 100 条启动回执", panel)
        receipt_hint.setStyleSheet(f"color: {self._palette['muted']};")
        header.addWidget(receipt_hint)
        layout.addLayout(header)
        self.receipt_view = QPlainTextEdit(panel)
        self.receipt_view.setReadOnly(True)
        self.receipt_view.setFixedHeight(72)
        self.receipt_view.setPlaceholderText("暂无远端回执")
        font = QFont("Consolas")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSize(9)
        self.receipt_view.setFont(font)
        self.receipt_view.setStyleSheet(
            f"QPlainTextEdit {{ background: {self._palette['log_bg']}; "
            f"color: {self._palette['log_fg']}; border: 1px solid {border}; "
            "border-radius: 6px; padding: 5px 7px; }"
        )
        layout.addWidget(self.receipt_view, 1)
        return panel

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

    def _accent_text_color(self) -> str:
        return "#5EEAD4" if self._dark else "#047857"

    def _success_text_color(self) -> str:
        return "#34D399" if self._dark else "#047857"

    def _warning_text_color(self) -> str:
        return "#F59E0B" if self._dark else "#B45309"

    def _error_text_color(self) -> str:
        return "#F87171" if self._dark else "#B91C1C"

    def _set_page(self, index: int) -> None:
        if index < 0 or index >= len(self.nav_buttons):
            return
        self.page_stack.setCurrentIndex(index)
        for i, button in enumerate(self.nav_buttons):
            button.setChecked(i == index)
        self.connection_action_bar.setVisible(index == 0)
        self.task_action_bar.setVisible(index != 0)

    def _set_connection_badge(self, text: str, kind: str) -> None:
        self._connection_badge_kind = kind
        if self._dark:
            colors = {
                "idle": ("rgba(148,163,184,0.16)", "#CBD5E1", "rgba(148,163,184,0.32)"),
                "testing": ("rgba(245,158,11,0.16)", "#FCD34D", "rgba(245,158,11,0.36)"),
                "ok": ("rgba(52,211,153,0.16)", "#6EE7B7", "rgba(52,211,153,0.36)"),
                "error": ("rgba(248,113,113,0.16)", "#FCA5A5", "rgba(248,113,113,0.36)"),
            }
        else:
            colors = {
                "idle": ("rgba(100,116,139,0.12)", "#475569", "rgba(100,116,139,0.25)"),
                "testing": ("rgba(245,158,11,0.14)", "#B45309", "rgba(245,158,11,0.30)"),
                "ok": ("rgba(16,185,129,0.14)", "#047857", "rgba(16,185,129,0.30)"),
                "error": ("rgba(239,68,68,0.12)", "#B91C1C", "rgba(239,68,68,0.28)"),
            }
        bg, fg, border = colors.get(kind, colors["idle"])
        self.connection_badge.setText(text)
        self.connection_badge.setStyleSheet(badge_stylesheet(bg, fg, border))

    def _set_notice(
        self,
        text: str,
        error: bool = False,
        success: bool = False,
        warning: bool = False,
    ) -> None:
        value = str(text or "").strip()
        self.notice_lbl.setText(value)
        self.notice_lbl.setVisible(bool(value))
        if error:
            color = self._error_text_color()
            bg = "rgba(248,113,113,0.10)" if self._dark else "rgba(239,68,68,0.08)"
        elif success:
            color = self._success_text_color()
            bg = "rgba(52,211,153,0.10)" if self._dark else "rgba(16,185,129,0.08)"
        elif warning:
            color = self._warning_text_color()
            bg = "rgba(245,158,11,0.10)" if self._dark else "rgba(245,158,11,0.08)"
        else:
            color = self._palette["muted"]
            bg = "rgba(255,255,255,0.04)" if self._dark else "rgba(15,23,42,0.04)"
        self.notice_lbl.setStyleSheet(
            f"color: {color}; background: {bg}; border-radius: 6px; padding: 7px 10px;"
        )

    def _apply_save_state_label(
        self, label: CaptionLabel, dirty: bool, saved: bool
    ) -> None:
        if dirty:
            label.setText("● 有未保存的修改")
            label.setStyleSheet(f"color: {self._warning_text_color()};")
        elif saved:
            label.setText("✓ 已保存到本机")
            label.setStyleSheet(f"color: {self._success_text_color()};")
        else:
            label.setText("")
            label.setStyleSheet(f"color: {self._palette['muted']};")

    def _update_save_state_labels(self) -> None:
        self._apply_save_state_label(
            self.conn_save_state_lbl, self._connection_dirty, self._connection_saved
        )
        self._apply_save_state_label(
            self.task_save_state_lbl, self._task_dirty, self._task_saved
        )

    def _mark_connection_dirty(self, *_args: Any) -> None:
        if self._closing:
            return
        self._connection_dirty = True
        self._update_save_state_labels()
        if self._connection_badge_kind in ("ok", "error", "testing"):
            self._set_connection_badge("尚未测试", "idle")

    def _mark_task_dirty(self, *_args: Any) -> None:
        if self._closing:
            return
        self._task_dirty = True
        self._update_save_state_labels()

    def _on_task_choice_changed(self, *_args: Any) -> None:
        self._mark_task_dirty()
        self._refresh_task_summary()

    def _refresh_task_summary(self) -> None:
        if not hasattr(self, "task_summary_lbl"):
            return
        _task, label, _dry_run = self._task_choice()
        env_name = "dev" if self.combo_env.currentIndex() == 1 else "prod"
        if bool(getattr(self.state, "is_release_mode", False)):
            env_name = "prod"
        level_label = LEVEL_LABELS[self.combo_level.currentIndex()] if 0 <= self.combo_level.currentIndex() < len(LEVEL_LABELS) else "全部"
        self.task_summary_lbl.setText(
            f"即将下发：{label}  ·  环境 {env_name}  ·  {level_label}"
        )

    def _populate_from_state(self) -> None:
        settings = getattr(self.state, "gui_settings", {}) or {}
        ucfg = self.state.get_user_config() or {}

        self.edit_url.setText(str(settings.get("remote_agent_url", "") or ""))
        self.edit_fingerprint.setText(
            str(settings.get("remote_agent_fingerprint", "") or "")
        )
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

        try:
            task_kind = int(settings.get("remote_task_kind", 0))
        except (TypeError, ValueError):
            task_kind = 0
        if 0 <= task_kind < len(TASK_KIND_LABELS):
            self.combo_task.setCurrentIndex(task_kind)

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
        for edit in (self.edit_url, self.edit_fingerprint, self.edit_ca, self.edit_token):
            edit.textChanged.connect(self._mark_connection_dirty)
        self.edit_url.textChanged.connect(self._refresh_token_status)

        for combo in (self.combo_task, self.combo_plan, self.combo_env, self.combo_level):
            combo.currentIndexChanged.connect(self._on_task_choice_changed)
        for spin in (
            self.spin_exit_min,
            self.spin_wake_lead,
            self.spin_keepalive,
            self.spin_stash_retry,
        ):
            spin.valueChanged.connect(self._mark_task_dirty)
        self.sw_auto_exit.checkedChanged.connect(self._mark_task_dirty)
        self.edit_webhook.textChanged.connect(self._mark_task_dirty)
        for edit in self.queue_edits.values():
            edit.textChanged.connect(self._mark_task_dirty)

        receipts_sig = getattr(self.state, "remote_receipts_changed", None)
        if receipts_sig is not None:
            receipts_sig.connect(self._refresh_receipts)
        # state._set_remote_status 每次都会同时发 remote_receipts_changed；
        # 不再额外订阅 remote_status_changed，避免每条回执刷新两次文本框。
        task_sig = getattr(self.state, "task_state_changed", None)
        if task_sig is not None:
            task_sig.connect(lambda _running, _label: self._refresh_start_button())

    # ---------- 令牌 / 连通性 ----------

    def _saved_token_for_url(self, url: str) -> str:
        try:
            return CredentialStore().get(url) or ""
        except Exception:
            return ""

    def _refresh_token_status(self) -> None:
        env_token = os.environ.get("DFMAA_AGENT_TOKEN", "").strip()
        url = self.edit_url.text().strip()
        saved = self._saved_token_for_url(url) if url else ""
        if env_token and len(env_token) < 24:
            text, color = "环境变量令牌长度不足 24 位；可删除该变量后使用已配对凭据", self._error_text_color()
        elif env_token:
            text, color = "当前进程已设置旧版令牌（不显示内容），优先于本机凭据", self._success_text_color()
        elif saved:
            text, color = "本机已保存该地址的配对凭据（不显示内容），无需设置环境变量", self._success_text_color()
        else:
            text, color = "尚未配对：填写 URL 后点击「首次配对」", self._warning_text_color()
        self.token_status_lbl.setText(text)
        self.token_status_lbl.setStyleSheet(f"color: {color};")
        if hasattr(self, "pair_status_lbl"):
            if saved:
                self.pair_status_lbl.setText("已配对并保存本机凭据")
            elif env_token:
                self.pair_status_lbl.setText("当前使用旧版环境变量令牌")
            elif self._pair_worker is None or not self._pair_worker.isRunning():
                self.pair_status_lbl.setText("尚未配对")

    def _pair_clicked(self) -> None:
        if self._pair_worker is not None and self._pair_worker.isRunning():
            return
        try:
            url, ca, fp = self._validated_connection_fields()
            self._save_connection_fields()
        except ValueError as exc:
            self._set_notice(str(exc), True)
            return
        except Exception as exc:
            self._set_notice(f"保存连接配置失败：{exc}", True)
            return
        pair_code = generate_pair_code()
        worker = RemotePairWorker(
            url,
            ca_file=ca or None,
            fingerprint=fp or None,
            device_name=socket.gethostname(),
            pair_code=pair_code,
            parent=self,
        )
        self._pair_worker = worker
        worker.result_ready.connect(self._on_pair_ready)
        worker.failed.connect(self._on_pair_failed)
        worker.finished.connect(self._on_pair_finished)
        self.btn_pair.setEnabled(False)
        self.btn_pair.setText("等待远端确认…")
        self.pair_status_lbl.setText(f"配对码：{pair_code}（请在远端 Agent 控制台确认）")
        self._set_notice(
            f"已发起配对，配对码 {pair_code}。请在远端 Agent 控制台核对设备名与相同配对码，输入 y 允许。"
        )
        worker.start()

    def _on_pair_ready(self, result: Any) -> None:
        if self._closing:
            return
        token = result.get("token") if isinstance(result, dict) else ""
        url = self.edit_url.text().strip()
        try:
            CredentialStore().save(url, str(token or ""))
        except Exception as exc:
            self._set_notice(f"配对成功但保存本机凭据失败：{exc}", True)
            return
        # 配对成功后使用新凭据；移除旧版环境变量覆盖，避免继续使用旧令牌。
        os.environ.pop("DFMAA_AGENT_TOKEN", None)
        self.edit_token.blockSignals(True)
        self.edit_token.clear()
        self.edit_token.blockSignals(False)
        self._refresh_token_status()
        self._set_notice(
            "配对成功，已安全保存本机凭据。现在可直接点击「测试连接」或「启动远端任务」。",
            success=True,
        )

    def _on_pair_failed(self, message: str, code: str = "") -> None:
        if self._closing:
            return
        self._set_notice(f"配对失败：{message}", True)
        self._refresh_token_status()

    def _on_pair_finished(self) -> None:
        self._pair_worker = None
        if not self._closing:
            self.btn_pair.setEnabled(True)
            self.btn_pair.setText("首次配对")

    def _shutdown_pair_worker(self) -> None:
        worker = self._pair_worker
        self._pair_worker = None
        if worker is None:
            return
        for signal_name, slot in (
            ("result_ready", self._on_pair_ready),
            ("failed", self._on_pair_failed),
            ("finished", self._on_pair_finished),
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

    def apply_pending_token(self) -> bool:
        raw = self.edit_token.text().strip()
        if not raw:
            return True
        if len(raw) < 24:
            self._set_notice("远端令牌至少需要 24 个字符，未应用。", True)
            return False
        os.environ["DFMAA_AGENT_TOKEN"] = raw
        self.edit_token.blockSignals(True)
        self.edit_token.clear()
        self.edit_token.blockSignals(False)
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
            if self.edit_fingerprint.text().strip():
                self.edit_fingerprint.clear()

    def _fetch_fingerprint(self) -> None:
        if self._fingerprint_worker is not None and self._fingerprint_worker.isRunning():
            return
        url = self.edit_url.text().strip()
        if not url:
            self._set_notice("请先填写远端 Agent URL，再读取证书指纹。", True)
            return
        try:
            RemoteAgentClient(url, VALIDATION_TOKEN)
        except ValueError as exc:
            self._set_notice(str(exc), True)
            return
        if url.lower().startswith("http://"):
            self._set_notice(
                "回环 HTTP 连接不启用证书指纹；只有 https:// 地址才需要读取证书指纹。",
                True,
            )
            return
        worker = RemoteFingerprintWorker(url, timeout=10.0, parent=self)
        self._fingerprint_worker = worker
        worker.result_ready.connect(self._on_fingerprint_ready)
        worker.failed.connect(self._on_fingerprint_failed)
        worker.finished.connect(self._on_fingerprint_finished)
        self.btn_fetch_fingerprint.setEnabled(False)
        self.btn_fetch_fingerprint.setText("读取中…")
        self._set_notice("正在读取远端证书指纹（不会发送令牌）…")
        worker.start()

    def _confirm_fingerprint(self, url: str, fingerprint: str) -> bool:
        settings = getattr(self.state, "gui_settings", {}) or {}
        saved = str(settings.get("remote_agent_fingerprint", "") or "").strip()
        changed_note = ""
        if saved:
            try:
                if normalize_fingerprint(saved) != fingerprint:
                    changed_note = "\n\n注意：本机已保存的证书指纹与此不同。"
            except ValueError:
                changed_note = "\n\n注意：本机原来保存的证书指纹格式无效。"
        box = QMessageBox(self)
        box.setWindowTitle("确认远端证书指纹")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(
            "请与远端 Agent 启动终端打印的「TLS 证书指纹（SHA-256）」逐段核对：\n\n"
            f"{fingerprint}\n\n目标：{url}{changed_note}\n\n"
            "只有完全一致时才点击「信任并填入」。"
        )
        trust_button = box.addButton("信任并填入", QMessageBox.ButtonRole.AcceptRole)
        cancel_button = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel_button)
        box.setEscapeButton(cancel_button)
        box.exec()
        return box.clickedButton() is trust_button

    def _on_fingerprint_ready(self, fingerprint: str) -> None:
        if self._closing:
            return
        try:
            normalized = normalize_fingerprint(fingerprint)
        except ValueError as exc:
            self._set_notice(str(exc), True)
            return
        url = self.edit_url.text().strip()
        if not self._confirm_fingerprint(url, normalized):
            self._set_notice("已取消信任该证书指纹，未修改当前设置。", warning=True)
            return
        cleared_ca = bool(self.edit_ca.text().strip())
        self.edit_fingerprint.setText(normalized)
        if cleared_ca:
            self.edit_ca.clear()
        suffix = "（已清空根证书，二选一）" if cleared_ca else ""
        self._set_notice(
            f"已填入并固定远端证书指纹{suffix}；请点击「保存连接设置」保存。",
            success=True,
        )

    def _on_fingerprint_failed(self, message: str) -> None:
        if self._closing:
            return
        self._set_notice(f"读取远端证书指纹失败：{message}", True)

    def _on_fingerprint_finished(self) -> None:
        self._fingerprint_worker = None
        if not self._closing:
            self.btn_fetch_fingerprint.setEnabled(True)
            self.btn_fetch_fingerprint.setText("读取指纹")

    def _shutdown_fingerprint_worker(self) -> None:
        worker = self._fingerprint_worker
        self._fingerprint_worker = None
        if worker is None:
            return
        for signal_name, slot in (
            ("result_ready", self._on_fingerprint_ready),
            ("failed", self._on_fingerprint_failed),
            ("finished", self._on_fingerprint_finished),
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

    # ---------- 连接设置保存 / 测试 ----------

    def _validated_connection_fields(self) -> tuple[str, str, str]:
        url = self.edit_url.text().strip()
        ca = self.edit_ca.text().strip()
        fp_raw = self.edit_fingerprint.text().strip()
        if not url:
            raise ValueError("请填写远端 Agent URL")
        if fp_raw:
            try:
                fp = normalize_fingerprint(fp_raw)
            except ValueError as exc:
                raise ValueError(str(exc)) from None
        else:
            fp = ""
        if ca and fp:
            raise ValueError(
                "证书指纹与根证书只能填写一种；请清空其中一个（推荐使用证书指纹）。"
            )
        # 复用客户端的 URL/证书指纹校验（scheme、主机、回环 HTTP 限制等）；
        # 这里不加载 CA 文件，文件有效性由连通性测试/启动阶段校验并显示错误。
        try:
            RemoteAgentClient(url, VALIDATION_TOKEN, fingerprint=fp or None)
        except ValueError as exc:
            raise ValueError(str(exc)) from None
        return url, ca, fp

    def _connection_updates(self, url: str, ca: str, fp: str) -> dict[str, Any]:
        return {
            "run_mode": "remote",
            "remote_agent_url": url,
            "remote_agent_ca_file": ca,
            "remote_agent_fingerprint": fp,
        }

    def _task_updates(self) -> dict[str, Any]:
        env_name = "dev" if self.combo_env.currentIndex() == 1 else "prod"
        if bool(getattr(self.state, "is_release_mode", False)):
            env_name = "prod"
        return {
            "plan_mode": "profit" if self.combo_plan.currentIndex() == 0 else "queue",
            "env": env_name,
            "profit_level": LEVEL_VALUES[self.combo_level.currentIndex()],
            "remote_task_kind": int(self.combo_task.currentIndex()),
        }

    def _mark_connection_saved(self) -> None:
        self._connection_dirty = False
        self._connection_saved = True
        self._update_save_state_labels()

    def _mark_task_saved(self) -> None:
        self._task_dirty = False
        self._task_saved = True
        self._update_save_state_labels()

    def _save_connection_fields(self) -> dict[str, Any]:
        url, ca, fp = self._validated_connection_fields()
        if self.edit_fingerprint.text().strip() != fp:
            self.edit_fingerprint.setText(fp)
        updates = self._connection_updates(url, ca, fp)
        self.state.save_gui_settings(updates)
        self._mark_connection_saved()
        return updates

    def _on_save_connection_clicked(self) -> None:
        self.save_connection_settings()

    def save_connection_settings(self) -> bool:
        """校验并保存 URL/证书指纹/CA 到本机，切换到远端模式；令牌只应用到当前进程。"""
        if not self.apply_pending_token():
            return False
        try:
            updates = self._save_connection_fields()
        except ValueError as exc:
            self._set_notice(str(exc), True)
            return False
        except Exception as exc:
            self._set_notice(f"保存连接设置失败：{exc}", True)
            return False

        url = str(updates.get("remote_agent_url") or "")
        ca = str(updates.get("remote_agent_ca_file") or "")
        fp = str(updates.get("remote_agent_fingerprint") or "")
        missing_ca = bool(ca and not Path(ca).is_file())
        token = os.environ.get("DFMAA_AGENT_TOKEN", "").strip() or self._saved_token_for_url(url)
        if missing_ca:
            self._set_notice(
                f"连接设置已保存，但根证书文件不存在：{ca}。连通性测试与启动可能失败。",
                warning=True,
            )
        elif url.lower().startswith("https://") and not fp and not ca:
            self._set_notice(
                "连接设置已保存到本机。尚未固定证书指纹：当前使用系统 CA 校验；"
                "若远端为自签证书，请先点击「读取指纹」核对并保存。",
                warning=True,
            )
        elif not token:
            self._set_notice(
                "连接设置已保存到本机，但尚未配对或保存凭据；请点击「首次配对」。",
                warning=True,
            )
        elif len(token) < 24:
            self._set_notice(
                "连接设置已保存到本机，但当前令牌长度不足 24 位。",
                warning=True,
            )
        else:
            self._set_notice("连接设置已保存到本机。", success=True)
        return True

    def _test_connection(self) -> None:
        if self._test_worker is not None and self._test_worker.isRunning():
            return
        if not self.apply_pending_token():
            return
        try:
            self._save_connection_fields()
        except ValueError as exc:
            self._set_connection_badge("配置无效", "error")
            self.test_lbl.setStyleSheet(f"color: {self._error_text_color()};")
            self.test_lbl.setText(str(exc))
            self._set_notice(str(exc), True)
            return
        except Exception as exc:
            self._set_notice(f"保存连接配置失败：{exc}", True)
            return
        self.btn_test.setEnabled(False)
        self.test_lbl.setStyleSheet(f"color: {self._palette['muted']};")
        self.test_lbl.setText("正在测试连接…")
        self._set_connection_badge("测试中…", "testing")
        worker = RemoteConnectivityWorker(dict(self.state.gui_settings), parent=self)
        self._test_worker = worker
        worker.result_ready.connect(self._on_test_result)
        worker.finished.connect(self._on_test_finished)
        worker.start()

    def _on_test_result(self, result: RemoteConnectivityResult) -> None:
        if self._closing:
            return
        if result.ok:
            color = self._success_text_color()
            self._set_connection_badge("已连接", "ok")
        else:
            color = self._error_text_color()
            self._set_connection_badge("连接失败", "error")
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

    # ---------- 任务设置保存 / 启动 / 回执 ----------

    def _validated_task_config(self) -> dict[str, Any]:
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
            raise ValueError(str(exc)) from None
        return validate_task_config(task_config)

    def _collect_task_config(self) -> dict[str, Any] | None:
        try:
            return self._validated_task_config()
        except ValueError as exc:
            self._set_notice(str(exc), True)
            return None

    def _on_save_task_clicked(self) -> None:
        self.save_task_settings()

    def save_task_settings(self) -> bool:
        """校验并保存任务选项与 10 项任务配置到本机，不向远端下发。"""
        try:
            task_config = self._validated_task_config()
        except ValueError as exc:
            self._set_notice(str(exc), True)
            return False
        try:
            self.state.save_gui_settings(self._task_updates())
            self.state.save_user_config_fields(task_config)
        except Exception as exc:
            self._set_notice(f"保存任务设置失败：{exc}", True)
            return False
        self._mark_task_saved()
        self._set_notice(
            "任务设置已保存到本机（任务选项、自动化参数与制造队列）。尚未启动远端任务。",
            success=True,
        )
        return True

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
        try:
            url, ca, fp = self._validated_connection_fields()
        except ValueError as exc:
            self._set_notice(str(exc), True)
            return
        pending_token = self.edit_token.text().strip()
        if not pending_token and not self._saved_token_for_url(url):
            env_token = os.environ.get("DFMAA_AGENT_TOKEN", "").strip()
            if not env_token:
                self._set_notice("尚未配对或保存凭据：请先点击「首次配对」。", True)
                return
        task_config = self._collect_task_config()
        if task_config is None:
            return
        gui_updates = {
            **self._connection_updates(url, ca, fp),
            **self._task_updates(),
        }
        try:
            self.state.save_gui_settings(gui_updates)
            self.state.save_user_config_fields(task_config)
        except Exception as exc:
            self._set_notice(f"保存配置失败：{exc}", True)
            return
        self._mark_connection_saved()
        self._mark_task_saved()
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
        self._shutdown_fingerprint_worker()
        self._shutdown_pair_worker()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._closing = True
        self._shutdown_test_worker()
        self._shutdown_fingerprint_worker()
        self._shutdown_pair_worker()
        super().closeEvent(event)
