from __future__ import annotations

import copy
import hmac
import ipaddress
import json
import os
import re
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

import yaml

from agent.remote_auth import AgentAuth, load_or_create_agent_token
from agent.remote_tls import certificate_fingerprint_file, ensure_agent_identity
from agent.remote_protocol import (
    MAX_BODY_BYTES,
    PROTOCOL_VERSION,
    REMOTE_STARTED_MARKER,
    RemoteProtocolError,
    build_runner_argv,
    merge_effective_user_config,
    parse_request,
    validate_start_payload,
)

_IDLE = "idle"
_RUNNING = "running"
_STOPPING = "stopping"
_TERMINAL_STATES = frozenset({"succeeded", "failed", "stopped"})
_ALL_STATES = frozenset({_IDLE, _RUNNING, _STOPPING}) | _TERMINAL_STATES
_JOB_FIELDS = (
    "job_id",
    "request_id",
    "task",
    "env",
    "started",
    "runner_pid",
    "runner_create_time",
    "state",
    "started_at",
    "finished_at",
    "exit_code",
    "error",
)
_PUBLIC_JOB_FIELDS = (
    "job_id",
    "task",
    "env",
    "started",
    "started_at",
    "finished_at",
    "exit_code",
    "error",
)
_ERROR_STATUS = {
    "invalid_request": 400,
    "unsupported_version": 400,
    "unknown_command": 400,
    "job_conflict": 409,
    "request_too_large": 413,
    "not_found": 404,
    "agent_config_error": 500,
    "unauthorized": 401,
    "pairing_rejected": 403,
}
STOP_SIGNAL = getattr(signal, "CTRL_BREAK_EVENT", signal.SIGINT)


@dataclass
class RemoteAgentConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    tls_cert: str = ""
    tls_key: str = ""


def _is_loopback_host(host: str) -> bool:
    lowered = host.strip().lower()
    if lowered == "localhost":
        return True
    try:
        return ipaddress.ip_address(lowered).is_loopback
    except ValueError:
        return False


def validate_agent_bind(host: str, cert_path: str, key_path: str) -> None:
    if not isinstance(host, str) or not host.strip():
        raise ValueError("远端 Agent 监听主机不能为空")
    has_cert = bool(cert_path)
    has_key = bool(key_path)
    if has_cert != has_key:
        raise ValueError("TLS 证书和私钥必须同时配置")
    if not _is_loopback_host(host) and not (has_cert and has_key):
        raise ValueError("非回环监听必须同时配置 TLS 证书和私钥")
    if not isinstance(cert_path, str) or not isinstance(key_path, str):
        raise ValueError("TLS 证书和私钥路径必须是字符串")


def _process_exists(identity_probe: Callable[[int], Any], pid: Any) -> tuple[int, str] | None:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    try:
        identity = identity_probe(pid)
    except Exception:
        return None
    if not isinstance(identity, tuple) or len(identity) != 2:
        return None
    try:
        return int(identity[0]), str(identity[1])
    except (TypeError, ValueError):
        return None


def _default_process_identity(pid: int) -> tuple[int, str] | None:
    from agent.win32_process import get_process_identity

    return get_process_identity(pid)


def _default_terminate_process(pid: int, create_time: int) -> bool:
    from agent.win32_process import terminate_process_if_identity

    return terminate_process_if_identity(pid, create_time)


