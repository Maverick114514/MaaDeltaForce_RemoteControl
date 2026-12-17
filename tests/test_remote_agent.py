from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import yaml

import remote_agent as remote_agent_entry
from agent import remote_agent as remote_agent_module
from agent.remote_agent import (
    JobManager,
    RemoteAgentConfig,
    RemoteAgentServer,
    validate_agent_bind,
)
from agent.remote_protocol import (
    MAX_BODY_BYTES,
    REMOTE_STARTED_MARKER,
    RemoteProtocolError,
    build_start_payload,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TOKEN = "t" * 32


def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class FakeProc:
    def __init__(
        self,
        lines=(),
        *,
        exit_code=0,
        auto_exit=True,
        ignore_signal=False,
        pid=4242,
    ):
        self.pid = pid
        self._lines = list(lines)
        self._lock = threading.Lock()
        self.returncode = exit_code if auto_exit else None
        self._done = threading.Event()
        if auto_exit:
            self._done.set()
        self.signals = []
        self.terminated = False
        self.ignore_signal = ignore_signal

    @property
    def stdout(self):
        return iter(self._lines)

    def wait(self, timeout=None):
        if not self._done.wait(timeout):
            raise subprocess.TimeoutExpired(self.pid, timeout or 0)
        return self.returncode

    def poll(self):
        return self.returncode

    def finish(self, code):
        with self._lock:
            if self.returncode is None:
                self.returncode = code
            self._done.set()

    def send_signal(self, sig):
        self.signals.append(sig)
        if not self.ignore_signal:
            self.finish(0)

    def terminate(self):
        self.terminated = True
        self.finish(1)


class PopenRecorder:
    def __init__(self, procs=()):
        self.procs = list(procs)
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        if self.procs:
            return self.procs.pop(0)
        return FakeProc()


def local_config(**overrides):
    config = {
        "tech": [["甲", 2]],
        "work": [["乙", 1]],
        "medical": [],
        "armor": [],
        "auto_exit_cloud_on_wait": True,
        "cloud_exit_min_wait": 600,
        "cloud_wake_lead_seconds": 150,
        "cloud_keepalive_interval": 180,
        "stash_full_retry_interval": 1800,
        "notify_webhook_url": "",
    }
    config.update(overrides)
    return config


def payload(**overrides):
    kwargs = dict(task="BlackSiteCraftLoopEntry", env="prod", level="all")
    kwargs.update(overrides)
    return build_start_payload(local_config(), **kwargs)


class ManagerHarness:
    def __init__(
        self,
        tmp,
        procs=(),
        *,
        identity=None,
        terminate=None,
        grace=0.2,
        log_limit=500,
        base_config=None,
        base_path=None,
    ):
        self.tmp = Path(tmp)
        self.base_path = Path(base_path) if base_path else self.tmp / "user_config.yaml"
        if base_path is None:
            data = {
                "local_launcher_path": "C:/remote/launcher.exe",
                "local_exit_timeout_seconds": 17,
                "remote_agent_port": 9999,
            }
            if base_config is not None:
                data = base_config
            self.base_path.write_text(
                yaml.safe_dump(data, allow_unicode=True), encoding="utf-8"
            )
        self.recorder = PopenRecorder(procs)
        self.identity = identity or (lambda pid: (1000, "C:/Python/python.exe"))
        self.terminate_calls = []

        def terminate_proc(pid, create_time):
            self.terminate_calls.append((pid, create_time))
            return terminate(pid, create_time) if terminate else True

        self.manager = JobManager(
            PROJECT_ROOT,
            state_dir=self.tmp / "state",
            user_config_path=self.base_path,
            popen_factory=self.recorder,
            stop_grace_sec=grace,
            log_limit=log_limit,
            process_identity=self.identity,
            terminate_process=terminate_proc,
        )


class JobManagerTests(unittest.TestCase):
    def test_start_launches_runner_with_native_controller_and_whitelisted_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = FakeProc(["hello", "世界"])
            h = ManagerHarness(tmp, [proc])
            result = h.manager.start("req-1", payload())
            job_id = result["job_id"]
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))
            status = h.manager.status()
            self.assertEqual(status["state"], "succeeded")
            self.assertEqual(status["job"]["job_id"], job_id)
            self.assertEqual(status["job"]["exit_code"], 0)
            self.assertEqual(len(h.recorder.calls), 1)
            argv, kwargs = h.recorder.calls[0]
            self.assertIn("-X", argv)
            self.assertIn("utf8", argv)
            self.assertIn("--controller", argv)
            self.assertEqual(argv[argv.index("--controller") + 1], "native")
            self.assertEqual(argv[argv.index("--task") + 1], "BlackSiteCraftLoopEntry")
            self.assertEqual(argv[argv.index("--env") + 1], "prod")
            self.assertEqual(argv[argv.index("--level") + 1], "all")
            self.assertEqual(argv[argv.index("--keepalive") + 1], "180")
            self.assertNotIn("--profit", argv)
            self.assertNotIn("--loop", argv)
            self.assertEqual(Path(kwargs["cwd"]), PROJECT_ROOT)
            self.assertEqual(kwargs["env"]["PYTHONUTF8"], "1")
            self.assertEqual(kwargs["env"]["PYTHONUNBUFFERED"], "1")
            snapshot = Path(kwargs["env"]["DFMAA_USER_CONFIG"])
            self.assertTrue(snapshot.is_absolute())
            self.assertTrue(snapshot.is_file())
            self.assertEqual(snapshot.parent.name, job_id)
            if os.name == "nt":
                self.assertTrue(
                    kwargs["creationflags"] & subprocess.CREATE_NEW_PROCESS_GROUP
                )
            self.assertEqual(proc.signals, [])
            self.assertFalse(proc.terminated)

    def test_start_writes_task_snapshot_from_remote_base_and_request_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = ManagerHarness(tmp, [FakeProc()])
            original = h.base_path.read_bytes()
            request_config = local_config(
                tech=[["新物品", 5]],
                work=[],
                medical=[["药", 1]],
                armor=[["甲片", -1]],
                cloud_keepalive_interval=300,
                cloud_exit_min_wait=900,
                cloud_wake_lead_seconds=60,
                stash_full_retry_interval=900,
                auto_exit_cloud_on_wait=False,
                notify_webhook_url="https://example.test/hook",
            )
            p = build_start_payload(request_config, task="BlackSiteProfitCraftEntry")
            h.manager.start("req-snap", p)
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))
            _, kwargs = h.recorder.calls[0]
            snapshot_path = Path(kwargs["env"]["DFMAA_USER_CONFIG"])
            snapshot = yaml.safe_load(snapshot_path.read_text(encoding="utf-8"))
            for key, value in request_config.items():
                self.assertEqual(snapshot[key], value, key)
            self.assertEqual(snapshot["local_launcher_path"], "C:/remote/launcher.exe")
            self.assertEqual(snapshot["local_exit_timeout_seconds"], 17)
            self.assertEqual(snapshot["remote_agent_port"], 9999)
            self.assertEqual(h.base_path.read_bytes(), original)
            argv, _ = h.recorder.calls[0]
            self.assertEqual(argv[argv.index("--keepalive") + 1], "300")

    def test_training_legacy_payload_shape_is_not_written_to_state_or_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = ManagerHarness(tmp, [FakeProc()])
            p = build_start_payload(
                local_config(notify_webhook_url="https://example.test/secret-hook"),
                task="BlackSiteAutoCraftEntry",
            )
            h.manager.start("req-a", p)
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))
            state_text = h.manager.state_file.read_text(encoding="utf-8")
            status_text = json.dumps(h.manager.status(), ensure_ascii=False)
            for text in (state_text, status_text):
                self.assertNotIn("task_config", text)
                self.assertNotIn("secret-hook", text)
            self.assertNotIn("task_config", h.manager.status()["job"])

    def test_task_snapshots_are_isolated_between_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = ManagerHarness(tmp, [FakeProc(), FakeProc()])
            p1 = build_start_payload(local_config(tech=[["第一", 1]]), task="BlackSiteCraftLoopEntry")
            p2 = build_start_payload(local_config(tech=[["第二", 2]]), task="BlackSiteCraftLoopEntry")
            r1 = h.manager.start("req-1", p1)
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))
            r2 = h.manager.start("req-2", p2)
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))
            snap1 = Path(h.recorder.calls[0][1]["env"]["DFMAA_USER_CONFIG"])
            snap2 = Path(h.recorder.calls[1][1]["env"]["DFMAA_USER_CONFIG"])
            self.assertNotEqual(snap1, snap2)
            self.assertEqual(yaml.safe_load(snap1.read_text(encoding="utf-8"))["tech"], [["第一", 1]])
            self.assertEqual(yaml.safe_load(snap2.read_text(encoding="utf-8"))["tech"], [["第二", 2]])
            self.assertNotEqual(r1["job_id"], r2["job_id"])

    def test_start_rejects_missing_or_malformed_base_config_without_spawn(self):
        cases = [
            ("missing", None),
            ("empty", ""),
            ("list", "[]"),
            ("empty-map", "{}"),
            ("bad-yaml", "a: [unclosed"),
        ]
        for name, text in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                base_path = Path(tmp) / "user_config.yaml"
                if text is not None:
                    base_path.write_text(text, encoding="utf-8")
                h = ManagerHarness(tmp, [], base_path=base_path)
                with self.assertRaises(RemoteProtocolError) as cm:
                    h.manager.start("req-bad", payload())
                self.assertEqual(cm.exception.code, "agent_config_error")
                self.assertEqual(h.recorder.calls, [])
                self.assertFalse(h.manager.status()["busy"])
                self.assertNotIn("local_launcher_path", str(cm.exception))

    def test_start_rejects_second_job_while_busy(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = FakeProc(auto_exit=False)
            h = ManagerHarness(tmp, [proc])
            first = h.manager.start("req-1", payload())
            self.assertEqual(first["state"], "running")
            with self.assertRaises(RemoteProtocolError) as cm:
                h.manager.start("req-2", payload())
            self.assertEqual(cm.exception.code, "job_conflict")
            self.assertEqual(len(h.recorder.calls), 1)
            proc.finish(0)
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))

    def test_duplicate_request_id_returns_same_job_without_spawn(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = ManagerHarness(tmp, [FakeProc(), FakeProc()])
            p = payload()
            first = h.manager.start("req-same", p)
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))
            second = h.manager.start("req-same", p)
            self.assertEqual(first["job_id"], second["job_id"])
            self.assertEqual(len(h.recorder.calls), 1)
            self.assertEqual(h.manager.status()["state"], "succeeded")

    def test_job_transitions_to_succeeded_and_failed_by_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = ManagerHarness(tmp, [FakeProc(exit_code=0), FakeProc(exit_code=3)])
            h.manager.start("req-ok", payload())
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))
            status = h.manager.status()
            self.assertEqual(status["state"], "succeeded")
            self.assertEqual(status["job"]["exit_code"], 0)
            self.assertEqual(status["job"]["error"], None)
            h.manager.start("req-fail", payload())
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))
            status = h.manager.status()
            self.assertEqual(status["state"], "failed")
            self.assertEqual(status["job"]["exit_code"], 3)
            self.assertIn("3", status["job"]["error"])

    def test_logs_are_bounded_and_report_truncation(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = FakeProc(["l1", "l2", "l3", "l4", "l5"])
            h = ManagerHarness(tmp, [proc], log_limit=3)
            h.manager.start("req-logs", payload())
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))
            page = h.manager.logs(tail=99)
            self.assertTrue(page["logs_available"])
            self.assertEqual([line["seq"] for line in page["lines"]], [3, 4, 5])
            self.assertEqual([line["text"] for line in page["lines"]], ["l3", "l4", "l5"])
            self.assertEqual(page["next_seq"], 6)
            self.assertFalse(page["truncated"])
            old = h.manager.logs(tail=2, since_seq=0)
            self.assertTrue(old["truncated"])
            self.assertEqual([line["seq"] for line in old["lines"]], [3, 4])
            self.assertEqual(old["next_seq"], 5)
            clamped = h.manager.logs(tail=0)
            self.assertEqual([line["text"] for line in clamped["lines"]], ["l5"])

    def test_logs_since_seq_returns_only_new_lines_and_reports_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = ManagerHarness(tmp, [FakeProc(["a", "b"])])
            h.manager.start("req-since", payload())
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))
            page = h.manager.logs(tail=10)
            self.assertEqual(page["next_seq"], 3)
            empty = h.manager.logs(tail=10, since_seq=page["next_seq"])
            self.assertEqual(empty["lines"], [])
            self.assertEqual(empty["next_seq"], 3)
            later = h.manager.logs(tail=10, since_seq=1)
            self.assertEqual([line["text"] for line in later["lines"]], ["b"])
            self.assertFalse(later["truncated"])
            with self.assertRaises(RemoteProtocolError):
                h.manager.logs(since_seq=-1)

    def test_stop_sends_graceful_signal_then_terminates_only_owned_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = FakeProc(auto_exit=False, ignore_signal=True)
            h = ManagerHarness(tmp, [proc], grace=0.05)
            result = h.manager.start("req-stop", payload())
            self.assertEqual(result["state"], "running")
            stop_result = h.manager.stop()
            self.assertEqual(stop_result, {"state": "stopping"})
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))
            status = h.manager.status()
            self.assertEqual(status["state"], "stopped")
            self.assertEqual(proc.signals, [remote_agent_module.STOP_SIGNAL])
            self.assertTrue(proc.terminated)

    def test_stop_graceful_signal_sufficient_does_not_terminate(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = FakeProc(auto_exit=False, ignore_signal=False)
            h = ManagerHarness(tmp, [proc], grace=1.0)
            h.manager.start("req-grace", payload())
            h.manager.stop()
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))
            self.assertEqual(h.manager.status()["state"], "stopped")
            self.assertEqual(proc.signals, [remote_agent_module.STOP_SIGNAL])
            self.assertFalse(proc.terminated)

    def test_invalid_action_does_not_spawn_and_logs_available_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = ManagerHarness(tmp, [])
            before = h.manager.logs(tail=5)
            self.assertEqual(before["job_id"], None)
            self.assertEqual(before["lines"], [])
            self.assertEqual(before["next_seq"], 1)
            self.assertTrue(before["logs_available"])
            with self.assertRaises(RemoteProtocolError):
                h.manager.start("req-bad", {"task": "BlackSiteCraftLoopEntry"})


