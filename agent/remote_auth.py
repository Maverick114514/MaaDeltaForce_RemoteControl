from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

MIN_TOKEN_LEN = 24
_TOKEN_FILE = "agent_token.txt"
_CLIENTS_FILE = "clients.json"
_CREDENTIALS_FILE = "credentials.json"


def validate_token(token: Any, *, what: str = "令牌") -> str:
    if not isinstance(token, str) or not token.strip():
        raise ValueError(f"{what}必须是非空字符串")
    text = token.strip()
    if len(text) < MIN_TOKEN_LEN:
        raise ValueError(f"{what}长度至少为 {MIN_TOKEN_LEN} 个字符")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValueError(f"{what}不能包含控制字符")
    return text


def create_agent_token(state_dir: str | os.PathLike[str]) -> tuple[str, Path]:
    """首次启动时在状态目录生成远端 Agent 主令牌；权限尽量限制为仅当前用户。"""
    directory = Path(state_dir).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / _TOKEN_FILE
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        existing = path.read_text(encoding="utf-8").strip()
        return validate_token(existing, what="远端 Agent 主令牌"), path
    token = secrets.token_urlsafe(32)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(token + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return token, path


def load_or_create_agent_token(
    state_dir: str | os.PathLike[str], *, env: Mapping[str, str] | None = None
) -> tuple[str, Path | None]:
    """优先使用显式环境变量；未设置时自动读取/生成状态目录中的主令牌。"""
    values = os.environ if env is None else env
    raw = values.get("DFMAA_AGENT_TOKEN")
    if raw is not None and str(raw).strip():
        return validate_token(raw, what="环境变量 DFMAA_AGENT_TOKEN"), None
    if raw is not None:
        raise ValueError("环境变量 DFMAA_AGENT_TOKEN 已设置但为空；请删除该变量或填写至少 24 位令牌")
    return create_agent_token(state_dir)


class AgentAuth:
    """远端 Agent 的令牌校验与配对客户端存储（只保存令牌哈希）。"""

    def __init__(
        self,
        master_token: str,
        *,
        clients_path: str | os.PathLike[str] | None = None,
        records: list[dict[str, Any]] | None = None,
    ) -> None:
        self.master_token = validate_token(master_token, what="远端 Agent 主令牌")
        self.clients_path = Path(clients_path).expanduser().resolve() if clients_path else None
        self._records: list[dict[str, Any]] = []
        if records is not None:
            for record in records:
                self._records.append(dict(record))
        elif self.clients_path is not None and self.clients_path.exists():
            try:
                data = json.loads(self.clients_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"无法读取已配对客户端文件：{exc}") from None
            if not isinstance(data, dict) or not isinstance(data.get("clients"), list):
                raise ValueError("已配对客户端文件格式不正确")
            for item in data["clients"]:
                if isinstance(item, dict) and isinstance(item.get("token_sha256"), str):
                    self._records.append(dict(item))

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def verify(self, token: str) -> bool:
        if not isinstance(token, str) or not token:
            return False
        digest = self._digest(token)
        matched = hmac.compare_digest(self._digest(self.master_token), digest)
        for record in self._records:
            stored = record.get("token_sha256")
            if isinstance(stored, str) and hmac.compare_digest(stored, digest):
                matched = True
        return matched

    def add_client(self, device_name: str) -> tuple[str, dict[str, Any]]:
        name = " ".join(str(device_name or "").split())[:64] or "未命名设备"
        token = secrets.token_urlsafe(32)
        record = {
            "client_id": uuid.uuid4().hex,
            "device_name": name,
            "token_sha256": self._digest(token),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        self._records.append(record)
        self._save()
        return token, record

    def _save(self) -> None:
        if self.clients_path is None:
            return
        self.clients_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.clients_path.with_name(self.clients_path.name + ".tmp")
        payload = {"version": 1, "clients": self._records}
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass
        os.replace(temp, self.clients_path)


def credential_key(url: str) -> str:
    """把远端 URL 规范化为凭据索引键（忽略末尾斜杠与默认端口）。"""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("缺少远端 Agent URL")
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("远端 Agent URL 只支持 http/https")
    host = (parts.hostname or "").lower()
    if not host:
        raise ValueError("远端 Agent URL 缺少主机名")
    port = parts.port
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    default_port = 443 if scheme == "https" else 80
    port_part = "" if port in (None, default_port) else f":{port}"
    return f"{scheme}://{host}{port_part}{parts.path.rstrip('/')}"


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    fn.argtypes = [
        ctypes.POINTER(DataBlob),
        wintypes.LPCWSTR,
        ctypes.POINTER(DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(DataBlob),
    ]
    fn.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data, len(data))
    in_blob = DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    out_blob = DataBlob()
    ok = fn(ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob))
    if not ok:
        raise OSError(ctypes.get_last_error(), "Windows 凭据保护操作失败")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))