class JobManager:
    def __init__(
        self,
        project_root: str | os.PathLike[str],
        *,
        state_dir: str | os.PathLike[str],
        user_config_path: str | os.PathLike[str] | None = None,
        popen_factory: Callable[..., Any] = subprocess.Popen,
        stop_grace_sec: float = 15.0,
        log_limit: int = 500,
        clock: Callable[[], float] = time.time,
        process_identity: Callable[[int], tuple[int, str] | None] | None = None,
        terminate_process: Callable[[int, int], bool] | None = None,
    ) -> None:
        if log_limit < 1:
            raise ValueError("log_limit 必须大于 0")
        self.project_root = Path(project_root).resolve()
        self.state_dir = Path(state_dir).resolve()
        self.jobs_dir = self.state_dir / "jobs"
        self.state_file = self.state_dir / "state.json"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.user_config_path = (
            Path(user_config_path).resolve()
            if user_config_path is not None
            else self.project_root / "user_config.yaml"
        )
        self._popen_factory = popen_factory
        self.stop_grace_sec = max(0.0, float(stop_grace_sec))
        self.log_limit = int(log_limit)
        self._clock = clock
        self._process_identity = process_identity or _default_process_identity
        self._terminate_process = terminate_process or _default_terminate_process

        self._lock = threading.RLock()
        self._state = _IDLE
        self._job: dict[str, Any] | None = None
        self._proc: Any = None
        self._stop_requested = False
        self._logs: deque[tuple[int, str]] = deque(maxlen=self.log_limit)
        self._next_log_seq = 1
        self._logs_job_id: str | None = None
        self._logs_available = True
        self._idempotency: OrderedDict[str, dict[str, Any]] = OrderedDict()

    # ------------------------------------------------------------------ state
    def _persist_locked(self) -> None:
        if self._job is not None:
            payload: dict[str, Any] = {
                key: self._job.get(key) for key in _JOB_FIELDS
            }
        else:
            payload = {"state": self._state}
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            data = json.dumps(payload, ensure_ascii=False, indent=2)
            tmp = self.state_file.with_name(
                f".state.{os.getpid()}.{threading.get_ident()}.tmp"
            )
            tmp.write_text(data, encoding="utf-8")
            os.replace(tmp, self.state_file)
        except OSError:
            pass

    def _cache_result_locked(self, request_id: str, result: Mapping[str, Any]) -> None:
        self._idempotency[request_id] = copy.deepcopy(dict(result))
        self._idempotency.move_to_end(request_id)
        while len(self._idempotency) > 100:
            self._idempotency.popitem(last=False)

    def _public_job_locked(self) -> dict[str, Any] | None:
        if self._job is None:
            return None
        return {key: self._job.get(key) for key in _PUBLIC_JOB_FIELDS}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self._state,
                "busy": self._state in (_RUNNING, _STOPPING),
                "started": bool(self._job and self._job.get("started")),
                "job": self._public_job_locked(),
            }

    # --------------------------------------------------------------- start job
    def _read_base_config(self) -> Mapping[str, Any]:
        try:
            raw = self.user_config_path.read_text(encoding="utf-8")
            data = yaml.safe_load(raw)
        except FileNotFoundError:
            raise RemoteProtocolError(
                "agent_config_error", "远端基础配置文件不存在"
            ) from None
        except (OSError, yaml.YAMLError, UnicodeDecodeError):
            raise RemoteProtocolError(
                "agent_config_error", "无法读取远端基础配置"
            ) from None
        if not isinstance(data, Mapping) or not data:
            raise RemoteProtocolError(
                "agent_config_error", "远端基础配置必须是非空对象"
            )
        return data

    def _write_snapshot(
        self, job_id: str, merged: Mapping[str, Any]
    ) -> Path:
        job_dir = self.jobs_dir / job_id
        snapshot_path = job_dir / "user_config.yaml"
        try:
            job_dir.mkdir(parents=True, exist_ok=True)
            text = yaml.safe_dump(
                dict(merged), allow_unicode=True, sort_keys=False
            )
            tmp = job_dir / f".user_config.{os.getpid()}.tmp"
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, snapshot_path)
        except Exception:
            raise RemoteProtocolError(
                "agent_config_error", "无法写入任务配置快照"
            ) from None
        return snapshot_path.resolve()

    def _new_job(
        self, job_id: str, request_id: str, normalized: Mapping[str, Any], now: float
    ) -> dict[str, Any]:
        return {
            "job_id": job_id,
            "request_id": request_id,
            "task": normalized["task"],
            "env": normalized["env"],
            "started": False,
            "runner_pid": None,
            "runner_create_time": None,
            "state": _RUNNING,
            "started_at": now,
            "finished_at": None,
            "exit_code": None,
            "error": None,
        }

    def start(self, request_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        normalized = validate_start_payload(payload)
        with self._lock:
            cached = self._idempotency.get(request_id)
            if cached is not None:
                self._idempotency.move_to_end(request_id)
                return copy.deepcopy(cached)
            if self._state in (_RUNNING, _STOPPING):
                raise RemoteProtocolError("job_conflict", "已有任务在运行")

            base = self._read_base_config()
            merged = merge_effective_user_config(base, normalized["task_config"])
            job_id = f"job-{uuid.uuid4().hex}"
            snapshot_path = self._write_snapshot(job_id, merged)
            argv = build_runner_argv(
                sys.executable,
                str(self.project_root / "maa_runner.py"),
                normalized,
            )
            env = dict(os.environ)
            env["PYTHONUTF8"] = "1"
            env["PYTHONUNBUFFERED"] = "1"
            env["DFMAA_USER_CONFIG"] = str(snapshot_path)
            popen_kwargs: dict[str, Any] = {
                "cwd": str(self.project_root),
                "env": env,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "bufsize": 1,
            }
            if os.name == "nt":
                popen_kwargs["creationflags"] = getattr(
                    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
                )

            now = self._clock()
            job = self._new_job(job_id, request_id, normalized, now)
            self._logs.clear()
            self._next_log_seq = 1
            self._logs_job_id = job_id
            self._logs_available = True
            self._stop_requested = False
            self._proc = None

            try:
                proc = self._popen_factory(argv, **popen_kwargs)
            except Exception:
                job["state"] = "failed"
                job["finished_at"] = self._clock()
                job["error"] = "启动 runner 进程失败"
                self._job = job
                self._state = "failed"
                result = {"job_id": job_id, "state": "failed"}
                self._cache_result_locked(request_id, result)
                self._persist_locked()
                return copy.deepcopy(result)

            pid = getattr(proc, "pid", None)
            identity = _process_exists(self._process_identity, pid)
            job["runner_pid"] = pid if isinstance(pid, int) and not isinstance(pid, bool) else None
            job["runner_create_time"] = identity[0] if identity else None
            self._proc = proc
            self._job = job
            self._state = _RUNNING
            result = {"job_id": job_id, "state": _RUNNING}
            self._cache_result_locked(request_id, result)
            self._persist_locked()

            reader = threading.Thread(
                target=self._read_stream,
                args=(proc, job_id),
                name=f"remote-log-{job_id}",
                daemon=True,
            )
            waiter = threading.Thread(
                target=self._wait_process,
                args=(proc, job_id, reader),
                name=f"remote-wait-{job_id}",
                daemon=True,
            )
            reader.start()
            waiter.start()
            return copy.deepcopy(result)

    # -------------------------------------------------------------- log/waiter
    def _read_stream(self, proc: Any, job_id: str) -> None:
        stream = getattr(proc, "stdout", None)
        if stream is None:
            return
        try:
            for raw_line in stream:
                text = str(raw_line).rstrip("\r\n")
                with self._lock:
                    if not self._job or self._job.get("job_id") != job_id:
                        continue
                    seq = self._next_log_seq
                    self._next_log_seq += 1
                    self._logs.append((seq, text))
                    if text.startswith(REMOTE_STARTED_MARKER) and not self._job.get("started"):
                        self._job["started"] = True
                        self._persist_locked()
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _wait_process(self, proc: Any, job_id: str, reader: threading.Thread) -> None:
        code: int | None
        try:
            code = proc.wait()
        except Exception:
            code = None
            try:
                code = proc.wait(timeout=0)
            except Exception:
                code = None
        try:
            reader.join(timeout=3.0)
        except Exception:
            pass
        with self._lock:
            if not self._job or self._job.get("job_id") != job_id:
                return
            if self._state in _TERMINAL_STATES:
                return
            self._job["exit_code"] = code if isinstance(code, int) and not isinstance(code, bool) else None
            self._job["finished_at"] = self._clock()
            if self._stop_requested or self._state == _STOPPING:
                new_state = "stopped"
                self._job["error"] = None
            elif code == 0:
                new_state = "succeeded"
                self._job["error"] = None
            else:
                new_state = "failed"
                if self._job["exit_code"] is None:
                    self._job["error"] = "runner 进程异常结束"
                else:
                    self._job["error"] = f"runner 退出码 {self._job['exit_code']}"
            self._state = new_state
            self._job["state"] = new_state
            self._persist_locked()

    def logs(self, tail: int = 200, *, since_seq: int | None = None) -> dict[str, Any]:
        if isinstance(tail, bool) or not isinstance(tail, int):
            raise RemoteProtocolError("invalid_request", "tail 必须是整数")
        if since_seq is not None and (
            isinstance(since_seq, bool)
            or not isinstance(since_seq, int)
            or since_seq < 0
        ):
            raise RemoteProtocolError("invalid_request", "since_seq 必须是非负整数")
        tail = max(1, min(self.log_limit, tail))
        with self._lock:
            job_id = self._job.get("job_id") if self._job else None
            if not self._logs_available:
                return {
                    "job_id": job_id,
                    "lines": [],
                    "next_seq": 1 if since_seq is None else since_seq,
                    "truncated": False,
                    "logs_available": False,
                }
            items = list(self._logs)
            if since_seq is None:
                selected = items[-tail:]
                next_seq = selected[-1][0] + 1 if selected else 1
                truncated = False
            else:
                earliest = items[0][0] if items else self._next_log_seq
                truncated = bool(items) and since_seq + 1 < earliest
                available = [(seq, text) for seq, text in items if seq > since_seq]
                selected = available[:tail]
                next_seq = selected[-1][0] + 1 if selected else since_seq
            return {
                "job_id": job_id,
                "lines": [{"seq": seq, "text": text} for seq, text in selected],
                "next_seq": next_seq,
                "truncated": truncated,
                "logs_available": True,
            }

    # -------------------------------------------------------------------- stop
    def stop(self) -> dict[str, Any]:
        thread_args: tuple[Any, ...] | None = None
        with self._lock:
            if self._state not in (_RUNNING, _STOPPING):
                return {"state": self._state}
            if self._state == _RUNNING:
                self._state = _STOPPING
                if self._job is not None:
                    self._job["state"] = _STOPPING
                self._stop_requested = True
                self._persist_locked()
                job = self._job or {}
                thread_args = (
                    job.get("job_id"),
                    self._proc,
                    job.get("runner_pid"),
                    job.get("runner_create_time"),
                )
                threading.Thread(
                    target=self._stop_worker,
                    args=thread_args,
                    name=f"remote-stop-{job.get('job_id')}",
                    daemon=True,
                ).start()
            return {"state": _STOPPING}

    @staticmethod
    def _poll_exited(proc: Any) -> bool:
        try:
            return proc.poll() is not None
        except Exception:
            return True

    def _stop_worker(
        self,
        job_id: str | None,
        proc: Any,
        pid: Any,
        create_time: Any,
    ) -> None:
        if proc is None:
            self._stop_recovered(job_id, pid, create_time)
            return
        try:
            proc.send_signal(STOP_SIGNAL)
        except Exception:
            pass
        deadline = time.monotonic() + self.stop_grace_sec
        while time.monotonic() < deadline:
            if self._poll_exited(proc):
                return
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        try:
            proc.terminate()
        except Exception:
            return
        # 给等待线程一点时间完成状态迁移；仍未迁移则由这里收尾。
        end = time.monotonic() + 2.0
        while time.monotonic() < end:
            with self._lock:
                if not self._job or self._job.get("job_id") != job_id:
                    return
                if self._state not in (_RUNNING, _STOPPING):
                    return
            if self._poll_exited(proc):
                break
            time.sleep(0.02)
        self._finalize_stopped(job_id, getattr(proc, "returncode", None))

    def _finalize_stopped(self, job_id: str | None, exit_code: Any) -> None:
        with self._lock:
            if not self._job or self._job.get("job_id") != job_id:
                return
            if self._state not in (_RUNNING, _STOPPING):
                return
            if self._job.get("exit_code") is None and isinstance(exit_code, int):
                self._job["exit_code"] = exit_code
            self._state = "stopped"
            self._job["state"] = "stopped"
            self._job["error"] = None
            self._job["finished_at"] = self._clock()
            self._persist_locked()

    def _stop_recovered(self, job_id: str | None, pid: Any, create_time: Any) -> None:
        identity = _process_exists(self._process_identity, pid)
        matches = (
            identity is not None
            and create_time is not None
            and not isinstance(create_time, bool)
            and int(identity[0]) == int(create_time)
        )
        if not matches:
            with self._lock:
                if (
                    self._job
                    and self._job.get("job_id") == job_id
                    and self._state in (_RUNNING, _STOPPING)
                ):
                    self._state = "failed"
                    self._job["state"] = "failed"
                    self._job["error"] = "无法确认恢复任务进程身份，未执行结束"
                    self._job["finished_at"] = self._clock()
                    self._persist_locked()
            return
        try:
            ok = bool(self._terminate_process(int(pid), int(create_time)))
        except Exception:
            ok = False
        with self._lock:
            if (
                not self._job
                or self._job.get("job_id") != job_id
                or self._state not in (_RUNNING, _STOPPING)
            ):
                return
            self._job["finished_at"] = self._clock()
            if ok:
                self._state = "stopped"
                self._job["state"] = "stopped"
                self._job["error"] = None
            else:
                self._state = "failed"
                self._job["state"] = "failed"
                self._job["error"] = "无法结束恢复任务的 runner 进程"
            self._persist_locked()

    # ----------------------------------------------------------------- recover
    def recover(self) -> None:
        data: Any = None
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = None
        except (OSError, ValueError):
            data = None
        with self._lock:
            self._logs.clear()
            self._next_log_seq = 1
            self._logs_job_id = None
            self._logs_available = True
            self._proc = None
            self._stop_requested = False
            self._job = None
            self._state = _IDLE
            if not isinstance(data, dict):
                self._persist_locked()
                return
            nested = data.get("job")
            raw_job = nested if isinstance(nested, dict) else data
            if not raw_job.get("job_id"):
                self._persist_locked()
                return
            job = {key: raw_job.get(key) for key in _JOB_FIELDS}
            job["started"] = bool(raw_job.get("started"))
            job["job_id"] = str(job["job_id"])
            job["request_id"] = str(job.get("request_id") or "")
            state = raw_job.get("state")
            if state not in _ALL_STATES:
                state = "failed"
            self._logs_job_id = job["job_id"]
            request_id = job.get("request_id") or ""

            if state in (_RUNNING, _STOPPING):
                pid = job.get("runner_pid")
                create_time = job.get("runner_create_time")
                identity = _process_exists(self._process_identity, pid)
                matches = (
                    identity is not None
                    and create_time is not None
                    and not isinstance(create_time, bool)
                    and int(identity[0]) == int(create_time)
                )
                if matches:
                    job["state"] = _RUNNING
                    job["started"] = True
                    self._job = job
                    self._state = _RUNNING
                    self._logs_available = False
                    if request_id:
                        self._cache_result_locked(
                            request_id,
                            {"job_id": job["job_id"], "state": _RUNNING},
                        )
                    self._persist_locked()
                    threading.Thread(
                        target=self._monitor_recovered,
                        args=(job["job_id"], pid, create_time),
                        name=f"remote-monitor-{job['job_id']}",
                        daemon=True,
                    ).start()
                    return
                job["state"] = "failed"
                job["error"] = "Agent 重启时任务已不在运行"
                job["finished_at"] = self._clock()
                self._job = job
                self._state = "failed"
                self._logs_available = False
                if request_id:
                    self._cache_result_locked(
                        request_id,
                        {"job_id": job["job_id"], "state": "failed"},
                    )
                self._persist_locked()
                return

            job["state"] = state
            self._job = job
            self._state = state
            self._logs_available = False
            if request_id:
                self._cache_result_locked(
                    request_id,
                    {"job_id": job["job_id"], "state": state},
                )
            self._persist_locked()

    def _monitor_recovered(self, job_id: str, pid: Any, create_time: Any) -> None:
        while True:
            with self._lock:
                if (
                    not self._job
                    or self._job.get("job_id") != job_id
                    or self._state not in (_RUNNING, _STOPPING)
                ):
                    return
            identity = _process_exists(self._process_identity, pid)
            matches = (
                identity is not None
                and not isinstance(create_time, bool)
                and int(identity[0]) == int(create_time)
            )
            if not matches:
                with self._lock:
                    if (
                        self._job
                        and self._job.get("job_id") == job_id
                        and self._state == _RUNNING
                    ):
                        self._job["state"] = "failed"
                        self._job["error"] = "Agent 重启后原 runner 已结束，无法确认退出码"
                        self._job["finished_at"] = self._clock()
                        self._state = "failed"
                        self._persist_locked()
                return
            time.sleep(0.2)


def _console_approve_pairing(request: Mapping[str, Any]) -> bool:
    """在远端 Agent 控制台人工确认配对请求；非交互环境默认拒绝。"""
    if not sys.stdin or not getattr(sys.stdin, "isatty", lambda: False)():
        print(
            "收到配对请求，但当前不是交互式终端，已拒绝；请从交互式终端启动远端 Agent。",
            file=sys.stderr,
        )
        return False
    print("=" * 60)
    print(f"收到来自 {request.get('address', '未知地址')} 的配对请求")
    print(f"设备名称：{request.get('device_name', '')}")
    print(f"配对码：{request.get('pair_code', '')}")
    try:
        answer = input("请确认客户端显示的配对码与上面完全一致；输入 y 允许，其他输入拒绝：")
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer.strip().lower() in ("y", "yes")


class _RemoteHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class RemoteAgentServer:
    def __init__(
        self,
        config: RemoteAgentConfig,
        job_manager: JobManager,
        *,
        token: str | None = None,
        auth: AgentAuth | None = None,
        approve_pairing: Callable[[Mapping[str, Any]], bool] | None = None,
    ) -> None:
        if auth is None:
            if not isinstance(token, str) or len(token) < 24:
                raise ValueError("远端 Agent 令牌长度至少为 24 个字符")
            auth = AgentAuth(token)
        if not isinstance(auth, AgentAuth):
            raise ValueError("auth 必须是 AgentAuth")
        if not isinstance(config, RemoteAgentConfig):
            raise ValueError("config 必须是 RemoteAgentConfig")
        if not isinstance(config.host, str) or not config.host.strip():
            raise ValueError("远端 Agent 监听主机不能为空")
        port = config.port
        if isinstance(port, bool) or not isinstance(port, int) or port < 0 or port > 65535:
            raise ValueError("远端 Agent 端口必须在 0–65535 之间")
        validate_agent_bind(config.host, config.tls_cert, config.tls_key)

        ssl_context: ssl.SSLContext | None = None
        if config.tls_cert:
            try:
                ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ssl_context.load_cert_chain(
                    certfile=config.tls_cert, keyfile=config.tls_key
                )
            except (OSError, ssl.SSLError, ValueError) as exc:
                raise ValueError(f"无法加载 TLS 证书或私钥：{exc}") from None

        manager = job_manager
        pairing_approver = approve_pairing or _console_approve_pairing
        expected_auth = ""  # 兼容占位：实际校验由 AgentAuth 完成

        class Handler(BaseHTTPRequestHandler):
            server_version = "DFMAARemoteAgent/1"
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return None

            def _send_json(self, status: int, body: Mapping[str, Any]) -> None:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            def _error_body(
                self, request_id: str, code: str, message: str
            ) -> dict[str, Any]:
                return {
                    "version": PROTOCOL_VERSION,
                    "request_id": request_id,
                    "ok": False,
                    "error": {"code": code, "message": message},
                }

            def _send_error(
                self, status: int, request_id: str, code: str, message: str
            ) -> None:
                self._send_json(status, self._error_body(request_id, code, message))

            def _not_found(self) -> None:
                self._send_error(404, "", "not_found", "未知路径")

            def do_GET(self) -> None:  # noqa: N802
                self._not_found()

            def do_PUT(self) -> None:  # noqa: N802
                self._not_found()

            def do_DELETE(self) -> None:  # noqa: N802
                self._not_found()

            def do_HEAD(self) -> None:  # noqa: N802
                self._not_found()

            def do_POST(self) -> None:  # noqa: N802
                if urlsplit(self.path).path != "/v1/commands":
                    self._not_found()
                    return
                auth_header = self.headers.get("Authorization", "")
                authenticated = False
                if auth_header:
                    prefix = "Bearer "
                    supplied = auth_header[len(prefix):] if auth_header.startswith(prefix) else ""
                    if not supplied or not auth.verify(supplied):
                        self._send_error(401, "", "unauthorized", "认证失败")
                        return
                    authenticated = True
                length_header = self.headers.get("Content-Length")
                try:
                    length = int(length_header) if length_header is not None else -1
                except (TypeError, ValueError):
                    length = -1
                if length < 0:
                    self._send_error(400, "", "invalid_request", "缺少合法的 Content-Length")
                    return
                if length > MAX_BODY_BYTES:
                    self._send_error(413, "", "request_too_large", "请求体超过大小限制")
                    return
                try:
                    raw = self.rfile.read(length)
                except OSError:
                    return
                if len(raw) > MAX_BODY_BYTES:
                    self._send_error(413, "", "request_too_large", "请求体超过大小限制")
                    return
                if len(raw) != length:
                    self._send_error(400, "", "invalid_request", "请求体不完整")
                    return

                request_id = ""
                try:
                    envelope = parse_request(raw)
                    request_id = envelope["request_id"]
                    command = envelope["command"]
                    payload = envelope["payload"]
                    if command == "pair_request":
                        result = self._pair(payload)
                    elif not authenticated:
                        self._send_error(401, "", "unauthorized", "认证失败")
                        return
                    elif command == "ping":
                        if payload:
                            raise RemoteProtocolError("invalid_request", "ping payload 必须为空对象")
                        current = manager.status()
                        result = {
                            "device_name": socket.gethostname(),
                            "busy": current["busy"],
                            "state": current["state"],
                        }
                    else:
                        result = self._dispatch(command, payload, request_id)
                    self._send_json(
                        200,
                        {
                            "version": PROTOCOL_VERSION,
                            "request_id": request_id,
                            "ok": True,
                            "result": result,
                        },
                    )
                except RemoteProtocolError as exc:
                    code = exc.code
                    status = _ERROR_STATUS.get(code, 400)
                    self._send_error(status, request_id, code, exc.message)
                except Exception:
                    self._send_error(500, request_id, "internal_error", "服务器内部错误")

            def _pair(self, payload: Mapping[str, Any]) -> dict[str, Any]:
                extra = set(payload.keys()) - {"device_name", "pair_code"}
                if extra:
                    raise RemoteProtocolError("invalid_request", "pair_request 包含不允许的字段")
                device_name = payload.get("device_name")
                pair_code = payload.get("pair_code")
                if not isinstance(device_name, str) or not device_name.strip():
                    raise RemoteProtocolError("invalid_request", "device_name 必须是非空字符串")
                if len(device_name) > 128:
                    raise RemoteProtocolError("invalid_request", "device_name 过长")
                if not isinstance(pair_code, str) or not re.fullmatch(
                    r"[A-Za-z0-9]{4}-[A-Za-z0-9]{4}", pair_code.strip()
                ):
                    raise RemoteProtocolError("invalid_request", "pair_code 格式应为 XXXX-XXXX")
                request = {
                    "device_name": " ".join(device_name.split())[:64] or "未命名设备",
                    "pair_code": pair_code.strip().upper(),
                    "address": self.client_address[0] if self.client_address else "",
                }
                try:
                    approved = bool(pairing_approver(request))
                except Exception:
                    approved = False
                if not approved:
                    raise RemoteProtocolError(
                        "pairing_rejected", "配对请求未获远端用户允许或配对码不匹配"
                    )
                token_value, record = auth.add_client(request["device_name"])
                return {
                    "token": token_value,
                    "client_id": record["client_id"],
                    "device_name": socket.gethostname(),
                }

            def _dispatch(
                self, command: str, payload: Mapping[str, Any], request_id: str
            ) -> dict[str, Any]:
                if command == "get_status":
                    if payload:
                        raise RemoteProtocolError("invalid_request", "get_status payload 必须为空对象")
                    return manager.status()
                if command == "stop_job":
                    if payload:
                        raise RemoteProtocolError("invalid_request", "stop_job payload 必须为空对象")
                    return manager.stop()
                if command == "start_job":
                    return manager.start(request_id, payload)
                if command == "get_logs":
                    extra = set(payload.keys()) - {"tail", "since_seq"}
                    if extra:
                        raise RemoteProtocolError("invalid_request", "get_logs 包含不允许的字段")
                    tail = payload.get("tail", 200)
                    if isinstance(tail, bool) or not isinstance(tail, int):
                        raise RemoteProtocolError("invalid_request", "tail 必须是整数")
                    since_seq = payload.get("since_seq")
                    if "since_seq" in payload and (
                        isinstance(since_seq, bool)
                        or not isinstance(since_seq, int)
                        or since_seq < 0
                    ):
                        raise RemoteProtocolError("invalid_request", "since_seq 必须是非负整数")
                    return manager.logs(tail=tail, since_seq=since_seq)
                raise RemoteProtocolError("unknown_command", "未知命令")

        try:
            self._httpd = _RemoteHTTPServer((config.host, port), Handler)
        except OSError as exc:
            raise ValueError(f"无法绑定远端 Agent 监听地址：{exc}") from None
        if ssl_context is not None:
            try:
                self._httpd.socket = ssl_context.wrap_socket(
                    self._httpd.socket, server_side=True
                )
            except (OSError, ssl.SSLError) as exc:
                self._httpd.server_close()
                raise ValueError(f"无法启用 TLS：{exc}") from None
        self._port = int(self._httpd.server_address[1])
        self._serve_started = False
        self._closed = False
        self._lifecycle_lock = threading.Lock()

    @property
    def port(self) -> int:
        return self._port

    def serve_forever(self) -> None:
        with self._lifecycle_lock:
            if self._closed:
                return
            self._serve_started = True
        self._httpd.serve_forever(poll_interval=0.2)

    def shutdown(self) -> None:
        with self._lifecycle_lock:
            if self._closed:
                return
            self._closed = True
            started = self._serve_started
        if started:
            try:
                self._httpd.shutdown()
            except Exception:
                pass
        try:
            self._httpd.server_close()
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="DFMAA 远端 Agent（指令包）")
    parser.add_argument(
        "--config",
        default=str(Path(__file__).resolve().parent.parent / "user_config.yaml"),
        help="配置文件路径",
    )
    parser.add_argument(
        "--state-dir",
        default=str(Path(__file__).resolve().parent.parent / "debug" / "remote_agent"),
        help="状态与任务快照目录",
    )
    args = parser.parse_args(argv)
    config_path = Path(args.config).expanduser().resolve()
    try:
        text = config_path.read_text(encoding="utf-8")
        raw = yaml.safe_load(text)
    except FileNotFoundError:
        print(f"远端 Agent 配置不存在：{config_path}", file=sys.stderr)
        return 1
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        print("无法读取远端 Agent 配置文件", file=sys.stderr)
        return 1
    if not isinstance(raw, Mapping) or not raw:
        print("远端 Agent 配置文件必须是非空对象", file=sys.stderr)
        return 1
    host = raw.get("remote_agent_host", "127.0.0.1")
    port = raw.get("remote_agent_port", 8765)
    tls_cert = raw.get("remote_agent_tls_cert", "")
    tls_key = raw.get("remote_agent_tls_key", "")
    if not isinstance(host, str) or not isinstance(tls_cert, str) or not isinstance(tls_key, str):
        print("远端 Agent 监听配置类型不正确", file=sys.stderr)
        return 1
    if isinstance(port, bool) or not isinstance(port, int):
        print("remote_agent_port 必须是整数", file=sys.stderr)
        return 1
    state_dir = Path(args.state_dir).expanduser().resolve()
    try:
        token, token_path = load_or_create_agent_token(state_dir)
    except (OSError, ValueError) as exc:
        print(f"无法准备远端 Agent 令牌：{exc}", file=sys.stderr)
        return 1
    if bool(tls_cert) != bool(tls_key):
        print("远端 Agent TLS 证书和私钥必须同时配置", file=sys.stderr)
        return 1
    tls_fingerprint: str | None = None
    if not tls_cert and not tls_key:
        # 回环监听保留 HTTP（通常经 SSH 隧道访问）；非回环监听自动生成自签证书。
        if not _is_loopback_host(host):
            try:
                identity = ensure_agent_identity(state_dir, host)
            except (OSError, ValueError) as exc:
                print(f"无法准备远端 Agent TLS 身份：{exc}", file=sys.stderr)
                return 1
            tls_cert = str(identity.cert_path)
            tls_key = str(identity.key_path)
            tls_fingerprint = identity.fingerprint
    else:
        try:
            tls_fingerprint = certificate_fingerprint_file(tls_cert)
        except (OSError, ValueError) as exc:
            print(f"无法读取远端 Agent TLS 证书：{exc}", file=sys.stderr)
            return 1
    config = RemoteAgentConfig(
        host=host, port=port, tls_cert=tls_cert, tls_key=tls_key
    )
    project_root = Path(__file__).resolve().parent.parent
    manager = JobManager(
        project_root,
        state_dir=state_dir,
        user_config_path=config_path,
    )
    manager.recover()
    try:
        auth = AgentAuth(token, clients_path=state_dir / "clients.json")
        server = RemoteAgentServer(config, manager, token=token, auth=auth)
    except (ValueError, OSError) as exc:
        print(f"无法启动远端 Agent：{exc}", file=sys.stderr)
        return 1
    print(f"远端 Agent 监听 {config.host}:{server.port}")
    print(f"状态目录：{state_dir}")
    if token_path is not None:
        print(f"已自动生成主令牌并保存到：{token_path}（无需手工设置环境变量）")
    else:
        print("主令牌来源：环境变量 DFMAA_AGENT_TOKEN")
    if tls_fingerprint:
        print(f"TLS 证书指纹（SHA-256）：{tls_fingerprint}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
    return 0
