from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence


PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
ERROR_ACCESS_DENIED = 5
SW_RESTORE = 9
SW_SHOW = 5
SW_SHOWNORMAL = 1

# 三角洲行动客户端主程序的已知文件名（Task Manager 中的进程文件名）。
EXPECTED_GAME_EXE_NAME = "DeltaForceClient-Win64-Shipping.exe"
# 启动器窗口切到前台后，等待“开始游戏”按钮出现的最长时间。
LAUNCHER_START_BUTTON_TIMEOUT_SEC = 15.0
# 登录界面可能只写“登录”或“扫码登录”，无需等到登录态失效才提示。
DEFAULT_LAUNCHER_LOGIN_KEYWORDS = (
    "登录已失效",
    "登录失效",
    "重新登录",
    "登录",
    "扫码登录",
    "扫码",
    "请登录",
    "账号登录",
    "QQ登录",
    "微信登录",
)
LAUNCHER_LOGIN_EXPIRED_MARKERS = ("失效", "过期", "重新登录")


def normalize_executable_path(path: str | Path) -> str:
    """Normalize an executable path for case-insensitive Windows comparison."""
    text = os.path.expanduser(str(path))
    return os.path.normcase(os.path.normpath(text)).replace("\\", "/").casefold()


def is_running_as_admin() -> bool:
    """当前进程是否已使用管理员令牌运行（Windows）。"""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.WinDLL("shell32", use_last_error=True).IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def game_exe_filename_warning(path: str | Path | None) -> str | None:
    """配置的游戏可执行文件名不是已知客户端名时返回警告，但不拒绝该路径。"""
    if path is None:
        return None
    text = str(path).strip()
    if not text:
        return None
    name = Path(text).name
    if not name:
        return None
    expected = EXPECTED_GAME_EXE_NAME.casefold()
    if name.casefold() in {expected, Path(expected).stem.casefold()}:
        return None
    return (
        f"警告：local_game_exe_path 的文件名「{name}」不是已知的三角洲行动客户端文件名 "
        f"「{EXPECTED_GAME_EXE_NAME}」。仍会按该路径严格校验游戏进程，不会仅因文件名不同而拒绝；"
        "如选错文件请更正 local_game_exe_path。"
    )


def executable_paths_match(actual: str | Path, expected: str | Path) -> bool:
    actual_text = str(actual).strip()
    expected_text = str(expected).strip()
    if not actual_text or not expected_text:
        return False
    if normalize_executable_path(actual_text) == normalize_executable_path(expected_text):
        return True
    try:
        return os.path.samefile(actual_text, expected_text)
    except OSError:
        return False


def launcher_login_prompt(hits: Sequence[Any]) -> str:
    """区分“登录已失效”和普通“需要登录”，给用户明确的处理提示。"""
    texts = [
        str(getattr(hit, "text", "") or "").strip()
        for hit in hits or ()
        if str(getattr(hit, "text", "") or "").strip()
    ]
    if not texts:
        return "启动器需要登录；已停止本地启动，请完成登录后重新启动任务"
    combined = " ".join(texts)
    label = texts[0]
    if any(marker in combined for marker in LAUNCHER_LOGIN_EXPIRED_MARKERS):
        return (
            f"启动器登录已失效（识别到「{label}」）；已停止本地启动，"
            "请先完成登录后重新启动任务"
        )
    return (
        f"启动器需要登录（识别到「{label}」）；已停止本地启动，"
        "请完成登录后重新启动任务"
    )


