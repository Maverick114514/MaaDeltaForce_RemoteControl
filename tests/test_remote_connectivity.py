from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from agent.remote_client import RemoteAgentError
from gui.remote_connectivity import (
    RemoteConnectionWorker,
    RemoteConnectivityResult,
    RemoteConnectivityWorker,
    connect_remote_agent,
    test_remote_connection,
)

TOKEN = "t" * 32
SETTINGS = {
    "run_mode": "remote",
    "remote_agent_url": "https://agent.example.test:8443",
    "remote_agent_ca_file": "",
    "remote_agent_token": TOKEN,
}


class FakePingClient:
    def __init__(self, result=None, error=None):
        self.result = result if result is not None else {
            "device_name": "MY-HOME-PC",
            "busy": False,
            "state": "idle",
        }
        self.error = error
        self.ping_calls = 0

    def ping(self):
        self.ping_calls += 1
        if self.error is not None:
            raise self.error
        return self.result


class RemoteConnectivityHelperTests(unittest.TestCase):
    def test_success_reports_device_activity_and_latency(self):
        client = FakePingClient()
        captured = {}

        def factory(settings):
            captured["settings"] = dict(settings)
            captured["token"] = settings["remote_agent_token"]
            return client

        result = test_remote_connection(SETTINGS, client_factory=factory)

        self.assertTrue(result.ok)
        self.assertEqual(result.device_name, "MY-HOME-PC")
        self.assertIs(result.busy, False)
        self.assertEqual(result.state, "idle")
        self.assertIn("连接成功：MY-HOME-PC", result.message)
        self.assertIn("当前空闲", result.message)
        self.assertIn("ms", result.message)
        self.assertGreaterEqual(result.latency_ms, 0.0)
        self.assertEqual(captured["settings"]["remote_agent_url"], SETTINGS["remote_agent_url"])
        self.assertEqual(captured["token"], TOKEN)
        self.assertEqual(client.ping_calls, 1)

    def test_success_busy_true_says_task_running(self):
        client = FakePingClient({"device_name": "PC", "busy": True, "state": "running"})
        result = test_remote_connection(
            SETTINGS, client_factory=lambda settings: client
        )
        self.assertTrue(result.ok)
        self.assertIs(result.busy, True)
        self.assertIn("当前有任务运行", result.message)

    def test_success_tolerates_missing_device_fields(self):
        client = FakePingClient({})
        result = test_remote_connection(
            SETTINGS, client_factory=lambda settings: client
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.device_name, "远端 Agent")
        self.assertIsNone(result.busy)
        self.assertIn("连接成功", result.message)

    def test_unauthorized_is_explained_without_leaking_token(self):
        client = FakePingClient(
            error=RemoteAgentError("unauthorized", f"bad token {TOKEN}", status=401)
        )
        result = test_remote_connection(
            SETTINGS, client_factory=lambda settings: client
        )
        self.assertFalse(result.ok)
        self.assertIn("认证失败", result.message)
        self.assertIn("拒绝了令牌", result.message)
        self.assertNotIn(TOKEN, result.message)
        self.assertEqual(result.error_code, "unauthorized")

    def test_forbidden_is_explained(self):
        client = FakePingClient(error=RemoteAgentError("forbidden", "no", status=403))
        result = test_remote_connection(
            SETTINGS, client_factory=lambda settings: client
        )
        self.assertFalse(result.ok)
        self.assertIn("认证失败", result.message)

    def test_network_error_redacts_token(self):
        client = FakePingClient(
            error=RemoteAgentError(
                "network_error", f"无法连接远端 Agent: {TOKEN} refused"
            )
        )
        result = test_remote_connection(
            SETTINGS, client_factory=lambda settings: client
        )
        self.assertFalse(result.ok)
        self.assertIn("连接失败", result.message)
        self.assertNotIn(TOKEN, result.message)
        self.assertIn("***", result.message)

    def test_timeout_is_named(self):
        client = FakePingClient(
            error=RemoteAgentError("network_error", "无法连接远端 Agent: timed out")
        )
        result = test_remote_connection(
            SETTINGS, client_factory=lambda settings: client
        )
        self.assertFalse(result.ok)
        self.assertIn("连接超时", result.message)

    def test_certificate_error_is_named(self):
        client = FakePingClient(
            error=RemoteAgentError(
                "network_error",
                "无法连接远端 Agent: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed",
            )
        )
        result = test_remote_connection(
            SETTINGS, client_factory=lambda settings: client
        )
        self.assertFalse(result.ok)
        self.assertIn("TLS/证书校验失败", result.message)

    def test_fingerprint_mismatch_is_explained(self):
        client = FakePingClient(
            error=RemoteAgentError(
                "tls_fingerprint_mismatch",
                "远端证书指纹不匹配：期望 AA，实际 BB",
            )
        )
        result = test_remote_connection(
            SETTINGS, client_factory=lambda settings: client
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "tls_fingerprint_mismatch")
        self.assertIn("证书指纹不匹配", result.message)
        self.assertIn("重新读取并人工核对", result.message)

    def test_config_error_does_not_contact_network(self):
        called = []

        def factory(settings):
            called.append(True)
            raise RemoteAgentError("client_config_error", "连接配置中尚未填写远端 Agent 令牌")

        settings = dict(SETTINGS)
        settings.pop("remote_agent_token")
        result = test_remote_connection(settings, client_factory=factory)
        self.assertFalse(result.ok)
        self.assertIn("配置错误", result.message)
        self.assertEqual(result.error_code, "client_config_error")

    def test_invalid_ping_response_is_protocol_error(self):
        client = FakePingClient(["not", "a", "mapping"])
        result = test_remote_connection(
            SETTINGS, client_factory=lambda settings: client
        )
        self.assertFalse(result.ok)
        self.assertIn("远端响应异常", result.message)
        self.assertEqual(result.error_code, "protocol_error")

    def test_unexpected_exception_is_contained(self):
        client = FakePingClient(error=RuntimeError("boom"))
        result = test_remote_connection(
            SETTINGS, client_factory=lambda settings: client
        )
        self.assertFalse(result.ok)
        self.assertIn("boom", result.message)


