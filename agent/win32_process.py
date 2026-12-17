from __future__ import annotations

import ctypes
import sys
from typing import Any

PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class _Win32ProcessBackend:
    """Win32 进程身份与按身份结束；导入时不访问 ctypes.windll，便于测试替换。"""

    @staticmethod
    def _kernel32() -> Any:
        return ctypes.WinDLL("kernel32", use_last_error=True)

    def get_identity(self, pid: int) -> tuple[int, str] | None:
        if sys.platform != "win32" or not pid or int(pid) <= 0:
            return None
        from ctypes import wintypes

        kernel32 = self._kernel32()
        handle = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)
        )
        if not handle:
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
            create_time = (int(creation.dwHighDateTime) << 32) | int(
                creation.dwLowDateTime
            )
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

    def terminate_process(self, pid: int, expected_create_time: int) -> bool:
        if sys.platform != "win32" or not pid or int(pid) <= 0:
            return False
        from ctypes import wintypes

        kernel32 = self._kernel32()
        access = PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION
        handle = kernel32.OpenProcess(access, False, int(pid))
        if not handle:
            return False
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
                return False
            create_time = (int(creation.dwHighDateTime) << 32) | int(
                creation.dwLowDateTime
            )
            if create_time != int(expected_create_time):
                return False
            return bool(kernel32.TerminateProcess(wintypes.HANDLE(handle), 1))
        finally:
            kernel32.CloseHandle(wintypes.HANDLE(handle))


_backend: Any = _Win32ProcessBackend()


def get_process_identity(pid: int) -> tuple[int, str] | None:
    try:
        if not pid or int(pid) <= 0:
            return None
        identity = _backend.get_identity(int(pid))
        if identity is None:
            return None
        create_time, exe_path = identity
        return int(create_time), str(exe_path)
    except Exception:
        return None


def terminate_process_if_identity(pid: int, expected_create_time: int) -> bool:
    try:
        if not pid or int(pid) <= 0:
            return False
        return bool(_backend.terminate_process(int(pid), int(expected_create_time)))
    except Exception:
        return False
