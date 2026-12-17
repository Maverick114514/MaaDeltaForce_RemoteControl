from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from agent import remote_client as _remote_client_module  # noqa: E402
from agent.remote_client import (  # noqa: E402
    RemoteAgentClient,
    RemoteAgentError,
    probe_agent_fingerprint,
)
from agent.remote_protocol import (  # noqa: E402
    ALLOWED_ENVS,
    ALLOWED_LEVELS,
    ALLOWED_TASKS,
    build_start_payload as _build_protocol_start_payload,
    RemoteProtocolError,
)


_ORIGINAL_CLIENT_CLASS = RemoteAgentClient


class _CliError(Exception):
    pass


def build_start_payload(
    args: argparse.Namespace, user_config: Mapping[str, Any]
) -> dict[str, Any]:
    return _build_protocol_start_payload(
        user_config,
        task=args.task,
        env=getattr(args, "env", "prod"),
        level=getattr(args, "level", "all"),
        profit=getattr(args, "profit", False),
        loop=getattr(args, "loop", False),
        no_auto_exit=getattr(args, "no_auto_exit", False),
        no_auto_launch=getattr(args, "no_auto_launch", False),
        dry_run=getattr(args, "dry_run", False),
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="remote_ctl.py",
        description="控制远端 DFMAA Agent（令牌从配置文件的 remote_agent_token 读取）",
    )
    parser.add_argument("--url", required=True, help="远端 Agent 的 URL（https 或回环 http）")
    parser.add_argument("--ca-file", default=None, help="自签名证书使用的 CA 文件")
    parser.add_argument(
        "--fingerprint",
        default=None,
        help="信任的远端 TLS 证书 SHA-256 指纹（与 --ca-file 二选一）",
    )
    parser.add_argument("--timeout", type=float, default=10.0, help="请求超时秒数")
    parser.add_argument(
        "--config",
        default=None,
        help="连接与任务配置文件 user_config.yaml 路径（默认仓库根目录；读取 remote_agent_token 与 start 任务配置）",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("fingerprint", help="读取远端 TLS 证书指纹（不发送令牌）")

    subparsers.add_parser("ping", help="检查 Agent 是否在线")

    start = subparsers.add_parser("start", help="向远端下发任务")
    start.add_argument(
        "--task",
        default="BlackSiteCraftLoopEntry",
        choices=sorted(ALLOWED_TASKS),
    )
    start.add_argument("--env", default="prod", choices=sorted(ALLOWED_ENVS))
    start.add_argument("--level", default="all", choices=sorted(ALLOWED_LEVELS))
    start.add_argument("--profit", action="store_true")
    start.add_argument("--loop", action="store_true")
    start.add_argument("--no-auto-exit", action="store_true")
    start.add_argument("--no-auto-launch", action="store_true")
    start.add_argument("--dry-run", action="store_true")
    start.add_argument(
        "--request-id",
        default=None,
        help="复用幂等请求编号（网络失败后可用同一编号重试）",
    )

    subparsers.add_parser("status", help="查看当前远端任务状态")

    logs = subparsers.add_parser("logs", help="查看当前远端任务日志尾部")
    logs.add_argument("--tail", type=int, default=200)

    subparsers.add_parser("stop", help="请求停止当前远端 runner")

    return parser


def _load_local_config(path: Path) -> Mapping[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        reason = exc.strerror or exc.__class__.__name__
        raise _CliError(f"无法读取本地配置文件 {path}: {reason}") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        raise _CliError(f"本地配置文件不是合法的 YAML: {path}") from None
    if not isinstance(data, Mapping):
        raise _CliError(f"本地配置文件必须是 YAML 映射对象: {path}")
    return data


def _print_json(result: Mapping[str, Any]) -> None:
    print(json.dumps(result, ensure_ascii=False))


def _print_log_lines(result: Mapping[str, Any]) -> None:
    if not isinstance(result, Mapping):
        raise RemoteProtocolError("protocol_error", "日志响应必须是对象")
    lines = result.get("lines")
    if not isinstance(lines, list):
        raise RemoteProtocolError("protocol_error", "日志响应缺少 lines 列表")
    texts: list[str] = []
    for item in lines:
        if not isinstance(item, Mapping) or not isinstance(item.get("text"), str):
            raise RemoteProtocolError("protocol_error", "日志行必须是包含 text 字符串的对象")
        texts.append(item["text"])
    if result.get("logs_available") is False:
        print("远端日志不可用，任务可能仍在运行", file=sys.stderr)
    for text in texts:
        print(text)


def _create_client(args: argparse.Namespace, token: str) -> RemoteAgentClient:
    client_class = RemoteAgentClient
    if client_class is _ORIGINAL_CLIENT_CLASS:
        module_class = getattr(
            _remote_client_module, "RemoteAgentClient", _ORIGINAL_CLIENT_CLASS
        )
        if module_class is not _ORIGINAL_CLIENT_CLASS:
            client_class = module_class
    return client_class(
        args.url,
        token,
        ca_file=getattr(args, "ca_file", None) or None,
        fingerprint=getattr(args, "fingerprint", None) or None,
        timeout=float(getattr(args, "timeout", 10.0)),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    command = args.command

    if command == "fingerprint":
        try:
            value = probe_agent_fingerprint(
                args.url, timeout=float(getattr(args, "timeout", 10.0))
            )
        except (ValueError, OSError, RemoteAgentError) as exc:
            print(f"读取远端证书指纹失败: {exc}", file=sys.stderr)
            return 1
        print(value)
        return 0

    config_path = (
        Path(args.config).expanduser()
        if getattr(args, "config", None)
        else PROJECT_ROOT / "user_config.yaml"
    )
    try:
        user_config = _load_local_config(config_path)
    except _CliError as exc:
        print(f"无法读取连接配置: {exc}", file=sys.stderr)
        return 1
    raw_token = user_config.get("remote_agent_token", "")
    token = raw_token.strip() if isinstance(raw_token, str) else ""
    if len(token) < 24:
        print(
            f"配置 {config_path} 中的 remote_agent_token 未填写或长度不足 24 个字符",
            file=sys.stderr,
        )
        return 1

    start_payload: dict[str, Any] | None = None
    if command == "start":
        try:
            start_payload = build_start_payload(args, user_config)
        except RemoteProtocolError as exc:
            message = getattr(exc, "message", None) or str(exc)
            print(f"本地任务配置无效: {message}", file=sys.stderr)
            return 1

    try:
        client = _create_client(args, token)
    except (ValueError, OSError) as exc:
        print(f"无法创建远端客户端: {exc}", file=sys.stderr)
        return 1

    try:
        if command == "ping":
            _print_json(client.ping())
        elif command == "start":
            assert start_payload is not None
            request_id = getattr(args, "request_id", None) or str(uuid.uuid4())
            print(f"request_id: {request_id}", file=sys.stderr)
            try:
                result = client.start_job(start_payload, request_id=request_id)
            except RemoteAgentError as exc:
                print(f"启动失败: {exc}", file=sys.stderr)
                print(
                    f"可用 --request-id {request_id} 重试（同一编号不会重复启动任务）",
                    file=sys.stderr,
                )
                return 1
            summary = {
                key: result[key]
                for key in ("job_id", "state")
                if isinstance(result, Mapping) and key in result
            }
            _print_json(summary)
        elif command == "status":
            _print_json(client.get_status())
        elif command == "logs":
            _print_log_lines(client.get_logs(tail=getattr(args, "tail", 200)))
        elif command == "stop":
            _print_json(client.stop_job())
        else:
            print(f"未知子命令: {command}", file=sys.stderr)
            return 1
    except (RemoteAgentError, RemoteProtocolError, OSError) as exc:
        print(f"请求失败: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
