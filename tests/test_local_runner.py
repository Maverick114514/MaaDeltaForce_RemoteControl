from __future__ import annotations

import gc
import unittest
import weakref
from unittest.mock import Mock

from agent.local_game import LocalGameError, LocalWaitOutcome, handle_local_wait
from maa_runner import _rebuild_local_binding, plan_lifecycle


class HandleLocalWaitTests(unittest.TestCase):
    def test_handle_local_wait_wakes_after_sleeping_sleep_sec(self) -> None:
        session = Mock()
        session.exit_game.return_value = True
        session.ensure_running.return_value = object()
        sleep_fn = Mock()

        outcome = handle_local_wait(
            {"action": "exit_game_and_sleep", "wait_sec": 630, "sleep_sec": 480},
            session,
            lambda: False,
            sleep_fn=sleep_fn,
        )

        self.assertIs(outcome, LocalWaitOutcome.WOKE)
        self.assertEqual(sum(call.args[0] for call in sleep_fn.call_args_list), 480)
        self.assertEqual(len(sleep_fn.call_args_list), 480)
        session.ensure_running.assert_called_once_with()

    def test_handle_local_wait_keeps_online_on_exit_failure(self) -> None:
        session = Mock()
        session.exit_game.return_value = False
        sleep_fn = Mock()

        outcome = handle_local_wait(
            {"action": "exit_game_and_sleep", "wait_sec": 630, "sleep_sec": 480},
            session,
            lambda: False,
            sleep_fn=sleep_fn,
        )

        self.assertIs(outcome, LocalWaitOutcome.KEPT_ONLINE)
        self.assertEqual(sum(call.args[0] for call in sleep_fn.call_args_list), 630)
        session.ensure_running.assert_not_called()

    def test_handle_local_wait_treats_exit_exception_as_exit_failure(self) -> None:
        session = Mock()
        session.exit_game.side_effect = RuntimeError("exit failed")
        sleep_fn = Mock()

        outcome = handle_local_wait(
            {"action": "exit_game_and_sleep", "wait_sec": 5, "sleep_sec": 4},
            session,
            lambda: False,
            sleep_fn=sleep_fn,
            log_fn=lambda _msg: None,
        )

        self.assertIs(outcome, LocalWaitOutcome.KEPT_ONLINE)
        self.assertEqual(sum(call.args[0] for call in sleep_fn.call_args_list), 5)
        session.ensure_running.assert_not_called()

    def test_handle_local_wait_stops_without_launch_after_exit(self) -> None:
        session = Mock()
        session.exit_game.return_value = True
        stopped = [False]

        def sleep_fn(_seconds: float) -> None:
            stopped[0] = True

        outcome = handle_local_wait(
            {"action": "exit_game_and_sleep", "wait_sec": 630, "sleep_sec": 480},
            session,
            lambda: stopped[0],
            sleep_fn=sleep_fn,
        )

        self.assertIs(outcome, LocalWaitOutcome.STOPPED)
        session.ensure_running.assert_not_called()

    def test_handle_local_wait_does_not_exit_when_already_stopping(self) -> None:
        session = Mock()
        sleep_fn = Mock()
        outcome = handle_local_wait(
            {"action": "exit_game_and_sleep", "wait_sec": 630, "sleep_sec": 480},
            session,
            lambda: True,
            sleep_fn=sleep_fn,
        )
        self.assertIs(outcome, LocalWaitOutcome.STOPPED)
        session.exit_game.assert_not_called()
        sleep_fn.assert_not_called()

    def test_handle_local_wait_propagates_wake_launch_error(self) -> None:
        session = Mock()
        session.exit_game.return_value = True
        session.ensure_running.side_effect = LocalGameError("启动失败")

        with self.assertRaisesRegex(LocalGameError, "启动失败"):
            handle_local_wait(
                {"action": "exit_game_and_sleep", "wait_sec": 630, "sleep_sec": 480},
                session,
                lambda: False,
                sleep_fn=Mock(),
            )


class RebuildLocalBindingTests(unittest.TestCase):
    def test_rebuild_local_binding_releases_previous_objects_before_connect(self) -> None:
        class FakeTasker:
            pass

        old_tasker = FakeTasker()
        old_controller = FakeTasker()
        previous_refs = [old_tasker, old_controller]
        old_refs = [weakref.ref(old_tasker), weakref.ref(old_controller)]
        del old_tasker, old_controller

        created_tasker = FakeTasker()
        connected_controller = FakeTasker()

        def connect(tasker_arg):
            gc.collect()
            self.assertIs(tasker_arg, created_tasker)
            self.assertIsNone(old_refs[0]())
            self.assertIsNone(old_refs[1]())
            return connected_controller

        tasker_obj, controller_obj = _rebuild_local_binding(
            previous_refs,
            connect=connect,
            create_tasker=lambda: created_tasker,
        )

        self.assertIs(tasker_obj, created_tasker)
        self.assertIs(controller_obj, connected_controller)
        self.assertEqual(previous_refs, [])


class PlanLifecycleTests(unittest.TestCase):
    def _plan(self, **overrides):
        kwargs = {
            "ctrl_mode": "native",
            "auto_launch_task": True,
            "is_craft_task": True,
            "is_loop": True,
            "dry_run": False,
            "test_image": False,
            "no_auto_exit": False,
            "no_auto_launch": False,
            "launcher_path": r"C:\DF\launcher.exe",
        }
        kwargs.update(overrides)
        ctrl_mode = kwargs.pop("ctrl_mode")
        return plan_lifecycle(ctrl_mode, **kwargs)

    def test_plan_lifecycle_native_loop_enables_local_owns(self) -> None:
        plan = self._plan()
        self.assertEqual(plan.mode, "local")
        self.assertTrue(plan.local_auto_launch)
        self.assertTrue(plan.runner_handles_lifecycle)
        self.assertTrue(plan.allow_wait_exit)

    def test_plan_lifecycle_honors_disable_switches(self) -> None:
        plan = self._plan(no_auto_launch=True)
        self.assertFalse(plan.local_auto_launch)
        self.assertFalse(plan.runner_handles_lifecycle)
        self.assertFalse(plan.allow_wait_exit)

        plan = self._plan(launcher_path="")
        self.assertTrue(plan.local_auto_launch)
        self.assertFalse(plan.runner_handles_lifecycle)
        self.assertFalse(plan.allow_wait_exit)

        for switch in ({"dry_run": True}, {"test_image": True}):
            plan = self._plan(**switch)
            self.assertFalse(plan.local_auto_launch)
            self.assertFalse(plan.runner_handles_lifecycle)
            self.assertFalse(plan.allow_wait_exit)

        plan = self._plan(no_auto_exit=True)
        self.assertTrue(plan.local_auto_launch)
        self.assertTrue(plan.runner_handles_lifecycle)
        self.assertFalse(plan.allow_wait_exit)

        plan = self._plan(ctrl_mode="cloud")
        self.assertEqual(plan.mode, "cloud")
        self.assertFalse(plan.local_auto_launch)
        self.assertTrue(plan.runner_handles_lifecycle)
        self.assertTrue(plan.allow_wait_exit)


if __name__ == "__main__":
    unittest.main()
