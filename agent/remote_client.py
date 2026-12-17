from __future__ import annotations

import functools
import hmac
import http.client
import json
import math
import re
import secrets
import socket
import ssl
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from agent.remote_protocol import PROTOCOL_VERSION, RemoteProtocolError
from agent.remote_tls import certificate_fingerprint, normalize_fingerprint

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_ORIGINAL_URLOPEN = urllib.request.urlopen
urlopen: Callable[..., Any] = _ORIGINAL_URLOPEN
_MAX_ERROR_MESSAGE = 300


class RemoteAgentError(RuntimeError):
    code: str
    message: str
    status: int | None

    def __init__(
        self,
        code: str,
        message: str = "",
        status: int | None = None,
        *,
        request_id: str | None = None,
    ) -> None:
        self.code = str(code)
        self.message = str(message) or self.code
        self.status = status
        self.request_id = request_id
        text = f"{self.code}: {self.message}"
        if request_id:
            text += f" [request_id={request_id}]"
        super().__init__(text)


def _truncate(value: str, limit: int = _MAX_ERROR_MESSAGE) -> str:
    text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _error_from_body(obj: Any, default_code: str, default_message: str) -> tuple[str, str]:
    code = default_code
    message = default_message
    if isinstance(obj, Mapping):
        error = obj.get("error")
        if isinstance(error, Mapping):
            raw_code = error.get("code")
            raw_message = error.get("message")
            if isinstance(raw_code, str) and raw_code:
                code = raw_code
            if isinstance(raw_message, str) and raw_message:
                message = raw_message
    return code, _truncate(message)


@dataclass(frozen=True)
class _ParsedAgentUrl:
    base_url: str
    scheme: str
    host: str
    port: int


def _parse_agent_url(base_url: str) -> _ParsedAgentUrl:
    if not isinstance(base_url, str) or not base_url.strip():
        raise ValueError("缺少远端 Agent URL")
    raw = base_url.strip()
    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("远端 Agent URL 只支持 http/https")
    if parts.username is not None or parts.password is not None:
        raise ValueError("远端 Agent URL 不能包含用户名或密码")
    if parts.query or parts.fragment:
        raise ValueError("远端 Agent URL 不能包含查询参数或片段")
    try:
        explicit_port = parts.port
    except ValueError:
        raise ValueError("远端 Agent URL 端口无效") from None
    host = (parts.hostname or "").lower()
    if not host:
        raise ValueError("远端 Agent URL 缺少主机名")
    if scheme == "http" and host not in _LOOPBACK_HOSTS:
        raise ValueError("非回环地址必须使用 https://")
    default_port = 443 if scheme == "https" else 80
    return _ParsedAgentUrl(
        base_url=raw,
        scheme=scheme,
        host=host,
        port=explicit_port if explicit_port is not None else default_port,
    )


class _FingerprintMismatch(OSError):
    pass


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """只信任指定 SHA-256 指纹的服务器证书，不依赖系统 CA/主机名校验。"""

    def __init__(self, host: str, *, fingerprint: str, **kwargs: Any) -> None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        super().__init__(host, context=context, **kwargs)
        self._pinned_fingerprint = fingerprint

    def connect(self) -> None:
        super().connect()
        try:
            der = self.sock.getpeercert(binary_form=True) if self.sock is not None else None
            if not der:
                raise _FingerprintMismatch("远端未提供 TLS 证书")
            actual = certificate_fingerprint(der)
            if not hmac.compare_digest(actual, self._pinned_fingerprint):
                raise _FingerprintMismatch(
                    f"远端证书指纹不匹配：期望 {self._pinned_fingerprint}，实际 {actual}"
                )
        except Exception:
            self.close()
            raise


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, fingerprint: str) -> None:
        super().__init__()
        self._fingerprint = fingerprint

    def https_open(self, req: Any) -> Any:
        return self.do_open(
            functools.partial(_PinnedHTTPSConnection, fingerprint=self._fingerprint),
            req,
        )


