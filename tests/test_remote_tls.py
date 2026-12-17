from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path

from agent.remote_agent import RemoteAgentConfig, RemoteAgentServer
from agent.remote_client import (
    RemoteAgentClient,
    RemoteAgentError,
    probe_agent_fingerprint,
)
from agent.remote_tls import (
    certificate_fingerprint_file,
    ensure_agent_identity,
    normalize_fingerprint,
)

TOKEN = "t" * 32
FINGERPRINT = ":".join(["AB"] * 32)


def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class StubManager:
    def __init__(self):
        self.status_calls = 0

    def status(self):
        self.status_calls += 1
        return {"state": "idle", "busy": False, "started": False, "job": None}


class FingerprintFormatTests(unittest.TestCase):
    def test_normalize_accepts_common_forms_and_returns_canonical(self):
        compact = FINGERPRINT.replace(":", "")
        for value in (
            FINGERPRINT,
            FINGERPRINT.lower(),
            compact,
            compact.lower(),
            "sha256:" + FINGERPRINT.lower(),
            FINGERPRINT.replace(":", "-"),
            " ".join(FINGERPRINT[i : i + 2] for i in range(0, 95, 3)),
        ):
            with self.subTest(value=value):
                self.assertEqual(normalize_fingerprint(value), FINGERPRINT)

    def test_normalize_rejects_invalid_values(self):
        for value in ("", "AA:BB", "Z" * 64, FINGERPRINT + ":00", None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    normalize_fingerprint(value)  # type: ignore[arg-type]


class AgentIdentityTests(unittest.TestCase):
    def test_generates_persistent_identity_and_certificate_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = ensure_agent_identity(tmp, "127.0.0.1")
            self.assertTrue(first.cert_path.is_file())
            self.assertTrue(first.key_path.is_file())
            self.assertEqual(first.fingerprint, normalize_fingerprint(first.fingerprint))
            self.assertEqual(
                certificate_fingerprint_file(first.cert_path), first.fingerprint
            )
            cert_bytes = first.cert_path.read_bytes()
            second = ensure_agent_identity(tmp, "127.0.0.1")
            self.assertEqual(second.fingerprint, first.fingerprint)
            self.assertEqual(second.cert_path.read_bytes(), cert_bytes)

    def test_refuses_partial_identity_instead_of_overwriting(self):
        with tempfile.TemporaryDirectory() as tmp:
            identity = ensure_agent_identity(tmp, "127.0.0.1")
            identity.key_path.unlink()
            with self.assertRaises(ValueError) as ctx:
                ensure_agent_identity(tmp, "127.0.0.1")
            self.assertIn("不完整", str(ctx.exception))


class PinnedTlsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.identity = ensure_agent_identity(self._tmp.name, "127.0.0.1")
        self.manager = StubManager()
        self.server = RemoteAgentServer(
            RemoteAgentConfig(
                host="127.0.0.1",
                port=0,
                tls_cert=str(self.identity.cert_path),
                tls_key=str(self.identity.key_path),
            ),
            self.manager,
            token=TOKEN,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.assertTrue(wait_for(lambda: self.server._serve_started, 2.0))
        self.base_url = f"https://127.0.0.1:{self.server.port}"

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(timeout=3.0)
        self._tmp.cleanup()

    def test_probe_reads_fingerprint_without_request(self):
        fingerprint = probe_agent_fingerprint(self.base_url, timeout=3.0)
        self.assertEqual(fingerprint, self.identity.fingerprint)
        self.assertEqual(self.manager.status_calls, 0)

    def test_pinned_client_connects_when_fingerprint_matches(self):
        client = RemoteAgentClient(
            self.base_url, TOKEN, fingerprint=self.identity.fingerprint.lower(), timeout=3.0
        )
        result = client.ping()
        self.assertFalse(result["busy"])
        self.assertEqual(self.manager.status_calls, 1)

    def test_pinned_client_rejects_mismatch_before_sending_request(self):
        wrong = normalize_fingerprint("00" * 32)
        client = RemoteAgentClient(self.base_url, TOKEN, fingerprint=wrong, timeout=3.0)
        with self.assertRaises(RemoteAgentError) as ctx:
            client.ping()
        self.assertEqual(ctx.exception.code, "tls_fingerprint_mismatch")
        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertEqual(self.manager.status_calls, 0)

    def test_probe_rejects_plain_http(self):
        with self.assertRaises(ValueError):
            probe_agent_fingerprint("http://127.0.0.1:8765")


class ClientFingerprintConfigTests(unittest.TestCase):
    def test_fingerprint_cannot_be_combined_with_other_trust_modes(self):
        with self.assertRaises(ValueError):
            RemoteAgentClient(
                "https://agent.example:8765",
                TOKEN,
                fingerprint=FINGERPRINT,
                ca_file="ca.pem",
            )
        with self.assertRaises(ValueError):
            RemoteAgentClient(
                "http://127.0.0.1:8765", TOKEN, fingerprint=FINGERPRINT
            )
        with self.assertRaises(ValueError):
            RemoteAgentClient(
                "https://agent.example:8765", TOKEN, fingerprint="not-a-fingerprint"
            )


if __name__ == "__main__":
    unittest.main()
