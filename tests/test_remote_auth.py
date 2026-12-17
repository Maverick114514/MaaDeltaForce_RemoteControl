import json
import tempfile
import threading
import unittest
from pathlib import Path

from agent.remote_agent import RemoteAgentConfig, RemoteAgentServer
from agent.remote_auth import (
    MIN_TOKEN_LEN,
    AgentAuth,
    CredentialStore,
    create_agent_token,
    load_or_create_agent_token,
)
from agent.remote_client import (
    RemoteAgentClient,
    RemoteAgentError,
    generate_pair_code,
    normalize_pair_code,
    request_agent_pairing,
)
from tests.test_remote_agent import ManagerHarness, wait_for

TOKEN = "m" * 32


class AgentAuthTests(unittest.TestCase):
    def test_master_and_paired_tokens_are_accepted_and_only_hashes_are_saved(self):
        with tempfile.TemporaryDirectory() as tmp:
            clients = Path(tmp) / "clients.json"
            auth = AgentAuth(TOKEN, clients_path=clients)
            self.assertTrue(auth.verify(TOKEN))
            self.assertFalse(auth.verify("x" * 32))
            token, record = auth.add_client("My Phone")
            self.assertTrue(auth.verify(token))
            self.assertGreaterEqual(len(token), MIN_TOKEN_LEN)
            self.assertEqual(record["device_name"], "My Phone")
            raw = clients.read_text(encoding="utf-8")
            self.assertNotIn(token, raw)
            reloaded = AgentAuth(TOKEN, clients_path=clients)
            self.assertTrue(reloaded.verify(token))
            self.assertFalse(reloaded.verify("another-wrong-token-value-123"))

    def test_auto_token_created_once_and_env_takes_priority(self):
        with tempfile.TemporaryDirectory() as tmp:
            token, path = create_agent_token(tmp)
            self.assertGreaterEqual(len(token), MIN_TOKEN_LEN)
            self.assertTrue(path.is_file())
            again, again_path = load_or_create_agent_token(tmp, env={})
            self.assertEqual(again, token)
            self.assertEqual(again_path, path)
            env_token, env_path = load_or_create_agent_token(
                tmp, env={"DFMAA_AGENT_TOKEN": "e" * 32}
            )
            self.assertEqual(env_token, "e" * 32)
            self.assertIsNone(env_path)
            with self.assertRaises(ValueError):
                load_or_create_agent_token(tmp, env={"DFMAA_AGENT_TOKEN": ""})
            with self.assertRaises(ValueError):
                load_or_create_agent_token(tmp, env={"DFMAA_AGENT_TOKEN": "short"})

    def test_credential_store_encrypts_token_and_normalizes_url_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "credentials.json"
            store = CredentialStore(path)
            token = "c" * 40
            store.save("https://example.test:8765/", token)
            self.assertEqual(store.get("https://example.test:8765"), token)
            self.assertTrue(store.has("https://EXAMPLE.test:8765/"))
            self.assertIsNone(store.get("https://other.test:8765"))
            self.assertNotIn(token, path.read_text(encoding="utf-8"))
            store.delete("https://example.test:8765")
            self.assertIsNone(store.get("https://example.test:8765"))

    def test_pair_code_helpers(self):
        self.assertEqual(normalize_pair_code("abcd efgh"), "ABCD-EFGH")
        self.assertRegex(generate_pair_code(), r"^[A-Z0-9]{4}-[A-Z0-9]{4}$")
        with self.assertRaises(ValueError):
            normalize_pair_code("short")


class PairingServerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.harness = ManagerHarness(self.tmp)
        self.auth = AgentAuth(TOKEN, clients_path=self.tmp / "state" / "clients.json")
        self.requests = []
        self.approve = True
        self.server = RemoteAgentServer(
            RemoteAgentConfig(host="127.0.0.1", port=0),
            self.harness.manager,
            auth=self.auth,
            approve_pairing=self._approve,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.port}"

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(timeout=3.0)
        self._tmp.cleanup()

    def _approve(self, request):
        self.requests.append(dict(request))
        return self.approve

    def test_pairing_returns_working_client_token_without_manual_token(self):
        result = request_agent_pairing(
            self.base_url,
            device_name="My Android Phone",
            pair_code="abcd-efgh",
        )
        token = result["token"]
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0]["pair_code"], "ABCD-EFGH")
        self.assertEqual(self.requests[0]["device_name"], "My Android Phone")
        self.assertTrue(self.auth.verify(token))
        self.assertNotIn(token, (self.tmp / "state" / "clients.json").read_text(encoding="utf-8"))

        client = RemoteAgentClient(self.base_url, token)
        ping = client.ping()
        self.assertEqual(ping["state"], "idle")
        self.assertTrue(client.get_status()["busy"] is False)

    def test_master_token_keeps_working_for_pairing_and_legacy(self):
        client = RemoteAgentClient(self.base_url, TOKEN)
        self.assertEqual(client.ping()["state"], "idle")
        request_agent_pairing(
            self.base_url,
            device_name="Tablet",
            pair_code="WXYZ-2345",
        )

    def test_rejected_pairing_returns_403_and_no_token(self):
        self.approve = False
        with self.assertRaises(RemoteAgentError) as ctx:
            request_agent_pairing(
                self.base_url,
                device_name="Phone",
                pair_code="ABCD-1234",
            )
        self.assertEqual(ctx.exception.code, "pairing_rejected")
        self.assertEqual(ctx.exception.status, 403)
        self.assertNotIn("phone", (self.tmp / "state" / "clients.json").read_text(encoding="utf-8").lower()
                         if (self.tmp / "state" / "clients.json").exists() else "")

    def test_invalid_pair_request_payload_rejected(self):
        from agent.remote_client import RemoteAgentClient as Client

        probe = Client(self.base_url, TOKEN)
        with self.assertRaises(RemoteAgentError) as ctx:
            probe._post(
                "pair_request",
                {"device_name": "x", "pair_code": "bad"},
                authenticated=False,
            )
        self.assertEqual(ctx.exception.code, "invalid_request")
        self.assertEqual(self.requests, [])


class RemoteCtlPairingTests(unittest.TestCase):
    def test_pair_saves_credential_and_later_commands_use_it_without_env(self):
        import io
        import os
        from contextlib import redirect_stderr, redirect_stdout
        from unittest import mock

        import remote_ctl

        class FakeClient:
            instances = []

            def __init__(self, base_url, token, **kwargs):
                self.base_url = base_url
                self.token = token
                FakeClient.instances.append(self)

            def ping(self):
                return {"device_name": "Agent-PC", "busy": False, "state": "idle"}

        with tempfile.TemporaryDirectory() as tmp:
            cred = Path(tmp) / "credentials.json"
            env = {k: v for k, v in os.environ.items() if k not in ("DFMAA_AGENT_TOKEN", "DFMAA_CREDENTIAL_FILE")}
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                remote_ctl,
                "request_agent_pairing",
                return_value={"token": "p" * 40, "device_name": "Agent-PC", "client_id": "id"},
            ) as pair_mock, mock.patch.object(remote_ctl, "RemoteAgentClient", FakeClient), redirect_stdout(out), redirect_stderr(err):
                code = remote_ctl.main(
                    [
                        "--credential-file",
                        str(cred),
                        "--url",
                        "http://127.0.0.1:8765",
                        "pair",
                        "--device-name",
                        "Phone",
                        "--pair-code",
                        "ABCD-EFGH",
                    ]
                )
            self.assertEqual(code, 0, err.getvalue())
            pair_mock.assert_called_once()
            self.assertEqual(pair_mock.call_args.kwargs["device_name"], "Phone")
            self.assertIn("配对成功", out.getvalue())
            self.assertNotIn("p" * 40, out.getvalue() + err.getvalue())

            out2, err2 = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                remote_ctl, "RemoteAgentClient", FakeClient
            ), redirect_stdout(out2), redirect_stderr(err2):
                code = remote_ctl.main(
                    [
                        "--credential-file",
                        str(cred),
                        "--url",
                        "http://127.0.0.1:8765",
                        "ping",
                    ]
                )
            self.assertEqual(code, 0, err2.getvalue())
            self.assertEqual(FakeClient.instances[-1].token, "p" * 40)
