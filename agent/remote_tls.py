"""远端 Agent 的本机 TLS 身份（自签证书）与证书指纹工具。

Agent 首次启动时在状态目录下生成一张仅本机自签服务器证书，并把
SHA-256 证书指纹作为“首次信任”的核对依据。客户端固定的是完整
证书 SHA-256 指纹；不依赖公网 CA，也不在每次启动时自动更换证书。
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import ipaddress
import os
import socket
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

_KEY_SIZE = 2048
_VALIDITY_DAYS = 3650
_IDENTITY_DIR_NAME = "identity"
_CERT_FILE_NAME = "agent.crt"
_KEY_FILE_NAME = "agent.key"


@dataclass(frozen=True)
class AgentIdentity:
    cert_path: Path
    key_path: Path
    fingerprint: str


def certificate_fingerprint(der: bytes) -> str:
    """返回 DER 证书的规范化 SHA-256 指纹（大写十六进制、冒号分隔）。"""
    if not isinstance(der, (bytes, bytearray)) or not der:
        raise ValueError("证书内容为空")
    digest = hashlib.sha256(bytes(der)).hexdigest().upper()
    return ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))


def normalize_fingerprint(value: str) -> str:
    """校验并规范化用户输入/配置中的 SHA-256 证书指纹。"""
    if not isinstance(value, str):
        raise ValueError("证书指纹必须是字符串")
    text = value.strip()
    if text.lower().startswith("sha256:"):
        text = text[7:].strip()
    compact = "".join(text.replace(":", " ").replace("-", " ").split())
    if len(compact) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in compact):
        raise ValueError("证书指纹必须是 SHA-256（64 个十六进制字符，可带冒号分隔）")
    digest = compact.upper()
    return ":".join(digest[i : i + 2] for i in range(0, 64, 2))


def certificate_fingerprint_file(path: str | os.PathLike[str]) -> str:
    """读取 PEM/DER 证书文件并返回规范化 SHA-256 指纹。"""
    data = Path(path).read_bytes()
    try:
        cert = x509.load_pem_x509_certificate(data)
    except ValueError:
        cert = x509.load_der_x509_certificate(data)
    return certificate_fingerprint(cert.public_bytes(serialization.Encoding.DER))


def _local_addresses() -> list[str]:
    result: list[str] = []
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, type=socket.SOCK_STREAM)
    except OSError:
        infos = []
    for info in infos:
        try:
            addr = str(info[4][0]).split("%", 1)[0]
        except (IndexError, TypeError):
            continue
        try:
            ipaddress.ip_address(addr)
        except ValueError:
            continue
        if addr not in result:
            result.append(addr)
    return result


def _subject_alt_names(host: str) -> list[x509.GeneralName]:
    names: list[str] = []
    host = str(host or "").strip()
    if host:
        names.append(host)
    if host in ("", "0.0.0.0", "::"):
        for addr in _local_addresses():
            names.append(addr)
    for loopback in ("localhost", "127.0.0.1", "::1"):
        names.append(loopback)

    entries: list[x509.GeneralName] = []
    seen: set[str] = set()
    for name in names:
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            entries.append(x509.IPAddress(ipaddress.ip_address(name)))
        except ValueError:
            entries.append(x509.DNSName(name))
    return entries


def _load_identity(cert_path: Path, key_path: Path) -> AgentIdentity:
    data = cert_path.read_bytes()
    try:
        cert = x509.load_pem_x509_certificate(data)
    except ValueError:
        cert = x509.load_der_x509_certificate(data)
    fingerprint = certificate_fingerprint(cert.public_bytes(serialization.Encoding.DER))
    return AgentIdentity(cert_path=cert_path, key_path=key_path, fingerprint=fingerprint)


def _generate_identity(cert_path: Path, key_path: Path, host: str) -> AgentIdentity:
    key = rsa.generate_private_key(public_exponent=65537, key_size=_KEY_SIZE)
    now = _dt.datetime.now(_dt.timezone.utc)
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "DFMAA"),
            x509.NameAttribute(NameOID.COMMON_NAME, "DFMAA Remote Agent"),
        ]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _dt.timedelta(minutes=5))
        .not_valid_after(now + _dt.timedelta(days=_VALIDITY_DAYS))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .add_extension(
            x509.SubjectAlternativeName(_subject_alt_names(host)), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    fingerprint = certificate_fingerprint(cert.public_bytes(serialization.Encoding.DER))

    cert_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(cert_path.parent, 0o700)
    except OSError:
        pass
    temp_suffix = f".tmp-{os.getpid()}"
    temp_key = key_path.with_name(key_path.name + temp_suffix)
    temp_cert = cert_path.with_name(cert_path.name + temp_suffix)
    try:
        fd = os.open(
            temp_key,
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
            0o600,
        )
        try:
            os.write(fd, key_pem)
        finally:
            os.close(fd)
        try:
            os.chmod(temp_key, 0o600)
        except OSError:
            pass
        temp_cert.write_bytes(cert_pem)
        os.replace(temp_key, key_path)
        os.replace(temp_cert, cert_path)
    finally:
        for leftover in (temp_key, temp_cert):
            try:
                leftover.unlink()
            except OSError:
                pass
    return AgentIdentity(cert_path=cert_path, key_path=key_path, fingerprint=fingerprint)


def ensure_agent_identity(
    state_dir: str | os.PathLike[str], host: str = "127.0.0.1"
) -> AgentIdentity:
    """获取状态目录中的 Agent 证书；不存在时生成自签证书并返回指纹。

    已有证书/私钥会保持原样，避免客户端固定指纹后因重启而失效。
    只存在其中一个文件时拒绝启动，不擅自覆盖可能仍被信任的私钥或证书。
    """
    base = Path(state_dir).expanduser()
    identity_dir = base / _IDENTITY_DIR_NAME
    cert_path = identity_dir / _CERT_FILE_NAME
    key_path = identity_dir / _KEY_FILE_NAME
    cert_exists = cert_path.exists()
    key_exists = key_path.exists()
    if cert_exists and key_exists:
        return _load_identity(cert_path, key_path)
    if cert_exists != key_exists:
        raise ValueError(
            f"远端 Agent 身份文件不完整（{identity_dir}）："
            "证书与私钥必须同时存在；请恢复备份或清空该 identity 目录后重新生成"
        )
    return _generate_identity(cert_path, key_path, host)