class RecoverTests(unittest.TestCase):
    def _write_state(self, h, *, state="running", pid=555, create_time=777, request_id="req-old"):
        h.manager.state_dir.mkdir(parents=True, exist_ok=True)
        data = {
            "job_id": "job-old",
            "request_id": request_id,
            "task": "BlackSiteCraftLoopEntry",
            "env": "prod",
            "runner_pid": pid,
            "runner_create_time": create_time,
            "state": state,
            "started_at": 100.0,
            "finished_at": None,
            "exit_code": None,
            "error": None,
        }
        h.manager.state_file.write_text(json.dumps(data), encoding="utf-8")

    def _recovered_manager(self, tmp, identities, term_records=None):
        h = ManagerHarness(
            tmp,
            [FakeProc()],
            identity=lambda pid: identities.get(pid),
            terminate=lambda pid, ct: (term_records.append((pid, ct)) if term_records is not None else None) or True,
        )
        self._write_state(h)
        h.manager.recover()
        return h

    def test_recover_busy_for_alive_matching_runner(self):
        with tempfile.TemporaryDirectory() as tmp:
            records = []
            h = self._recovered_manager(tmp, {555: (777, "C:/python.exe")}, records)
            status = h.manager.status()
            self.assertTrue(status["busy"])
            self.assertEqual(status["state"], "running")
            self.assertEqual(status["job"]["job_id"], "job-old")
            logs = h.manager.logs(tail=10)
            self.assertFalse(logs["logs_available"])
            self.assertEqual(logs["lines"], [])
            self.assertEqual(logs["job_id"], "job-old")
            with self.assertRaises(RemoteProtocolError) as cm:
                h.manager.start("req-new", payload())
            self.assertEqual(cm.exception.code, "job_conflict")
            h.manager.stop()
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))
            self.assertEqual(records, [(555, 777)])
            self.assertEqual(h.manager.status()["state"], "stopped")
            logs = h.manager.logs(tail=10, since_seq=4)
            self.assertFalse(logs["logs_available"])
            self.assertEqual(logs["next_seq"], 4)

    def test_recover_does_not_terminate_when_identity_changed_before_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            identities = {555: (777, "C:/python.exe")}
            records = []
            h = self._recovered_manager(tmp, identities, records)
            identities[555] = (888, "C:/python.exe")
            h.manager.stop()
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))
            self.assertEqual(records, [])
            self.assertEqual(h.manager.status()["state"], "failed")

    def test_recover_marks_old_job_failed_when_runner_identity_mismatches(self):
        for identities in ({}, {555: (888, "C:/python.exe")}):
            with self.subTest(identities=identities), tempfile.TemporaryDirectory() as tmp:
                h = self._recovered_manager(tmp, identities)
                status = h.manager.status()
                self.assertFalse(status["busy"])
                self.assertEqual(status["state"], "failed")
                self.assertEqual(status["job"]["job_id"], "job-old")
                self.assertIn("已不在运行", status["job"]["error"])
                # 最近一次任务的 request_id 仍然幂等：返回原失败结果，不重新启动
                duplicate = h.manager.start("req-old", payload())
                self.assertEqual(duplicate["job_id"], "job-old")
                self.assertEqual(duplicate["state"], "failed")
                self.assertEqual(len(h.recorder.calls), 0)
                # 新任务可以启动
                started = h.manager.start("req-new", payload())
                self.assertEqual(len(h.recorder.calls), 1)
                self.assertTrue(started["job_id"].startswith("job-"))
                self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))

    def test_recover_stopping_state_restores_running_when_alive(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = ManagerHarness(
                tmp,
                [FakeProc()],
                identity=lambda pid: (777, "C:/python.exe") if pid == 555 else None,
            )
            self._write_state(h, state="stopping")
            h.manager.recover()
            self.assertEqual(h.manager.status()["state"], "running")
            self.assertTrue(h.manager.status()["busy"])


class BindTests(unittest.TestCase):
    def test_validate_bind_allows_loopback_without_tls(self):
        validate_agent_bind("127.0.0.1", "", "")
        validate_agent_bind("localhost", "", "")
        validate_agent_bind("::1", "", "")

    def test_validate_bind_requires_tls_when_not_loopback(self):
        for host in ("0.0.0.0", "192.168.1.20"):
            with self.subTest(host=host):
                with self.assertRaises(ValueError):
                    validate_agent_bind(host, "", "")
                with self.assertRaises(ValueError):
                    validate_agent_bind(host, "cert.pem", "")
                with self.assertRaises(ValueError):
                    validate_agent_bind(host, "", "key.pem")
                validate_agent_bind(host, "cert.pem", "key.pem")

    def test_validate_bind_rejects_empty_host(self):
        with self.assertRaises(ValueError):
            validate_agent_bind("", "", "")

    def test_server_rejects_short_token_and_bad_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = ManagerHarness(tmp)
            with self.assertRaises(ValueError):
                RemoteAgentServer(RemoteAgentConfig(port=0), h.manager, token="short")
            with self.assertRaises(ValueError):
                RemoteAgentServer(RemoteAgentConfig(port=70000), h.manager, token=TOKEN)


class HttpServerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.harness = ManagerHarness(self._tmp.name, [FakeProc(["server-log"])])
        self.server = RemoteAgentServer(
            RemoteAgentConfig(host="127.0.0.1", port=0),
            self.harness.manager,
            token=TOKEN,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.assertTrue(wait_for(lambda: self.server._serve_started, 2.0))

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(timeout=3.0)
        self._tmp.cleanup()

    def _post(self, path, body, token=TOKEN, request_id="req-1"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.server.port}{path}",
            data=data,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            return exc.code, json.loads(raw)

    def _envelope(self, command, payload_data=None, request_id="req-1"):
        return {
            "version": 1,
            "request_id": request_id,
            "command": command,
            "payload": payload_data if payload_data is not None else {},
        }

    def test_http_requires_valid_token(self):
        for token in (None, "w" * 32):
            status, body = self._post("/v1/commands", self._envelope("ping"), token=token)
            self.assertEqual(status, 401)
            self.assertFalse(body["ok"])
            self.assertEqual(body["error"]["code"], "unauthorized")
            self.assertNotIn(TOKEN, json.dumps(body))

    def test_http_ping_and_unknown_path(self):
        status, body = self._post("/v1/commands", self._envelope("ping"))
        self.assertEqual(status, 200)
        self.assertEqual(body["version"], 1)
        self.assertEqual(body["request_id"], "req-1")
        self.assertTrue(body["ok"])
        self.assertEqual(body["result"]["state"], "idle")
        self.assertFalse(body["result"]["busy"])
        self.assertTrue(body["result"]["device_name"])
        status, body = self._post("/v1/other", self._envelope("ping"))
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "not_found")

    def test_http_rejects_oversized_body_before_reading(self):
        sock = socket.create_connection(("127.0.0.1", self.server.port), timeout=5)
        try:
            headers = (
                "POST /v1/commands HTTP/1.1\r\n"
                "Host: 127.0.0.1\r\n"
                f"Authorization: Bearer {TOKEN}\r\n"
                "Content-Type: application/json\r\n"
                f"Content-Length: {MAX_BODY_BYTES + 1}\r\n"
                "Connection: close\r\n\r\n"
            )
            sock.sendall(headers.encode("ascii"))
            chunks = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
            raw = b"".join(chunks)
        finally:
            sock.close()
        head, _, body_bytes = raw.partition(b"\r\n\r\n")
        self.assertIn(b" 413 ", head.split(b"\r\n")[0])
        body = json.loads(body_bytes.decode("utf-8"))
        self.assertEqual(body["error"]["code"], "request_too_large")

    def test_http_start_status_logs_and_stop(self):
        request_id = "req-http"
        status, body = self._post(
            "/v1/commands",
            self._envelope("start_job", payload(), request_id=request_id),
            request_id=request_id,
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        job_id = body["result"]["job_id"]
        self.assertTrue(wait_for(lambda: not self.harness.manager.status()["busy"]))
        status, body = self._post(
            "/v1/commands", self._envelope("get_status", request_id="s1")
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["state"], "succeeded")
        self.assertEqual(body["result"]["job"]["job_id"], job_id)
        status, body = self._post(
            "/v1/commands",
            self._envelope("get_logs", {"tail": 10, "since_seq": 0}, request_id="l1"),
        )
        self.assertEqual(status, 200)
        logs = body["result"]
        self.assertEqual(logs["job_id"], job_id)
        self.assertEqual(logs["lines"], [{"seq": 1, "text": "server-log"}])
        self.assertEqual(logs["next_seq"], 2)
        self.assertTrue(logs["logs_available"])

    def test_http_error_mapping_and_payload_validation(self):
        bad_version = self._envelope("ping")
        bad_version["version"] = 3
        status, body = self._post("/v1/commands", bad_version)
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "unsupported_version")
        status, body = self._post("/v1/commands", self._envelope("nope"))
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "unknown_command")
        status, body = self._post(
            "/v1/commands", self._envelope("get_logs", {"since_seq": -1})
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "invalid_request")
        status, body = self._post("/v1/commands", b"not json")
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "invalid_request")


