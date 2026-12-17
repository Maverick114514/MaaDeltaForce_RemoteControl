from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from agent.remote_client import RemoteAgentError, RemoteLogCursor
from gui.remote_task import RemoteTaskWorker, create_remote_client, format_remote_status


def _page(job_id: str, lines: list[tuple[int, str]], *, next_seq: int | None = None,
          truncated: bool = False, available: bool = True) -> dict:
    if next_seq is None:
        next_seq = lines[-1][0] if lines else 0
    return {
        "job_id": job_id,
        "lines": [{"seq": seq, "text": text} for seq, text in lines],
        "next_seq": next_seq,
        "truncated": truncated,
        "logs_available": available,
    }


class ScriptedClient:
    def __init__(self, *, start=(), statuses=(), logs=(), stop=()):
        self.start_script = list(start)
        self.status_script = list(statuses)
        self.log_script = list(logs)
        self.stop_script = list(stop)
        self.start_calls: list[dict] = []
        self.status_calls = 0
        self.log_calls: list[dict] = []
        self.stop_calls = 0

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

    def get_logs(self, tail=200, *, since_seq=None):
        self.log_calls.append({"tail": tail, "since_seq": since_seq})
        return self._next("get_logs", self.log_script)

    def stop_job(self):
        self.stop_calls += 1
        return self._next("stop_job", self.stop_script)


class WorkerHarness:
    def __init__(self, client: ScriptedClient, **kwargs):
        self.waits: list[float] = []
        self.started: list[tuple] = []
        self.statuses: list[object] = []
        self.logs: list[list[str]] = []
        self.notices: list[str] = []
        self.finished: list[tuple] = []
        self.failed: list[tuple] = []
        self.lost: list[str] = []
        self.restored = 0
        self.worker = RemoteTaskWorker(
            client,
            {"task": "BlackSiteAutoCraftEntry"},
            poll_interval=kwargs.pop("poll_interval", 0.25),
            retry_interval=kwargs.pop("retry_interval", 2.0),
            max_consecutive_failures=kwargs.pop("max_consecutive_failures", 3),
            **kwargs,
        )
        self.worker._wait = self.waits.append
        self.worker.started_job.connect(lambda *a: self.started.append(a))
        self.worker.status_received.connect(self.statuses.append)
        self.worker.logs_received.connect(lambda lines: self.logs.append(list(lines)))
        self.worker.log_notice.connect(self.notices.append)
        self.worker.job_finished.connect(lambda *a: self.finished.append(a))
        self.worker.failed.connect(lambda *a: self.failed.append(a))
        self.worker.connection_lost.connect(self.lost.append)
        self.worker.connection_restored.connect(self._on_restored)

    def _on_restored(self):
        self.restored += 1

    def run(self):
        self.worker.run()
        return self