class FakeStatusClient(FakePingClient):
    def __init__(self, status=None, ping_result=None, error=None, status_error=None):
        super().__init__(ping_result, error)
        self.status = (
            status
            if status is not None
            else {"state": "idle", "busy": False, "started": False, "job": None}
        )
        self.status_error = status_error
        self.status_calls = 0
        self.calls = []

    def ping(self):
        self.calls.append("ping")
        return super().ping()

    def get_status(self):
        self.status_calls += 1
        self.calls.append("get_status")
        if self.status_error is not None:
            raise self.status_error
        return self.status


class RemoteConnectionHelperTests(unittest.TestCase):
    def test_connect_pings_then_syncs_status_without_sending_start(self):
        client = FakeStatusClient(
            ping_result={"device_name": "HOME-PC", "busy": False, "state": "idle"},
            status={
                "state": "idle",
                "busy": False,
                "started": False,
                "job": None,
            },
        )
        result = connect_remote_agent(SETTINGS, client_factory=lambda s: client)

        self.assertTrue(result.ok)
        self.assertEqual(result.device_name, "HOME-PC")
        self.assertIs(result.busy, False)
        self.assertEqual(result.state, "idle")
        self.assertFalse(result.started)
        self.assertIsNone(result.job)
        self.assertIn("当前空闲", result.message)
        self.assertEqual(client.calls, ["ping", "get_status"])

    def test_connect_success_busy_running_includes_job(self):
        job = {"job_id": "job-42", "task": "BlackSiteProfitLoopEntry"}
        client = FakeStatusClient(
            ping_result={"device_name": "HOME-PC"},
            status={
                "state": "running",
                "busy": True,
                "started": True,
                "job": job,
            },
        )
        result = connect_remote_agent(SETTINGS, client_factory=lambda s: client)

        self.assertTrue(result.ok)
        self.assertIs(result.busy, True)
        self.assertEqual(result.state, "running")
        self.assertTrue(result.started)
        self.assertEqual(result.job, job)
        self.assertIn("当前有任务运行", result.message)

    def test_connect_terminal_job_is_not_busy(self):
        client = FakeStatusClient(
            ping_result={"device_name": "HOME-PC"},
            status={
                "state": "succeeded",
                "busy": False,
                "started": True,
                "job": {"job_id": "job-9", "task": "EnterBlackSiteEntry"},
            },
        )
        result = connect_remote_agent(SETTINGS, client_factory=lambda s: client)
        self.assertTrue(result.ok)
        self.assertIs(result.busy, False)
        self.assertEqual(result.state, "succeeded")

    def test_connect_status_error_fails_even_when_ping_succeeds(self):
        client = FakeStatusClient(
            ping_result={"device_name": "HOME-PC", "busy": False},
            status_error=RemoteAgentError("unauthorized", f"bad {TOKEN}", status=401),
        )
        result = connect_remote_agent(SETTINGS, client_factory=lambda s: client)
        self.assertFalse(result.ok)
        self.assertIn("认证失败", result.message)
        self.assertNotIn(TOKEN, result.message)

    def test_connect_invalid_status_response_is_protocol_error(self):
        client = FakeStatusClient(
            ping_result={"device_name": "HOME-PC"},
            status=["not", "a", "mapping"],
        )
        result = connect_remote_agent(SETTINGS, client_factory=lambda s: client)
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "protocol_error")
        self.assertIn("get_status", result.message)


