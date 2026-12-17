from __future__ import annotations

import inspect
import io
import tempfile
from contextlib import redirect_stdout
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from agent.local_game import (
    DEFAULT_LAUNCHER_LOGIN_KEYWORDS,
    EXPECTED_GAME_EXE_NAME,
    LocalGameConfig,
    LocalGameError,
    LocalGameSession,
    TextHit,
    TextLocator,
    TrackedGame,
    Win32Backend,
    executable_paths_match,
    game_exe_filename_warning,
    is_running_as_admin,
    launcher_login_prompt,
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
        self.assertIn("登录", default.launcher_login_keywords)
        legacy = LocalGameConfig.from_user_config(
            {"local_launcher_login_texts": ["登录已失效", "扫码登录"]}
        )
        self.assertIn("登录", legacy.launcher_login_keywords)

    def test_launcher_login_prompt_distinguishes_required_and_expired(self) -> None:
        self.assertIn("需要登录", launcher_login_prompt([make_hit("登录")]))
        self.assertNotIn("已失效", launcher_login_prompt([make_hit("登录")]))
        self.assertIn("登录已失效", launcher_login_prompt([make_hit("请重新登录")]))
        self.assertIn("已停止本地启动", launcher_login_prompt([make_hit("登录")]))
        self.assertIn("登录", DEFAULT_LAUNCHER_LOGIN_KEYWORDS)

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

    def test_ensure_running_refreshes_replaced_launcher_window(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.side_effect = [[], [GAME]]
        backend.find_launcher_window.side_effect = [501, 501, 502]
        backend.ensure_foreground.side_effect = [False, True]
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
        backend.ensure_foreground.assert_has_calls([call(501), call(502)])
        locator.locate.assert_called_once_with(502, config.launcher_start_labels)
        backend.click_hit.assert_called_once_with(502, hit)

    def test_ensure_running_rebinds_when_launcher_window_changes_after_foreground(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.side_effect = [[], [], [GAME]]
        backend.find_launcher_window.side_effect = [501, 501, 502]
        backend.ensure_foreground.return_value = True
        backend.click_hit.return_value = True
        locator = Mock(spec=TextLocator)
        hit = make_hit()
        locator.locate.side_effect = [[], [hit]]
        config = LocalGameConfig(
            launcher_path=self.launcher_path,
            game_exe_path=Path(GAME.exe_path),
            launch_timeout_sec=2.0,
            exit_confirm_delay_sec=0.0,
            poll_interval_sec=0.01,
        )
        session = self._session(backend=backend, locator=locator, config=config)

        self.assertEqual(session.ensure_running(), GAME)
        backend.ensure_foreground.assert_has_calls([call(501), call(502)])
        self.assertEqual(locator.locate.call_args_list, [call(501, config.launcher_start_labels), call(502, config.launcher_start_labels)])
        backend.click_hit.assert_called_once_with(502, hit)

    def test_ensure_running_stops_with_login_expired_message(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.return_value = []
        backend.find_launcher_window.return_value = 501
        backend.ensure_foreground.return_value = True
        locator = Mock(spec=TextLocator)
        locator.locate.return_value = []
        locator.locate_containing.return_value = [make_hit("登录已失效")]
        config = LocalGameConfig(
            launcher_path=self.launcher_path,
            game_exe_path=Path(GAME.exe_path),
            launch_timeout_sec=0.0,
        )
        session = self._session(backend=backend, locator=locator, config=config)

        with self.assertRaises(LocalGameError) as ctx:
            session.ensure_running()
        self.assertIn("登录已失效", str(ctx.exception))
        backend.click_hit.assert_not_called()
        locator.locate_containing.assert_called_once_with(501, config.launcher_login_keywords)

    def test_ensure_running_prompts_plain_login_required(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.return_value = []
        backend.find_launcher_window.return_value = 501
        backend.ensure_foreground.return_value = True
        locator = Mock(spec=TextLocator)
        locator.locate.return_value = []
        locator.locate_containing.return_value = [make_hit("登录")]
        config = LocalGameConfig(
            launcher_path=self.launcher_path,
            game_exe_path=Path(GAME.exe_path),
            launch_timeout_sec=0.0,
        )
        session = self._session(backend=backend, locator=locator, config=config)

        with self.assertRaises(LocalGameError) as ctx:
            session.ensure_running()
        self.assertIn("需要登录", str(ctx.exception))
        self.assertNotIn("已失效", str(ctx.exception))
        backend.click_hit.assert_not_called()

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
        locator.locate_containing.return_value = []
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

    def test_ensure_running_notifies_once_when_foreground_fails(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.return_value = []
        backend.find_launcher_window.return_value = 501
        backend.ensure_foreground.return_value = False
        locator = Mock(spec=TextLocator)
        config = LocalGameConfig(
            launcher_path=self.launcher_path,
            game_exe_path=Path(GAME.exe_path),
            launch_timeout_sec=60.0,
        )
        session = self._session(backend=backend, locator=locator, config=config)

        with self.assertRaises(LocalGameError) as ctx:
            session.ensure_running()
        self.assertIn("前台", str(ctx.exception))
        backend.ensure_foreground.assert_called_once_with(501)
        locator.locate.assert_not_called()
        backend.click_hit.assert_not_called()

    def test_ensure_running_notifies_once_when_start_button_click_fails(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.return_value = []
        backend.find_launcher_window.return_value = 501
        backend.ensure_foreground.return_value = True
        backend.click_hit.return_value = False
        locator = Mock(spec=TextLocator)
        locator.locate.return_value = [make_hit()]
        session = self._session(backend=backend, locator=locator)

        with self.assertRaises(LocalGameError) as ctx:
            session.ensure_running()
        self.assertIn("点击启动器开始按钮失败", str(ctx.exception))
        backend.ensure_foreground.assert_called_once_with(501)
        locator.locate.assert_called_once()
        backend.click_hit.assert_called_once()

    def test_ensure_running_does_not_repeat_foreground_when_start_button_missing(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.return_value = []
        backend.find_launcher_window.return_value = 501
        backend.ensure_foreground.return_value = True
        locator = Mock(spec=TextLocator)
        locator.locate.return_value = []
        locator.locate_containing.return_value = []
        config = LocalGameConfig(
            launcher_path=self.launcher_path,
            game_exe_path=Path(GAME.exe_path),
            launch_timeout_sec=0.0,
        )
        session = self._session(backend=backend, locator=locator, config=config)

        with self.assertRaises(LocalGameError) as ctx:
            session.ensure_running()
        self.assertIn("超时", str(ctx.exception))
        backend.ensure_foreground.assert_called_once_with(501)
        backend.click_hit.assert_not_called()

    def test_ensure_running_multiple_game_windows_is_ambiguous(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.return_value = [
            GAME,
            TrackedGame(hwnd=101, pid=201, create_time=301, exe_path=r"C:\Games\DeltaForce.exe"),
        ]
        session = self._session(backend=backend)

        with self.assertRaises(LocalGameError):
            session.ensure_running()

    def test_known_game_filename_has_no_warning(self) -> None:
        self.assertIsNone(game_exe_filename_warning(f"D:/Games/{EXPECTED_GAME_EXE_NAME}"))
        self.assertIsNone(game_exe_filename_warning(EXPECTED_GAME_EXE_NAME.casefold()))
        self.assertIsNone(game_exe_filename_warning(EXPECTED_GAME_EXE_NAME[:-4]))
        self.assertIsNone(game_exe_filename_warning(""))
        self.assertIsNone(game_exe_filename_warning(None))

    def test_unexpected_game_filename_warns_without_rejecting(self) -> None:
        warning = game_exe_filename_warning("C:/Games/DeltaForce.exe")

        self.assertIsNotNone(warning)
        self.assertIn("DeltaForce.exe", warning)
        self.assertIn(EXPECTED_GAME_EXE_NAME, warning)
        self.assertIn("不会", warning)
        self.assertIn("local_game_exe_path", warning)

    def test_session_accepts_other_configured_filename_with_one_warning(self) -> None:
        backend = Mock(spec=Win32Backend)
        backend.find_game_windows.return_value = [GAME]
        session = self._session(backend=backend)

        output = io.StringIO()
        with redirect_stdout(output):
            first = session.ensure_running()
            second = session.ensure_running()

        self.assertEqual(first, GAME)
        self.assertEqual(second, GAME)
        self.assertEqual(output.getvalue().count("警告："), 1)
        self.assertIn("DeltaForce.exe", output.getvalue())

    def test_is_running_as_admin_on_windows_queries_isuseradmin(self) -> None:
        shell32 = Mock()
        shell32.IsUserAnAdmin.return_value = 1
        with patch("agent.local_game.sys.platform", "win32"):
            with patch("agent.local_game.ctypes.WinDLL", return_value=shell32):
                self.assertTrue(is_running_as_admin())
        shell32.IsUserAnAdmin.assert_called_once_with()

    def test_is_running_as_admin_is_false_off_windows(self) -> None:
        with patch("agent.local_game.sys.platform", "linux"):
            self.assertFalse(is_running_as_admin())

    def test_start_process_falls_back_to_runas_when_launcher_requires_elevation(self) -> None:
        backend = Win32Backend()
        error = OSError("The requested operation requires elevation")
        error.winerror = 740
        with patch("agent.local_game.subprocess.Popen", side_effect=error):
            with patch.object(
                backend, "_start_process_elevated", return_value=4321
            ) as elevated:
                pid = backend.start_process(self.launcher_path)

        self.assertEqual(pid, 4321)
        elevated.assert_called_once_with(self.launcher_path)

    def test_start_process_reports_other_launcher_errors(self) -> None:
        backend = Win32Backend()
        error = OSError("access denied")
        with patch("agent.local_game.subprocess.Popen", side_effect=error):
            with self.assertRaises(LocalGameError) as ctx:
                backend.start_process(self.launcher_path)

        self.assertIn("启动启动器失败", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
