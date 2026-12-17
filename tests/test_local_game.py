from __future__ import annotations

import inspect
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agent.local_game import (
    LocalGameConfig,
    LocalGameError,
    LocalGameSession,
    TextHit,
    TextLocator,
    TrackedGame,
    Win32Backend,
    executable_paths_match,
)


GAME = TrackedGame(hwnd=100, pid=200, create_time=300, exe_path=r"C:\Games\DeltaForce.exe")


def make_hit(text: str = "启动游戏") -> TextHit:
    return TextHit(
        text=text,
        x=100,
        y=50,
        width=80,
        height=30,
        image_width=1280,
        image_height=720,
        score=0.99,
    )


class LocalGameTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.launcher_path = Path(self._tmp.name) / "launcher.exe"
        self.launcher_path.write_bytes(b"fake")
        self.sleep_patcher = patch("agent.local_game.time.sleep", return_value=None)
        self.sleep_patcher.start()
        self.addCleanup(self.sleep_patcher.stop)

    def _session(
        self,
        *,
        backend: Mock | None = None,
        locator: Mock | None = None,
        config: LocalGameConfig | None = None,
    ) -> LocalGameSession:
        return LocalGameSession(
            config or LocalGameConfig(
                launcher_path=self.launcher_path,
                game_exe_path=Path(GAME.exe_path),
                launch_timeout_sec=1.0,
                exit_timeout_sec=0.0,
                exit_confirm_delay_sec=0.0,
            ),
            backend=backend or Mock(spec=Win32Backend),
            text_locator=locator,
        )

    def test_tracked_game_rejects_reused_pid(self) -> None:
        game = TrackedGame(hwnd=1, pid=42, create_time=100, exe_path="x")
        self.assertFalse(game.matches_process(42, 101))
        self.assertTrue(game.matches_process(42, 100))

    def test_exit_is_noop_when_game_already_gone(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.process_alive.return_value = False
        session = self._session(backend=backend)
        session._current = GAME

        self.assertTrue(session.exit_game())
        backend.send_alt_f4.assert_not_called()
        self.assertIsNone(session.current)

    def test_exit_aborts_without_keys_when_foreground_cannot_be_acquired(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.process_alive.return_value = True
        backend.ensure_foreground.return_value = False
        session = self._session(backend=backend)
        session._current = GAME

        self.assertFalse(session.exit_game())
        backend.send_alt_f4.assert_not_called()

    def test_exit_sends_alt_f4_once_and_waits_for_original_process(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.ensure_foreground.return_value = True
        backend.process_alive.side_effect = [True, False]
        session = self._session(
            backend=backend,
            config=LocalGameConfig(
                launcher_path=self.launcher_path,
                game_exe_path=Path(GAME.exe_path),
                exit_timeout_sec=1.0,
                exit_confirm_delay_sec=0.0,
            ),
        )
        session._current = GAME

        self.assertTrue(session.exit_game())
        backend.send_alt_f4.assert_called_once_with()
        self.assertIsNone(session.current)

    def test_exit_timeout_returns_false_without_force_kill(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.ensure_foreground.return_value = True
        backend.process_alive.return_value = True
        session = self._session(
            backend=backend,
            config=LocalGameConfig(
                launcher_path=self.launcher_path,
                game_exe_path=Path(GAME.exe_path),
                exit_timeout_sec=0.0,
                exit_confirm_delay_sec=0.0,
            ),
        )
        session._current = GAME

        self.assertFalse(session.exit_game())
        self.assertIsNotNone(session.current)
        source = inspect.getsource(LocalGameSession.exit_game)
        self.assertNotIn("TerminateProcess", source)
        self.assertNotIn("taskkill", source)
        self.assertFalse(hasattr(Win32Backend, "terminate_process"))
        self.assertFalse(hasattr(Win32Backend, "kill_process"))

    def test_exit_confirmation_clicks_unique_hit(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.ensure_foreground.return_value = True
        backend.click_hit.return_value = True
        backend.process_alive.side_effect = [True, False]
        locator = Mock(spec=TextLocator)
        hit = make_hit("确认退出")
        locator.locate.return_value = [hit]
        session = self._session(backend=backend, locator=locator)
        session._current = GAME

        self.assertTrue(session.exit_game())
        backend.click_hit.assert_called_once_with(GAME.hwnd, hit)

    def test_exit_confirmation_ambiguous_hit_does_not_click(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.ensure_foreground.return_value = True
        backend.process_alive.side_effect = [True, False]
        locator = Mock(spec=TextLocator)
        locator.locate.return_value = [make_hit("确认退出"), make_hit("确认退出")]
        session = self._session(backend=backend, locator=locator)
        session._current = GAME

        self.assertFalse(session.exit_game())
        backend.click_hit.assert_not_called()

    def test_exit_confirmation_zero_hit_does_not_click_and_times_out(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.ensure_foreground.return_value = True
        backend.process_alive.return_value = True
        locator = Mock(spec=TextLocator)
        locator.locate.return_value = []
        session = self._session(backend=backend, locator=locator)
        session._current = GAME

        self.assertFalse(session.exit_game())
        backend.click_hit.assert_not_called()

    def test_config_parses_local_keys_and_string_labels(self) -> None:
        cfg = LocalGameConfig.from_user_config(
            {
                "local_launcher_path": "C:/DF/launcher.exe",
                "local_game_exe_path": "C:/DF/DeltaForceClient.exe",
                "local_launch_timeout_seconds": "90",
                "local_exit_timeout_seconds": 15,
                "local_launcher_start_texts": "启动",
                "local_exit_confirm_texts": ["确认退出"],
            }
        )
        self.assertEqual(cfg.launcher_path.as_posix(), "C:/DF/launcher.exe")
        self.assertEqual(cfg.game_exe_path.as_posix(), "C:/DF/DeltaForceClient.exe")
        self.assertEqual(cfg.launch_timeout_sec, 90.0)
        self.assertEqual(cfg.exit_timeout_sec, 15.0)
        self.assertEqual(cfg.launcher_start_labels, ("启动",))
        self.assertEqual(cfg.exit_confirm_labels, ("确认退出",))
        default = LocalGameConfig.from_user_config({})
        self.assertIsNone(default.launcher_path)
        self.assertIsNone(default.game_exe_path)
        self.assertEqual(default.launch_timeout_sec, 180.0)
        self.assertEqual(default.launcher_start_labels, ("启动游戏", "开始游戏", "进入游戏"))

    def test_game_exe_path_is_required_for_local_session(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.return_value = [GAME]
        session = self._session(
            backend=backend,
            config=LocalGameConfig(launcher_path=None, launch_timeout_sec=1.0),
        )

        with self.assertRaises(LocalGameError) as ctx:
            session.ensure_running()
        self.assertIn("local_game_exe_path", str(ctx.exception))
        backend.find_game_windows.assert_not_called()

    def test_ensure_running_ignores_window_with_unconfigured_executable(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.return_value = [GAME]
        session = self._session(
            backend=backend,
            config=LocalGameConfig(
                launcher_path=self.launcher_path,
                game_exe_path=Path(r"C:\Games\Other.exe"),
                launch_timeout_sec=1.0,
            ),
        )

        with self.assertRaises(LocalGameError) as ctx:
            session.ensure_running(launch_if_missing=False)
        self.assertIn("local_game_exe_path", str(ctx.exception))
        self.assertIsNone(session.current)

    def test_ensure_running_launches_then_accepts_only_matching_executable(self) -> None:
        wrong = TrackedGame(
            hwnd=101,
            pid=201,
            create_time=301,
            exe_path=r"C:\Games\Other.exe",
        )
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.side_effect = [[wrong], [wrong], [GAME]]
        backend.find_launcher_window.return_value = 501
        backend.ensure_foreground.return_value = True
        backend.click_hit.return_value = True
        locator = Mock(spec=TextLocator)
        locator.locate.return_value = [make_hit()]
        session = self._session(backend=backend, locator=locator)

        self.assertEqual(session.ensure_running(), GAME)
        self.assertEqual(session.current, GAME)
        backend.start_process.assert_not_called()

    def test_exit_cancelled_when_tracked_executable_is_not_configured(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.process_alive.return_value = True
        session = self._session(
            backend=backend,
            config=LocalGameConfig(
                launcher_path=self.launcher_path,
                game_exe_path=Path(r"C:\Games\Other.exe"),
                exit_timeout_sec=0.0,
                exit_confirm_delay_sec=0.0,
            ),
        )
        session._current = GAME

        self.assertFalse(session.exit_game())
        backend.ensure_foreground.assert_not_called()
        backend.send_alt_f4.assert_not_called()
        self.assertIsNone(session.current)

    def test_executable_path_comparison_is_case_and_separator_insensitive(self) -> None:
        self.assertTrue(
            executable_paths_match(
                r"C:\Games\DeltaForce.exe",
                "c:/games/deltaforce.exe",
            )
        )
        self.assertFalse(executable_paths_match("", r"C:\Games\DeltaForce.exe"))
        self.assertFalse(
            executable_paths_match(
                r"C:\Games\Other.exe",
                r"C:\Games\DeltaForce.exe",
            )
        )

    def test_ensure_running_adopts_existing_game_without_launcher(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.return_value = [GAME]
        session = self._session(
            backend=backend,
            config=LocalGameConfig(
                launcher_path=None,
                game_exe_path=Path(GAME.exe_path),
                launch_timeout_sec=1.0,
            ),
        )

        self.assertEqual(session.ensure_running(), GAME)
        self.assertEqual(session.current, GAME)
        backend.start_process.assert_not_called()

    def test_ensure_running_requires_launcher_path_when_game_missing(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.return_value = []
        session = self._session(
            backend=backend,
            config=LocalGameConfig(
                launcher_path=None,
                game_exe_path=Path(GAME.exe_path),
                launch_timeout_sec=1.0,
            ),
        )

        with self.assertRaises(LocalGameError) as ctx:
            session.ensure_running()
        self.assertIn("启动器", str(ctx.exception))
        backend.start_process.assert_not_called()

    def test_ensure_running_starts_launcher_and_clicks_unique_start_label_once(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.side_effect = [[], [GAME]]
        backend.find_launcher_window.side_effect = [None, 501]
        backend.start_process.return_value = 111
        backend.ensure_foreground.return_value = True
        backend.click_hit.return_value = True
        locator = Mock(spec=TextLocator)
        hit = make_hit()
        locator.locate.return_value = [hit]
        config = LocalGameConfig(
            launcher_path=self.launcher_path,
            game_exe_path=Path(GAME.exe_path),
            launch_timeout_sec=1.0,
            exit_confirm_delay_sec=0.0,
        )
        session = self._session(backend=backend, locator=locator, config=config)

        self.assertEqual(session.ensure_running(), GAME)
        backend.start_process.assert_called_once_with(self.launcher_path)
        locator.locate.assert_called_once_with(501, config.launcher_start_labels)
        backend.click_hit.assert_called_once_with(501, hit)
        self.assertEqual(backend.find_launcher_window.call_count, 2)

    def test_ensure_running_reuses_existing_launcher_window(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.side_effect = [[], [GAME]]
        backend.find_launcher_window.return_value = 501
        backend.ensure_foreground.return_value = True
        backend.click_hit.return_value = True
        locator = Mock(spec=TextLocator)
        locator.locate.return_value = [make_hit()]
        session = self._session(backend=backend, locator=locator)

        self.assertEqual(session.ensure_running(), GAME)
        backend.start_process.assert_not_called()
        locator.locate.assert_called_once()
        backend.click_hit.assert_called_once()

    def test_ensure_running_ambiguous_start_label_raises_without_click(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.return_value = []
        backend.find_launcher_window.return_value = 501
        backend.ensure_foreground.return_value = True
        locator = Mock(spec=TextLocator)
        locator.locate.return_value = [make_hit(), make_hit("开始游戏")]
        session = self._session(backend=backend, locator=locator)

        with self.assertRaises(LocalGameError):
            session.ensure_running()
        backend.click_hit.assert_not_called()

    def test_ensure_running_launch_timeout_leaves_launcher_running(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.return_value = []
        backend.find_launcher_window.side_effect = [None, 501]
        backend.start_process.return_value = 111
        backend.ensure_foreground.return_value = True
        locator = Mock(spec=TextLocator)
        locator.locate.return_value = []
        config = LocalGameConfig(
            launcher_path=self.launcher_path,
            game_exe_path=Path(GAME.exe_path),
            launch_timeout_sec=0.0,
            exit_confirm_delay_sec=0.0,
        )
        session = self._session(backend=backend, locator=locator, config=config)

        with self.assertRaises(LocalGameError) as ctx:
            session.ensure_running()
        self.assertIn("超时", str(ctx.exception))
        self.assertFalse(hasattr(Win32Backend, "terminate_process"))
        self.assertFalse(hasattr(Win32Backend, "kill_process"))

    def test_ensure_running_multiple_game_windows_is_ambiguous(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.return_value = [
            GAME,
            TrackedGame(hwnd=101, pid=201, create_time=301, exe_path=r"C:\Games\DeltaForce.exe"),
        ]
        session = self._session(backend=backend)

        with self.assertRaises(LocalGameError):
            session.ensure_running()


if __name__ == "__main__":
    unittest.main()
