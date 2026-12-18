from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from PySide6.QtCore import QThread, Signal

from agent.remote_client import RemoteAgentError, probe_agent_fingerprint
from gui.remote_task import create_remote_client


@dataclass(frozen=True)
class RemoteConnectivityResult:
    """一次远端连通性测试的结果；message 可直接显示到界面，不含令牌。"""

    ok: bool
    message: str
    latency_ms: float = 0.0
    device_name: str = ""
    busy: bool | None = None
    state: str = ""
    error_code: str = ""
    started: bool = False
    job: dict[str, Any] | None = None


def _redact(text: str, token: str) -> str:
    message = str(text or "")
    if token:
        message = message.replace(token, "***")
    return message


def _elapsed_ms(started: float) -> float:
    return round(max(0.0, (time.perf_counter() - started) * 1000.0), 1)


def _failure(
    code: str,
    message: str,
    *,
    latency_ms: float,
    token: str,
) -> RemoteConnectivityResult:
    """把传输层/协议层错误翻译成可操作的提示，并确保令牌不进入界面。"""
    raw = _redact(message, token)
    lower = raw.lower()
    if code in ("unauthorized", "http_401"):
        text = "认证失败：远端 Agent 拒绝了令牌，请检查连接设置中的令牌是否与远端一致"
    elif code in ("forbidden", "http_403"):
        text = "认证失败：当前令牌无权访问远端 Agent"
    elif code == "client_config_error":
        text = f"配置错误：{raw}"
    elif code == "protocol_error":
        text = f"远端响应异常：{raw}"
    elif code == "tls_fingerprint_mismatch":
        text = f"证书指纹不匹配：{raw}。请重新读取并人工核对远端证书指纹"
    elif code == "network_error":
        if "certificate" in lower or "ssl" in lower or "证书" in raw:
            text = (
                f"TLS/证书校验失败：{raw}。"
                "如果远端使用自签证书，请先在连接设置页读取并核对证书指纹"
            )
        elif "timed out" in lower or "timeout" in lower or "超时" in raw:
            text = f"连接超时：{raw}"
        else:
            text = f"连接失败：{raw}"
    else:
        text = f"连接失败（{code}）：{raw}"
    return RemoteConnectivityResult(
        ok=False,
        message=text,
        latency_ms=latency_ms,
        error_code=code,
    )


def test_remote_connection(
    gui_settings: Mapping[str, Any],
    *,
    client_factory: Callable[..., Any] | None = None,
) -> RemoteConnectivityResult:
    """向远端 Agent 发送 ping，验证地址、TLS、令牌和 Agent 状态。

    只读取状态，不创建任务、不修改任何设置；网络、认证和协议错误都转成
    ok=False 的结果，调用方无需再捕获异常。
    """
    settings = gui_settings if isinstance(gui_settings, Mapping) else {}
    raw_token = settings.get("remote_agent_token")
    token = raw_token.strip() if isinstance(raw_token, str) else ""
    started = time.perf_counter()
    try:
        factory = create_remote_client if client_factory is None else client_factory
        client = factory(settings)
        info = client.ping()
    except RemoteAgentError as exc:
        return _failure(
            exc.code,
            exc.message,
            latency_ms=_elapsed_ms(started),
            token=token,
        )
    except Exception as exc:  # 测试按钮不能因意外异常崩溃
        code = "unexpected_error"
        message = str(exc) or exc.__class__.__name__
        return _failure(
            code,
            message,
            latency_ms=_elapsed_ms(started),
            token=token,
        )

    if not isinstance(info, Mapping):
        return _failure(
            "protocol_error",
            "ping 响应不是对象",
            latency_ms=_elapsed_ms(started),
            token=token,
        )
    raw_name = info.get("device_name")
    device_name = raw_name.strip() if isinstance(raw_name, str) else ""
    if not device_name:
        device_name = "远端 Agent"
    raw_busy = info.get("busy")
    busy: bool | None = raw_busy if isinstance(raw_busy, bool) else None
    raw_state = info.get("state")
    state = raw_state.strip() if isinstance(raw_state, str) else ""
    latency = _elapsed_ms(started)
    if busy is True:
        activity = "当前有任务运行"
    elif busy is False:
        activity = "当前空闲"
    else:
        activity = ""
    message = f"连接成功：{device_name}"
    if activity:
        message += f"（{activity}）"
    message += f"，耗时 {latency:.0f} ms"
    return RemoteConnectivityResult(
        ok=True,
        message=message,
        latency_ms=latency,
        device_name=device_name,
        busy=busy,
        state=state,
    )


