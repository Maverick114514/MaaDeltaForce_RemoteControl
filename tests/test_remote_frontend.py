from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from agent.remote_client import RemoteAgentError
from agent.remote_protocol import RemoteProtocolError
from gui.remote_task import RemoteTaskWorker, create_remote_client, format_remote_status

TOKEN = "abcdefghijklmnopqrstuvwx"  # 24 chars


class ScriptedClient:
    def __init__(self, *, start=(), statuses=()):
        self.start_script = list(start)
        self.status_script = list(statuses)
        self.start_calls: list[dict] = []
        self.status_calls = 0
        self._token = TOKEN

    @staticmethod
    def _next(name, script):
        if not script:
            raise AssertionError(f"unexpected call: {name}")
        item = script.pop(0)
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return item()
        return item

    def start_job(self, payload, *, request_id=None):
        self.start_calls.append({"payload": dict(payload), "request_id": request_id})
        return self._next("start_job", self.start_script)

    def get_status(self):
        self.status_calls += 1
        return self._next("get_status", self.status_script)


class WorkerHarness:
    def __init__(self, client, *, clock=None, on_wait=None, **kwargs):
        self.waits: list[float] = []
        self.succeeded: list[tuple] = []
        self.failed: list[str] = []
        self._clock = clock or (lambda: 0.0)
        self._on_wait = on_wait
        self.worker = RemoteTaskWorker(
            client,
            {"task": "BlackSiteAutoCraftEntry"},
            poll_interval=kwargs.pop("poll_interval", 0.25),
            retry_interval=kwargs.pop("retry_interval", 2.0),
            max_consecutive_failures=kwargs.pop("max_consecutive_failures", 3),
            startup_timeout=kwargs.pop("startup_timeout", 300.0),
            clock=self._clock,
            **kwargs,
        )
        self.worker._wait = self._wait
        self.worker.start_succeeded.connect(lambda *a: self.succeeded.append(a))
        self.worker.start_failed.connect(self.failed.append)

    def _wait(self, seconds: float) -> bool:
        self.waits.append(seconds)
        if self._on_wait is not None:
            self._on_wait(self.worker)
        return not self.worker.cancelled

    def run(self):
        self.worker.run()
        return self