@dataclass(frozen=True)
class LocalGameConfig:
    launcher_path: Path | None = None
    game_exe_path: Path | None = None
    launch_timeout_sec: float = 180.0
    exit_timeout_sec: float = 30.0
    exit_confirm_delay_sec: float = 3.0
    launcher_start_labels: tuple[str, ...] = ("启动游戏", "开始游戏", "进入游戏")
    launcher_login_keywords: tuple[str, ...] = DEFAULT_LAUNCHER_LOGIN_KEYWORDS
    exit_confirm_labels: tuple[str, ...] = ("确认退出",)
    poll_interval_sec: float = 0.5

    @classmethod
    def from_user_config(cls, cfg: Mapping[str, Any]) -> "LocalGameConfig":
        def _number(key: str, default: float, *, minimum: float = 0.0) -> float:
            raw = cfg.get(key, default)
            if isinstance(raw, bool):
                raise LocalGameError(f"配置项 {key} 必须是非负数字")
            try:
                value = float(raw)
            except (TypeError, ValueError) as exc:
                raise LocalGameError(f"配置项 {key} 必须是非负数字") from exc
            if value < minimum:
                raise LocalGameError(f"配置项 {key} 不能小于 {minimum:g}")
            return value

        def _labels(key: str, default: tuple[str, ...]) -> tuple[str, ...]:
            raw = cfg.get(key, None)
            if raw is None:
                return default
            if isinstance(raw, str):
                items: Sequence[Any] = (raw,)
            elif isinstance(raw, (list, tuple)):
                items = raw
            else:
                raise LocalGameError(f"配置项 {key} 必须是文案列表或单个字符串")
            return tuple(
                str(item).strip() for item in items if str(item).strip()
            )

        raw_path = cfg.get("local_launcher_path", "")
        if raw_path is None:
            raw_path = ""
        if not isinstance(raw_path, str):
            raise LocalGameError("配置项 local_launcher_path 必须是字符串")
        launcher_path = Path(raw_path.strip()).expanduser() if raw_path.strip() else None
        raw_game_exe = cfg.get("local_game_exe_path", "")
        if raw_game_exe is None:
            raw_game_exe = ""
        if not isinstance(raw_game_exe, str):
            raise LocalGameError("配置项 local_game_exe_path 必须是字符串")
        game_exe_path = (
            Path(raw_game_exe.strip()).expanduser() if raw_game_exe.strip() else None
        )
        login_keywords = _labels(
            "local_launcher_login_texts", DEFAULT_LAUNCHER_LOGIN_KEYWORDS
        )
        if "登录" not in login_keywords:
            # 旧版配置的关键词列表可能没有裸“登录”；只要启动器出现登录字样就应提示用户。
            login_keywords = (*login_keywords, "登录")
        return cls(
            launcher_path=launcher_path,
            game_exe_path=game_exe_path,
            launch_timeout_sec=_number("local_launch_timeout_seconds", 180.0),
            exit_timeout_sec=_number("local_exit_timeout_seconds", 30.0),
            exit_confirm_delay_sec=_number("local_exit_confirm_delay_seconds", 3.0),
            launcher_start_labels=_labels(
                "local_launcher_start_texts", ("启动游戏", "开始游戏", "进入游戏")
            ),
            launcher_login_keywords=login_keywords,
            exit_confirm_labels=_labels("local_exit_confirm_texts", ("确认退出",)),
            poll_interval_sec=_number("local_poll_interval_seconds", 0.5, minimum=0.01),
        )


@dataclass(frozen=True)
class TrackedGame:
    hwnd: int
    pid: int
    create_time: int
    exe_path: str

    def matches_process(self, pid: int, create_time: int) -> bool:
        return self.pid == pid and self.create_time == create_time


@dataclass(frozen=True)
class TextHit:
    text: str
    x: int
    y: int
    width: int
    height: int
    image_width: int
    image_height: int
    score: float


class TextLocator(Protocol):
    def locate(self, hwnd: int, labels: Sequence[str]) -> list[TextHit]: ...

    def locate_containing(self, hwnd: int, keywords: Sequence[str]) -> list[TextHit]: ...


class LocalGameError(RuntimeError):
    pass