def probe_agent_fingerprint(base_url: str, *, timeout: float = 10.0) -> str:
    """TLS 握手读取远端证书 SHA-256 指纹；不发送令牌或任何 HTTP 数据。"""
    parsed = _parse_agent_url(base_url)
    if parsed.scheme != "https":
        raise ValueError("读取远端证书指纹需要 https:// 地址；回环 http 连接无需指纹")
    try:
        seconds = float(timeout)
    except (TypeError, ValueError):
        raise ValueError("timeout 必须是正数") from None
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("timeout 必须是正数")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((parsed.host, parsed.port), timeout=seconds) as raw:
            with context.wrap_socket(raw, server_hostname=parsed.host) as tls:
                der = tls.getpeercert(binary_form=True)
    except (OSError, ssl.SSLError) as exc:
        raise RemoteAgentError(
            "tls_probe_failed",
            _truncate(f"无法读取远端证书指纹：{exc}"),
            None,
        ) from None
    if not der:
        raise RemoteAgentError("tls_probe_failed", "远端未提供 TLS 证书", None)
    return certificate_fingerprint(der)


class RemoteAgentClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        ca_file: str | None = None,
        fingerprint: str | None = None,
        timeout: float = 10.0,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        if not isinstance(token, str) or not token:
            raise ValueError("token 必须是非空字符串")
        parsed = _parse_agent_url(base_url)
        if ca_file and ssl_context is not None:
            raise ValueError("ca_file 与 ssl_context 不能同时传入")
        pin: str | None = None
        if fingerprint is not None:
            if not isinstance(fingerprint, str):
                raise ValueError("证书指纹必须是字符串")
            if fingerprint.strip():
                pin = normalize_fingerprint(fingerprint)
        if pin is not None:
            if ca_file:
                raise ValueError("证书指纹与 ca_file 不能同时配置，请只选择一种信任方式")
            if ssl_context is not None:
                raise ValueError("证书指纹与 ssl_context 不能同时配置")
            if parsed.scheme != "https":
                raise ValueError("http:// 连接不能使用证书指纹")

        if ssl_context is not None:
            if not isinstance(ssl_context, ssl.SSLContext):
                raise ValueError("ssl_context 必须是 SSLContext")
            if (
                ssl_context.verify_mode == ssl.CERT_NONE
                or not ssl_context.check_hostname
            ):
                raise ValueError("ssl_context 必须校验证书和主机名，禁止 CERT_NONE")
            resolved_context: ssl.SSLContext | None = ssl_context
        elif ca_file:
            resolved_context = ssl.create_default_context(cafile=ca_file)
        else:
            resolved_context = None

        self.base_url = parsed.base_url
        self._token = token
        self._ca_file = ca_file
        self._fingerprint = pin
        self._timeout = float(timeout)
        self._ssl_context = resolved_context
        self._scheme = parsed.scheme
        self._endpoint = self.base_url.rstrip("/") + "/v1/commands"

    def __repr__(self) -> str:
        return f"RemoteAgentClient(base_url={self.base_url!r})"

    def _open(self, request: urllib.request.Request) -> Any:
        if self._fingerprint is not None and self._scheme == "https":
            opener = urllib.request.build_opener(_PinnedHTTPSHandler(self._fingerprint))
            return opener.open(request, timeout=self._timeout)
        opener = urlopen
        if opener is _ORIGINAL_URLOPEN:
            opener = urllib.request.urlopen
        if self._ssl_context is not None and self._scheme == "https":
            return opener(
                request,
                timeout=self._timeout,
                context=self._ssl_context,
            )
        return opener(request, timeout=self._timeout)

    def _post(
        self,
        command: str,
        payload: Mapping[str, Any],
        *,
        request_id: str | None = None,
        authenticated: bool = True,
    ) -> dict[str, Any]:
        rid = request_id if request_id is not None else str(uuid.uuid4())
        envelope = {
            "version": PROTOCOL_VERSION,
            "request_id": rid,
            "command": command,
            "payload": dict(payload),
        }
        data = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        }
        if authenticated:
            headers["Authorization"] = f"Bearer {self._token}"
        request = urllib.request.Request(
            self._endpoint,
            data=data,
            headers=headers,
            method="POST",
        )
        try:
            response = self._open(request)
        except urllib.error.HTTPError as exc:
            status = int(getattr(exc, "code", 0) or 0)
            raw = b""
            try:
                raw = exc.read()
            except Exception:
                raw = b""
            finally:
                try:
                    exc.close()
                except Exception:
                    pass
            body: Any = None
            if raw:
                try:
                    body = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                    body = None
            code, message = _error_from_body(
                body, f"http_{status}" if status else "http_error", f"远端 Agent 返回 HTTP {status}"
            )
            raise RemoteAgentError(code, message, status=status or None, request_id=rid) from None
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, _FingerprintMismatch):
                raise RemoteAgentError(
                    "tls_fingerprint_mismatch",
                    _truncate(str(reason)),
                    request_id=rid,
                ) from None
            raise RemoteAgentError(
                "network_error",
                _truncate(f"无法连接远端 Agent: {reason}"),
                request_id=rid,
            ) from None

        try:
            status = getattr(response, "status", None)
            if not isinstance(status, int):
                getcode = getattr(response, "getcode", None)
                status = getcode() if callable(getcode) else 200
            if not isinstance(status, int):
                status = 200
            try:
                raw = response.read()
            except (TimeoutError, socket.timeout, OSError) as exc:
                raise RemoteAgentError(
                    "network_error",
                    _truncate(f"读取远端 Agent 响应失败: {exc}"),
                    status=status,
                    request_id=rid,
                ) from None
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        try:
            obj = json.loads(bytes(raw).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError):
            if not 200 <= status < 300:
                raise RemoteAgentError(
                    f"http_{status}",
                    f"远端 Agent 返回 HTTP {status}",
                    status=status,
                    request_id=rid,
                ) from None
            raise RemoteAgentError(
                "protocol_error",
                "远端 Agent 响应不是合法的 JSON",
                status=status,
                request_id=rid,
            ) from None

        ok = obj.get("ok") if isinstance(obj, dict) else None
        if not isinstance(obj, dict) or not isinstance(ok, bool):
            if not 200 <= status < 300:
                code, message = _error_from_body(obj, f"http_{status}", f"远端 Agent 返回 HTTP {status}")
                raise RemoteAgentError(code, message, status=status, request_id=rid)
            raise RemoteAgentError(
                "protocol_error",
                "远端 Agent 响应缺少合法的 ok 字段",
                status=status,
                request_id=rid,
            )
        if not 200 <= status < 300 or not ok:
            code, message = _error_from_body(
                obj,
                "remote_failed" if 200 <= status < 300 else f"http_{status}",
                "远端 Agent 返回失败" if 200 <= status < 300 else f"远端 Agent 返回 HTTP {status}",
            )
            raise RemoteAgentError(code, message, status=status, request_id=rid) from None
        result = obj.get("result")
        if not isinstance(result, dict):
            raise RemoteAgentError(
                "protocol_error",
                "远端 Agent 响应缺少 result 对象",
                status=status,
                request_id=rid,
            )
        return result

    def pair_request(self, *, device_name: str, pair_code: str) -> dict[str, Any]:
        return self._post(
            "pair_request",
            {"device_name": str(device_name), "pair_code": str(pair_code)},
            authenticated=False,
        )

    def ping(self) -> dict[str, Any]:
        return self._post("ping", {})

    def start_job(
        self, payload: Mapping[str, Any], *, request_id: str | None = None
    ) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise ValueError("start_job payload 必须是对象")
        return self._post("start_job", payload, request_id=request_id)

    def get_status(self) -> dict[str, Any]:
        return self._post("get_status", {})

    def get_logs(
        self, tail: int = 200, *, since_seq: int | None = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"tail": int(tail)}
        if since_seq is not None:
            payload["since_seq"] = int(since_seq)
        return self._post("get_logs", payload)

    def stop_job(self) -> dict[str, Any]:
        return self._post("stop_job", {})


