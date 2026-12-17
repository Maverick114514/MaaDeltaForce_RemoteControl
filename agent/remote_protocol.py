from __future__ import annotations

import json
import re
from typing import Any, Mapping
from urllib.parse import urlsplit

PROTOCOL_VERSION = 1
CONFIG_SCHEMA_VERSION = 1
MAX_BODY_BYTES = 64 * 1024
REMOTE_STARTED_MARKER = "[DFMAA] STARTED"

ALLOWED_TASKS = frozenset(
    {
        "EnterBlackSiteEntry",
        "BlackSiteAutoCraftEntry",
        "BlackSiteCraftLoopEntry",
        "BlackSiteProfitCraftEntry",
        "BlackSiteProfitLoopEntry",
    }
)
ALLOWED_ENVS = frozenset({"prod", "dev"})
ALLOWED_LEVELS = frozenset({"all", "1", "2", "3"})
ALLOWED_COMMANDS = frozenset({"ping", "start_job", "get_status", "get_logs", "stop_job", "pair_request"})

TASK_CONFIG_KEYS = frozenset(
    {
        "tech",
        "work",
        "medical",
        "armor",
        "auto_exit_cloud_on_wait",
        "cloud_exit_min_wait",
        "cloud_wake_lead_seconds",
        "cloud_keepalive_interval",
        "stash_full_retry_interval",
        "notify_webhook_url",
    }
)
DEFAULT_TASK_CONFIG: dict[str, Any] = {
    "tech": [],
    "work": [],
    "medical": [],
    "armor": [],
    "auto_exit_cloud_on_wait": True,
    "cloud_exit_min_wait": 600,
    "cloud_wake_lead_seconds": 150,
    "cloud_keepalive_interval": 180,
    "stash_full_retry_interval": 1800,
    "notify_webhook_url": "",
}

_QUEUE_KEYS = ("tech", "work", "medical", "armor")
_INT_RANGES: dict[str, tuple[int, int]] = {
    "cloud_exit_min_wait": (0, 86400),
    "cloud_wake_lead_seconds": (0, 86400),
    "cloud_keepalive_interval": (30, 1800),
    "stash_full_retry_interval": (60, 7200),
}
_BOOL_KEYS = ("auto_exit_cloud_on_wait",)
_TOP_LEVEL_KEYS = frozenset(
    {
        "task",
        "env",
        "level",
        "profit",
        "loop",
        "no_auto_exit",
        "no_auto_launch",
        "dry_run",
        "config_version",
        "task_config",
    }
)
_TASK_BOOL_KEYS = ("profit", "loop", "no_auto_exit", "no_auto_launch", "dry_run")
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_MAX_QUEUE_ITEMS = 200
_MAX_ITEM_NAME_LEN = 128
_MAX_QUANTITY = 1_000_000
_MAX_WEBHOOK_LEN = 2048


class RemoteProtocolError(ValueError):
    """协议/配置校验错误，不携带请求体或配置内容。"""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = str(code)
        self.message = str(message) or self.code
        super().__init__(self.message)


def _error(code: str, message: str) -> RemoteProtocolError:
    raise RemoteProtocolError(code, message)


def parse_request(raw_body: bytes) -> dict[str, Any]:
    if not isinstance(raw_body, (bytes, bytearray, memoryview)):
        _error("invalid_request", "请求体必须是字节串")
    raw = bytes(raw_body)
    if len(raw) > MAX_BODY_BYTES:
        _error("request_too_large", "请求体超过大小限制")
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        _error("invalid_request", "请求体不是合法的 UTF-8 JSON")
    if not isinstance(obj, dict):
        _error("invalid_request", "请求体必须是 JSON 对象")
    if set(obj.keys()) != {"version", "request_id", "command", "payload"}:
        _error("invalid_request", "请求顶层字段必须恰好是 version/request_id/command/payload")

    version = obj.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        _error("unsupported_version", "协议版本不受支持")
    if version != PROTOCOL_VERSION:
        _error("unsupported_version", "协议版本不受支持")

    request_id = obj.get("request_id")
    if not isinstance(request_id, str) or not _REQUEST_ID_RE.fullmatch(request_id):
        _error("invalid_request", "request_id 必须是 1–64 位字母、数字或 ._-")

    command = obj.get("command")
    if not isinstance(command, str):
        _error("unknown_command", "未知命令")
    if command not in ALLOWED_COMMANDS:
        _error("unknown_command", "未知命令")

    payload = obj.get("payload")
    if not isinstance(payload, dict):
        _error("invalid_request", "payload 必须是 JSON 对象")

    return {
        "version": version,
        "request_id": request_id,
        "command": command,
        "payload": payload,
    }


def _validate_queue(name: str, value: Any) -> list[list[Any]]:
    if not isinstance(value, (list, tuple)):
        _error("invalid_request", f"{name} 必须是队列列表")
    if len(value) > _MAX_QUEUE_ITEMS:
        _error("invalid_request", f"{name} 队列条目过多")
    out: list[list[Any]] = []
    for entry in value:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            _error("invalid_request", f"{name} 队列条目必须是 [物品名, 数量]")
        item, qty = entry
        if not isinstance(item, str) or not item.strip():
            _error("invalid_request", f"{name} 物品名必须是非空字符串")
        if len(item) > _MAX_ITEM_NAME_LEN:
            _error("invalid_request", f"{name} 物品名过长")
        if not isinstance(qty, int) or isinstance(qty, bool):
            _error("invalid_request", f"{name} 数量必须是整数")
        if qty < -1 or qty > _MAX_QUANTITY:
            _error("invalid_request", f"{name} 数量超出范围")
        out.append([item, qty])
    return out