class Win32Backend:
    """Windows API 封装；不在导入时访问 ctypes.windll，便于在测试中完全替换。"""

    def _kernel32(self) -> Any:
        return ctypes.WinDLL("kernel32", use_last_error=True)

    def _user32(self) -> Any:
        return ctypes.WinDLL("user32", use_last_error=True)

    @staticmethod
    def _identity_for_pid(pid: int, *, raise_on_denied: bool = False) -> tuple[int, str] | None:
        if sys.platform != "win32" or not pid:
            return None
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            err = ctypes.get_last_error()
            if raise_on_denied and err == ERROR_ACCESS_DENIED:
                raise LocalGameError(
                    f"权限不足，无法读取进程 {pid} 的身份；请使用与启动器/游戏相同的权限运行本程序"
                )
            return None
        try:
            creation = wintypes.FILETIME()
            exit_time = wintypes.FILETIME()
            kernel_time = wintypes.FILETIME()
            user_time = wintypes.FILETIME()
            if not kernel32.GetProcessTimes(
                wintypes.HANDLE(handle),
                ctypes.byref(creation),
                ctypes.byref(exit_time),
                ctypes.byref(kernel_time),
                ctypes.byref(user_time),
            ):
                return None
            create_time = (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
            size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if not kernel32.QueryFullProcessImageNameW(
                wintypes.HANDLE(handle), 0, buffer, ctypes.byref(size)
            ):
                exe_path = ""
            else:
                exe_path = buffer.value
            return int(create_time), exe_path
        finally:
            kernel32.CloseHandle(wintypes.HANDLE(handle))

    @staticmethod
    def _window_pid(hwnd: int) -> int:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(wintypes.HWND(int(hwnd)), ctypes.byref(pid))
        return int(pid.value)

    @staticmethod
    def _window_text(hwnd: int, *, class_name: bool = False) -> str:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        buffer = ctypes.create_unicode_buffer(512)
        if class_name:
            user32.GetClassNameW(wintypes.HWND(int(hwnd)), buffer, len(buffer))
        else:
            user32.GetWindowTextW(wintypes.HWND(int(hwnd)), buffer, len(buffer))
        return buffer.value

    @staticmethod
    def _window_area(hwnd: int) -> int:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        rect = wintypes.RECT()
        if not user32.GetClientRect(wintypes.HWND(int(hwnd)), ctypes.byref(rect)):
            return 0
        return max(0, int(rect.right) - int(rect.left)) * max(
            0, int(rect.bottom) - int(rect.top)
        )

    def _visible_top_level_windows(self) -> list[int]:
        if sys.platform != "win32":
            return []
        from ctypes import wintypes

        user32 = self._user32()
        found: list[int] = []
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _callback(hwnd: Any, _lparam: Any) -> bool:
            if user32.IsWindowVisible(hwnd):
                found.append(int(hwnd))
            return True

        callback = enum_proc(_callback)
        user32.EnumWindows(callback, 0)
        return found

    def find_game_windows(self) -> list[TrackedGame]:
        if sys.platform != "win32":
            return []
        games: list[TrackedGame] = []
        for hwnd in self._visible_top_level_windows():
            if self._window_text(hwnd, class_name=True) != "UnrealWindow":
                continue
            if "三角洲行动" not in self._window_text(hwnd):
                continue
            pid = self._window_pid(hwnd)
            identity = self._identity_for_pid(pid, raise_on_denied=True)
            if identity is None:
                continue
            create_time, exe_path = identity
            games.append(
                TrackedGame(
                    hwnd=int(hwnd),
                    pid=int(pid),
                    create_time=int(create_time),
                    exe_path=exe_path,
                )
            )
        return games

    def find_launcher_window(self, path: Path, launched_pid: int | None = None) -> int | None:
        if sys.platform != "win32":
            return None
        target_path = os.path.normcase(os.path.normpath(str(path)))
        candidates: list[tuple[int, int]] = []
        for hwnd in self._visible_top_level_windows():
            pid = self._window_pid(hwnd)
            if not pid:
                continue
            identity = self._identity_for_pid(pid)
            exe_path = identity[1] if identity else ""
            same_path = bool(exe_path) and os.path.normcase(
                os.path.normpath(exe_path)
            ) == target_path
            same_launch = launched_pid is not None and pid == int(launched_pid) and (
                not target_path or not exe_path or same_path
            )
            if same_path or same_launch:
                candidates.append((self._window_area(hwnd), hwnd))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        return int(candidates[0][1])

    def process_alive(self, target: TrackedGame) -> bool:
        from agent.win32_process import get_process_identity

        identity = get_process_identity(target.pid)
        if identity is None:
            return False
        if not target.matches_process(target.pid, identity[0]):
            return False
        if not target.exe_path or not identity[1]:
            return False
        return executable_paths_match(identity[1], target.exe_path)

    def start_process(self, path: Path) -> int:
        if not path.is_file():
            raise LocalGameError(f"启动器文件不存在: {path}")
        try:
            process = subprocess.Popen(
                [str(path)],
                cwd=str(path.parent),
                close_fds=True,
            )
        except OSError as exc:
            if getattr(exc, "winerror", None) == 740 and sys.platform == "win32":
                # 启动器清单要求管理员权限（manifest requireAdministrator）时，
                # 以与资源管理器相同的 runas 方式拉起，由系统处理 UAC。
                return self._start_process_elevated(path)
            raise LocalGameError(f"启动启动器失败: {exc}") from exc
        return int(process.pid)

    def _start_process_elevated(self, path: Path) -> int:
        if sys.platform != "win32":
            raise LocalGameError("当前平台不支持管理员权限启动")
        from ctypes import wintypes

        class SHELLEXECUTEINFOW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("fMask", wintypes.ULONG),
                ("hwnd", wintypes.HWND),
                ("lpVerb", wintypes.LPCWSTR),
                ("lpFile", wintypes.LPCWSTR),
                ("lpParameters", wintypes.LPCWSTR),
                ("lpDirectory", wintypes.LPCWSTR),
                ("nShow", ctypes.c_int),
                ("hInstApp", wintypes.HINSTANCE),
                ("lpIDList", ctypes.c_void_p),
                ("lpClass", wintypes.LPCWSTR),
                ("hkeyClass", wintypes.HKEY),
                ("dwHotKey", wintypes.DWORD),
                ("hIcon", wintypes.HANDLE),
                ("hProcess", wintypes.HANDLE),
            ]

        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        kernel32 = self._kernel32()
        shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
        shell32.ShellExecuteExW.restype = wintypes.BOOL
        info = SHELLEXECUTEINFOW()
        info.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
        info.fMask = 0x00000040 | 0x00000100  # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
        info.lpVerb = "runas"
        info.lpFile = str(path)
        info.lpDirectory = str(path.parent)
        info.nShow = SW_SHOWNORMAL
        ok = shell32.ShellExecuteExW(ctypes.byref(info))
        if not ok:
            error = ctypes.get_last_error()
            if error == 1223:
                raise LocalGameError("启动启动器需要管理员权限，但 UAC 提权被取消")
            raise LocalGameError(f"启动启动器失败（提权）: {ctypes.WinError(error)}")
        pid = 0
        if info.hProcess:
            kernel32.GetProcessId.argtypes = [wintypes.HANDLE]
            kernel32.GetProcessId.restype = wintypes.DWORD
            pid = int(kernel32.GetProcessId(info.hProcess))
            kernel32.CloseHandle(info.hProcess)
        if not pid:
            raise LocalGameError("启动启动器失败（提权）: 未取得启动器进程 PID")
        print(f"[LocalGame] 已通过 UAC 提权启动启动器 pid={pid}: {path}", flush=True)
        return pid

    def ensure_foreground(self, hwnd: int) -> bool:
        if sys.platform != "win32":
            return False
        user32 = self._user32()
        kernel32 = self._kernel32()
        hwnd = int(hwnd)
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        else:
            user32.ShowWindow(hwnd, SW_SHOW)
        if int(user32.GetForegroundWindow() or 0) == hwnd:
            return True

        current_thread = kernel32.GetCurrentThreadId()
        foreground = user32.GetForegroundWindow()
        target_thread = user32.GetWindowThreadProcessId(hwnd, None)
        foreground_thread = (
            user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
        )
        attached: list[int] = []
        try:
            for thread_id in (foreground_thread, target_thread):
                if thread_id and thread_id != current_thread and thread_id not in attached:
                    if user32.AttachThreadInput(current_thread, thread_id, True):
                        attached.append(int(thread_id))
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            for thread_id in reversed(attached):
                user32.AttachThreadInput(current_thread, thread_id, False)

        for _ in range(10):
            if int(user32.GetForegroundWindow() or 0) == hwnd:
                return True
            time.sleep(0.05)
        return False

    @staticmethod
    def _send_inputs(inputs: list[Any]) -> bool:
        if sys.platform != "win32" or not inputs:
            return False
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        array_type = type(inputs[0]) * len(inputs)
        array = array_type(*inputs)
        user32.SendInput.argtypes = (
            wintypes.UINT,
            ctypes.POINTER(type(inputs[0])),
            ctypes.c_int,
        )
        user32.SendInput.restype = wintypes.UINT
        sent = user32.SendInput(len(inputs), array, ctypes.sizeof(type(inputs[0])))
        return int(sent) == len(inputs)

    def send_alt_f4(self) -> None:
        if sys.platform != "win32":
            raise LocalGameError("当前平台不支持 SendInput")
        from ctypes import wintypes

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", wintypes.WORD),
                ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class INPUT(ctypes.Structure):
            class _InputUnion(ctypes.Union):
                _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

            _anonymous_ = ("u",)
            _fields_ = [("type", wintypes.DWORD), ("u", _InputUnion)]

        def _key(vk: int, up: bool = False) -> Any:
            event = INPUT()
            event.type = 1  # INPUT_KEYBOARD
            event.ki = KEYBDINPUT(
                wVk=vk,
                wScan=0,
                dwFlags=0x0002 if up else 0,
                time=0,
                dwExtraInfo=0,
            )
            return event

        events = [_key(0x12), _key(0x73), _key(0x73, up=True), _key(0x12, up=True)]
        if not self._send_inputs(events):
            raise LocalGameError("SendInput 发送 Alt+F4 失败")

    def click_hit(self, hwnd: int, hit: TextHit) -> bool:
        if sys.platform != "win32":
            return False
        from ctypes import wintypes

        user32 = self._user32()
        hwnd = int(hwnd)
        if int(user32.GetForegroundWindow() or 0) != hwnd:
            return False
        rect = wintypes.RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
            return False
        origin = wintypes.POINT(0, 0)
        if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
            return False
        width = int(rect.right) - int(rect.left)
        height = int(rect.bottom) - int(rect.top)
        if width <= 0 or height <= 0 or hit.image_width <= 0 or hit.image_height <= 0:
            return False
        center_x = hit.x + hit.width / 2.0
        center_y = hit.y + hit.height / 2.0
        screen_x = int(origin.x) + int(round(center_x * width / hit.image_width))
        screen_y = int(origin.y) + int(round(center_y * height / hit.image_height))
        screen_x = max(int(origin.x), min(screen_x, int(origin.x) + width - 1))
        screen_y = max(int(origin.y), min(screen_y, int(origin.y) + height - 1))
        if not user32.SetCursorPos(screen_x, screen_y):
            return False

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class INPUT(ctypes.Structure):
            class _InputUnion(ctypes.Union):
                _fields_ = [("mi", MOUSEINPUT)]

            _anonymous_ = ("u",)
            _fields_ = [("type", wintypes.DWORD), ("u", _InputUnion)]

        def _mouse(flags: int) -> Any:
            event = INPUT()
            event.type = 0  # INPUT_MOUSE
            event.mi = MOUSEINPUT(
                dx=0,
                dy=0,
                mouseData=0,
                dwFlags=flags,
                time=0,
                dwExtraInfo=0,
            )
            return event

        return self._send_inputs([_mouse(0x0002), _mouse(0x0004)])


