"""HTTP-клиент внешнего ИИ-моста. Настройки задаёт администратор в UI и они хранятся в БД РД."""
from contextlib import contextmanager
import json
from pathlib import Path
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_PDF_BYTES = 100 * 1024 * 1024


class BridgeClientError(Exception):
    """Мост недоступен или вернул ответ с ошибкой."""


class BridgeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    url: str = Field(default="", max_length=2048)
    token: str = Field(default="", max_length=512)
    timeout_seconds: int = Field(default=1500, ge=30, le=3600)
    proposal_timeout_seconds: int = Field(default=900, ge=30, le=3600)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        value = (value or "").strip()
        if not value:
            return ""
        try:
            parsed = urlparse(value)
            port = parsed.port
        except ValueError as exc:
            raise ValueError("Некорректный URL моста") from exc
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("URL моста должен начинаться с http:// или https:// и содержать хост")
        if parsed.username or parsed.password:
            raise ValueError("URL моста не должен содержать логин или пароль")
        if parsed.query or parsed.fragment:
            raise ValueError("URL моста не должен содержать query или fragment")
        if parsed.path not in ("", "/"):
            raise ValueError("Укажите базовый адрес моста без пути")
        netloc = parsed.hostname
        if ":" in netloc:
            netloc = f"[{netloc}]"
        if port is not None:
            netloc = f"{netloc}:{port}"
        return f"{parsed.scheme}://{netloc}"

    @property
    def complete(self) -> bool:
        return bool(self.url and self.token)

    def public_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "url": self.url,
            "has_token": bool(self.token),
            "timeout_seconds": self.timeout_seconds,
            "proposal_timeout_seconds": self.proposal_timeout_seconds,
        }


class BridgeSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    url: str = Field(default="", max_length=2048)
    token: str | None = Field(default=None, max_length=512)
    timeout_seconds: int = Field(default=1500, ge=30, le=3600)
    proposal_timeout_seconds: int = Field(default=900, ge=30, le=3600)

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        return BridgeSettings.validate_url(value)


def _headers(settings: BridgeSettings) -> dict:
    return {"X-Bridge-Token": settings.token}


@contextmanager
def _client(timeout: httpx.Timeout, client: httpx.Client | None = None):
    if client is not None:
        yield client
        return
    with httpx.Client(timeout=timeout) as owned:
        yield owned


def check_health(settings: BridgeSettings, timeout: float = 5.0, *, client: httpx.Client | None = None) -> dict:
    if not settings.url:
        raise BridgeClientError("Адрес моста не задан")
    try:
        with _client(httpx.Timeout(timeout, connect=timeout), client) as http:
            response = http.get(f"{settings.url}/health", headers=_headers(settings))
    except httpx.HTTPError as exc:
        raise BridgeClientError("Мост недоступен по сети") from exc
    if response.status_code != 200:
        raise BridgeClientError(f"Мост ответил с кодом {response.status_code}")
    try:
        data = response.json()
    except ValueError as exc:
        raise BridgeClientError("Мост вернул невалидный JSON") from exc
    if not isinstance(data, dict):
        raise BridgeClientError("Неожиданный формат ответа моста")
    return data


def parse_pdf(settings: BridgeSettings, *, source_path, filename: str, digest: str,
              client: httpx.Client | None = None, return_llm_flag: bool = False):
    if not settings.complete:
        raise BridgeClientError("Мост выключен или не настроен администратором")
    try:
        content = Path(source_path).read_bytes()
    except OSError as exc:
        raise BridgeClientError("Не удалось прочитать PDF для передачи в мост") from exc
    if len(content) > MAX_PDF_BYTES:
        raise BridgeClientError("PDF больше допустимых 100 МБ")
    timeout = httpx.Timeout(settings.timeout_seconds, connect=5.0)
    try:
        with _client(timeout, client) as http:
            response = http.post(
                f"{settings.url}/v1/parse",
                files={"file": (filename, content, "application/pdf")},
                data={"filename": filename, "file_sha256": digest},
                headers=_headers(settings),
            )
    except httpx.HTTPError as exc:
        raise BridgeClientError("Ошибка сети или таймаут моста") from exc
    if response.status_code != 200:
        raise BridgeClientError(f"Мост вернул HTTP {response.status_code}")
    try:
        data = json.loads(response.text)
    except ValueError as exc:
        raise BridgeClientError("Мост вернул невалидный JSON") from exc
    if not isinstance(data, dict):
        raise BridgeClientError("Мост вернул JSON не словарь")
    if return_llm_flag:
        hdr = response.headers.get("x-bridge-llm-applied")
        responded = str(response.headers.get("x-bridge-agent-responded") or "").strip() == "1"
        if hdr is None and not responded:
            flag = None
        elif hdr is not None and str(hdr).strip() == "1":
            flag = True
        elif responded:
            flag = "confirmed"
        else:
            flag = False
        return response.text, flag
    return response.text


def audit_pdf(settings: BridgeSettings, *, source_path, filename: str, digest: str,
              client: httpx.Client | None = None) -> dict:
    """Комплексный анализ «Проверки РД»: возвращает {"result": AgentResult JSON, "analysis": {...}}."""
    if not settings.complete:
        raise BridgeClientError("Мост выключен или не настроен администратором")
    try:
        content = Path(source_path).read_bytes()
    except OSError as exc:
        raise BridgeClientError("Не удалось прочитать PDF для передачи в мост") from exc
    if len(content) > MAX_PDF_BYTES:
        raise BridgeClientError("PDF больше допустимых 100 МБ")
    timeout = httpx.Timeout(settings.timeout_seconds, connect=5.0)
    try:
        with _client(timeout, client) as http:
            response = http.post(
                f"{settings.url}/v1/parse",
                files={"file": (filename, content, "application/pdf")},
                data={"filename": filename, "file_sha256": digest, "audit": "1"},
                headers=_headers(settings),
            )
    except httpx.HTTPError as exc:
        raise BridgeClientError("Ошибка сети или таймаут моста") from exc
    if response.status_code != 200:
        raise BridgeClientError(f"Мост вернул HTTP {response.status_code}")
    try:
        data = json.loads(response.text)
    except ValueError as exc:
        raise BridgeClientError("Мост вернул невалидный JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("result"), dict):
        raise BridgeClientError("Мост вернул ответ без результата разбора result")
    return data


def propose_tree_import(settings: BridgeSettings, payload: dict,
                        client: httpx.Client | None = None) -> dict:
    if not settings.complete:
        raise BridgeClientError("Мост выключен или не настроен администратором")
    timeout = httpx.Timeout(settings.proposal_timeout_seconds, connect=5.0)
    try:
        with _client(timeout, client) as http:
            response = http.post(f"{settings.url}/v1/tree-import", json=payload,
                                 headers=_headers(settings))
    except httpx.HTTPError as exc:
        raise BridgeClientError("Мост недоступен или превышено время ожидания") from exc
    if response.status_code != 200:
        raise BridgeClientError(f"Мост вернул HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError as exc:
        raise BridgeClientError("Мост вернул невалидный JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("suggested_options"), dict):
        raise BridgeClientError("Мост вернул ответ без suggested_options")
    return data