def _aes_key(key_path: Path) -> bytes:
    try:
        return key_path.read_bytes()
    except FileNotFoundError:
        key_path.parent.mkdir(parents=True, exist_ok=True)
        key = os.urandom(32)
        try:
            fd = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return key_path.read_bytes()
        with os.fdopen(fd, "wb") as handle:
            handle.write(key)
        return key


def _aes_encrypt(data: bytes, key: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, data, b"dfmaa-credentials-v1")


def _aes_decrypt(data: bytes, key: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return AESGCM(key).decrypt(data[:12], data[12:], b"dfmaa-credentials-v1")


def default_credential_path() -> Path:
    override = os.environ.get("DFMAA_CREDENTIAL_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    try:
        home = Path.home()
    except RuntimeError:
        home = Path(os.environ.get("USERPROFILE") or os.environ.get("HOME") or ".")
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
        return Path(base) / "DFMAA" / _CREDENTIALS_FILE
    return home / ".config" / "dfmaa" / _CREDENTIALS_FILE


class CredentialStore:
    """客户端令牌存储：Windows 使用 DPAPI；其他系统使用受限权限的 AES-GCM 密钥。"""

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self.path = Path(path).expanduser() if path is not None else default_credential_path()

    def _key_path(self) -> Path:
        return self.path.with_name(self.path.name + ".key")

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return {}
        entries = data.get("entries") if isinstance(data, dict) else None
        return entries if isinstance(entries, dict) else {}

    def _save(self, entries: Mapping[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(self.path.name + ".tmp")
        temp.write_text(
            json.dumps({"version": 1, "entries": dict(entries)}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass
        os.replace(temp, self.path)

    def _protect(self, token: str) -> dict[str, str]:
        raw = token.encode("utf-8")
        if os.name == "nt":
            return {
                "scheme": "dpapi",
                "data": base64.b64encode(_dpapi(raw, protect=True)).decode("ascii"),
            }
        return {
            "scheme": "aesgcm",
            "data": base64.b64encode(_aes_encrypt(raw, _aes_key(self._key_path()))).decode("ascii"),
        }

    def _unprotect(self, entry: Any) -> str | None:
        if not isinstance(entry, dict):
            return None
        scheme = entry.get("scheme")
        data = entry.get("data")
        if not isinstance(data, str):
            return None
        try:
            raw = base64.b64decode(data.encode("ascii"), validate=True)
            if scheme == "dpapi" and os.name == "nt":
                return _dpapi(raw, protect=False).decode("utf-8")
            if scheme == "aesgcm" and os.name != "nt":
                return _aes_decrypt(raw, _aes_key(self._key_path())).decode("utf-8")
        except Exception:
            return None
        return None

    def get(self, url: str) -> str | None:
        try:
            key = credential_key(url)
        except ValueError:
            return None
        token = self._unprotect(self._load().get(key))
        return token if token and len(token) >= MIN_TOKEN_LEN else None

    def save(self, url: str, token: str) -> None:
        validated = validate_token(token)
        key = credential_key(url)
        entries = self._load()
        entries[key] = self._protect(validated)
        self._save(entries)

    def delete(self, url: str) -> None:
        try:
            key = credential_key(url)
        except ValueError:
            return
        entries = self._load()
        if key in entries:
            entries.pop(key, None)
            self._save(entries)

    def has(self, url: str) -> bool:
        return self.get(url) is not None