def normalize_pair_code(value: str) -> str:
    text = "".join(ch for ch in str(value or "").upper() if ch.isalnum())
    if len(text) != 8:
        raise ValueError("配对码格式应为 XXXX-XXXX")
    return f"{text[:4]}-{text[4:]}"


def generate_pair_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return f"{''.join(secrets.choice(alphabet) for _ in range(4))}-{''.join(secrets.choice(alphabet) for _ in range(4))}"


def request_agent_pairing(
    base_url: str,
    *,
    device_name: str,
    pair_code: str,
    ca_file: str | None = None,
    fingerprint: str | None = None,
    timeout: float = 10.0,
    ssl_context: ssl.SSLContext | None = None,
) -> dict[str, Any]:
    """发起自动配对；此时还没有令牌，配对请求本身不需要 Authorization。"""
    name = " ".join(str(device_name or "").split())[:64] or "未命名设备"
    code = normalize_pair_code(pair_code)
    # 仅用于满足客户端构造校验；该请求不携带真实凭据，服务端对配对请求不校验 Authorization。
    placeholder = "pairing-only-not-a-credential"
    probe = RemoteAgentClient(
        base_url,
        placeholder,
        ca_file=ca_file,
        fingerprint=fingerprint,
        timeout=timeout,
        ssl_context=ssl_context,
    )
    result = probe.pair_request(device_name=name, pair_code=code)
    token = result.get("token")
    if not isinstance(token, str) or len(token) < 24:
        raise RemoteAgentError("protocol_error", "配对响应缺少有效令牌", 200)
    if not isinstance(result.get("device_name"), str):
        raise RemoteAgentError("protocol_error", "配对响应缺少设备名称", 200)
    return result


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _bad_page(message: str) -> None:
    raise RemoteProtocolError("protocol_error", message)