class EntrypointTests(unittest.TestCase):
    def test_main_generates_master_token_when_env_is_missing(self):
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "user_config.yaml"
            config_path.write_text(
                yaml.safe_dump(
                    {
                        "remote_agent_host": "127.0.0.1",
                        "remote_agent_port": 8765,
                        "remote_agent_tls_cert": "",
                        "remote_agent_tls_key": "",
                    }
                ),
                encoding="utf-8",
            )
            class FakeServer:
                def __init__(self, config, manager, *, token=None, **kwargs):
                    self.config = config
                    self.port = config.port
                    self.token = token
                def serve_forever(self):
                    pass
                def shutdown(self):
                    pass

            env = {k: v for k, v in os.environ.items() if k != "DFMAA_AGENT_TOKEN"}
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                remote_agent_module, "RemoteAgentServer", FakeServer
            ), redirect_stdout(io.StringIO()):
                code = remote_agent_entry.main(
                    ["--config", str(config_path), "--state-dir", str(Path(tmp) / "state")]
                )
            self.assertEqual(code, 0)
            token_file = Path(tmp) / "state" / "agent_token.txt"
            self.assertTrue(token_file.is_file())
            self.assertGreaterEqual(len(token_file.read_text(encoding="utf-8").strip()), 24)

    def test_main_refuses_missing_or_short_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "user_config.yaml"
            config_path.write_text(
                yaml.safe_dump(
                    {
                        "remote_agent_host": "127.0.0.1",
                        "remote_agent_port": 8765,
                        "remote_agent_tls_cert": "",
                        "remote_agent_tls_key": "",
                    }
                ),
                encoding="utf-8",
            )
            for token in ("", "short"):
                with self.subTest(token=token):
                    env = dict(os.environ)
                    if token is None:
                        env.pop("DFMAA_AGENT_TOKEN", None)
                    else:
                        env["DFMAA_AGENT_TOKEN"] = token
                    with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                        remote_agent_module,
                        "RemoteAgentServer",
                        side_effect=AssertionError("不应创建监听服务"),
                    ):
                        code = remote_agent_entry.main(
                            [
                                "--config",
                                str(config_path),
                                "--state-dir",
                                str(Path(tmp) / "state"),
                            ]
                        )
                    self.assertEqual(code, 1)

    def test_main_refuses_missing_config_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["DFMAA_AGENT_TOKEN"] = TOKEN
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                remote_agent_module,
                "RemoteAgentServer",
                side_effect=AssertionError("不应创建监听服务"),
            ):
                code = remote_agent_entry.main(
                    [
                        "--config",
                        str(Path(tmp) / "missing.yaml"),
                        "--state-dir",
                        str(Path(tmp) / "state"),
                    ]
                )
            self.assertEqual(code, 1)