class LocalWaitOutcome(Enum):
    WOKE = "woke"
    KEPT_ONLINE = "kept_online"
    STOPPED = "stopped"


class LocalGameSession:
    def __init__(
        self,
        config: LocalGameConfig,
        *,
        text_locator: TextLocator | None = None,
        backend: Win32Backend | None = None,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self.config = config
        self._text_locator = text_locator
        self.backend = backend or Win32Backend()
        self._clock = clock or time.monotonic
        self._sleep = sleep_fn or (lambda seconds: time.sleep(seconds))
        self._current: TrackedGame | None = None
        self._exe_name_warned = False

    @property
    def current(self) -> TrackedGame | None:
        return self._current

    def _require_game_exe(self) -> Path:
        if self.config.game_exe_path is None:
            raise LocalGameError(
                "未配置本地游戏可执行文件路径 local_game_exe_path，无法校验游戏窗口所属进程"
            )
        if not self._exe_name_warned:
            self._exe_name_warned = True
            warning = game_exe_filename_warning(self.config.game_exe_path)
            if warning:
                print(f"[LocalGame] {warning}", flush=True)
        return self.config.game_exe_path

    def _matches_configured_exe(self, game: TrackedGame) -> bool:
        expected = self._require_game_exe()
        return bool(game.exe_path) and executable_paths_match(game.exe_path, expected)

    def _find_configured_games(self, *, warn_mismatch: bool = True) -> list[TrackedGame]:
        expected = self._require_game_exe()
        all_games = self.backend.find_game_windows()
        matched = [game for game in all_games if self._matches_configured_exe(game)]
        if all_games and not matched and warn_mismatch:
            actual = ", ".join(sorted({game.exe_path or "<未知>" for game in all_games}))
            print(
                f"[LocalGame] 忽略 {len(all_games)} 个可执行文件不匹配的游戏窗口"
                f"（要求 {expected}，实际 {actual}）",
                flush=True,
            )
        return matched

    def _select_game(self, games: Sequence[TrackedGame]) -> TrackedGame:
        if len(games) != 1:
            expected = self.config.game_exe_path or "<未配置>"
            raise LocalGameError(
                f"检测到 {len(games)} 个可执行文件匹配 {expected} 的《三角洲行动》游戏窗口，"
                "无法确定要接管哪一个；请只保留一个客户端"
            )
        return games[0]

    def ensure_running(self, *, launch_if_missing: bool = True) -> TrackedGame:
        existing = self._find_configured_games()
        if existing:
            game = self._select_game(existing)
            self._current = game
            print(
                f"[LocalGame] 已接管现有游戏窗口 hwnd={game.hwnd} pid={game.pid} "
                f"exe={game.exe_path}",
                flush=True,
            )
            return game

        if not launch_if_missing:
            expected = self._require_game_exe()
            raise LocalGameError(
                f"未找到可执行文件与 local_game_exe_path 匹配的《三角洲行动》游戏窗口: {expected}"
            )

        path = self.config.launcher_path
        if path is None:
            raise LocalGameError("未配置本地启动器路径 local_launcher_path，无法启动游戏")
        path = Path(path)
        if not path.is_file():
            raise LocalGameError(f"本地启动器路径不存在或不是文件: {path}")

        launcher_hwnd = self.backend.find_launcher_window(path)
        launched_pid: int | None = None
        if launcher_hwnd is None:
            launched_pid = self.backend.start_process(path)
            print(f"[LocalGame] 已启动启动器 pid={launched_pid}: {path}", flush=True)

        deadline = self._clock() + self.config.launch_timeout_sec
        clicked = False
        warned_mismatch = False
        foreground_ready = False
        start_button_deadline: float | None = None
        while True:
            if not clicked:
                refreshed_launcher = self.backend.find_launcher_window(
                    path, launched_pid=launched_pid
                )
                if refreshed_launcher is not None and refreshed_launcher != launcher_hwnd:
                    # 启动器常见“启动画面 → 主窗口”：窗口句柄变化后需要重新绑定并
                    # 至多再切一次前台；同一窗口识别失败时不重复抢占前台。
                    launcher_hwnd = refreshed_launcher
                    foreground_ready = False
                    start_button_deadline = None
                if launcher_hwnd is not None and not foreground_ready:
                    foreground = self.backend.ensure_foreground(launcher_hwnd)
                    if not foreground:
                        # 启动器常见“启动画面 → 主窗口”：启动画面关闭后旧 HWND 失效，
                        # 仅在句柄已失效时刷新并重试一次；仍失败则通知用户，不循环抢占前台。
                        refreshed_hwnd = self.backend.find_launcher_window(
                            path, launched_pid=launched_pid
                        )
                        if refreshed_hwnd is not None and refreshed_hwnd != launcher_hwnd:
                            launcher_hwnd = refreshed_hwnd
                            foreground = self.backend.ensure_foreground(launcher_hwnd)
                    if not foreground:
                        raise LocalGameError(
                            "无法将启动器窗口切换到前台；请手动切换到启动器后重新启动任务"
                        )
                    foreground_ready = True
                    start_button_deadline = min(
                        deadline,
                        self._clock() + LAUNCHER_START_BUTTON_TIMEOUT_SEC,
                    )
                if launcher_hwnd is not None and foreground_ready and self._text_locator is not None:
                    hits = self._text_locator.locate(
                        launcher_hwnd, self.config.launcher_start_labels
                    )
                    if len(hits) > 1:
                        raise LocalGameError(
                            f"启动器窗口同时出现 {len(hits)} 个启动按钮文案，无法确定点击目标；未点击"
                        )
                    if len(hits) == 1:
                        if not self.backend.click_hit(launcher_hwnd, hits[0]):
                            raise LocalGameError(
                                "点击启动器开始按钮失败；请确认启动器窗口仍在前台后重新启动任务"
                            )
                        clicked = True
                        print(
                            f"[LocalGame] 已点击启动器按钮「{hits[0].text}」，等待游戏窗口",
                            flush=True,
                        )
                    elif (
                        start_button_deadline is not None
                        and self._clock() >= start_button_deadline
                    ):
                        login_hits = self._text_locator.locate_containing(
                            launcher_hwnd, self.config.launcher_login_keywords
                        )
                        if login_hits:
                            raise LocalGameError(launcher_login_prompt(login_hits))
                        raise LocalGameError(
                            f"等待启动器开始按钮超时（{LAUNCHER_START_BUTTON_TIMEOUT_SEC:g} 秒）；"
                            "请确认启动器已完成登录/更新并停留在主界面后重新启动任务"
                        )

            warn_now = not warned_mismatch
            games = self._find_configured_games(warn_mismatch=warn_now)
            if warn_now:
                warned_mismatch = True
            if games:
                game = self._select_game(games)
                self._current = game
                print(
                    f"[LocalGame] 游戏窗口已就绪 hwnd={game.hwnd} pid={game.pid} exe={game.exe_path}",
                    flush=True,
                )
                return game

            if self._clock() >= deadline:
                expected = self._require_game_exe()
                raise LocalGameError(
                    f"等待可执行文件匹配 local_game_exe_path 的游戏窗口超时"
                    f"（{self.config.launch_timeout_sec:g} 秒，要求 {expected}）；"
                    "启动器可能仍在运行，未强制结束。请检查登录/更新/防作弊弹窗，"
                    "或调整 local_launcher_start_texts / local_game_exe_path"
                )
            self._sleep(self.config.poll_interval_sec)

    def is_current_alive(self) -> bool:
        target = self._current
        if target is None:
            return False
        if not self._matches_configured_exe(target):
            return False
        return bool(self.backend.process_alive(target))

    def _confirmation_hits(self, target: TrackedGame) -> list[TextHit]:
        if self._text_locator is None:
            return []
        return self._text_locator.locate(target.hwnd, self.config.exit_confirm_labels)

    def exit_game(self) -> bool:
        target = self._current
        if target is None:
            try:
                games = self._find_configured_games()
            except LocalGameError as exc:
                print(f"[LocalGame] 校验游戏可执行文件失败: {exc}", flush=True)
                return False
            if not games:
                return True
            if len(games) != 1:
                print(
                    f"[LocalGame] 检测到 {len(games)} 个匹配的游戏窗口，无法确定退出目标",
                    flush=True,
                )
                return False
            target = games[0]
            self._current = target

        if not self._matches_configured_exe(target):
            print(
                "[LocalGame] 当前记录的进程可执行文件与 local_game_exe_path 不匹配，已取消退出",
                flush=True,
            )
            self._current = None
            return False

        try:
            alive = self.backend.process_alive(target)
        except LocalGameError as exc:
            print(f"[LocalGame] 校验游戏进程失败: {exc}", flush=True)
            return False
        if not alive:
            self._current = None
            print("[LocalGame] 游戏进程已退出", flush=True)
            return True

        if not self.backend.ensure_foreground(target.hwnd):
            print("[LocalGame] 无法将游戏窗口切到前台，已取消退出", flush=True)
            return False

        try:
            self.backend.send_alt_f4()
        except LocalGameError as exc:
            print(f"[LocalGame] 发送 Alt+F4 失败: {exc}", flush=True)
            return False

        if self.config.exit_confirm_delay_sec > 0:
            self._sleep(self.config.exit_confirm_delay_sec)

        if self._text_locator is not None:
            hits = self._confirmation_hits(target)
            if len(hits) > 1:
                print(
                    f"[LocalGame] 退出确认弹窗出现 {len(hits)} 个确认文案，无法确定点击目标；未点击",
                    flush=True,
                )
                return False
            if len(hits) == 1:
                if not self.backend.ensure_foreground(target.hwnd):
                    print("[LocalGame] 退出确认时无法保持窗口在前台", flush=True)
                    return False
                if not self.backend.click_hit(target.hwnd, hits[0]):
                    print("[LocalGame] 点击退出确认按钮失败", flush=True)
                    return False
                print(f"[LocalGame] 已点击退出确认「{hits[0].text}」", flush=True)

        deadline = self._clock() + self.config.exit_timeout_sec
        while True:
            try:
                alive = self.backend.process_alive(target)
            except LocalGameError as exc:
                print(f"[LocalGame] 校验游戏进程失败: {exc}", flush=True)
                return False
            if not alive:
                self._current = None
                print("[LocalGame] 游戏已退出", flush=True)
                return True
            if self._clock() >= deadline:
                break
            self._sleep(self.config.poll_interval_sec)

        try:
            alive = self.backend.process_alive(target)
        except LocalGameError as exc:
            print(f"[LocalGame] 校验游戏进程失败: {exc}", flush=True)
            return False
        if not alive:
            self._current = None
            print("[LocalGame] 游戏已退出", flush=True)
            return True
        print(
            f"[LocalGame] 等待游戏退出超时（{self.config.exit_timeout_sec:g} 秒）；"
            "未强制结束进程，请检查退出确认弹窗或游戏状态",
            flush=True,
        )
        return False


def handle_local_wait(
    request: Mapping[str, Any],
    session: LocalGameSession,
    stop_check: Callable[[], bool],
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
    log_fn: Callable[[str], None] = print,
) -> LocalWaitOutcome:
    """执行 runner 请求的本地退游、休眠与唤醒；停止只在休眠中被响应。"""
    if request.get("action") != "exit_game_and_sleep":
        raise LocalGameError(f"不支持的本地等待请求: {request!r}")

    def _sleep_and_check(total_sec: float) -> bool:
        remaining = max(0.0, float(total_sec))
        while remaining > 0:
            if stop_check():
                return True
            step = min(1.0, remaining)
            sleep_fn(step)
            remaining -= step
        return bool(stop_check())

    if stop_check():
        log_fn("[LocalGame] 收到停止请求，不退出游戏")
        return LocalWaitOutcome.STOPPED

    try:
        exited = bool(session.exit_game())
    except Exception as exc:
        log_fn(f"[LocalGame] 退出本地游戏失败（保留游戏在线）: {exc}")
        exited = False

    if not exited:
        wait_sec = max(0.0, float(request.get("wait_sec", 0.0)))
        log_fn("[LocalGame] 退出未确认，保持游戏在线等待到下一轮")
        if _sleep_and_check(wait_sec):
            log_fn("[LocalGame] 等待中收到停止请求")
            return LocalWaitOutcome.STOPPED
        return LocalWaitOutcome.KEPT_ONLINE

    sleep_sec = max(0.0, float(request.get("sleep_sec", 0.0)))
    if _sleep_and_check(sleep_sec):
        log_fn("[LocalGame] 休眠中收到停止请求，不重新启动游戏")
        return LocalWaitOutcome.STOPPED

    session.ensure_running()
    log_fn("[LocalGame] 已重新启动游戏，继续执行任务")
    return LocalWaitOutcome.WOKE
