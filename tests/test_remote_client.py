from __future__ import annotations

import io
import json
import os
import ssl
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import remote_ctl
from agent.remote_client import RemoteAgentClient, RemoteAgentError, RemoteLogCursor
from agent.remote_protocol import (
    CONFIG_SCHEMA_VERSION,
    PROTOCOL_VERSION,
    TASK_CONFIG_KEYS,
    RemoteProtocolError,
)


class FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self._data = (
            payload
            if isinstance(payload, bytes)
            else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        )
        self.closed = False

    def read(self):
        return self._data

    def close(self):
        self.closed = True


class Opener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request, timeout=None, **kwargs):
        self.requests.append((request, timeout, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


def ok_envelope(result, request_id="", **extra):
    body = {"version": PROTOCOL_VERSION, "request_id": request_id, "ok": True, "result": result}
    body.update(extra)
    return body


def error_envelope(code, message="失败", request_id=""):
    return {
        "version": PROTOCOL_VERSION,
        "request_id": request_id,
        "ok": False,
        "error": {"code": code, "message": message},
    }


def request_json(request):
    return json.loads(request.data.decode("utf-8"))


def page(job_id="job-1", lines=(), next_seq=1, truncated=False, logs_available=True):
    return {
        "job_id": job_id,
        "lines": [{"seq": seq, "text": text} for seq, text in lines],
        "next_seq": next_seq,
        "truncated": truncated,
        "logs_available": logs_available,
    }


class RemoteAgentClientTests(unittest.TestCase):
    def test_client_sends_bearer_header_and_parses_success(self):
        opener = Opener([FakeResponse(200, ok_envelope({"device_name": "远端", "busy": False, "state": "idle"}))])
        token = "a" * 24
        client = RemoteAgentClient("http://127.0.0.1:8765/", token)
        with mock.patch("agent.remote_client.urlopen", opener):
            result = client.ping()

        self.assertEqual(result["device_name"], "远端")
        self.assertEqual(len(opener.requests), 1)
        request, timeout, _kwargs = opener.requests[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:8765/v1/commands")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), f"Bearer {token}")
        self.assertIn("application/json", request.get_header("Content-type"))
        body = request_json(request)
        self.assertEqual(body["version"], PROTOCOL_VERSION)
        self.assertEqual(body["command"], "ping")
        self.assertEqual(body["payload"], {})
        self.assertTrue(body["request_id"])
        self.assertEqual(timeout, 10.0)
        self.assertTrue(opener.responses == [])

    def test_client_maps_401_409_and_network_errors_to_remote_agent_error(self):
        token = "a" * 24
        client = RemoteAgentClient("https://example.test", token)

        http_401 = urllib.error.HTTPError(
            "https://example.test/v1/commands",
            401,
            "Unauthorized",
            {},
            io.BytesIO(json.dumps(error_envelope("unauthorized", "认证失败")).encode("utf-8")),
        )
        with mock.patch("agent.remote_client.urlopen", Opener([http_401])):
            with self.assertRaises(RemoteAgentError) as ctx:
                client.ping()
        self.assertEqual(ctx.exception.status, 401)
        self.assertEqual(ctx.exception.code, "unauthorized")
        self.assertIn("request_id=", str(ctx.exception))
        self.assertNotIn(token, str(ctx.exception))

        http_409 = urllib.error.HTTPError(
            "https://example.test/v1/commands",
            409,
            "Conflict",
            {},
            io.BytesIO(
                json.dumps(error_envelope("job_conflict", "已有任务在运行")).encode("utf-8")
            ),
        )
        with mock.patch("agent.remote_client.urlopen", Opener([http_409])):
            with self.assertRaises(RemoteAgentError) as ctx:
                client.get_status()
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "job_conflict")

        with mock.patch(
            "agent.remote_client.urlopen",
            Opener([urllib.error.URLError("connection refused")]),
        ):
            with self.assertRaises(RemoteAgentError) as ctx:
                client.get_status()
        self.assertIsNone(ctx.exception.status)
        self.assertEqual(ctx.exception.code, "network_error")
        self.assertIn("request_id=", str(ctx.exception))
        self.assertNotIn(token, str(ctx.exception))

        with mock.patch("agent.remote_client.urlopen", Opener([FakeResponse(200, {"ok": "yes", "result": {}})])):
            with self.assertRaises(RemoteAgentError) as ctx:
                client.ping()
        self.assertEqual(ctx.exception.code, "protocol_error")

        with mock.patch(
            "agent.remote_client.urlopen",
            Opener([FakeResponse(200, ok_envelope({}),)]),
        ):
            client.ping()
        # ok=true 但 result 不是对象
        with mock.patch("agent.remote_client.urlopen", Opener([FakeResponse(200, {"ok": True, "result": []})])):
            with self.assertRaises(RemoteAgentError) as ctx:
                client.ping()
        self.assertEqual(ctx.exception.code, "protocol_error")

    def test_client_rejects_plaintext_non_loopback_url(self):
        for url in (
            "http://192.168.1.20:8765",
            "http://example.test:8765",
            "ftp://127.0.0.1:8765",
            "http://user:pass@127.0.0.1:8765",
            "http://127.0.0.1:8765/?token=abc",
        ):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    RemoteAgentClient(url, "a" * 24)

        for url in (
            "http://127.0.0.1:8765",
            "http://localhost:8765",
            "http://[::1]:8765",
            "https://example.test",
        ):
            with self.subTest(url=url):
                client = RemoteAgentClient(url, "a" * 24)
                self.assertEqual(client.base_url, url)

        with self.assertRaises(ValueError):
            RemoteAgentClient(
                "https://example.test",
                "a" * 24,
                ca_file="ca.pem",
                ssl_context=ssl.create_default_context(),
            )
        with self.assertRaises(ValueError):
            RemoteAgentClient(
                "https://example.test",
                "a" * 24,
                ssl_context=ssl._create_unverified_context(),
            )
        with self.assertRaises(ValueError):
            RemoteAgentClient("http://127.0.0.1:8765", "")

    def test_client_get_logs_sends_since_seq_and_cursor_deduplicates(self):
        opener = Opener(
            [
                FakeResponse(200, ok_envelope(page("j", [(1, "a")], next_seq=2))),
                FakeResponse(200, ok_envelope(page("j", [(1, "a")], next_seq=2))),
            ]
        )
        client = RemoteAgentClient("http://127.0.0.1:8765", "a" * 24)
        with mock.patch("agent.remote_client.urlopen", opener):
            client.get_logs(tail=5, since_seq=7)
            client.get_logs()

        first = request_json(opener.requests[0][0])
        self.assertEqual(first["command"], "get_logs")
        self.assertEqual(first["payload"], {"tail": 5, "since_seq": 7})
        second = request_json(opener.requests[1][0])
        self.assertEqual(second["payload"], {"tail": 200})
        self.assertNotIn("since_seq", second["payload"])

        cursor = RemoteLogCursor("old-job")
        self.assertEqual(
            cursor.consume(page("j", [(1, "a"), (2, "b")], next_seq=3)), ["a", "b"]
        )
        self.assertEqual(cursor.job_id, "j")
        self.assertEqual(cursor.next_seq, 3)
        self.assertEqual(cursor.consume(page("j", [(1, "a"), (2, "b")], next_seq=3)), [])
        self.assertEqual(cursor.next_seq, 3)
        self.assertEqual(
            cursor.consume(
                page("j", [(3, "c"), (4, "d")], next_seq=5, truncated=True)
            ),
            ["c", "d"],
        )
        self.assertEqual(cursor.next_seq, 5)
        self.assertTrue(cursor.truncated)
        self.assertEqual(
            cursor.consume(
                page("j", lines=(), next_seq=99, logs_available=False)
            ),
            [],
        )
        self.assertFalse(cursor.logs_available)
        self.assertEqual(cursor.next_seq, 5)
        self.assertEqual(
            cursor.consume(page("j", [(5, "e")], next_seq=6)), ["e"]
        )
        self.assertTrue(cursor.logs_available)
        self.assertEqual(cursor.next_seq, 6)
        self.assertEqual(
            cursor.consume(page("k", [(1, "x")], next_seq=2)), ["x"]
        )
        self.assertEqual(cursor.job_id, "k")
        self.assertEqual(cursor.next_seq, 2)

        bad_pages = [
            {"job_id": "j", "lines": []},
            page("j") | {"extra": 1},
            {"job_id": "j", "lines": [], "next_seq": "1", "truncated": False, "logs_available": True},
            {
                "job_id": "j",
                "lines": [{"seq": "1", "text": "a"}],
                "next_seq": 2,
                "truncated": False,
                "logs_available": True,
            },
            {
                "job_id": "j",
                "lines": [{"seq": 1, "text": 3}],
                "next_seq": 2,
                "truncated": False,
                "logs_available": True,
            },
            {
                "job_id": "j",
                "lines": [],
                "next_seq": 1,
                "truncated": 1,
                "logs_available": True,
            },
        ]
        for bad in bad_pages:
            with self.subTest(bad=bad):
                with self.assertRaises(RemoteProtocolError):
                    RemoteLogCursor().consume(bad)

    def test_client_start_uses_supplied_request_id_and_does_not_auto_retry(self):
        max_calls = []

        def failing(req, timeout=None, **kwargs):
            max_calls.append(req)
            raise TimeoutError("timed out")

        client = RemoteAgentClient("http://127.0.0.1:8765", "a" * 24)
        with mock.patch("agent.remote_client.urlopen", failing):
            with self.assertRaises(RemoteAgentError) as ctx:
                client.start_job({"task": "BlackSiteCraftLoopEntry"}, request_id="req-fixed")
        self.assertEqual(len(max_calls), 1)
        self.assertEqual(request_json(max_calls[0])["request_id"], "req-fixed")
        self.assertEqual(ctx.exception.request_id, "req-fixed")
        self.assertIn("req-fixed", str(ctx.exception))

        opener = Opener([FakeResponse(200, ok_envelope({"job_id": "job-1", "state": "running"}))])
        with mock.patch("agent.remote_client.urlopen", opener):
            result = client.start_job({"task": "BlackSiteCraftLoopEntry"}, request_id="req-fixed-2")
        self.assertEqual(result["job_id"], "job-1")
        self.assertEqual(request_json(opener.requests[0][0])["request_id"], "req-fixed-2")
        self.assertEqual(len(opener.requests), 1)


VALID_LOCAL_CONFIG = {
    "tech": [["3/7可调倍率狙击镜", -1]],
    "work": [["9x39mm BP", 2]],
    "medical": [["战地医疗箱", -1]],
    "armor": [["精英防弹背心", -1]],
    "auto_exit_cloud_on_wait": False,
    "cloud_exit_min_wait": 700,
    "cloud_wake_lead_seconds": 120,
    "cloud_keepalive_interval": 150,
    "stash_full_retry_interval": 600,
    "notify_webhook_url": "https://example.test/hook",
    "local_launcher_path": r"D:\secret\launcher.exe",
    "remote_agent_host": "127.0.0.1",
    "remote_agent_token": "super-secret-token-value",
}


class FakeClient:
    instances = []
    start_error = None
    logs_result = None

    def __init__(self, base_url, token, *, ca_file=None, fingerprint=None, timeout=10.0):
        self.base_url = base_url
        self.token = token
        self.ca_file = ca_file
        self.fingerprint = fingerprint
        self.timeout = timeout
        self.calls = []
        FakeClient.instances.append(self)

    def ping(self):
        self.calls.append(("ping",))
        return {"device_name": "远端", "busy": False, "state": "idle"}

    def start_job(self, payload, *, request_id=None):
        self.calls.append(("start_job", payload, request_id))
        if FakeClient.start_error is not None:
            raise FakeClient.start_error
        return {"job_id": "job-123", "state": "running"}

    def get_status(self):
        self.calls.append(("get_status",))
        return {"state": "idle", "busy": False, "job": None}

    def get_logs(self, tail=200, *, since_seq=None):
        self.calls.append(("get_logs", tail, since_seq))
        if FakeClient.logs_result is not None:
            return FakeClient.logs_result
        return {"lines": [], "next_seq": 1, "truncated": False, "logs_available": True, "job_id": None}

    def stop_job(self):
        self.calls.append(("stop_job",))
        return {"state": "stopping"}


class RemoteCtlTests(unittest.TestCase):
    def setUp(self):
        FakeClient.instances = []
        FakeClient.start_error = None
        FakeClient.logs_result = None
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.config_path = self.tmp / "local_config.yaml"
        self.config_path.write_text(json.dumps(VALID_LOCAL_CONFIG, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, argv, env=None):
        stdout = io.StringIO()
        stderr = io.StringIO()
        environment = {"PATH": os.environ.get("PATH", "")}
        if env:
            environment.update(env)
        with mock.patch.dict(os.environ, environment, clear=True), mock.patch.object(
            remote_ctl, "RemoteAgentClient", FakeClient
        ), redirect_stdout(stdout), redirect_stderr(stderr):
            code = remote_ctl.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cli_start_maps_only_allowed_args_to_payload(self):
        args = remote_ctl._build_parser().parse_args(
            [
                "--url",
                "http://127.0.0.1:8765",
                "start",
                "--task",
                "BlackSiteCraftLoopEntry",
                "--env",
                "dev",
                "--level",
                "2",
                "--loop",
                "--no-auto-exit",
                "--dry-run",
                "--request-id",
                "req-001",
            ]
        )
        payload = remote_ctl.build_start_payload(args, VALID_LOCAL_CONFIG)
        self.assertEqual(
            set(payload),
            {
                "task",
                "env",
                "level",
                "profit",
                "loop",
                "no_auto_exit",
                "no_auto_launch",
                "dry_run",
                "config_version",
                "task_config",
            },
        )
        self.assertEqual(payload["task"], "BlackSiteCraftLoopEntry")
        self.assertEqual(payload["env"], "dev")
        self.assertEqual(payload["level"], "2")
        self.assertTrue(payload["loop"])
        self.assertTrue(payload["no_auto_exit"])
        self.assertTrue(payload["dry_run"])
        self.assertFalse(payload["profit"])
        self.assertFalse(payload["no_auto_launch"])
        self.assertEqual(payload["config_version"], CONFIG_SCHEMA_VERSION)
        self.assertEqual(set(payload["task_config"]), set(TASK_CONFIG_KEYS))
        self.assertEqual(payload["task_config"]["work"], [["9x39mm BP", 2]])
        self.assertEqual(payload["task_config"]["cloud_exit_min_wait"], 700)
        self.assertFalse(any(key.startswith("local_") for key in payload))
        self.assertFalse(any(key.startswith("remote_agent_") for key in payload))

        code, out, err = self._run(
            [
                "--url",
                "http://127.0.0.1:8765",
                "--config",
                str(self.config_path),
                "start",
                "--request-id",
                "req-xyz",
            ]
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(len(FakeClient.instances), 1)
        call = FakeClient.instances[0].calls[0]
        self.assertEqual(call[0], "start_job")
        self.assertEqual(call[2], "req-xyz")
        self.assertIn("job-123", out)
        self.assertIn("running", out)
        self.assertIn("req-xyz", err)

    def test_cli_start_reads_local_config_file_and_sends_snapshot(self):
        code, out, err = self._run(
            [
                "--url",
                "http://127.0.0.1:8765",
                "--config",
                str(self.config_path),
                "start",
            ]
        )
        self.assertEqual(code, 0, err)
        client = FakeClient.instances[0]
        self.assertEqual(client.token, "super-secret-token-value")
        self.assertEqual(client.base_url, "http://127.0.0.1:8765")
        call = client.calls[0]
        payload = call[1]
        self.assertEqual(set(payload["task_config"]), set(TASK_CONFIG_KEYS))
        self.assertEqual(payload["task_config"]["tech"], [["3/7可调倍率狙击镜", -1]])
        self.assertEqual(payload["task_config"]["notify_webhook_url"], "https://example.test/hook")
        self.assertFalse(payload["task_config"]["auto_exit_cloud_on_wait"])
        serialized = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("local_launcher_path", serialized)
        self.assertNotIn("remote_agent_host", serialized)
        self.assertNotIn("secret\\launcher", serialized)
        self.assertNotIn(str(self.config_path), serialized)
        self.assertNotIn("super-secret-token-value", out + err)

    def test_cli_start_invalid_or_missing_config_fails_without_network(self):
        bad_mapping = self.tmp / "list.yaml"
        bad_mapping.write_text("- 1\n- 2\n", encoding="utf-8")
        secret_text = self.tmp / "secret.yaml"
        secret_text.write_text("SECRET_VALUE: [unclosed", encoding="utf-8")
        invalid_values = self.tmp / "invalid.yaml"
        invalid_values.write_text(
            json.dumps({"cloud_exit_min_wait": -1, "notify_webhook_url": "file:///x"}, ensure_ascii=False),
            encoding="utf-8",
        )

        for path in (
            self.tmp / "missing.yaml",
            bad_mapping,
            secret_text,
            invalid_values,
        ):
            with self.subTest(path=path):
                with mock.patch.object(
                    remote_ctl,
                    "RemoteAgentClient",
                    side_effect=AssertionError("配置无效时不应创建客户端"),
                ):
                    stdout = io.StringIO()
                    stderr = io.StringIO()
                    with mock.patch.dict(os.environ, {}, clear=True), redirect_stdout(
                        stdout
                    ), redirect_stderr(stderr):
                        code = remote_ctl.main(
                            [
                                "--url",
                                "http://127.0.0.1:8765",
                                "--config",
                                str(path),
                                "start",
                            ]
                        )
                self.assertEqual(code, 1)
                self.assertTrue(stderr.getvalue().strip())
                self.assertNotIn("SECRET_VALUE", stderr.getvalue())

    def test_cli_reads_token_from_config_and_never_prints_it(self):
        code, out, err = self._run(
            [
                "--url",
                "http://127.0.0.1:8765",
                "--config",
                str(self.config_path),
                "status",
            ]
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(FakeClient.instances[0].token, "super-secret-token-value")
        self.assertNotIn("super-secret-token-value", out + err)

        no_token = self.tmp / "no_token.yaml"
        no_token.write_text(
            json.dumps(
                {k: v for k, v in VALID_LOCAL_CONFIG.items() if k != "remote_agent_token"},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        with mock.patch.object(
            remote_ctl, "RemoteAgentClient", side_effect=AssertionError("缺少令牌时不应创建客户端")
        ), mock.patch.dict(os.environ, {}, clear=True):
            stdout = io.StringIO()
            stderr = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = remote_ctl.main(
                    ["--url", "http://127.0.0.1:8765", "--config", str(no_token), "ping"]
                )
        self.assertEqual(code, 1)
        self.assertIn("remote_agent_token", stderr.getvalue())
        self.assertEqual(stdout.getvalue(), "")

    def test_cli_start_prints_request_id_before_sending(self):
        FakeClient.start_error = RemoteAgentError("job_conflict", "已有任务在运行")
        code, out, err = self._run(
            [
                "--url",
                "http://127.0.0.1:8765",
                "--config",
                str(self.config_path),
                "start",
                "--request-id",
                "req-retry-1",
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("req-retry-1", err)
        self.assertIn("job_conflict", err)
        self.assertIn("重试", err)
        self.assertLess(err.index("request_id: req-retry-1"), err.index("job_conflict"))
        self.assertEqual(FakeClient.instances[0].calls[0][2], "req-retry-1")

    def test_cli_logs_prints_text_lines_without_seq_wrappers(self):
        FakeClient.logs_result = {
            "job_id": "job-1",
            "lines": [{"seq": 3, "text": "hello"}, {"seq": 4, "text": "世界"}],
            "next_seq": 5,
            "truncated": False,
            "logs_available": True,
        }
        code, out, err = self._run(
            [
                "--url",
                "http://127.0.0.1:8765",
                "--config",
                str(self.config_path),
                "logs",
                "--tail",
                "5",
            ]
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "hello\n世界\n")
        self.assertNotIn('"seq"', out)
        self.assertEqual(FakeClient.instances[0].calls[0], ("get_logs", 5, None))

    def test_cli_passes_fingerprint_to_client(self):
        fingerprint = ":".join(["AB"] * 32)
        code, out, err = self._run(
            [
                "--url",
                "https://agent.example:8765",
                "--fingerprint",
                "sha256:" + fingerprint.lower(),
                "--config",
                str(self.config_path),
                "ping",
            ]
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            FakeClient.instances[0].fingerprint, "sha256:" + fingerprint.lower()
        )

    def test_cli_fingerprint_reads_without_token_or_client(self):
        fingerprint = ":".join(["AB"] * 32)
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(
            remote_ctl, "probe_agent_fingerprint", return_value=fingerprint
        ) as probe, mock.patch.object(
            remote_ctl,
            "RemoteAgentClient",
            side_effect=AssertionError("fingerprint 子命令不应创建带令牌客户端"),
        ), mock.patch.dict(os.environ, {}, clear=True), redirect_stdout(
            stdout
        ), redirect_stderr(stderr):
            code = remote_ctl.main(
                [
                    "--url",
                    "https://agent.example:8765",
                    "--timeout",
                    "3",
                    "fingerprint",
                ]
            )
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertEqual(stdout.getvalue().strip(), fingerprint)
        probe.assert_called_once_with("https://agent.example:8765", timeout=3.0)


if __name__ == "__main__":
    unittest.main()