class EntrypointAutoCertificateTests(unittest.TestCase):
    def _config(self, tmp: str, **overrides) -> Path:
        data = {
            "remote_agent_host": "127.0.0.1",
            "remote_agent_port": 8765,
            "remote_agent_tls_cert": "",
            "remote_agent_tls_key": "",
        }
        data.update(overrides)
        path = Path(tmp) / "user_config.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        return path

    def test_main_generates_certificate_and_prints_fingerprint(self):
        from contextlib import redirect_stdout

        from agent.remote_tls import certificate_fingerprint_file

        class FakeServer:
            def __init__(self, config, manager, *, token=None, **kwargs):
                self.config = config
                self.port = config.port

            def serve_forever(self):
                pass

            def shutdown(self):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            config_path = self._config(tmp, remote_agent_host="0.0.0.0")
            state_dir = Path(tmp) / "state"
            stdout = io.StringIO()
            env = dict(os.environ)
            env["DFMAA_AGENT_TOKEN"] = TOKEN
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                remote_agent_module, "RemoteAgentServer", FakeServer
            ), redirect_stdout(stdout):
                code = remote_agent_entry.main(
                    [
                        "--config",
                        str(config_path),
                        "--state-dir",
                        str(state_dir),
                    ]
                )
            self.assertEqual(code, 0)
            cert = state_dir / "identity" / "agent.crt"
            key = state_dir / "identity" / "agent.key"
            self.assertTrue(cert.is_file())
            self.assertTrue(key.is_file())
            self.assertIn(
                f"TLS 证书指纹（SHA-256）：{certificate_fingerprint_file(cert)}",
                stdout.getvalue(),
            )

    def test_main_keeps_loopback_http_without_generating_identity(self):
        from contextlib import redirect_stdout

        class FakeServer:
            def __init__(self, config, manager, *, token=None, **kwargs):
                self.config = config
                self.port = config.port

            def serve_forever(self):
                pass

            def shutdown(self):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            config_path = self._config(tmp)
            state_dir = Path(tmp) / "state"
            stdout = io.StringIO()
            env = dict(os.environ)
            env["DFMAA_AGENT_TOKEN"] = TOKEN
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                remote_agent_module, "RemoteAgentServer", FakeServer
            ), redirect_stdout(stdout):
                code = remote_agent_entry.main(
                    [
                        "--config",
                        str(config_path),
                        "--state-dir",
                        str(state_dir),
                    ]
                )
            self.assertEqual(code, 0)
            self.assertFalse((state_dir / "identity").exists())
            self.assertNotIn("TLS 证书指纹", stdout.getvalue())

    def test_main_refuses_partial_custom_certificate(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = self._config(tmp, remote_agent_tls_cert="cert.pem")
            env = dict(os.environ)
            env["DFMAA_AGENT_TOKEN"] = TOKEN
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                remote_agent_module,
                "RemoteAgentServer",
                side_effect=AssertionError("不应创建监听服务"),
            ):
                code = remote_agent_entry.main(
                    [
                        "--config",
                        str(config_path),
                        "--state-dir",
                        str(Path(tmp) / "state"),
                    ]
                )
            self.assertEqual(code, 1)
            self.assertFalse((Path(tmp) / "state" / "identity").exists())


