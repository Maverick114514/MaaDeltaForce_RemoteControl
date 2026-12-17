from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import maa_runner


class RemoteRunnerSignalTests(unittest.TestCase):
    def test_install_registers_supported_signals_and_calls_on_stop(self):
        on_stop = Mock()
        with patch.object(maa_runner.signal, "signal") as mock_signal:
            maa_runner.install_stop_signal_handlers(on_stop)

        registered = {call.args[0]: call.args[1] for call in mock_signal.call_args_list}
        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            sig_obj = getattr(maa_runner.signal, name, None)
            if sig_obj is None:
                continue
            self.assertIn(sig_obj, registered, name)
            registered[sig_obj](int(sig_obj), None)
            self.assertGreaterEqual(on_stop.call_count, 1)
        on_stop.reset_mock()
        for handler in registered.values():
            handler(0, None)
        self.assertEqual(on_stop.call_count, len(registered))

    def test_stop_callback_sets_flag_before_tasker_post_stop(self):
        events: list[str] = []
        fake_tasker = Mock()
        fake_tasker.post_stop.side_effect = lambda: events.append("post_stop")
        callback = maa_runner.make_runner_stop_callback(
            lambda: events.append("set_stop"), lambda: fake_tasker
        )
        callback()
        self.assertEqual(events, ["set_stop", "post_stop"])
        fake_tasker.post_stop.assert_called_once_with()

    def test_stop_callback_before_tasker_exists_only_sets_flag(self):
        flag = []
        callback = maa_runner.make_runner_stop_callback(
            lambda: flag.append(True), lambda: None
        )
        callback()
        self.assertEqual(flag, [True])


if __name__ == "__main__":
    unittest.main()
