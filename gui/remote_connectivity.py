from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from PySide6.QtCore import QThread, Signal

from agent.remote_client import (
    RemoteAgentError,
    probe_agent_fingerprint,
    request_agent_pairing,
)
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
        text = "认证失败：远端未接受本机凭据，请重新点击「首次配对」完成配对"
    elif code in ("forbidden", "http_403"):
        text = "认证失败：当前令牌无权访问远端 Agent"
    elif code == "pairing_rejected":
        text = "配对被拒绝：请在远端 Agent 控制台核对配对码并输入 y 允许"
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
    env: Mapping[str, str] | None = None,
    client_factory: Callable[..., Any] | None = None,
) -> RemoteConnectivityResult:
    """向远端 Agent 发送 ping，验证地址、TLS、令牌和 Agent 状态。

    只读取状态，不创建任务、不修改任何设置；网络、认证和协议错误都转成
    ok=False 的结果，调用方无需再捕获异常。
    """
    settings = gui_settings if isinstance(gui_settings, Mapping) else {}
    env_map: Mapping[str, str] = os.environ if env is None else env
    raw_token = env_map.get("DFMAA_AGENT_TOKEN")
    token = raw_token.strip() if isinstance(raw_token, str) else ""
    started = time.perf_counter()
    try:
        factory = create_remote_client if client_factory is None else client_factory
        client = factory(settings, env=env_map)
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


class RemoteConnectivityWorker(QThread):
    """在后台线程执行阻塞的 HTTPS ping，避免界面卡顿。"""

    result_ready = Signal(object)

    def __init__(
        self,
        gui_settings: Mapping[str, Any],
        *,
        env: Mapping[str, str] | None = None,
        client_factory: Callable[..., Any] | None = None,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._settings = dict(gui_settings) if isinstance(gui_settings, Mapping) else {}
        self._env = dict(env) if env is not None else None
        self._client_factory = client_factory

    def run(self) -> None:
        started = time.perf_counter()
        try:
            result = test_remote_connection(
                self._settings,
                env=self._env,
                client_factory=self._client_factory,
            )
        except Exception as exc:  # 兜底，保证按钮状态一定恢复
            env_map = os.environ if self._env is None else self._env
            raw_token = env_map.get("DFMAA_AGENT_TOKEN")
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


class RemotePairWorker(QThread):
    """首次自动配对：等待远端 Agent 控制台确认后返回新客户端令牌。"""

    result_ready = Signal(object)
    failed = Signal(str, str)

    def __init__(
        self,
        base_url: str,
        *,
        ca_file: str | None = None,
        fingerprint: str | None = None,
        device_name: str = "",
        pair_code: str = "",
        timeout: float = 30.0,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._base_url = str(base_url)
        self._ca_file = ca_file
        self._fingerprint = fingerprint
        self._device_name = device_name
        self._pair_code = pair_code
        self._timeout = float(timeout)

    def run(self) -> None:
        try:
            result = request_agent_pairing(
                self._base_url,
                device_name=self._device_name,
                pair_code=self._pair_code,
                ca_file=self._ca_file,
                fingerprint=self._fingerprint,
                timeout=self._timeout,
            )
        except RemoteAgentError as exc:
            self.failed.emit(exc.message, exc.code)
            return
        except Exception as exc:
            self.failed.emit(str(exc) or exc.__class__.__name__, "pairing_failed")
            return
        self.result_ready.emit(result)