class RemoteConnectionWorkerTests(unittest.TestCase):
    def test_worker_emits_synced_status_from_injected_client(self):
        client = FakeStatusClient(
            ping_result={"device_name": "HOME-PC"},
            status={
                "state": "running",
                "busy": True,
                "started": True,
                "job": {"job_id": "job-1", "task": "BlackSiteCraftLoopEntry"},
            },
        )
        worker = RemoteConnectionWorker(SETTINGS, client_factory=lambda s: client)
        results = []
        worker.result_ready.connect(results.append)

        worker.run()

        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].ok)
        self.assertIs(results[0].busy, True)
        self.assertEqual(results[0].job["job_id"], "job-1")
        self.assertEqual(client.calls, ["ping", "get_status"])


class RemoteConnectivityWorkerTests(unittest.TestCase):
    def test_worker_emits_result_from_injected_client(self):
        client = FakePingClient()
        worker = RemoteConnectivityWorker(
            SETTINGS,
            client_factory=lambda settings: client,
        )
        results = []
        worker.result_ready.connect(results.append)

        worker.run()

        self.assertEqual(len(results), 1)
        self.assertIsInstance(results[0], RemoteConnectivityResult)
        self.assertTrue(results[0].ok)
        self.assertEqual(results[0].device_name, "MY-HOME-PC")

    def test_worker_emits_failure_without_leaking_token(self):
        client = FakePingClient(
            error=RemoteAgentError("network_error", f"refused {TOKEN}")
        )
        worker = RemoteConnectivityWorker(
            SETTINGS,
            client_factory=lambda settings: client,
        )
        results = []
        worker.result_ready.connect(results.append)

        worker.run()

        self.assertEqual(len(results), 1)
        self.assertFalse(results[0].ok)
        self.assertNotIn(TOKEN, results[0].message)


class RemoteConnectivityGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from PySide6.QtCore import QObject, Signal

        class FakeState(QObject):
            update_check_finished = Signal()
            update_check_failed = Signal()
            settings_updated = Signal()

            def __init__(self):
                super().__init__()
                self.is_release_mode = False
                self.current_version = "test"
                self.gui_settings = {
                    "run_mode": "remote",
                    "remote_agent_url": "https://agent.example.test:8443",
                    "remote_agent_ca_file": "",
                    "theme": "dark",
                    "controller": "auto",
                    "env": "prod",
                }
                self.saved = []
                self.webhook_tests = []

            def get_user_config(self):
                return {}

            def save_gui_settings(self, changes):
                self.saved.append(dict(changes))
                self.gui_settings.update(changes)

            def save_user_config_fields(self, *args, **kwargs):
                pass

            def test_webhook(self, url):
                self.webhook_tests.append(url)

            def check_for_updates(self, manual=False):
                pass

        self.FakeState = FakeState

        class FakeWorker(QObject):
            result_ready = Signal(object)
            finished = Signal()
            created = []

            def __init__(self, settings, *, parent=None):
                super().__init__(parent)
                self.settings = dict(settings)
                self.started = False
                self.deleted = False
                self.__class__.created.append(self)

            def start(self):
                self.started = True

            def deleteLater(self):
                self.deleted = True

        FakeWorker.created = []
        self.FakeWorker = FakeWorker
        from gui.pages import settings as settings_mod

        self.settings_mod = settings_mod
        self._worker_original = settings_mod.RemoteConnectivityWorker
        settings_mod.RemoteConnectivityWorker = FakeWorker

    def tearDown(self):
        self.settings_mod.RemoteConnectivityWorker = self._worker_original
        for worker in self.FakeWorker.created:
            worker.deleteLater()
        self.app.processEvents()

    def _page(self, run_mode="remote"):
        state = self.FakeState()
        state.gui_settings["run_mode"] = run_mode
        page = self.settings_mod.SettingsPage(state)
        self.addCleanup(page.deleteLater)
        return state, page

    def test_button_flushes_settings_starts_worker_and_shows_result(self):
        state, page = self._page()
        page.edit_remote_url.setText("https://new.example.test")
        page.edit_remote_ca.setText("C:/certs/ca.pem")

        page.btn_test_remote.click()

        self.assertEqual(len(self.FakeWorker.created), 1)
        worker = self.FakeWorker.created[0]
        self.assertTrue(worker.started)
        self.assertEqual(worker.settings["run_mode"], "remote")
        self.assertEqual(worker.settings["remote_agent_url"], "https://new.example.test")
        self.assertEqual(worker.settings["remote_agent_ca_file"], "C:/certs/ca.pem")
        self.assertEqual(state.gui_settings["remote_agent_url"], "https://new.example.test")
        self.assertFalse(page.btn_test_remote.isEnabled())
        self.assertIn("正在测试", page.lbl_remote_test.text())

        worker.result_ready.emit(
            RemoteConnectivityResult(
                ok=True,
                message="连接成功：MY-HOME-PC（当前空闲），耗时 12 ms",
                latency_ms=12.0,
                device_name="MY-HOME-PC",
                busy=False,
                state="idle",
            )
        )
        self.assertIn("连接成功：MY-HOME-PC", page.lbl_remote_test.text())

        worker.finished.emit()
        self.assertTrue(worker.deleted)
        self.assertTrue(page.btn_test_remote.isEnabled())
        self.assertIsNone(page._remote_test_worker)

    def test_failure_result_is_displayed(self):
        _state, page = self._page()
        page.btn_test_remote.click()
        worker = self.FakeWorker.created[0]

        worker.result_ready.emit(
            RemoteConnectivityResult(ok=False, message="连接超时：远端无响应", error_code="network_error")
        )
        worker.finished.emit()

        self.assertIn("连接超时", page.lbl_remote_test.text())
        self.assertTrue(page.btn_test_remote.isEnabled())

    def test_button_disabled_while_testing_and_ignores_second_click(self):
        _state, page = self._page()
        page.btn_test_remote.click()
        page.btn_test_remote.click()
        self.assertEqual(len(self.FakeWorker.created), 1)

    def test_local_mode_disables_test_button_and_switching_back_enables(self):
        _state, page = self._page(run_mode="local")
        self.assertFalse(page.btn_test_remote.isEnabled())
        self.assertIn("切换到远端模式后", page.lbl_remote_test.text())

        page.combo_run_mode.setCurrentIndex(1)
        self.assertTrue(page.btn_test_remote.isEnabled())
        self.assertEqual(page.lbl_remote_test.text(), "尚未测试")

        page.combo_run_mode.setCurrentIndex(0)
        self.assertFalse(page.btn_test_remote.isEnabled())

    def test_queued_result_update_does_not_enable_button_before_finish(self):
        _state, page = self._page()
        page.btn_test_remote.click()
        worker = self.FakeWorker.created[0]

        worker.result_ready.emit(RemoteConnectivityResult(ok=True, message="连接成功"))
        self.assertFalse(page.btn_test_remote.isEnabled())

        worker.finished.emit()
        self.assertTrue(page.btn_test_remote.isEnabled())
        self.assertEqual(page.lbl_remote_test.text(), "连接成功")


if __name__ == "__main__":
    unittest.main()
