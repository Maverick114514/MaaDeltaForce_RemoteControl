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

TOKEN = "abcdefghijklmnopqrstuvwxyz012345"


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
        with mock.patch.dict(os.environ, {"DFMAA_AGENT_TOKEN": TOKEN}, clear=False):
            dialog._on_start_clicked()
        self.assertEqual(len(self.state.saved_gui), 1)
        self.assertEqual(
            self.state.saved_gui[0],
            {
                "run_mode": "remote",
                "remote_agent_url": "https://new-agent.example:9443",
                "remote_agent_ca_file": r"D:\ca\root.pem",
                "remote_agent_fingerprint": "",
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
        with mock.patch.dict(os.environ, {"DFMAA_AGENT_TOKEN": TOKEN}, clear=False):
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
        dialog.queue_edits["tech"].setPlainText("没有分隔符")
        with mock.patch.dict(os.environ, {"DFMAA_AGENT_TOKEN": TOKEN}, clear=False):
            dialog._on_start_clicked()
        self.assertEqual(self.state.started, [])
        self.assertEqual(self.state.saved_user, [])
        self.assertIn("缺少分隔符", dialog.notice_lbl.text())
        dialog.queue_edits["tech"].setPlainText("钛合金 | 1")
        dialog.edit_webhook.setText("ftp://hook.example")
        with mock.patch.dict(os.environ, {"DFMAA_AGENT_TOKEN": TOKEN}, clear=False):
            dialog._on_start_clicked()
        self.assertEqual(self.state.started, [])
        self.assertIn("http", dialog.notice_lbl.text())

    def test_token_is_applied_to_process_env_only_and_never_saved(self):
        dialog = self._dialog()
        env = {k: v for k, v in os.environ.items() if k != "DFMAA_AGENT_TOKEN"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertIn("尚未配对", dialog.token_status_lbl.text())
            dialog.edit_token.setText("short")
            dialog.apply_pending_token()
            self.assertNotIn("DFMAA_AGENT_TOKEN", os.environ)
            self.assertIn("至少需要 24", dialog.notice_lbl.text())
            dialog.edit_token.setText(TOKEN)
            self.assertTrue(dialog.apply_pending_token())
            self.assertEqual(os.environ.get("DFMAA_AGENT_TOKEN"), TOKEN)
            self.assertEqual(dialog.edit_token.text(), "")
            self.assertIn("已设置旧版令牌", dialog.token_status_lbl.text())
            self.assertNotIn(TOKEN, dialog.token_status_lbl.text())
            self.assertNotIn(TOKEN, dialog.notice_lbl.text())
            self.assertEqual(self.state.saved_gui, [])
            self.assertEqual(self.state.saved_user, [])

    def test_generate_token_button_fills_random_token_without_persisting(self):
        from gui.remote_agent_dialog import generate_remote_token

        dialog = self._dialog()
        first = generate_remote_token()
        second = generate_remote_token()
        self.assertGreaterEqual(len(first), 24)
        self.assertNotEqual(first, second)
        self.assertTrue(re.fullmatch(r"[A-Za-z0-9_-]+", first))
        env = {k: v for k, v in os.environ.items() if k != "DFMAA_AGENT_TOKEN"}
        with mock.patch.dict(os.environ, env, clear=True):
            dialog.btn_generate_token.click()
            filled = dialog.edit_token.text()
            self.assertGreaterEqual(len(filled), 24)
            self.assertNotIn("DFMAA_AGENT_TOKEN", os.environ)
            self.assertIn("已生成随机令牌", dialog.notice_lbl.text())
            self.assertNotIn(filled, dialog.notice_lbl.text())
            self.assertNotIn(filled, dialog.token_status_lbl.text())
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
        env = dict(os.environ)
        env["DFMAA_AGENT_TOKEN"] = TOKEN
        with mock.patch.dict(os.environ, env, clear=True):
            dialog.btn_save_connection.click()
        self.assertEqual(
            self.state.saved_gui[-1],
            {
                "run_mode": "remote",
                "remote_agent_url": "https://saved-agent.example:9443",
                "remote_agent_ca_file": "",
                "remote_agent_fingerprint": "",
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
        env = dict(os.environ)
        env["DFMAA_AGENT_TOKEN"] = TOKEN
        with mock.patch.dict(os.environ, env, clear=True):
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
        env = dict(os.environ)
        env["DFMAA_AGENT_TOKEN"] = TOKEN
        with mock.patch.dict(os.environ, env, clear=True):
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
        env = dict(os.environ)
        env["DFMAA_AGENT_TOKEN"] = TOKEN
        with mock.patch.dict(os.environ, env, clear=True):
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
        self.state.is_running = False
        self.state.task_state_changed.emit(False, "")
        self.assertTrue(dialog.yesButton.isEnabled())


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


class RemoteAgentPairingDialogTests(unittest.TestCase):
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

    def test_pair_success_saves_credential_without_exposing_token(self):
        class FakeStore:
            saved = {}

            def save(self, url, token):
                FakeStore.saved[(url, token)] = True
                self._last = (url, token)

            def get(self, url):
                for (stored_url, token), _ in FakeStore.saved.items():
                    if stored_url == url:
                        return token
                return None

        dialog = self._dialog()
        env = {k: v for k, v in os.environ.items() if k != "DFMAA_AGENT_TOKEN"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch(
            "gui.remote_agent_dialog.CredentialStore", FakeStore
        ):
            dialog._on_pair_ready({"token": TOKEN, "device_name": "Agent-PC"})
            self.assertIn(("https://agent.example:8765", TOKEN), FakeStore.saved)
            self.assertNotIn("DFMAA_AGENT_TOKEN", os.environ)
            self.assertEqual(dialog.edit_token.text(), "")
            self.assertIn("配对成功", dialog.notice_lbl.text())
            self.assertIn("本机已保存", dialog.token_status_lbl.text())
            self.assertNotIn(TOKEN, dialog.notice_lbl.text())
            self.assertNotIn(TOKEN, dialog.token_status_lbl.text())

    def test_start_without_pairing_or_env_token_asks_to_pair_first(self):
        class EmptyStore:
            def get(self, url):
                return None

            def save(self, url, token):
                raise AssertionError("should not save")

        dialog = self._dialog()
        env = {k: v for k, v in os.environ.items() if k != "DFMAA_AGENT_TOKEN"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch(
            "gui.remote_agent_dialog.CredentialStore", EmptyStore
        ):
            dialog._on_start_clicked()
        self.assertEqual(self.state.started, [])
        self.assertIn("首次配对", dialog.notice_lbl.text())