class StartConfirmationTests(unittest.TestCase):
    def test_runner_marker_sets_started_for_running_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = FakeProc(
                [f"{REMOTE_STARTED_MARKER} task=BlackSiteCraftLoopEntry"],
                auto_exit=False,
            )
            h = ManagerHarness(tmp, [proc])
            result = h.manager.start("req-started", payload())
            self.assertEqual(result["job_id"], h.manager.status()["job"]["job_id"])
            self.assertTrue(wait_for(lambda: h.manager.status()["started"]))
            status = h.manager.status()
            self.assertEqual(status["state"], "running")
            self.assertTrue(status["started"])
            self.assertTrue(status["job"]["started"])
            # 确认前重复使用同一 request_id 仍返回同一 job，不启动第二个 runner。
            again = h.manager.start("req-started", payload())
            self.assertEqual(again["job_id"], result["job_id"])
            self.assertEqual(len(h.recorder.calls), 1)
            h.manager.stop()
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))

    def test_failure_before_marker_keeps_started_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = FakeProc(["booting"], exit_code=3)
            h = ManagerHarness(tmp, [proc])
            h.manager.start("req-failed", payload())
            self.assertTrue(wait_for(lambda: not h.manager.status()["busy"]))
            status = h.manager.status()
            self.assertEqual(status["state"], "failed")
            self.assertFalse(status["started"])
            self.assertFalse(status["job"]["started"])
            self.assertIn("3", status["job"]["error"])

if __name__ == "__main__":
    unittest.main()