def validate_task_config(task_config: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(task_config, Mapping):
        _error("invalid_request", "task_config 必须是对象")
    keys = set(task_config.keys())
    if keys != TASK_CONFIG_KEYS:
        _error("invalid_request", "task_config 的键集合不正确")

    result: dict[str, Any] = {}
    for key in _QUEUE_KEYS:
        result[key] = _validate_queue(key, task_config[key])

    for key in _BOOL_KEYS:
        value = task_config[key]
        if not isinstance(value, bool):
            _error("invalid_request", f"{key} 必须是布尔值")
        result[key] = value

    for key, (low, high) in _INT_RANGES.items():
        value = task_config[key]
        if not isinstance(value, int) or isinstance(value, bool):
            _error("invalid_request", f"{key} 必须是整数")
        if value < low or value > high:
            _error("invalid_request", f"{key} 超出允许范围")
        result[key] = int(value)

    webhook = task_config["notify_webhook_url"]
    if not isinstance(webhook, str):
        _error("invalid_request", "notify_webhook_url 必须是字符串")
    webhook = webhook.strip()
    if len(webhook) > _MAX_WEBHOOK_LEN:
        _error("invalid_request", "notify_webhook_url 过长")
    if webhook:
        try:
            parts = urlsplit(webhook)
        except ValueError:
            _error("invalid_request", "notify_webhook_url 不是合法 URL")
        if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
            _error("invalid_request", "notify_webhook_url 只支持 http/https 且需要主机名")
    result["notify_webhook_url"] = webhook
    return result


def extract_local_task_config(user_config: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(user_config, Mapping):
        _error("invalid_request", "本地任务配置必须是对象")
    merged: dict[str, Any] = {}
    for key in TASK_CONFIG_KEYS:
        if key in user_config:
            value = user_config[key]
            if key in _QUEUE_KEYS and value is None:
                value = []
            merged[key] = value
        else:
            merged[key] = DEFAULT_TASK_CONFIG[key]
    try:
        return validate_task_config(merged)
    except RemoteProtocolError as exc:
        raise RemoteProtocolError("invalid_request", exc.message) from None


def merge_effective_user_config(
    base: Mapping[str, Any], task_config: Mapping[str, Any]
) -> dict[str, Any]:
    if not isinstance(base, Mapping):
        _error("agent_config_error", "远端基础配置不是对象")
    validated = validate_task_config(task_config)
    merged = dict(base)
    merged.update(validated)
    return merged


def validate_start_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        _error("invalid_request", "start_job payload 必须是对象")
    extra = set(payload.keys()) - _TOP_LEVEL_KEYS
    if extra:
        _error("invalid_request", "start_job payload 包含不允许的字段")

    if "config_version" not in payload:
        _error("invalid_request", "缺少 config_version")
    config_version = payload.get("config_version")
    if not isinstance(config_version, int) or isinstance(config_version, bool):
        _error("unsupported_version", "不支持的配置版本")
    if config_version != CONFIG_SCHEMA_VERSION:
        _error("unsupported_version", "不支持的配置版本")

    task = payload.get("task")
    if not isinstance(task, str) or task not in ALLOWED_TASKS:
        _error("invalid_request", "未知或不允许的任务入口")

    env = payload.get("env", "prod")
    if not isinstance(env, str) or env not in ALLOWED_ENVS:
        _error("invalid_request", "env 只允许 prod/dev")
    level = payload.get("level", "all")
    if not isinstance(level, str) or level not in ALLOWED_LEVELS:
        _error("invalid_request", "level 只允许 all/1/2/3")

    if "task_config" not in payload:
        _error("invalid_request", "缺少 task_config")
    task_config = validate_task_config(payload.get("task_config"))

    result: dict[str, Any] = {
        "task": task,
        "env": env,
        "level": level,
    }
    for key in _TASK_BOOL_KEYS:
        value = payload.get(key, False)
        if not isinstance(value, bool):
            _error("invalid_request", f"{key} 必须是布尔值")
        result[key] = value
    result["config_version"] = CONFIG_SCHEMA_VERSION
    result["task_config"] = task_config
    return result


def build_start_payload(
    user_config: Mapping[str, Any],
    *,
    task: str,
    env: str = "prod",
    level: str = "all",
    profit: bool = False,
    loop: bool = False,
    no_auto_exit: bool = False,
    no_auto_launch: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    payload = {
        "task": task,
        "env": env,
        "level": level,
        "profit": profit,
        "loop": loop,
        "no_auto_exit": no_auto_exit,
        "no_auto_launch": no_auto_launch,
        "dry_run": dry_run,
        "config_version": CONFIG_SCHEMA_VERSION,
        "task_config": extract_local_task_config(user_config),
    }
    return validate_start_payload(payload)


def build_runner_argv(python_exe: str, runner_path: str, payload: Mapping[str, Any]) -> list[str]:
    normalized = validate_start_payload(payload)
    task_config = normalized["task_config"]
    argv = [
        python_exe,
        "-X",
        "utf8",
        runner_path,
        "--env",
        normalized["env"],
        "--controller",
        "native",
        "--task",
        normalized["task"],
        "--level",
        normalized["level"],
        "--keepalive",
        str(task_config["cloud_keepalive_interval"]),
    ]
    if normalized["profit"]:
        argv.append("--profit")
    if normalized["loop"]:
        argv.append("--loop")
    if normalized["no_auto_exit"]:
        argv.append("--no-auto-exit")
    if normalized["no_auto_launch"]:
        argv.append("--no-auto-launch")
    if normalized["dry_run"]:
        argv.append("--dry-run")
    return argv
