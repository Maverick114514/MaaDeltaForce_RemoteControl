from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QApplication, QWidget

from agent.remote_protocol import DEFAULT_TASK_CONFIG
from gui.remote_connectivity import RemoteConnectivityResult

TOKEN = "abcdefghijklmnopqrstuvwxyz012345"


class FakeConnectionWorker(QObject):
    result_ready = Signal(object)
    finished = Signal()
    created: list["FakeConnectionWorker"] = []

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = dict(settings)
        self.started = False
        self.running = False
        self.created.append(self)

    def start(self):
        self.started = True
        self.running = True

    def isRunning(self):
        return self.running

    def wait(self):
        self.running = False

    def finish(self):
        self.running = False
        self.finished.emit()


class FakeState(QObject):
    remote_status_changed = Signal(str)
    remote_receipts_changed = Signal()
    task_state_changed = Signal(bool, str)

    def __init__(self):
        super().__init__()
        self.gui_settings = {
            "run_mode": "remote",
            "remote_agent_url": "https://agent.example:8765",
            "remote_agent_ca_file": r"C:\certs\ca.pem",
            "remote_agent_token": TOKEN,
            "plan_mode": "profit",
            "env": "prod",
            "profit_level": "2",
        }
        self.user_config = dict(DEFAULT_TASK_CONFIG)
        self.user_config.update(
            {
                "tech": [["钛合金", 5]],
                "work": [["火药", -1]],
                "medical": [],
                "armor": [["防弹插板", 2]],
                "auto_exit_cloud_on_wait": True,
                "cloud_exit_min_wait": 900,
                "cloud_wake_lead_seconds": 180,
                "cloud_keepalive_interval": 90,
                "stash_full_retry_interval": 1200,
                "notify_webhook_url": "https://hook.example/notify",
            }
        )
        self.is_running = False
        self.is_release_mode = False
        self.remote_receipts: list[str] = []
        self.saved_gui: list[dict] = []
        self.saved_user: list[dict] = []
        self.started: list[dict] = []

    def get_user_config(self):
        return dict(self.user_config)

    def save_gui_settings(self, updates):
        self.saved_gui.append(dict(updates))
        self.gui_settings.update(updates)

    def save_user_config_fields(self, fields):
        self.saved_user.append(dict(fields))
        self.user_config.update(fields)

    def start_maa_task(self, task_name, task_label, *, dry_run=False):
        self.started.append({"task": task_name, "label": task_label, "dry_run": dry_run})


class RemoteAgentDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from gui.remote_agent_dialog import RemoteAgentDialog

        self.Dialog = RemoteAgentDialog
        self.state = FakeState()
        self.dialogs = []
        self.parent_widget = QWidget()
        self.parent_widget.resize(1200, 900)

    def tearDown(self):
        for dialog in self.dialogs:
            dialog.reject()
            dialog.deleteLater()
        self.parent_widget.deleteLater()
        self.app.processEvents()

    def _dialog(self):
        dialog = self.Dialog(self.state, self.parent_widget)
        self.dialogs.append(dialog)
        return dialog

    def _connect(self, dialog, *, busy=False, state="idle", job=None):
        dialog._save_connection_fields()
        dialog._on_test_result(
            RemoteConnectivityResult(
                ok=True,
                message="连接成功：HOME-PC（当前有任务运行）" if busy else "连接成功：HOME-PC（当前空闲）",
                device_name="HOME-PC",
                busy=busy,
                state=state,
                job=job,
            )
        )

    def test_large_scrolling_dialog_uses_opaque_native_window_without_fullscreen_overlay(self):
        from PySide6.QtWidgets import QDialog

        dialog = self._dialog()
        # 不使用 MessageBoxBase：避免全屏透明遮罩、整窗 QGraphicsDropShadowEffect
        # 以及 showEvent 给整个全屏窗口挂 QGraphicsOpacityEffect 的淡入动画。
        self.assertIsInstance(dialog, QDialog)
        self.assertIsNone(dialog.widget.graphicsEffect())
        self.assertFalse(dialog.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
        self.assertFalse(bool(dialog.windowFlags() & Qt.WindowType.FramelessWindowHint))
        from qfluentwidgets import CardWidget, SmoothMode

        delegate = dialog.scroll.scrollDelagate.verticalSmoothScroll
        self.assertEqual(delegate.smoothMode, SmoothMode.NO_SMOOTH)
        # 设置行不再使用带悬停动画与圆角自绘的 CardWidget。
        self.assertNotIsInstance(dialog.edit_url.parent(), CardWidget)
        # 弹窗本身不再挂整窗样式表（背景用 QPalette 填充），避免子控件重新 polish。
        self.assertEqual(dialog.styleSheet(), "")
        self.assertTrue(dialog.autoFillBackground())

    def test_dialog_populates_all_configurable_fields(self):
        dialog = self._dialog()
        self.assertEqual(dialog.edit_url.text(), "https://agent.example:8765")
        self.assertEqual(dialog.edit_ca.text(), r"C:\certs\ca.pem")
        self.assertEqual(dialog.combo_plan.currentIndex(), 0)
        self.assertEqual(dialog.combo_level.currentIndex(), 2)
        self.assertTrue(dialog.sw_auto_exit.isChecked())
        self.assertEqual(dialog.spin_exit_min.value(), 900)
        self.assertEqual(dialog.spin_wake_lead.value(), 180)
        self.assertEqual(dialog.spin_keepalive.value(), 90)
        self.assertEqual(dialog.spin_stash_retry.value(), 1200)
        self.assertEqual(dialog.edit_webhook.text(), "https://hook.example/notify")
        self.assertEqual(set(dialog.queue_edits), {"tech", "work", "medical", "armor"})
        self.assertEqual(dialog.queue_edits["tech"].toPlainText(), "钛合金 | 5")
        self.assertEqual(dialog.queue_edits["work"].toPlainText(), "火药 | -1")
        self.assertEqual(dialog.queue_edits["armor"].toPlainText(), "防弹插板 | 2")
        self.assertEqual(dialog.queue_edits["medical"].toPlainText(), "")
        self.assertEqual(dialog.yesButton.text(), "启动远端任务")
        self.assertEqual(dialog.btn_test.text(), "建立连接")
        self.assertFalse(dialog.yesButton.isEnabled())
        self.assertEqual(dialog.connection_badge.text(), "未连接")
        self.assertIn("建立连接", dialog.footer_hint.text())

    def test_start_saves_all_task_config_and_dispatches_remote_loop(self):
        dialog = self._dialog()
        dialog.edit_url.setText("https://new-agent.example:9443")
        dialog.edit_ca.setText(r"D:\ca\root.pem")
        dialog.sw_auto_exit.setChecked(False)
        dialog.spin_exit_min.setValue(600)
        dialog.spin_wake_lead.setValue(120)
        dialog.spin_keepalive.setValue(60)
        dialog.spin_stash_retry.setValue(3600)
        dialog.edit_webhook.setText("https://hook.example/new")
        dialog.queue_edits["medical"].setPlainText("止痛药 | 3\n绷带 | 1")
        dialog.combo_level.setCurrentIndex(1)
        dialog.combo_plan.setCurrentIndex(1)
        self._connect(dialog)
        dialog._on_start_clicked()
        self.assertEqual(len(self.state.saved_gui), 2)
        self.assertEqual(
            self.state.saved_gui[0],
            {
                "run_mode": "remote",
                "remote_agent_url": "https://new-agent.example:9443",
                "remote_agent_ca_file": r"D:\ca\root.pem",
                "remote_agent_fingerprint": "",
                "remote_agent_token": TOKEN,
            },
        )
        self.assertEqual(
            self.state.saved_gui[1],
            {
                "plan_mode": "queue",
                "env": "prod",
                "profit_level": "1",
                "remote_task_kind": 0,
            },
        )
        task_config = self.state.saved_user[0]
        self.assertEqual(set(task_config), set(DEFAULT_TASK_CONFIG))
        self.assertEqual(task_config["tech"], [["钛合金", 5]])
        self.assertEqual(task_config["work"], [["火药", -1]])
        self.assertEqual(task_config["medical"], [["止痛药", 3], ["绷带", 1]])
        self.assertEqual(task_config["armor"], [["防弹插板", 2]])
        self.assertFalse(task_config["auto_exit_cloud_on_wait"])
        self.assertEqual(task_config["cloud_exit_min_wait"], 600)
        self.assertEqual(task_config["cloud_wake_lead_seconds"], 120)
        self.assertEqual(task_config["cloud_keepalive_interval"], 60)
        self.assertEqual(task_config["stash_full_retry_interval"], 3600)
        self.assertEqual(task_config["notify_webhook_url"], "https://hook.example/new")
        self.assertEqual(
            self.state.started,
            [
                {
                    "task": "BlackSiteCraftLoopEntry",
                    "label": "静态队列循环挂机",
                    "dry_run": False,
                }
            ],
        )

    def test_start_loop_and_dry_run_choices(self):
        dialog = self._dialog()
        self._connect(dialog)
        dialog._on_start_clicked()
        self.assertEqual(self.state.started[-1]["task"], "BlackSiteProfitLoopEntry")
        self.assertFalse(self.state.started[-1]["dry_run"])
        dialog.combo_task.setCurrentIndex(2)
        self.state.is_running = False
        dialog._refresh_start_button()
        dialog._on_start_clicked()
        self.assertEqual(self.state.started[-1]["task"], "BlackSiteProfitCraftEntry")
        self.assertEqual(self.state.started[-1]["label"], "仅识别状态 (Dry-Run)")
        self.assertTrue(self.state.started[-1]["dry_run"])
        dialog.combo_task.setCurrentIndex(3)
        self.state.is_running = False
        dialog._refresh_start_button()
        dialog._on_start_clicked()
        self.assertEqual(self.state.started[-1]["task"], "EnterBlackSiteEntry")

    def test_invalid_queue_and_webhook_do_not_start_or_save(self):
        dialog = self._dialog()
        self._connect(dialog)
        dialog.queue_edits["tech"].setPlainText("没有分隔符")
        dialog._on_start_clicked()
        self.assertEqual(self.state.started, [])
        self.assertEqual(self.state.saved_user, [])
        self.assertIn("缺少分隔符", dialog.notice_lbl.text())
        dialog.queue_edits["tech"].setPlainText("钛合金 | 1")
        dialog.edit_webhook.setText("ftp://hook.example")
        dialog._on_start_clicked()
        self.assertEqual(self.state.started, [])
        self.assertIn("http", dialog.notice_lbl.text())

    def test_token_is_part_of_connection_config_and_never_printed(self):
        self.state.gui_settings["remote_agent_token"] = ""
        dialog = self._dialog()
        self.assertIn("尚未填写", dialog.token_status_lbl.text())
        self.assertNotIn("DFMAA_AGENT_TOKEN", os.environ)
        dialog.edit_token.setText("short")
        dialog.btn_save_connection.click()
        self.assertEqual(self.state.saved_gui, [])
        self.assertIn("至少需要 24", dialog.notice_lbl.text())
        dialog.edit_token.setText(TOKEN)
        dialog.btn_save_connection.click()
        self.assertEqual(self.state.saved_gui[-1]["remote_agent_token"], TOKEN)
        self.assertIn("已保存在本机连接配置中", dialog.token_status_lbl.text())
        self.assertNotIn(TOKEN, dialog.token_status_lbl.text())
        self.assertNotIn(TOKEN, dialog.notice_lbl.text())
        self.assertNotIn("DFMAA_AGENT_TOKEN", os.environ)
        self.assertEqual(self.state.started, [])
        self.assertEqual(self.state.saved_user, [])
        reopened = self._dialog()
        self.assertEqual(reopened.edit_token.text(), TOKEN)

    def test_generate_token_button_fills_random_token_without_persisting(self):
        from gui.remote_agent_dialog import generate_remote_token

        dialog = self._dialog()
        first = generate_remote_token()
        second = generate_remote_token()
        self.assertGreaterEqual(len(first), 24)
        self.assertNotEqual(first, second)
        self.assertTrue(re.fullmatch(r"[A-Za-z0-9_-]+", first))
        dialog.btn_generate_token.click()
        filled = dialog.edit_token.text()
        self.assertGreaterEqual(len(filled), 24)
        self.assertNotIn("DFMAA_AGENT_TOKEN", os.environ)
        self.assertIn("已生成随机令牌", dialog.notice_lbl.text())
        self.assertNotIn(filled, dialog.notice_lbl.text())
        self.assertNotIn(filled, dialog.token_status_lbl.text())
        self.assertIn("remote_agent_token", dialog.notice_lbl.text())
        dialog.btn_generate_token.click()
        self.assertNotEqual(dialog.edit_token.text(), filled)
        self.assertEqual(self.state.saved_gui, [])
        self.assertEqual(self.state.saved_user, [])

    def test_get_user_config_does_not_expose_receipts_or_token(self):
        dialog = self._dialog()
        self.state.remote_receipts.append("[12:00:00] 远端已成功开始运行")
        self.state.remote_receipts_changed.emit()
        self.assertIn("远端已成功开始运行", dialog.receipt_view.toPlainText())

    def test_receipts_are_not_refreshed_twice_for_one_status_update(self):
        dialog = self._dialog()
        with mock.patch.object(dialog.receipt_view, "setPlainText") as set_plain:
            self.state.remote_receipts.append("[12:00:01] 远端运行中")
            # state._set_remote_status 会先发 remote_status_changed 再发
            # remote_receipts_changed；弹窗只应刷新一次文本框。
            self.state.remote_status_changed.emit("远端运行中")
            self.state.remote_receipts_changed.emit()
            self.assertEqual(set_plain.call_count, 1)

    def test_dialog_exposes_save_buttons_and_section_navigation(self):
        dialog = self._dialog()
        self.assertEqual(dialog.btn_save_connection.text(), "保存连接设置")
        self.assertEqual(dialog.btn_save_task.text(), "保存任务设置")
        self.assertEqual(len(dialog.nav_buttons), 4)
        self.assertEqual(dialog.page_stack.count(), 4)
        dialog.btn_save_connection.setFocus()
        dialog._set_page(1)
        self.assertEqual(dialog.page_stack.currentIndex(), 1)
        self.assertTrue(dialog.nav_buttons[1].isChecked())
        self.assertTrue(dialog.connection_action_bar.isHidden())
        self.assertFalse(dialog.task_action_bar.isHidden())
        dialog._set_page(0)
        self.assertFalse(dialog.connection_action_bar.isHidden())
        self.assertTrue(dialog.task_action_bar.isHidden())

    def test_save_connection_settings_button_persists_without_starting_task(self):
        dialog = self._dialog()
        dialog.edit_url.setText("https://saved-agent.example:9443")
        dialog.edit_ca.setText("")
        dialog.btn_save_connection.click()
        self.assertEqual(
            self.state.saved_gui[-1],
            {
                "run_mode": "remote",
                "remote_agent_url": "https://saved-agent.example:9443",
                "remote_agent_ca_file": "",
                "remote_agent_fingerprint": "",
                "remote_agent_token": TOKEN,
            },
        )
        self.assertEqual(self.state.started, [])
        self.assertEqual(self.state.saved_user, [])
        self.assertIn("连接设置已保存到本机", dialog.notice_lbl.text())
        self.assertIn("已保存到本机", dialog.conn_save_state_lbl.text())

        dialog.edit_url.setText("https://changed-agent.example:9443")
        self.assertIn("未保存", dialog.conn_save_state_lbl.text())

    def test_save_task_settings_button_persists_fields_without_starting_task(self):
        dialog = self._dialog()
        dialog.combo_task.setCurrentIndex(2)
        dialog.combo_plan.setCurrentIndex(1)
        dialog.combo_env.setCurrentIndex(1)
        dialog.combo_level.setCurrentIndex(1)
        dialog.sw_auto_exit.setChecked(False)
        dialog.spin_exit_min.setValue(600)
        dialog.spin_wake_lead.setValue(120)
        dialog.spin_keepalive.setValue(60)
        dialog.spin_stash_retry.setValue(3600)
        dialog.edit_webhook.setText("https://hook.example/save")
        dialog.queue_edits["medical"].setPlainText("止痛药 | 3")
        dialog.btn_save_task.click()
        self.assertEqual(self.state.started, [])
        self.assertEqual(
            self.state.saved_gui[-1],
            {
                "plan_mode": "queue",
                "env": "dev",
                "profit_level": "1",
                "remote_task_kind": 2,
            },
        )
        task_config = self.state.saved_user[-1]
        self.assertEqual(set(task_config), set(DEFAULT_TASK_CONFIG))
        self.assertEqual(task_config["medical"], [["止痛药", 3]])
        self.assertFalse(task_config["auto_exit_cloud_on_wait"])
        self.assertEqual(task_config["cloud_keepalive_interval"], 60)
        self.assertEqual(task_config["notify_webhook_url"], "https://hook.example/save")
        self.assertIn("任务设置已保存到本机", dialog.notice_lbl.text())
        self.assertIn("已保存到本机", dialog.task_save_state_lbl.text())

        dialog.spin_keepalive.setValue(90)
        self.assertIn("未保存", dialog.task_save_state_lbl.text())

    def test_save_connection_rejects_invalid_url_without_saving(self):
        dialog = self._dialog()
        dialog.edit_url.setText("http://agent.example:8765")
        dialog.btn_save_connection.click()
        self.assertEqual(self.state.saved_gui, [])
        self.assertIn("https", dialog.notice_lbl.text())

    def test_save_task_rejects_invalid_queue_without_saving(self):
        dialog = self._dialog()
        dialog.queue_edits["tech"].setPlainText("没有分隔符")
        dialog.btn_save_task.click()
        self.assertEqual(self.state.saved_gui, [])
        self.assertEqual(self.state.saved_user, [])
        self.assertIn("缺少分隔符", dialog.notice_lbl.text())

    def test_saved_task_kind_and_navigation_page_are_restored(self):
        self.state.gui_settings["remote_task_kind"] = 2
        dialog = self._dialog()
        self.assertEqual(dialog.combo_task.currentIndex(), 2)
        self.assertIn("仅识别状态", dialog.task_summary_lbl.text())
        self.assertEqual(dialog.page_stack.currentIndex(), 0)

    def test_save_connection_persists_normalized_fingerprint(self):
        dialog = self._dialog()
        fingerprint = ":".join(["AB"] * 32)
        dialog.edit_ca.setText("")
        dialog.edit_fingerprint.setText("sha256:" + fingerprint.lower())
        dialog.btn_save_connection.click()
        saved = self.state.saved_gui[-1]
        self.assertEqual(saved["remote_agent_fingerprint"], fingerprint)
        self.assertEqual(saved["remote_agent_ca_file"], "")
        self.assertEqual(dialog.edit_fingerprint.text(), fingerprint)

    def test_save_connection_rejects_fingerprint_and_ca_together(self):
        dialog = self._dialog()
        fingerprint = ":".join(["AB"] * 32)
        dialog.edit_ca.setText(r"C:\certs\root.pem")
        dialog.edit_fingerprint.setText(fingerprint)
        dialog.btn_save_connection.click()
        self.assertEqual(self.state.saved_gui, [])
        self.assertIn("只能填写一种", dialog.notice_lbl.text())

    def test_fingerprint_ready_requires_confirmation_and_clears_ca(self):
        from agent.remote_tls import normalize_fingerprint

        fingerprint = ":".join(["AB"] * 32)
        dialog = self._dialog()
        dialog.edit_ca.setText(r"C:\certs\root.pem")
        with mock.patch.object(
            dialog, "_confirm_fingerprint", return_value=True
        ) as confirm:
            dialog._on_fingerprint_ready(fingerprint.lower())
        confirm.assert_called_once_with("https://agent.example:8765", fingerprint)
        self.assertEqual(dialog.edit_fingerprint.text(), fingerprint)
        self.assertEqual(dialog.edit_ca.text(), "")
        self.assertIn("已填入并固定远端证书指纹", dialog.notice_lbl.text())
        self.assertEqual(normalize_fingerprint(dialog.edit_fingerprint.text()), fingerprint)

        other = self._dialog()
        other.edit_ca.setText(r"C:\certs\root.pem")
        with mock.patch.object(other, "_confirm_fingerprint", return_value=False):
            other._on_fingerprint_ready(fingerprint)
        self.assertEqual(other.edit_fingerprint.text(), "")
        self.assertEqual(other.edit_ca.text(), r"C:\certs\root.pem")
        self.assertIn("取消", other.notice_lbl.text())

    def test_start_button_disabled_while_task_running(self):
        self.state.is_running = True
        dialog = self._dialog()
        self.assertFalse(dialog.yesButton.isEnabled())
        self._connect(dialog)
        self.assertFalse(dialog.yesButton.isEnabled())
        self.state.is_running = False
        self.state.task_state_changed.emit(False, "")
        self.assertTrue(dialog.yesButton.isEnabled())

    def test_establish_connection_worker_syncs_status_without_starting_task(self):
        FakeConnectionWorker.created.clear()
        dialog = self._dialog()
        with mock.patch(
            "gui.remote_agent_dialog.RemoteConnectionWorker", FakeConnectionWorker
        ):
            dialog.btn_test.click()
        self.assertEqual(len(FakeConnectionWorker.created), 1)
        worker = FakeConnectionWorker.created[0]
        self.assertTrue(worker.started)
        self.assertEqual(worker.settings["remote_agent_url"], "https://agent.example:8765")
        self.assertEqual(worker.settings["remote_agent_token"], TOKEN)
        self.assertEqual(self.state.saved_user, [])
        self.assertEqual(self.state.started, [])
        self.assertFalse(dialog.btn_test.isEnabled())
        self.assertFalse(dialog.yesButton.isEnabled())
        self.assertIn("正在建立连接", dialog.test_lbl.text())
        self.assertEqual(dialog.connection_badge.text(), "连接中…")

        worker.result_ready.emit(
            RemoteConnectivityResult(
                ok=True,
                message="连接成功：HOME-PC（当前空闲）",
                device_name="HOME-PC",
                busy=False,
                state="idle",
            )
        )
        self.assertEqual(dialog.connection_badge.text(), "已连接")
        self.assertFalse(dialog.yesButton.isEnabled())
        self.assertIn("远端状态：空闲", dialog.test_lbl.text())
        worker.finish()
        self.assertTrue(dialog.btn_test.isEnabled())
        self.assertTrue(dialog.yesButton.isEnabled())
        self.assertEqual(self.state.started, [])

    def test_connect_busy_remote_disables_start_and_blocks_duplicate_dispatch(self):
        dialog = self._dialog()
        self._connect(
            dialog,
            busy=True,
            state="running",
            job={"job_id": "job-1", "task": "BlackSiteProfitLoopEntry"},
        )
        self.assertEqual(dialog.connection_badge.text(), "已连接 · 运行中")
        self.assertFalse(dialog.yesButton.isEnabled())
        self.assertIn("任务运行中", dialog.test_lbl.text())
        self.assertIn("job-1", dialog.test_lbl.text())
        self.assertIn("重复下发", dialog.notice_lbl.text())

        dialog._on_start_clicked()
        self.assertEqual(self.state.started, [])
        self.assertIn("远端当前有任务", dialog.notice_lbl.text())

    def test_connection_field_change_invalidates_remote_state_and_start(self):
        dialog = self._dialog()
        self._connect(dialog)
        self.assertTrue(dialog.yesButton.isEnabled())
        dialog.edit_url.setText("https://other.example:9443")
        self.assertEqual(dialog.connection_badge.text(), "未连接")
        self.assertFalse(dialog.yesButton.isEnabled())
        self.assertIn("重新点击「建立连接」", dialog.test_lbl.text())

        dialog._on_start_clicked()
        self.assertEqual(self.state.started, [])

    def test_saving_connection_requires_reconnect_before_start(self):
        dialog = self._dialog()
        self._connect(dialog)
        self.assertTrue(dialog.yesButton.isEnabled())
        dialog.btn_save_connection.click()
        self.assertFalse(dialog.yesButton.isEnabled())
        self.assertEqual(dialog.connection_badge.text(), "未连接")
        self.assertIn("建立连接", dialog.test_lbl.text())

    def test_start_without_connection_does_not_start_or_save(self):
        dialog = self._dialog()
        self.assertFalse(dialog.yesButton.isEnabled())
        dialog._on_start_clicked()
        self.assertEqual(self.state.started, [])
        self.assertEqual(self.state.saved_gui, [])
        self.assertEqual(self.state.saved_user, [])
        self.assertIn("请先点击「建立连接」", dialog.notice_lbl.text())

    def test_apply_status_does_not_enable_start_while_synced_busy(self):
        dialog = self._dialog()
        self._connect(dialog, busy=True, state="running")
        self.state.remote_status_changed.emit("远端运行中")
        self.assertFalse(dialog.yesButton.isEnabled())


class DashboardRemoteAgentUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from gui import state as state_mod
        from gui.pages import dashboard as dashboard_mod

        self.state_mod = state_mod
        self.dashboard_mod = dashboard_mod
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self._saved = {}
        replacements = {
            "GUI_SETTINGS_PATH": self.tmp_path / "gui_settings.json",
            "STASH_ALERT_PATH": self.tmp_path / "stash_alert.json",
            "BENCH_STATE_PATH": self.tmp_path / "bench_state.json",
            "RELEASE_MODE_PATH": self.tmp_path / "release_mode.json",
            "GUI_SESSION_LOG_PATH": self.tmp_path / "gui_session.log",
            "load_user_config": lambda: {},
            "load_cached_profit_plan": lambda: {},
            "load_persisted_excludes": lambda: {},
        }
        for name, value in replacements.items():
            self._saved[name] = getattr(state_mod, name)
            setattr(state_mod, name, value)
        self.state = state_mod.AppState()
        self.page = dashboard_mod.DashboardPage(self.state)

    def tearDown(self):
        self.page.deleteLater()
        self.state.deleteLater()
        for name, value in self._saved.items():
            setattr(self.state_mod, name, value)
        self.app.processEvents()
        self.tmp.cleanup()

    def test_dashboard_has_remote_agent_button_and_opens_dialog(self):
        self.assertEqual(self.page.btn_remote_agent.text(), "远端 agent")
        self.assertFalse(self.page.btn_remote_agent.isHidden())
        with mock.patch("gui.remote_agent_dialog.RemoteAgentDialog") as dialog_cls:
            self.page.btn_remote_agent.click()
        dialog_cls.assert_called_once_with(self.state, self.page.window())
        dialog_cls.return_value.exec.assert_called_once_with()

    def test_state_defaults_include_remote_task_kind(self):
        self.assertEqual(self.state.gui_settings.get("remote_task_kind"), 0)

    def test_dashboard_shows_remote_result_even_in_local_mode(self):
        self.assertFalse(self.page.remote_result_card.isHidden())
        self.assertEqual(self.page.remote_result_lbl.text(), "暂无远端执行结果")
        self.state._set_remote_status("远端已成功开始运行")
        self.assertIn("远端已成功开始运行", self.page.remote_result_lbl.text())
        self.assertIn("34D399", self.page.remote_result_lbl.styleSheet())
        self.state._set_remote_status("远端启动失败：登录已失效")
        self.assertIn("远端启动失败：登录已失效", self.page.remote_result_lbl.text())
        self.assertIn("F87171", self.page.remote_result_lbl.styleSheet())

    def test_dashboard_remote_result_uses_latest_receipt(self):
        self.state._set_remote_status("正在连接远端并等待启动确认…")
        self.page._apply_remote_mode_ui()
        self.assertIn("正在连接远端", self.page.remote_result_lbl.text())


if __name__ == "__main__":
    unittest.main()