class RemoteTaskWorkerTests(unittest.TestCase):
    def test_worker_reports_success_only_after_agent_confirms_started(self):
        client = ScriptedClient(
            start=[{"job_id": "job-1", "state": "running", "started": False}],
            statuses=[
                {"state": "running", "started": False, "job": {"job_id": "job-1", "started": False}},
                {"state": "running", "started": False, "job": {"job_id": "job-1", "started": True}},
            ],
        )
        h = WorkerHarness(client).run()

        self.assertEqual(len(client.start_calls), 1)
        self.assertEqual(len(h.succeeded), 1)
        self.assertEqual(h.succeeded[0][0], "job-1")
        self.assertTrue(h.succeeded[0][1]["started"] or h.succeeded[0][1]["job"]["started"])
        self.assertEqual(h.failed, [])
        self.assertEqual(h.waits, [0.25])

    def test_worker_treats_completed_task_as_started(self):
        client = ScriptedClient(
            start=[{"job_id": "job-1", "state": "running"}],
            statuses=[{"state": "succeeded", "started": False, "job": {"job_id": "job-1"}}],
        )
        h = WorkerHarness(client).run()
        self.assertEqual(len(h.succeeded), 1)
        self.assertEqual(h.failed, [])

    def test_worker_reports_remote_failure_before_loop_starts(self):
        client = ScriptedClient(
            start=[{"job_id": "job-1", "state": "running"}],
            statuses=[
                {
                    "state": "failed",
                    "started": False,
                    "job": {"job_id": "job-1", "started": False, "error": "启动器登录已失效", "exit_code": 1},
                }
            ],
        )
        h = WorkerHarness(client).run()
        self.assertEqual(h.succeeded, [])
        self.assertEqual(h.failed, ["启动器登录已失效"])

    def test_worker_falls_back_to_exit_code_when_failure_has_no_error_text(self):
        client = ScriptedClient(
            start=[{"job_id": "job-1", "state": "running"}],
            statuses=[{"state": "failed", "job": {"job_id": "job-1", "exit_code": 7}}],
        )
        h = WorkerHarness(client).run()
        self.assertEqual(h.failed, ["runner 已退出，退出码 7"])

    def test_worker_reuses_one_request_id_across_start_retries(self):
        client = ScriptedClient(
            start=[
                ConnectionError("first"),
                TimeoutError("second"),
                {"job_id": "job-1", "state": "running"},
            ],
            statuses=[{"state": "succeeded", "started": True, "job": {"job_id": "job-1", "started": True}}],
        )
        h = WorkerHarness(client).run()
        ids = [c["request_id"] for c in client.start_calls]
        self.assertEqual(len(ids), 3)
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(len(h.succeeded), 1)
        self.assertEqual(h.failed, [])
        self.assertEqual(h.waits, [2.0, 2.0])

    def test_worker_reports_error_after_max_consecutive_failures(self):
        client = ScriptedClient(
            start=[ConnectionError("a"), ConnectionError("b"), TimeoutError("c")],
        )
        h = WorkerHarness(client).run()
        self.assertEqual(len(client.start_calls), 3)
        self.assertEqual(len(h.succeeded), 0)
        self.assertEqual(len(h.failed), 1)
        self.assertIn("c", h.failed[0])

    def test_worker_retries_transient_status_errors_then_succeeds(self):
        client = ScriptedClient(
            start=[{"job_id": "job-1", "state": "running"}],
            statuses=[
                ConnectionError("blip"),
                TimeoutError("slow"),
                {"state": "running", "started": True, "job": {"job_id": "job-1", "started": True}},
            ],
        )
        h = WorkerHarness(client).run()
        self.assertEqual(len(h.succeeded), 1)
        self.assertEqual(h.failed, [])
        self.assertEqual(h.waits, [2.0, 2.0])

    def test_worker_auth_error_fails_immediately_and_hides_token(self):
        client = ScriptedClient(
            start=[RemoteAgentError("auth_failed", f"bad token {TOKEN}", 401)],
        )
        h = WorkerHarness(client).run()
        self.assertEqual(len(h.failed), 1)
        self.assertNotIn(TOKEN, h.failed[0])
        self.assertIn("***", h.failed[0])
        self.assertEqual(h.waits, [])

    def test_worker_protocol_or_job_mismatch_fails_immediately(self):
        for status in (
            {"state": "running", "job": {"job_id": "another-job"}},
            {"state": "weird", "job": {"job_id": "job-1"}},
            {"state": "running", "job": "bad"},
        ):
            with self.subTest(status=status):
                client = ScriptedClient(
                    start=[{"job_id": "job-1", "state": "running"}], statuses=[status]
                )
                h = WorkerHarness(client).run()
                self.assertEqual(len(h.failed), 1)
                self.assertEqual(h.succeeded, [])
                self.assertEqual(h.waits, [])

    def test_worker_timeout_reports_error_without_claiming_success(self):
        now = [0.0]

        def advance(_worker):
            now[0] += 100.0

        client = ScriptedClient(
            start=[{"job_id": "job-1", "state": "running"}],
            statuses=[
                {"state": "running", "started": False, "job": {"job_id": "job-1"}},
                {"state": "running", "started": False, "job": {"job_id": "job-1"}},
            ],
        )
        h = WorkerHarness(client, clock=lambda: now[0], on_wait=advance, startup_timeout=10.0).run()
        self.assertEqual(len(h.failed), 1)
        self.assertIn("超时", h.failed[0])
        self.assertEqual(h.succeeded, [])

    def test_worker_cancel_during_wait_emits_nothing(self):
        client = ScriptedClient(
            start=[{"job_id": "job-1", "state": "running"}],
            statuses=[{"state": "running", "started": False, "job": {"job_id": "job-1"}}],
        )
        h = WorkerHarness(client, on_wait=lambda worker: worker.cancel_monitoring()).run()
        self.assertEqual(h.succeeded, [])
        self.assertEqual(h.failed, [])

    def test_worker_cancel_before_run_does_not_contact_remote(self):
        client = ScriptedClient()
        worker = RemoteTaskWorker(client, {"task": "BlackSiteAutoCraftEntry"})
        worker.cancel_monitoring()
        worker.run()
        self.assertEqual(client.start_calls, [])


