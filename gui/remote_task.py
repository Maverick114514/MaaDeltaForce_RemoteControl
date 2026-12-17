from __future__ import annotations

import os
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from PySide6.QtCore import QThread, Signal

from agent.remote_auth import CredentialStore, MIN_TOKEN_LEN
from agent.remote_client import RemoteAgentClient, RemoteAgentError
from agent.remote_protocol import RemoteProtocolError
from agent.remote_tls import normalize_fingerprint

_KNOWN_STATES = frozenset({"running", "stopping", "succeeded", "failed", "stopped"})
_MIN_TOKEN_LEN = MIN_TOKEN_LEN


def format_remote_status(state: str, detail: str = "") -> str:
    """远端 GUI 只区分“正在确认启动”和“启动成功/失败”。"""
    key = str(state or "").strip().lower()
    text = str(detail or "").strip()
    if key in ("", "none"):
        return ""
    if key in ("connecting", "starting"):
        return "远端正在连接并确认任务启动…"
    if key in ("started", "succeeded", "completed", "success"):
        return "远端已成功开始运行"
    if key in ("failed", "error", "startup_failed", "failed_startup"):
        return f"远端启动失败：{text or '未知错误'}"
    return f"远端启动失败：{text or key}"


def create_remote_client(
    gui_settings: Mapping[str, Any],
    *,
    env: Mapping[str, str] | None = None,
    ssl_context: Any = None,
    fingerprint: str | None = None,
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
    if token and len(token) < _MIN_TOKEN_LEN:
        raise RemoteAgentError(
            "client_config_error",
            f"环境变量 DFMAA_AGENT_TOKEN 长度至少需要 {_MIN_TOKEN_LEN} 个字符；"
            "也可以删除该变量并使用已配对保存的本机凭据",
            None,
        )
    if not token:
        try:
            token = CredentialStore().get(url) or ""
        except Exception:
            token = ""
    if not token:
        raise RemoteAgentError(
            "client_config_error",
            "尚未配对或本机没有保存的凭据：请在远端 Agent 连接设置中点击「首次配对」完成一次配对",
            None,
        )

    raw_ca = settings.get("remote_agent_ca_file")
    ca_file = raw_ca.strip() if isinstance(raw_ca, str) and raw_ca.strip() else None
    if fingerprint is None:
        raw_fingerprint = settings.get("remote_agent_fingerprint")
        pin = (
            raw_fingerprint.strip()
            if isinstance(raw_fingerprint, str) and raw_fingerprint.strip()
            else None
        )
    else:
        pin = str(fingerprint).strip() or None
    try:
        if pin is not None:
            pin = normalize_fingerprint(pin)
        kwargs: dict[str, Any] = {"ca_file": ca_file, "fingerprint": pin}
        if ssl_context is not None:
            kwargs["ssl_context"] = ssl_context
        return RemoteAgentClient(url, token, **kwargs)
    except Exception as exc:  # ValueError/OSError/SSL 错误都转成可操作提示
        message = str(exc) or "远端 Agent 客户端配置无效"
        if token and token in message:
            message = message.replace(token, "***")
        raise RemoteAgentError("client_config_error", message, None) from None


def _redact(message: str, token: str | None) -> str:
    text = str(message or "")
    if token and token in text:
        text = text.replace(token, "***")
    return text


def _describe_error(exc: BaseException, token: str | None) -> str:
    message = str(exc).strip() or exc.__class__.__name__
    return _redact(message, token)


def _is_transient(exc: BaseException) -> bool:
    """网络/超时/服务端暂时不可用可重试；认证、协议和 4xx 不重试。"""
    if isinstance(exc, RemoteProtocolError):
        return False
    if isinstance(exc, RemoteAgentError):
        status = getattr(exc, "status", None)
        if status is not None:
            return status >= 500
        code = str(getattr(exc, "code", "") or "").lower()
        if code in ("auth_failed", "unauthorized", "forbidden", "protocol_error", "invalid_response"):
            return False
        # 其他客户端错误（连接失败、超时）按暂时性处理。
        return True
    return not isinstance(exc, ValueError)


def _remote_job_error(status: Mapping[str, Any]) -> str:
    job = status.get("job")
    if isinstance(job, Mapping):
        for key in ("error", "message"):
            value = job.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        code = job.get("exit_code")
        if code is not None:
            return f"runner 已退出，退出码 {code}"
    value = status.get("error")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return "未知错误"


class RemoteTaskWorker(QThread):
    """只确认远端任务是否真正开始运行，不做日志/终态/重连显示。"""

    start_succeeded = Signal(str, object)
    start_failed = Signal(str)

    def __init__(
        self,
        client: RemoteAgentClient,
        payload: Mapping[str, Any],
        *,
        request_id: str | None = None,
        poll_interval: float = 1.5,
        retry_interval: float = 5.0,
        max_consecutive_failures: int = 3,
        startup_timeout: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._payload = dict(payload)
        self._request_id = request_id or uuid.uuid4().hex
        self._poll_interval = max(0.01, float(poll_interval))
        self._retry_interval = max(0.01, float(retry_interval))
        self._max_failures = max(1, int(max_consecutive_failures))
        self._startup_timeout = max(0.0, float(startup_timeout))
        self._clock = clock
        self._cancel_event = threading.Event()
        self._cancelled = False

    @property
    def request_id(self) -> str:
        return self._request_id

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    def cancel_monitoring(self) -> None:
        self._cancelled = True
        self._cancel_event.set()

    def _wait(self, seconds: float) -> bool:
        """等待；返回 False 表示已取消。测试可替换此方法避免真实等待。"""
        return not self._cancel_event.wait(seconds)

    def _fail(self, message: str) -> None:
        if not self._cancelled:
            self.start_failed.emit(message)

    def _emit_started(self, job_id: str, status: Mapping[str, Any]) -> None:
        if not self._cancelled:
            self.start_succeeded.emit(job_id, dict(status))

    def run(self) -> None:
        token = getattr(self._client, "_token", None)
        if not isinstance(token, str):
            token = None
        job_id: str | None = None
        failures = 0
        deadline = (
            self._clock() + self._startup_timeout if self._startup_timeout > 0 else None
        )
        while not self._cancelled:
            try:
                if job_id is None:
                    result = self._client.start_job(
                        self._payload, request_id=self._request_id
                    )
                    if not isinstance(result, Mapping):
                        raise RemoteProtocolError("start_job 响应不是 JSON 对象")
                    raw_id = result.get("job_id")
                    if not isinstance(raw_id, str) or not raw_id.strip():
                        raise RemoteProtocolError("start_job 响应缺少 job_id")
                    job_id = raw_id.strip()

                status = self._client.get_status()
                if not isinstance(status, Mapping):
                    raise RemoteProtocolError("get_status 响应不是 JSON 对象")
                job = status.get("job")
                if job is not None and not isinstance(job, Mapping):
                    raise RemoteProtocolError("get_status 的 job 字段格式错误")
                reported = status.get("job_id")
                if reported is None and isinstance(job, Mapping):
                    reported = job.get("job_id")
                if reported is not None and str(reported) != job_id:
                    raise RemoteProtocolError("远端当前任务与本次启动的 job_id 不一致")
                state = str(status.get("state") or "").strip().lower()
                if state not in _KNOWN_STATES:
                    raise RemoteProtocolError(f"远端返回未知任务状态：{state or '空'}")
                if state == "failed":
                    self._fail(_remote_job_error(status))
                    return
                if state == "stopped":
                    self._fail("远端任务在开始运行前被停止")
                    return
                started = bool(status.get("started")) or (
                    isinstance(job, Mapping) and bool(job.get("started"))
                )
                if started or state == "succeeded":
                    self._emit_started(job_id, status)
                    return
                failures = 0
                if deadline is not None and self._clock() >= deadline:
                    self._fail("等待远端确认任务启动超时")
                    return
                if not self._wait(self._poll_interval):
                    return
            except Exception as exc:
                if self._cancelled:
                    return
                failures += 1
                if failures >= self._max_failures or not _is_transient(exc):
                    self._fail(_describe_error(exc, token))
                    return
                if deadline is not None and self._clock() >= deadline:
                    self._fail(_describe_error(exc, token))
                    return
                if not self._wait(self._retry_interval):
                    return
