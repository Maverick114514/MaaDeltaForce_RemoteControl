from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Mapping
from typing import Any

from PySide6.QtCore import QThread, Signal

from agent.remote_client import RemoteAgentClient, RemoteAgentError, RemoteLogCursor
from agent.remote_protocol import RemoteProtocolError

_CONNECTION_LOST_TEXT = "远端失联，任务可能仍在运行"
_ACTIVE_STATES = frozenset({"running", "stopping"})
_TERMINAL_STATES = frozenset({"succeeded", "failed", "stopped"})
_KNOWN_STATES = _ACTIVE_STATES | _TERMINAL_STATES
_MIN_TOKEN_LEN = 24


def format_remote_status(
    state: str,
    detail: str = "",
    may_be_running: bool = True,
) -> str:
    """把远端状态/错误转成不会把未知状态误报成“已停止”的中文文案。"""
    key = str(state or "").strip().lower()
    text = str(detail or "").strip()
    if key in ("", "none"):
        return ""
    if key in ("connecting", "starting", "connecting_remote"):
        return "远端正在连接…"
    if key == "running":
        return "远端运行中"
    if key == "stopping":
        return "远端正在停止（等待确认）"
    if key in ("succeeded", "completed", "success"):
        return "远端任务已完成"
    if key == "stopped":
        return "远端任务已停止"
    if key in ("lost", "connection_lost", "disconnected"):
        return _CONNECTION_LOST_TEXT
    if key in ("failed_startup", "startup_failed"):
        return f"远端启动失败：{text or '未知错误'}"
    if key == "unknown":
        suffix = f"：{text}" if text else ""
        return f"远端任务状态未知{suffix}，任务可能仍在运行"
    if key in ("failed", "error"):
        if may_be_running:
            return f"远端任务失败或状态未知：{text or '未知错误'}，任务可能仍在运行"
        return f"远端任务失败：{text or '未知错误'}"
    if key == "idle":
        return "远端当前没有运行中的任务"
    return f"远端状态：{text or key}"


def create_remote_client(
    gui_settings: Mapping[str, Any],
    *,
    env: Mapping[str, str] | None = None,
    ssl_context: Any = None,
) -> RemoteAgentClient:
    """根据 GUI 设置创建远端客户端；不发起网络请求，也不泄露令牌。"""
    settings = gui_settings if isinstance(gui_settings, Mapping) else {}
    mode = str(settings.get("run_mode") or "local").strip()
    if mode != "remote":
        raise RemoteAgentError(
            "client_config_error",
            "当前运行方式不是远端 Agent，请先在设置页选择远端模式",
            None,
        )

    raw_url = settings.get("remote_agent_url")
    url = raw_url.strip() if isinstance(raw_url, str) else ""
    if not url:
        raise RemoteAgentError(
            "client_config_error",
            "请先在设置页填写远端 Agent URL",
            None,
        )

    env_map: Mapping[str, str] = os.environ if env is None else env
    raw_token = env_map.get("DFMAA_AGENT_TOKEN")
    token = raw_token.strip() if isinstance(raw_token, str) else ""
    if not token:
        raise RemoteAgentError(
            "client_config_error",
            "未设置环境变量 DFMAA_AGENT_TOKEN，请在启动 GUI 的终端中设置远端令牌",
            None,
        )
    if len(token) < _MIN_TOKEN_LEN:
        raise RemoteAgentError(
            "client_config_error",
            f"环境变量 DFMAA_AGENT_TOKEN 长度至少需要 {_MIN_TOKEN_LEN} 个字符",
            None,
        )

    raw_ca = settings.get("remote_agent_ca_file")
    ca_file = raw_ca.strip() if isinstance(raw_ca, str) and raw_ca.strip() else None
    kwargs: dict[str, Any] = {"ca_file": ca_file}
    if ssl_context is not None:
        kwargs["ssl_context"] = ssl_context
    try:
        return RemoteAgentClient(url, token, **kwargs)
    except Exception as exc:  # ValueError/OSError/SSL 错误都转成可操作提示
        message = str(exc) or "远端 Agent 客户端配置无效"
        if token and token in message:
            message = message.replace(token, "***")
        raise RemoteAgentError("client_config_error", message, None) from None