class RemoteLogCursor:
    job_id: str | None
    next_seq: int | None
    truncated: bool
    logs_available: bool

    _REQUIRED_KEYS = frozenset(
        {"job_id", "lines", "next_seq", "truncated", "logs_available"}
    )
    _LINE_KEYS = frozenset({"seq", "text"})

    def __init__(self, job_id: str | None = None) -> None:
        if job_id is not None and (not isinstance(job_id, str) or not job_id):
            raise ValueError("job_id 必须是非空字符串或 None")
        self.job_id = job_id
        self.next_seq = None
        self.truncated = False
        self.logs_available = True
        self._max_seq: int | None = None

    def consume(self, page: Mapping[str, Any]) -> list[str]:
        if not isinstance(page, Mapping):
            _bad_page("日志分页必须是对象")
        if set(page.keys()) != self._REQUIRED_KEYS:
            _bad_page("日志分页字段不完整或包含未知字段")
        job_id = page.get("job_id")
        if job_id is not None and (not isinstance(job_id, str) or not job_id):
            _bad_page("日志分页 job_id 必须是字符串或 None")
        next_seq = page.get("next_seq")
        if not _is_int(next_seq) or next_seq < 0:
            _bad_page("日志分页 next_seq 必须是非负整数")
        truncated = page.get("truncated")
        if not isinstance(truncated, bool):
            _bad_page("日志分页 truncated 必须是布尔值")
        logs_available = page.get("logs_available")
        if not isinstance(logs_available, bool):
            _bad_page("日志分页 logs_available 必须是布尔值")
        lines = page.get("lines")
        if not isinstance(lines, list):
            _bad_page("日志分页 lines 必须是列表")
        parsed: list[tuple[int, str]] = []
        for item in lines:
            if not isinstance(item, Mapping) or set(item.keys()) != self._LINE_KEYS:
                _bad_page("日志行必须是仅含 seq/text 的对象")
            seq = item.get("seq")
            text = item.get("text")
            if not _is_int(seq) or seq < 1:
                _bad_page("日志行 seq 必须是正整数")
            if not isinstance(text, str):
                _bad_page("日志行 text 必须是字符串")
            parsed.append((seq, text))

        if self.job_id != job_id:
            self.job_id = job_id
            self.next_seq = None
            self.truncated = False
            self.logs_available = True
            self._max_seq = None

        self.truncated = truncated
        if not logs_available:
            self.logs_available = False
            return []
        self.logs_available = True

        fresh: list[str] = []
        for seq, text in parsed:
            if self._max_seq is None or seq > self._max_seq:
                self._max_seq = seq
                fresh.append(text)

        if fresh:
            self.next_seq = next_seq
        elif self.next_seq is None:
            self.next_seq = next_seq
        return fresh