class RemoteClientFactoryTests(unittest.TestCase):
    def test_create_remote_client_validates_settings_without_leaking_token(self):
        with mock.patch("gui.remote_task.RemoteAgentClient") as cls:
            instance = object()
            cls.return_value = instance
            client = create_remote_client(
                {
                    "run_mode": "remote",
                    "remote_agent_url": " https://agent.example:8765/ ",
                    "remote_agent_ca_file": " C:/certs/ca.pem ",
                },
                env={"DFMAA_AGENT_TOKEN": "  " + TOKEN + "  "},
            )
            self.assertIs(client, instance)
            args, kwargs = cls.call_args
            self.assertEqual(args, ("https://agent.example:8765/", TOKEN))
            self.assertEqual(
                kwargs, {"ca_file": "C:/certs/ca.pem", "fingerprint": None}
            )

        for settings, env in (
            ({"run_mode": "local", "remote_agent_url": "https://a.test"}, {"DFMAA_AGENT_TOKEN": TOKEN}),
            ({"run_mode": "remote", "remote_agent_url": "   "}, {"DFMAA_AGENT_TOKEN": TOKEN}),
            ({"run_mode": "remote", "remote_agent_url": "https://a.test"}, {}),
        ):
            with self.subTest(settings=settings):
                with self.assertRaises(RemoteAgentError) as ctx:
                    create_remote_client(settings, env=env)
                self.assertEqual(ctx.exception.code, "client_config_error")
                self.assertNotIn(TOKEN, str(ctx.exception))

        with mock.patch("gui.remote_task.RemoteAgentClient", side_effect=ValueError(f"bad token {TOKEN}")):
            with self.assertRaises(RemoteAgentError) as ctx:
                create_remote_client({"run_mode": "remote", "remote_agent_url": "https://a.test"}, env={"DFMAA_AGENT_TOKEN": TOKEN})
        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertIn("***", str(ctx.exception))

    def test_create_remote_client_passes_normalized_fingerprint_setting(self):
        fingerprint = ":".join(["AB"] * 32)
        with mock.patch("gui.remote_task.RemoteAgentClient") as cls:
            create_remote_client(
                {
                    "run_mode": "remote",
                    "remote_agent_url": "https://agent.example:8765",
                    "remote_agent_fingerprint": " sha256:" + fingerprint.lower() + " ",
                    "remote_agent_ca_file": "",
                },
                env={"DFMAA_AGENT_TOKEN": TOKEN},
            )
            args, kwargs = cls.call_args
            self.assertEqual(kwargs, {"ca_file": None, "fingerprint": fingerprint})

    def test_remote_status_formatting_only_covers_startup(self):
        self.assertIn("正在连接", format_remote_status("connecting"))
        self.assertIn("成功开始运行", format_remote_status("started"))
        self.assertIn("远端启动失败：boom", format_remote_status("failed", "boom"))
        self.assertNotIn("已停止", format_remote_status("failed", "boom"))
        self.assertEqual(format_remote_status(""), "")


class _DummySignal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args):
        for slot in list(self.slots):
            slot(*args)



class FakeWorker:
    created: list["FakeWorker"] = []

    def __init__(self, client, payload, *, request_id=None, parent=None, **kwargs):
        self.client = client
        self.payload = payload
        self.started = False
        self.cancel_requested = False
        self._running = False
        self.start_succeeded = _DummySignal()
        self.start_failed = _DummySignal()
        FakeWorker.created.append(self)

    def start(self):
        self.started = True
        self._running = True

    def cancel_monitoring(self):
        self.cancel_requested = True

    def isRunning(self):
        return self._running

    def wait(self, ms):
        self._running = False
        return True


class AppStateRemoteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from gui import state as state_mod

        self.state_mod = state_mod
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self._saved = {}
        self.gui_settings_path = self.tmp_path / "gui_settings.json"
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
        FakeWorker.created = []
        self._saved["RemoteTaskWorker"] = state_mod.RemoteTaskWorker
        self._saved["create_remote_client"] = state_mod.create_remote_client
        self._saved["build_start_payload"] = state_mod.build_start_payload
        state_mod.RemoteTaskWorker = FakeWorker
        state_mod.create_remote_client = mock.Mock(return_value=object())
        state_mod.build_start_payload = mock.Mock(return_value={"task": "BlackSiteAutoCraftEntry"})
        self.states = []

    def tearDown(self):
        for name, value in self._saved.items():
            setattr(self.state_mod, name, value)
        for state in self.states:
            state.deleteLater()
        self.app.processEvents()
        self.tmp.cleanup()

    def _new_state(self, *, run_mode="remote", url="http://127.0.0.1:8765"):
        self.gui_settings_path.write_text(
            json.dumps({"run_mode": run_mode, "remote_agent_url": url}), encoding="utf-8"
        )
        state = self.state_mod.AppState()
        self.states.append(state)
        return state

    def _connect(self, state):
        out = {"tasks": [], "logs": [], "statuses": [], "toasts": []}
        state.task_state_changed.connect(lambda r, l: out["tasks"].append((r, l)))
        state.log_received.connect(out["logs"].append)
        state.remote_status_changed.connect(out["statuses"].append)
        state.toast_requested.connect(
            lambda level, title, content: out["toasts"].append((level, title, content))
        )
        return out

    def test_remote_start_confirms_success_then_returns_to_idle(self):
        state = self._new_state()
        out = self._connect(state)
        with mock.patch.object(state, "_parse_log_line", side_effect=AssertionError("no local log parsing")),              mock.patch.object(state, "_save_bench_state", side_effect=AssertionError("no local state writes")):
            state.start_maa_task("BlackSiteAutoCraftEntry", "单次静态队列制造")
            worker = FakeWorker.created[0]
            self.assertTrue(worker.started)
            self.assertIsNone(state._runner_proc)
            self.assertTrue(state.is_running)
            self.assertEqual(out["tasks"][0], (True, "远端：单次静态队列制造"))
            self.assertIn("正在连接", state._remote_status_text)
            kwargs = self.state_mod.build_start_payload.call_args.kwargs
            self.assertEqual(
                (kwargs["task"], kwargs["env"], kwargs["level"], kwargs["dry_run"]),
                ("BlackSiteAutoCraftEntry", "prod", "all", False),
            )

            worker.start_succeeded.emit("job-1", {"state": "running", "started": True})

            self.assertFalse(state.is_running)
            self.assertIsNone(state._remote_worker)
            self.assertEqual(out["tasks"][-1], (False, ""))
            self.assertEqual(state._remote_status_text, "远端已成功开始运行")
            joined = chr(10).join(out["logs"])
            self.assertIn("[GUI] ✅", joined)
            self.assertIn("job-1", joined)
            self.assertEqual(out["toasts"][-1][0], "success")
            self.assertFalse(self.state_mod.BENCH_STATE_PATH.exists())
            self.assertFalse(worker.cancel_requested)

    def test_remote_start_failure_reports_error_and_clears_running(self):
        state = self._new_state()
        out = self._connect(state)
        state.start_maa_task("BlackSiteCraftLoopEntry", "制造循环")
        FakeWorker.created[0].start_failed.emit("启动器登录已失效")
        self.assertFalse(state.is_running)
        self.assertEqual(state._remote_status_text, "远端启动失败：启动器登录已失效")
        self.assertEqual(out["tasks"][-1], (False, ""))
        self.assertIn("启动器登录已失效", out["logs"][-1])
        self.assertEqual(out["toasts"][-1][0], "error")

    def test_remote_stop_during_startup_only_cancels_local_wait(self):
        state = self._new_state()
        out = self._connect(state)
        state.start_maa_task("BlackSiteCraftLoopEntry", "制造循环")
        worker = FakeWorker.created[0]
        state.stop_maa_task()
        self.assertTrue(worker.cancel_requested)
        self.assertFalse(state.is_running)
        self.assertFalse(hasattr(worker, "request_stop"))
        self.assertIn("已取消等待远端启动结果", state._remote_status_text)
        self.assertIn("remote_ctl.py stop", state._remote_status_text)
        self.assertEqual(out["tasks"][-1], (False, ""))

    def test_cancel_remote_monitoring_clears_wait_without_error(self):
        state = self._new_state()
        out = self._connect(state)
        state.start_maa_task("BlackSiteCraftLoopEntry", "制造循环")
        worker = FakeWorker.created[0]
        state.cancel_remote_monitoring()
        self.assertTrue(worker.cancel_requested)
        self.assertFalse(state.is_running)
        self.assertEqual(state._remote_status_text, "")
        self.assertEqual(out["tasks"][-1], (False, ""))
        self.assertFalse(any(t[1] == "远端启动失败" for t in out["toasts"]))

    def test_remote_start_config_error_does_not_create_worker(self):
        state = self._new_state()
        self.state_mod.create_remote_client.side_effect = RemoteAgentError(
            "client_config_error", "请先填写远端 Agent URL", None
        )
        out = self._connect(state)
        state.start_maa_task("BlackSiteCraftLoopEntry", "制造循环")
        self.assertEqual(FakeWorker.created, [])
        self.assertFalse(state.is_running)
        self.assertEqual(state._remote_status_text, "远端启动失败：请先填写远端 Agent URL")
        self.assertEqual(out["toasts"][-1][0], "error")

    def test_unknown_run_mode_is_normalized_to_local(self):
        state = self._new_state(run_mode="???")
        self.assertEqual(state._run_mode(), "local")

if __name__ == "__main__":
    unittest.main()