class RemoteTaskWorkerTests(unittest.TestCase):
    def test_worker_starts_polls_status_and_emits_incremental_logs_until_success(self):
        client = ScriptedClient(
            start=[{"job_id": "job-1", "state": "running"}],
            statuses=[
                {"state": "running", "job_id": "job-1"},
                {"state": "succeeded", "job_id": "job-1", "job": {"job_id": "job-1", "exit_code": 0}},
            ],
            logs=[
                _page("job-1", [(1, "one"), (2, "two")], next_seq=2),
                _page("job-1", [(2, "two"), (3, "three")], next_seq=3),
                _page("job-1", [], next_seq=3),
            ],
        )
        h = WorkerHarness(client).run()

        self.assertEqual(len(client.start_calls), 1)
        self.assertEqual(h.started[0][0], "job-1")
        self.assertEqual([s["state"] for s in h.statuses], ["running", "succeeded"])
        self.assertEqual(h.logs, [["one", "two"], ["three"]])
        self.assertEqual(len(h.finished), 1)
        self.assertEqual(h.finished[0][0], "succeeded")
        self.assertEqual(h.failed, [])
        self.assertEqual(h.waits, [0.25])
        # 非终态时先无 since_seq 拉取，终态分页携带原游标继续补齐。
        self.assertEqual(client.log_calls[0], {"tail": 200, "since_seq": None})
        self.assertEqual(client.log_calls[1], {"tail": 200, "since_seq": 2})
        self.assertEqual(client.log_calls[2], {"tail": 200, "since_seq": 3})

    def test_worker_reuses_one_request_id_across_start_retries(self):
        client = ScriptedClient(
            start=[
                ConnectionError("first"),
                TimeoutError("second"),
                {"job_id": "job-1", "state": "running"},
            ],
            statuses=[{"state": "succeeded", "job_id": "job-1", "job": {"job_id": "job-1"}}],
            logs=[_page("job-1", [], next_seq=0)],
        )
        h = WorkerHarness(client).run()

        ids = [c["request_id"] for c in client.start_calls]
        self.assertEqual(len(ids), 3)
        self.assertEqual(len(set(ids)), 1)
        self.assertTrue(ids[0])
        self.assertEqual(len(h.started), 1)
        self.assertEqual(h.failed, [])
        self.assertEqual(h.waits, [2.0, 2.0])
        self.assertEqual(len(h.finished), 1)

    def test_worker_request_stop_waits_for_remote_terminal_state(self):
        holder: dict[str, RemoteTaskWorker] = {}

        def first_status():
            holder["w"].request_stop()
            return {"state": "running", "job_id": "job-1"}

        client = ScriptedClient(
            start=[{"job_id": "job-1", "state": "running"}],
            statuses=[
                first_status,
                {"state": "stopping", "job_id": "job-1"},
                {"state": "stopped", "job_id": "job-1"},
            ],
            logs=[_page("job-1", [], next_seq=0)],
            stop=[{"state": "stopping", "job_id": "job-1"}],
        )
        h = WorkerHarness(client)
        holder["w"] = h.worker
        h.run()

        self.assertEqual(client.stop_calls, 1)
        self.assertEqual(len(h.finished), 1)
        self.assertEqual(h.finished[0][0], "stopped")
        self.assertEqual(h.failed, [])
        self.assertEqual([s["state"] for s in h.statuses], ["running", "stopping", "stopped"])

        # 远端实际返回 succeeded 时不能伪造成 stopped。
        holder2: dict[str, RemoteTaskWorker] = {}

        def first_status2():
            holder2["w"].request_stop()
            return {"state": "running", "job_id": "job-2"}

        client2 = ScriptedClient(
            start=[{"job_id": "job-2", "state": "running"}],
            statuses=[first_status2, {"state": "succeeded", "job_id": "job-2"}],
            logs=[_page("job-2", [], next_seq=0)],
            stop=[{"state": "running", "job_id": "job-2"}],
        )
        h2 = WorkerHarness(client2)
        holder2["w"] = h2.worker
        h2.run()

        self.assertEqual(client2.stop_calls, 1)
        self.assertEqual(len(h2.finished), 1)
        self.assertEqual(h2.finished[0][0], "succeeded")

    def test_worker_connection_loss_reports_and_recovers_without_claiming_stopped(self):
        client = ScriptedClient(
            start=[{"job_id": "job-1", "state": "running"}],
            statuses=[
                ConnectionError("down-1"),
                TimeoutError("down-2"),
                ConnectionError("down-3"),
                {"state": "running", "job_id": "job-1"},
                {"state": "succeeded", "job_id": "job-1"},
            ],
            logs=[
                _page("job-1", [(1, "before")], next_seq=1),
                _page("job-1", [(1, "before"), (2, "after")], next_seq=2),
                _page("job-1", [], next_seq=2),
            ],
        )
        h = WorkerHarness(client).run()

        self.assertEqual(h.lost, ["远端失联，任务可能仍在运行",])
        self.assertEqual(h.restored, 1)
        self.assertEqual(h.logs, [["before"], ["after"]])
        self.assertEqual(h.failed, [])
        self.assertEqual(len(h.finished), 1)
        self.assertEqual(h.finished[0][0], "succeeded")
        self.assertTrue(all("已停止" not in text for text in h.lost))
        self.assertEqual(client.log_calls[0], {"tail": 200, "since_seq": None})
        self.assertEqual(client.log_calls[1], {"tail": 200, "since_seq": 1})
        self.assertEqual(h.waits, [2.0, 2.0, 2.0, 0.25])

    def test_worker_auth_or_protocol_error_fails_without_finish_event(self):
        # 启动阶段 401：可确定没有启动，may_be_running=False。
        client = ScriptedClient(start=[RemoteAgentError("unauthorized", "认证失败", 401)])
        h = WorkerHarness(client).run()
        self.assertEqual(len(h.failed), 1)
        self.assertFalse(h.failed[0][1])
        self.assertNotIn("已停止", h.failed[0][0])
        self.assertEqual(h.finished, [])
        self.assertEqual(client.status_calls, 0)
        self.assertEqual(client.log_calls, [])

        # 拿到 job_id 后 401：任务可能仍在运行。
        client = ScriptedClient(
            start=[{"job_id": "job-1", "state": "running"}],
            statuses=[RemoteAgentError("unauthorized", "认证失败", 401)],
        )
        h = WorkerHarness(client).run()
        self.assertEqual(len(h.failed), 1)
        self.assertTrue(h.failed[0][1])
        self.assertEqual(h.finished, [])
        self.assertEqual(client.log_calls, [])

        # job_id 不一致：协议错误，任务可能仍在运行，不继续调用日志或停止。
        client = ScriptedClient(
            start=[{"job_id": "job-1", "state": "running"}],
            statuses=[{"state": "running", "job_id": "other-job"}],
        )
        h = WorkerHarness(client).run()
        self.assertEqual(len(h.failed), 1)
        self.assertTrue(h.failed[0][1])
        self.assertIn("job_id", h.failed[0][0])
        self.assertEqual(h.finished, [])
        self.assertEqual(client.log_calls, [])

        # 日志接口 400：不可重试，直接 failed(True)，不再请求状态。
        client = ScriptedClient(
            start=[{"job_id": "job-1", "state": "running"}],
            statuses=[{"state": "running", "job_id": "job-1"}],
            logs=[RemoteAgentError("invalid_request", "bad since_seq", 400)],
        )
        h = WorkerHarness(client).run()
        self.assertEqual(len(h.failed), 1)
        self.assertTrue(h.failed[0][1])
        self.assertEqual(h.finished, [])
        self.assertEqual(client.status_calls, 1)

        # 各错误摘要不含令牌。
        token = "secret-token-should-not-leak-123456"
        client = ScriptedClient(start=[RemoteAgentError("unauthorized", f"bad {token}", 401)])
        client._token = token
        h = WorkerHarness(client).run()
        self.assertNotIn(token, h.failed[0][0])

    def test_worker_log_unavailable_keeps_cursor_and_truncated_warns(self):
        client = ScriptedClient(
            start=[{"job_id": "job-1", "state": "running"}],
            statuses=[
                {"state": "running", "job_id": "job-1"},
                {"state": "running", "job_id": "job-1"},
                {"state": "succeeded", "job_id": "job-1"},
            ],
            logs=[
                _page("job-1", [], next_seq=0, available=False),
                _page("job-1", [(5, "five")], next_seq=5, truncated=True),
                _page("job-1", [], next_seq=5),
            ],
        )
        h = WorkerHarness(client).run()

        self.assertEqual(h.logs, [["five"]])
        self.assertEqual(client.log_calls[0]["since_seq"], None)
        self.assertEqual(client.log_calls[1]["since_seq"], None)
        self.assertEqual(client.log_calls[2]["since_seq"], 5)
        self.assertEqual(sum("不可用" in n for n in h.notices), 1)
        self.assertEqual(sum("部分日志可能已丢失" in n for n in h.notices), 2)
        self.assertEqual(h.finished[0][0], "succeeded")

    def test_remote_log_cursor_resets_for_new_job_and_ignores_unavailable_page(self):
        cursor = RemoteLogCursor()
        self.assertIsNone(cursor.next_seq)
        page = _page("job-a", [], next_seq=4, available=False)
        self.assertEqual(cursor.consume(page), [])
        self.assertIsNone(cursor.next_seq)
        self.assertFalse(cursor.logs_available)

        page = _page("job-a", [(1, "a"), (2, "b")], next_seq=2)
        self.assertEqual(cursor.consume(page), ["a", "b"])
        self.assertEqual(cursor.next_seq, 2)
        self.assertTrue(cursor.logs_available)

        # 同 job 重复页去重。
        page = _page("job-a", [(2, "b")], next_seq=2)
        self.assertEqual(cursor.consume(page), [])
        self.assertEqual(cursor.next_seq, 2)

        # 换 job 重置游标和已见最大 seq。
        page = _page("job-b", [(1, "new")], next_seq=1, truncated=True)
        self.assertEqual(cursor.consume(page), ["new"])
        self.assertEqual(cursor.job_id, "job-b")
        self.assertEqual(cursor.next_seq, 1)
        self.assertTrue(cursor.truncated)
        self.assertTrue(cursor.logs_available)