class RemoteTaskWorker(QThread):
    """轮询远端 Agent 的受控任务，只负责信号转发，不触碰本机 QProcess。"""

    started_job = Signal(str, object)  # job_id, first status
    status_received = Signal(object)
    logs_received = Signal(object)  # list[str]
    log_notice = Signal(str)
    job_finished = Signal(str, object)  # terminal state, terminal status
    failed = Signal(str, bool)  # message, may_be_running
    connection_lost = Signal(str)
    connection_restored = Signal()

    def __init__(
        self,
        client: Any,
        payload: Mapping[str, Any],
        *,
        request_id: str | None = None,
        poll_interval: float = 1.5,
        retry_interval: float = 5.0,
        max_consecutive_failures: int = 3,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._payload = dict(payload)
        self.request_id = str(request_id) if request_id else uuid.uuid4().hex
        self._request_id = self.request_id
        self._poll_interval = max(0.0, float(poll_interval))
        self._retry_interval = max(0.0, float(retry_interval))
        self._max_consecutive_failures = max(1, int(max_consecutive_failures))
        self._cancel_event = threading.Event()
        self._stop_event = threading.Event()
        self._job_id: str | None = None
        self._consecutive_failures = 0
        self._lost_announced = False
        self._notified_log_unavailable = False
        self._notified_log_truncated = False

    # ------------------------------------------------------------- control
    def request_stop(self) -> None:
        """线程安全地请求远端停止；在拿到 job_id 前只记录意图。"""
        self._stop_event.set()

    def cancel_monitoring(self) -> None:
        """只取消本地轮询与等待，不向远端发送 stop_job。"""
        self._cancel_event.set()

    def _wait(self, seconds: float) -> None:
        self._cancel_event.wait(max(0.0, float(seconds)))

    def _cancelled(self) -> bool:
        return self._cancel_event.is_set()

    # -------------------------------------------------------------- helpers
    def _describe(self, exc: BaseException) -> str:
        text = str(exc).strip() or exc.__class__.__name__
        # 服务端错误文本理论上不应带令牌；前端仍做一次兜底脱敏，避免把令牌显示/记录到日志。
        token = getattr(self._client, "_token", None)
        if isinstance(token, str) and token and token in text:
            text = text.replace(token, "***")
        return text

    @staticmethod
    def _is_transient(exc: BaseException) -> bool:
        if isinstance(exc, RemoteProtocolError):
            return False
        if isinstance(exc, RemoteAgentError):
            if exc.status is not None:
                return 500 <= exc.status < 600
            return exc.code in (
                "network_error",
                "timeout",
                "connection_error",
                "temporarily_unavailable",
            )
        return isinstance(exc, (TimeoutError, ConnectionError, OSError))

    def _record_success(self) -> None:
        self._consecutive_failures = 0
        if self._lost_announced:
            self._lost_announced = False
            self.connection_restored.emit()

    def _handle_transient(self, _exc: BaseException) -> None:
        self._consecutive_failures += 1
        if (
            self._consecutive_failures >= self._max_consecutive_failures
            and not self._lost_announced
        ):
            self._lost_announced = True
            self.connection_lost.emit(_CONNECTION_LOST_TEXT)
        self._wait(self._retry_interval)

    def _get_logs_page(self, cursor: RemoteLogCursor) -> Any:
        if cursor.next_seq is None:
            return self._client.get_logs(tail=200)
        return self._client.get_logs(tail=200, since_seq=cursor.next_seq)

    def _consume_log_page(self, cursor: RemoteLogCursor, page: Any) -> list[str]:
        fresh = cursor.consume(page)
        if not cursor.logs_available:
            if not self._notified_log_unavailable:
                self._notified_log_unavailable = True
                self.log_notice.emit("远端日志不可用：部分日志可能已丢失")
        else:
            self._notified_log_unavailable = False
        if cursor.truncated:
            if not self._notified_log_truncated:
                self._notified_log_truncated = True
                self.log_notice.emit("远端日志不完整：部分日志可能已丢失")
        else:
            self._notified_log_truncated = False
        if fresh:
            self.logs_received.emit(list(fresh))
        return fresh

    def _fetch_logs_with_retry(self, cursor: RemoteLogCursor) -> Any | None:
        while not self._cancelled():
            try:
                page = self._get_logs_page(cursor)
            except Exception as exc:
                if self._cancelled():
                    return None
                if self._is_transient(exc):
                    self._handle_transient(exc)
                    continue
                raise
            if self._cancelled():
                return None
            self._record_success()
            return page
        return None

    @staticmethod
    def _status_state_and_job(status: Any) -> tuple[str, Any, Any]:
        if not isinstance(status, Mapping):
            raise RemoteProtocolError("protocol_error", "远端状态响应必须是对象")
        state = status.get("state")
        job = status.get("job")
        if isinstance(job, Mapping):
            if state is None:
                state = job.get("state")
        if not isinstance(state, str) or state not in {"idle"} | _KNOWN_STATES:
            raise RemoteProtocolError("protocol_error", "远端返回了无法识别的任务状态")
        if state == "idle":
            raise RemoteProtocolError("protocol_error", "远端没有正在运行的任务")
        job_id = status.get("job_id")
        if not isinstance(job_id, str) or not job_id:
            if isinstance(job, Mapping):
                job_id = job.get("job_id")
        if not isinstance(job_id, str) or not job_id:
            raise RemoteProtocolError("protocol_error", "远端状态响应缺少 job_id")
        return state, job_id, status.get("job")

    def _send_stop(self) -> bool:
        while not self._cancelled():
            try:
                self._client.stop_job()
            except Exception as exc:
                if self._cancelled():
                    return False
                if self._is_transient(exc):
                    self._handle_transient(exc)
                    continue
                self.failed.emit(self._describe(exc), True)
                return False
            if self._cancelled():
                return False
            self._record_success()
            return True
        return False

    def _drain_final_logs(self, cursor: RemoteLogCursor) -> None:
        for _ in range(50):
            if self._cancelled():
                return
            previous_next = cursor.next_seq
            page = self._fetch_logs_with_retry(cursor)
            if page is None or self._cancelled():
                return
            fresh = self._consume_log_page(cursor, page)
            if not fresh:
                return
            if cursor.next_seq == previous_next:
                return

    def _poll_logs_once(self, cursor: RemoteLogCursor) -> bool:
        page = self._fetch_logs_with_retry(cursor)
        if page is None or self._cancelled():
            return False
        self._consume_log_page(cursor, page)
        return True

    # ------------------------------------------------------------------ run
    def run(self) -> None:
        try:
            self._run_inner()
        except Exception as exc:
            # 最外层兜底：不把异常抛进 Qt 事件循环，也不冒充已停止。
            if not self._cancelled():
                self.failed.emit(self._describe(exc), self._job_id is not None)

    def _run_inner(self) -> None:
        job_id: str | None = None
        while not self._cancelled():
            try:
                result = self._client.start_job(self._payload, request_id=self.request_id)
            except Exception as exc:
                if self._cancelled():
                    return
                if self._is_transient(exc):
                    self._handle_transient(exc)
                    continue
                self.failed.emit(self._describe(exc), False)
                return
            if self._cancelled():
                return
            self._record_success()
            if not isinstance(result, Mapping):
                self.failed.emit("远端启动响应必须是对象", False)
                return
            start_job_id = result.get("job_id")
            if not isinstance(start_job_id, str) or not start_job_id:
                self.failed.emit("远端启动响应缺少 job_id", False)
                return
            start_state = result.get("state")
            if start_state is not None and (
                not isinstance(start_state, str) or start_state not in _KNOWN_STATES
            ):
                self.failed.emit("远端启动响应包含无法识别的任务状态", False)
                return
            job_id = start_job_id
            self._job_id = job_id
            self.started_job.emit(job_id, result)
            break
        if job_id is None or self._cancelled():
            return

        cursor = RemoteLogCursor()
        stop_sent = False
        while not self._cancelled():
            if self._stop_event.is_set() and not stop_sent:
                if not self._send_stop():
                    return
                stop_sent = True
                if self._cancelled():
                    return

            try:
                status = self._client.get_status()
            except Exception as exc:
                if self._cancelled():
                    return
                if self._is_transient(exc):
                    self._handle_transient(exc)
                    continue
                self.failed.emit(self._describe(exc), True)
                return
            if self._cancelled():
                return
            self._record_success()

            try:
                state, status_job_id, _job = self._status_state_and_job(status)
            except RemoteProtocolError as exc:
                self.failed.emit(self._describe(exc), True)
                return
            if status_job_id != job_id:
                self.failed.emit("远端任务 job_id 与当前监视任务不一致", True)
                return

            self.status_received.emit(status)

            if state in _TERMINAL_STATES:
                try:
                    self._drain_final_logs(cursor)
                except Exception as exc:
                    if self._cancelled():
                        return
                    self.failed.emit(self._describe(exc), True)
                    return
                if self._cancelled():
                    return
                self.job_finished.emit(state, status)
                return

            if state == "running" and not stop_sent and not self._stop_event.is_set():
                try:
                    if not self._poll_logs_once(cursor):
                        if self._cancelled():
                            return
                except Exception as exc:
                    if self._cancelled():
                        return
                    if self._is_transient(exc):
                        self._handle_transient(exc)
                        continue
                    self.failed.emit(self._describe(exc), True)
                    return

            if self._stop_event.is_set() and not stop_sent:
                continue
            self._wait(self._poll_interval)
