"""OpenSSH transport for the RD agent. The private identity stays in RD storage."""
import asyncio
from base64 import b64decode, urlsafe_b64encode
import binascii
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from typing import Self

from pydantic import BaseModel, Field, IPvAnyAddress, field_validator, model_validator

READY_TIMEOUT = 5
MAX_RESULT_BYTES = 16 * 1024 * 1024


class Settings(BaseModel):
    enabled: bool = False
    address: IPvAnyAddress | None = None
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(default="", pattern=r"^(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63})?$")
    host_key: str = Field(default="", max_length=1024)
    timeout_seconds: int = Field(default=120, ge=10, le=600)

    @field_validator("address")
    @classmethod
    def unscoped_unicast(cls, value):
        if value is not None and (getattr(value, "scope_id", None) or value.is_unspecified or value.is_multicast):
            raise ValueError("Укажите отдельный IPv4 или IPv6 адрес без идентификатора зоны.")
        return value

    @field_validator("host_key")
    @classmethod
    def ed25519_key(cls, value):
        parts = value.split()
        if not parts:
            return ""
        if len(parts) >= 2 and parts[0] == "ssh-ed25519" and len(parts[1]) == 68:
            try:
                raw = b64decode(parts[1], validate=True)
            except binascii.Error:
                pass
            else:
                if len(raw) == 51 and raw.startswith(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"):
                    return " ".join(parts[:2])
        raise ValueError("Укажите открытый ключ сервера в формате ssh-ed25519.")

    @property
    def complete(self):
        return bool(self.address and self.username and self.host_key)

    @model_validator(mode="after")
    def require_enabled_connection(self) -> Self:
        if self.enabled and not self.complete:
            raise ValueError("Для включения укажите IP, пользователя и ключ SSH сервера.")
        return self


def identity(rd_path: Path) -> Path:
    return (rd_path / "ai-ssh" / "id_ed25519").resolve()


def public_key(key: Path) -> str | None:
    if not key.is_file():
        return None
    completed = subprocess.run(
        ["ssh-keygen", "-y", "-P", "", "-f", str(key)],
        check=True, capture_output=True, text=True, timeout=READY_TIMEOUT,
    )
    return Settings.ed25519_key(completed.stdout)


def create_identity(key: Path) -> str:
    if not key.is_file():
        key.parent.mkdir(mode=0o700, exist_ok=True)
        with TemporaryDirectory(dir=key.parent) as stage:
            generated = Path(stage) / key.name
            subprocess.run(
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(generated)],
                check=True, capture_output=True, timeout=READY_TIMEOUT,
            )
            try:
                os.link(generated, key)
            except FileExistsError:
                pass  # Another admin request installed the same shared identity first.
    return public_key(key)


def ssh_args(settings: Settings, key: Path, known_hosts: Path):
    return [
        "ssh", "-F", "/dev/null", "-T",
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={known_hosts}",
        "-o", "GlobalKnownHostsFile=/dev/null",
        "-o", "HostKeyAlias=rd-ai-agent",
        "-o", "HostKeyAlgorithms=ssh-ed25519",
        "-o", "UpdateHostKeys=no",
        "-o", "IdentitiesOnly=yes",
        "-o", "IdentityAgent=none",
        "-o", "PreferredAuthentications=publickey",
        "-o", "ClearAllForwardings=yes",
        "-o", f"ConnectTimeout={READY_TIMEOUT}",
        "-i", str(key), "-p", str(settings.port), "-l", settings.username,
        "--", str(settings.address),
    ]


async def run_ssh(args, *, stdin, limit, timeout):
    async with asyncio.timeout(timeout):
        proc = await asyncio.create_subprocess_exec(
            *args, stdin=stdin, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            result = bytearray()
            while chunk := await proc.stdout.read(128 * 1024):
                if len(result) + len(chunk) > limit:
                    raise ValueError("SSH agent response exceeds size limit")
                result.extend(chunk)
            if await proc.wait() != 0:
                raise OSError("RD agent SSH command failed")
            return result
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.communicate()


async def exchange(settings: Settings, key: Path, *, source=None, filename="", digest=""):
    if not settings.complete or not key.is_file():
        raise ValueError("Incomplete SSH configuration")
    with TemporaryDirectory(prefix="rd-ai-host-") as tmp:
        known_hosts = Path(tmp) / "known_hosts"
        known_hosts.write_text(f"rd-ai-agent {settings.host_key}\n", encoding="ascii")
        args = ssh_args(settings, key, known_hosts)
        ready = await run_ssh([*args, "rd-ai-v1 health"], stdin=asyncio.subprocess.DEVNULL,
                              limit=128, timeout=READY_TIMEOUT)
        if ready != b"ready\n":
            raise ValueError("RD agent is not ready")
        if source is None:
            return None
        # OpenSSH passes the command through the remote shell. Both arguments contain only token characters.
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            raise ValueError("Invalid PDF digest")
        name = urlsafe_b64encode(filename.encode("utf-8")).decode("ascii")
        with source.open("rb") as pdf_file:
            return await run_ssh([*args, f"rd-ai-v1 parse {digest} {name}"], stdin=pdf_file,
                                 limit=MAX_RESULT_BYTES, timeout=settings.timeout_seconds)