class RemoteClientFactoryTests(unittest.TestCase):
    def test_create_remote_client_validates_settings_without_leaking_token(self):
        token = "abcdefghijklmnopqrstuvwx"  # 24 chars
        with mock.patch("gui.remote_task.RemoteAgentClient") as cls:
            instance = object()
            cls.return_value = instance
            client = create_remote_client(
                {
                    "run_mode": "remote",
                    "remote_agent_url": " https://agent.example:8765/ ",
                    "remote_agent_ca_file": " C:/certs/ca.pem ",
                },
                env={"DFMAA_AGENT_TOKEN": "  " + token + "  "},
            )
            self.assertIs(client, instance)
            args, kwargs = cls.call_args
            self.assertEqual(args, ("https://agent.example:8765/", token))
            self.assertEqual(kwargs, {"ca_file": "C:/certs/ca.pem"})

        # 非远端模式不创建客户端。
        with self.assertRaises(RemoteAgentError) as ctx:
            create_remote_client({"run_mode": "local", "remote_agent_url": "https://a.test"}, env={"DFMAA_AGENT_TOKEN": token})
        self.assertEqual(ctx.exception.code, "client_config_error")
        self.assertEqual(ctx.exception.status, None)

        # 缺 URL。
        with self.assertRaises(RemoteAgentError) as ctx:
            create_remote_client({"run_mode": "remote", "remote_agent_url": "   "}, env={"DFMAA_AGENT_TOKEN": token})
        self.assertEqual(ctx.exception.code, "client_config_error")
        self.assertNotIn(token, str(ctx.exception))
        self.assertNotIn(token, repr(ctx.exception))

        # 缺令牌。
        with self.assertRaises(RemoteAgentError) as ctx:
            create_remote_client({"run_mode": "remote", "remote_agent_url": "https://a.test"}, env={})
        self.assertEqual(ctx.exception.code, "client_config_error")
        self.assertIn("DFMAA_AGENT_TOKEN", str(ctx.exception))

        # 短令牌：异常文本和 repr 均不含令牌。
        short = "short-token-123"
        with self.assertRaises(RemoteAgentError) as ctx:
            create_remote_client({"run_mode": "remote", "remote_agent_url": "https://a.test"}, env={"DFMAA_AGENT_TOKEN": short})
        self.assertEqual(ctx.exception.code, "client_config_error")
        self.assertNotIn(short, str(ctx.exception))
        self.assertNotIn(short, repr(ctx.exception))

        # 客户端构造异常中的令牌也要脱敏。
        with mock.patch("gui.remote_task.RemoteAgentClient", side_effect=ValueError(f"bad token {token}")):
            with self.assertRaises(RemoteAgentError) as ctx:
                create_remote_client({"run_mode": "remote", "remote_agent_url": "https://a.test"}, env={"DFMAA_AGENT_TOKEN": token})
        self.assertNotIn(token, str(ctx.exception))
        self.assertIn("***", str(ctx.exception))

        # 非回环 http 由 RemoteAgentClient 拒绝。
        with self.assertRaises(RemoteAgentError) as ctx:
            create_remote_client({"run_mode": "remote", "remote_agent_url": "http://192.168.1.20:8765"}, env={"DFMAA_AGENT_TOKEN": token})
        self.assertEqual(ctx.exception.code, "client_config_error")
        self.assertNotIn(token, str(ctx.exception))

        # 真实客户端：回环 http 可用；env=None 时读取环境变量。
        with mock.patch.dict(os.environ, {"DFMAA_AGENT_TOKEN": token}, clear=False):
            client = create_remote_client({"run_mode": "remote", "remote_agent_url": "http://127.0.0.1:8765"})
        self.assertEqual(client.base_url, "http://127.0.0.1:8765")
        self.assertNotIn(token, repr(client))

    def test_remote_status_formatting_never_renders_lost_or_unknown_as_stopped(self):
        stopped = format_remote_status("stopped")
        self.assertIn("已停止", stopped)

        states = ["connecting", "running", "stopping", "succeeded", "idle", "lost", "unknown"]
        for state in states:
            text = format_remote_status(state)
            self.assertNotIn("已停止", text, state)
        for state in ("lost", "unknown", "failed"):
            self.assertIn("可能仍在运行", format_remote_status(state, "网络异常"), state)
        self.assertIn("远端正在连接", format_remote_status("connecting"))
        self.assertIn("远端运行中", format_remote_status("running"))
        self.assertIn("等待确认", format_remote_status("stopping"))
        self.assertIn("已完成", format_remote_status("succeeded"))
        self.assertIn("失败", format_remote_status("failed", "boom", may_be_running=False))
        self.assertNotIn("可能仍在运行", format_remote_status("failed", "boom", may_be_running=False))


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
        self.parent = parent
        self.started = False
        self.stop_requested = False
        self.cancel_requested = False
        self._running = False
        self.started_job = _DummySignal()
        self.status_received = _DummySignal()
        self.logs_received = _DummySignal()
        self.log_notice = _DummySignal()
        self.job_finished = _DummySignal()
        self.failed = _DummySignal()
        self.connection_lost = _DummySignal()
        self.connection_restored = _DummySignal()
        FakeWorker.created.append(self)

    def start(self):
        self.started = True
        self._running = True

    def request_stop(self):
        self.stop_requested = True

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
        state_mod.build_start_payload = mock.Mock(return_value={"task": "BlackSiteAutoCraftEntry", "task_config": {"config_version": 1}})
        self.states = []

    def tearDown(self):
        for name, value in self._saved.items():
            setattr(self.state_mod, name, value)
        for state in self.states:
            state.deleteLater()
        self.app.processEvents()
        self.tmp.cleanup()

    def _new_state(self, *, run_mode="remote", url="http://127.0.0.1:8765"):
        data = {"run_mode": run_mode, "remote_agent_url": url}
        self.gui_settings_path.write_text(json.dumps(data), encoding="utf-8")
        state = self.state_mod.AppState()
        self.states.append(state)
        return state

    def test_remote_start_uses_worker_and_shows_logs_without_local_refresh(self):
        state = self._new_state()
        task_states = []
        logs = []
        entries = []
        statuses = []
        state.task_state_changed.connect(lambda running, label: task_states.append((running, label)))
        state.log_received.connect(logs.append)
        state.log_entry_received.connect(entries.append)
        state.remote_status_changed.connect(statuses.append)

        with mock.patch.object(state, "_parse_log_line", side_effect=AssertionError("remote logs must not parse local state")), \
             mock.patch.object(state, "_save_bench_state", side_effect=AssertionError("remote logs must not save bench state")):
            state.start_maa_task("BlackSiteAutoCraftEntry", "单次静态队列制造")
            self.assertEqual(len(FakeWorker.created), 1)
            worker = FakeWorker.created[0]
            self.assertTrue(worker.started)
            self.assertIsNone(state._runner_proc)
            self.assertTrue(state.is_running)
            self.assertEqual(task_states[0], (True, "远端：单次静态队列制造"))
            self.assertEqual(state._current_task_label, "单次静态队列制造")
            self.assertIn("正在连接", state._remote_status_text)
            self.assertEqual(self.state_mod.build_start_payload.call_args.kwargs["task"], "BlackSiteAutoCraftEntry")
            self.assertEqual(self.state_mod.build_start_payload.call_args.kwargs["env"], "prod")
            self.assertEqual(self.state_mod.build_start_payload.call_args.kwargs["level"], "all")
            self.assertIs(self.state_mod.build_start_payload.call_args.kwargs["dry_run"], False)

            worker.started_job.emit("job-1", {"state": "running", "job_id": "job-1"})
            self.assertEqual(state._remote_job_id, "job-1")
            self.assertEqual(state._remote_status_text, "远端运行中")

            worker.logs_received.emit(["远端第一行", "远端第二行"])
            self.assertIn("远端第一行", logs)
            self.assertIn("远端第二行", logs)
            self.assertEqual(len(entries), len(logs))
            self.assertFalse(self.state_mod.BENCH_STATE_PATH.exists())
            self.assertTrue(state.is_running)

            worker.job_finished.emit("succeeded", {"state": "succeeded", "job": {"job_id": "job-1"}})
            self.assertFalse(state.is_running)
            self.assertEqual(task_states[-1], (False, ""))
            self.assertEqual(state._remote_status_text, "远端任务已完成")
            self.assertIsNone(state._remote_worker)

    def test_remote_unknown_failure_blocks_new_task_until_cancel(self):
        state = self._new_state()
        task_states = []
        statuses = []
        state.task_state_changed.connect(lambda running, label: task_states.append((running, label)))
        state.remote_status_changed.connect(statuses.append)
        state.start_maa_task("BlackSiteAutoCraftEntry", "测试远端")
        worker = FakeWorker.created[0]

        worker.failed.emit("认证失败", True)
        self.assertTrue(state.is_running)
        self.assertTrue(state._remote_unknown)
        self.assertIn("状态未知", "".join(statuses))
        self.assertIn("可能仍在运行", "".join(statuses))
        self.assertNotIn("已停止", "".join(statuses))

        # 状态未知时不允许启动第二个任务。
        state.start_maa_task("BlackSiteAutoCraftEntry", "第二个任务")
        self.assertEqual(len(FakeWorker.created), 1)

        worker._running = False  # 真实 worker 发出 failed 后即结束 run()
        state.cancel_remote_monitoring()
        self.assertFalse(state.is_running)
        self.assertFalse(state._remote_unknown)
        self.assertFalse(worker.stop_requested)

    def test_remote_stop_requests_worker_stop_and_cancel_does_not_stop_remote(self):
        state = self._new_state()
        state.start_maa_task("BlackSiteAutoCraftEntry", "测试停止")
        worker = FakeWorker.created[0]
        worker.started_job.emit("job-1", {"state": "running"})

        state.stop_maa_task()
        self.assertTrue(worker.stop_requested)
        self.assertFalse(worker.cancel_requested)
        self.assertIn("等待确认", state._remote_status_text)

        # 关闭窗口/取消监视只取消本地 worker，不再发 stop_job。
        state.cancel_remote_monitoring()
        self.assertFalse(state.is_running)
        self.assertTrue(worker.cancel_requested)
        self.assertEqual(worker.stop_requested, True)  # 仍只是之前那次，无新增接口可断言数量

    def test_remote_start_config_error_does_not_create_worker(self):
        from agent.remote_client import RemoteAgentError

        state = self._new_state()
        self.state_mod.create_remote_client = mock.Mock(
            side_effect=RemoteAgentError("client_config_error", "未设置环境变量 DFMAA_AGENT_TOKEN", None)
        )
        state.start_maa_task("BlackSiteAutoCraftEntry", "测试失败")
        self.assertFalse(state.is_running)
        self.assertEqual(len(FakeWorker.created), 0)
        self.assertIn("远端启动失败", state._remote_status_text)
        self.assertIn("DFMAA_AGENT_TOKEN", state._remote_status_text)

    def test_unknown_run_mode_is_normalized_to_local(self):
        state = self._new_state(run_mode="something-else")
        self.assertEqual(state.gui_settings["run_mode"], "local")
        self.assertEqual(state._run_mode(), "local")

        state.save_gui_settings({"run_mode": "remote"})
        self.assertEqual(state.gui_settings["run_mode"], "remote")
        state.save_gui_settings({"run_mode": "invalid"})
        self.assertEqual(state.gui_settings["run_mode"], "local")


if __name__ == "__main__":
    unittest.main()
