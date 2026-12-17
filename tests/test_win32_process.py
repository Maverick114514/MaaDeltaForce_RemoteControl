from __future__ import annotations

import unittest
from unittest import mock

from agent import win32_process


class FakeBackend:
    def __init__(self, identities=None):
        self.identities = dict(identities or {})
        self.terminated = []

    def get_identity(self, pid):
        return self.identities.get(pid)

    def terminate_process(self, pid, expected_create_time):
        identity = self.identities.get(pid)
        if identity is None or identity[0] != expected_create_time:
            return False
        self.terminated.append((pid, expected_create_time))
        del self.identities[pid]
        return True


class Win32ProcessTests(unittest.TestCase):
    def test_get_identity_returns_creation_time_and_exe_path(self):
        backend = FakeBackend({123: (987654, "C:/Games/runner.exe")})
        with mock.patch.object(win32_process, "_backend", backend):
            self.assertEqual(
                win32_process.get_process_identity(123),
                (987654, "C:/Games/runner.exe"),
            )

    def test_get_identity_returns_none_for_missing_or_invalid_pid(self):
        backend = FakeBackend({})
        with mock.patch.object(win32_process, "_backend", backend):
            self.assertIsNone(win32_process.get_process_identity(123))
            self.assertIsNone(win32_process.get_process_identity(0))
            self.assertIsNone(win32_process.get_process_identity(-5))

    def test_terminate_matching_identity_terminates_only_that_process(self):
        backend = FakeBackend({123: (987654, "C:/Games/runner.exe"), 124: (1, "x")})
        with mock.patch.object(win32_process, "_backend", backend):
            self.assertTrue(win32_process.terminate_process_if_identity(123, 987654))
            self.assertEqual(backend.terminated, [(123, 987654)])
            self.assertIn(124, backend.identities)
            self.assertFalse(win32_process.terminate_process_if_identity(123, 987654))

    def test_terminate_rejects_different_creation_time_and_missing_process(self):
        backend = FakeBackend({123: (111, "x")})
        with mock.patch.object(win32_process, "_backend", backend):
            self.assertFalse(win32_process.terminate_process_if_identity(123, 222))
            self.assertEqual(backend.terminated, [])
            self.assertFalse(win32_process.terminate_process_if_identity(999, 111))

    def test_backend_exceptions_become_none_or_false(self):
        class ExplodingBackend:
            def get_identity(self, pid):
                raise PermissionError("denied")

            def terminate_process(self, pid, expected):
                raise PermissionError("denied")

        with mock.patch.object(win32_process, "_backend", ExplodingBackend()):
            self.assertIsNone(win32_process.get_process_identity(1))
            self.assertFalse(win32_process.terminate_process_if_identity(1, 2))


if __name__ == "__main__":
    unittest.main()