def connect_remote_agent(
    gui_settings: Mapping[str, Any],
    *,
    client_factory: Callable[..., Any] | None = None,
) -> RemoteConnectivityResult:
    """建立连接并读取远端任务状态：依次 ping 与 get_status，不发送任务数据。

    只有连接成功后调用方才应允许「启动远端任务」，从而先用远端 running/busy
    状态同步界面，避免用户在远端任务执行中重复下发任务。
    """
    settings = gui_settings if isinstance(gui_settings, Mapping) else {}
    raw_token = settings.get("remote_agent_token")
    token = raw_token.strip() if isinstance(raw_token, str) else ""
    started_at = time.perf_counter()
    try:
        factory = create_remote_client if client_factory is None else client_factory
        client = factory(settings)
        info = client.ping()
        status = client.get_status()
    except RemoteAgentError as exc:
        return _failure(
            exc.code,
            exc.message,
            latency_ms=_elapsed_ms(started_at),
            token=token,
        )
    except Exception as exc:
        return _failure(
            "unexpected_error",
            str(exc) or exc.__class__.__name__,
            latency_ms=_elapsed_ms(started_at),
            token=token,
        )
    if not isinstance(info, Mapping):
        return _failure(
            "protocol_error",
            "ping 响应不是对象",
            latency_ms=_elapsed_ms(started_at),
            token=token,
        )
    if not isinstance(status, Mapping):
        return _failure(
            "protocol_error",
            "get_status 响应不是对象",
            latency_ms=_elapsed_ms(started_at),
            token=token,
        )
    raw_name = info.get("device_name")
    device_name = raw_name.strip() if isinstance(raw_name, str) else ""
    if not device_name:
        device_name = "远端 Agent"

    raw_busy = status.get("busy")
    raw_state = status.get("state")
    state = raw_state.strip() if isinstance(raw_state, str) else ""
    if isinstance(raw_busy, bool):
        busy: bool | None = raw_busy
    elif state in ("running", "stopping"):
        busy = True
    elif state in ("idle", "succeeded", "failed", "stopped"):
        busy = False
    else:
        raw_ping_busy = info.get("busy")
        busy = raw_ping_busy if isinstance(raw_ping_busy, bool) else True

    raw_started = status.get("started")
    started = raw_started if isinstance(raw_started, bool) else False
    raw_job = status.get("job")
    job = dict(raw_job) if isinstance(raw_job, Mapping) else None

    latency = _elapsed_ms(started_at)
    if busy is True:
        activity = "当前有任务运行"
    elif busy is False:
        activity = "当前空闲"
    else:
        activity = ""
    message = f"连接成功：{device_name}"
    if activity:
        message += f"（{activity}）"
    message += f"，耗时 {latency:.0f} ms"
    return RemoteConnectivityResult(
        ok=True,
        message=message,
        latency_ms=latency,
        device_name=device_name,
        busy=busy,
        state=state,
        started=started,
        job=job,
    )


class RemoteConnectionWorker(QThread):
    """后台建立连接并同步远端状态，避免阻塞界面。"""

    result_ready = Signal(object)

    def __init__(
        self,
        gui_settings: Mapping[str, Any],
        *,
        client_factory: Callable[..., Any] | None = None,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._settings = dict(gui_settings) if isinstance(gui_settings, Mapping) else {}
        self._client_factory = client_factory

    def run(self) -> None:
        started_at = time.perf_counter()
        try:
            result = connect_remote_agent(
                self._settings,
                client_factory=self._client_factory,
            )
        except Exception as exc:  # 兜底，保证按钮状态一定恢复
            raw_token = self._settings.get("remote_agent_token")
            token = raw_token.strip() if isinstance(raw_token, str) else ""
            result = RemoteConnectivityResult(
                ok=False,
                message=f"连接失败：{_redact(str(exc) or exc.__class__.__name__, token)}",
                latency_ms=_elapsed_ms(started_at),
                error_code="unexpected_error",
            )
        self.result_ready.emit(result)


class RemoteConnectivityWorker(QThread):
    """在后台线程执行阻塞的 HTTPS ping，避免界面卡顿。"""

    result_ready = Signal(object)

    def __init__(
        self,
        gui_settings: Mapping[str, Any],
        *,
        client_factory: Callable[..., Any] | None = None,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._settings = dict(gui_settings) if isinstance(gui_settings, Mapping) else {}
        self._client_factory = client_factory

    def run(self) -> None:
        started = time.perf_counter()
        try:
            result = test_remote_connection(
                self._settings,
                client_factory=self._client_factory,
            )
        except Exception as exc:  # 兜底，保证按钮状态一定恢复
            raw_token = self._settings.get("remote_agent_token")
            token = raw_token.strip() if isinstance(raw_token, str) else ""
            result = RemoteConnectivityResult(
                ok=False,
                message=f"测试失败：{_redact(str(exc) or exc.__class__.__name__, token)}",
                latency_ms=_elapsed_ms(started),
                error_code="unexpected_error",
            )
        self.result_ready.emit(result)


class RemoteFingerprintWorker(QThread):
    """后台读取远端 TLS 证书指纹（不发送令牌）；首次信任需由用户人工核对。"""

    result_ready = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 10.0,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self.base_url = str(base_url)
        self.timeout = float(timeout)

    def run(self) -> None:
        try:
            fingerprint = probe_agent_fingerprint(self.base_url, timeout=self.timeout)
        except Exception as exc:  # 网络/TLS/URL 错误统一转为界面提示
            self.failed.emit(str(exc) or exc.__class__.__name__)
            return
        self.result_ready.emit(fingerprint)
