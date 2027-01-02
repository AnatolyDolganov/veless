"""Конфигурация сервиса моста. Все чувствительные данные задаются переменными окружения."""
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class BridgeConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BRIDGE_", extra="ignore", populate_by_name=True)

    host: str = "127.0.0.1"
    port: int = 18791
    token: str = ""
    token_file: str = ""
    workdir: Path = Path("./jobs")

    node_bin: str = "node"
    openclaw_entry: str = ""
    agent_id: str = "doc-analyzer"
    model: str = "zai/glm-4.5-flash"
    # Резервные модели (через запятую, BRIDGE_MODEL_FALLBACKS) на случай 429/перегрузки primary.
    model_fallbacks: str = "cloudflare/@cf/openai/gpt-oss-120b,sandbase/deepseek/deepseek-v4.1-flash:free,zai/glm-4.5-flash"
    # Уровень рассуждения для моделей Z.AI и др. (при thinking=off glm-4.7-flash иногда печатает XML tool-теги текстом).
    # Пустая строка (BRIDGE_THINKING="") — не передавать флаг --thinking.
    thinking: str = "low"
    per_model_timeout: int = 150
    agent_budget_seconds: int = 360
    default_timeout: int = 1200
    proposal_timeout: int = 900
    max_concurrent_jobs: int = 2
    job_retention_hours: int = 24

    @model_validator(mode="after")
    def _validate(self):
        if self.host not in ("127.0.0.1", "localhost"):
            raise ValueError("Мост может слушать только loopback (127.0.0.1 или localhost)")
        if not self.token and self.token_file:
            path = Path(self.token_file)
            if path.is_file():
                self.token = path.read_text(encoding="utf-8").strip()
        if not self.token:
            raise ValueError("Токен моста обязателен: задайте BRIDGE_TOKEN или BRIDGE_TOKEN_FILE")
        self.workdir = Path(self.workdir).expanduser().resolve()
        self.workdir.mkdir(parents=True, exist_ok=True)
        return self
