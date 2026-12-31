"""Конфигурация приложения (pydantic-settings).

Прод-контур (Docker): PostgreSQL + MinIO.
Локальный контур: SQLite + файловое хранилище (по умолчанию).
"""
from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, computed_field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent  # backend/
ROOT_DIR = BASE_DIR.parent                          # корень репозитория

# Известные «заглушки» SECRET_KEY из примеров/дефолтов репозитория.
# В production-контуре такая подпись JWT недопустима (см. _check_secrets).
INSECURE_SECRET_KEYS = frozenset({
    "veles-dev-secret-change-me",
    "change-me",
    "secret",
    "changeme",
})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT_DIR / ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    # --- общее ---
    app_name: str = "ВелесстройМонтаж · Система учёта строительных работ"
    app_version: str = "1.10.1"
    environment: str = "production"          # production | development
    secret_key: str = "veles-dev-secret-change-me"
    access_token_ttl_minutes: int = 480      # смена + запас (было 720)
    algorithm: str = "HS256"
    # Двухфакторная аутентификация (TOTP): добровольна по умолчанию.
    # require_2fa_roles — роли через запятую (например, "admin,manager"), для которых
    # при входе требуется обязательная привязка 2FA перед выдачей полного токена.
    totp_issuer: str = "VelesStroyMontazh"
    totp_challenge_ttl_minutes: int = 5
    totp_max_attempts: int = 5
    totp_rate_window_seconds: int = 300
    require_2fa_roles: str = ""
    # false — токен НЕ принимается из query-параметра ?token=.
    # Скачивание файлов (Excel/PDF) во фронтенде идёт через fetch + Blob,
    # заголовок Authorization не попадает в access-логи nginx и историю браузера.
    allow_query_token: bool = False

    # --- виртуальный помощник: LLM-слой (этап 1-LLM, docs/AI_ASSISTANT.md) ---
    # off  — «вопросы к данным» выключены (только детерминированное ядро);
    # stub — шаблонные ответы из детерминированного слоя, без модели
    #        (демо-стенд, тесты UI);
    # on   — локальный Ollama-совместимый API (on-prem only, внешних API нет).
    assistant_llm: str = "off"
    assistant_llm_url: str = "http://127.0.0.1:11434"
    assistant_llm_model: str = "qwen3:4b"
    assistant_llm_timeout: int = 30
    # автозапуск Ollama-сайдкара при старте приложения (app/ollama_autostart.py):
    # если API на assistant_llm_url уже отвечает — ничего не запускается.
    assistant_llm_autostart: bool = False
    ollama_bin: str = "ollama"               # путь к бинарю (или имя в PATH)
    ollama_autostart_wait: int = 15          # секунд ожидания готовности serve
    assistant_llm_autopull: bool = False     # фоново `ollama pull`, если модели нет

    # --- черновики переводов справочников: off | glossary | ollama ---
    catalog_translation_drafts: Literal["off", "glossary", "ollama"] = "off"

    # --- проактивные напоминания помощника (этап 3) ---
    assistant_reminders_on: bool = True       # глобальный выключатель рассылки
    assistant_reminder_daily_cap: int = 5     # лимит напоминаний на пользователя в сутки

    # --- БД ---
    database_url: str = f"sqlite:///{BASE_DIR / 'data' / 'veles.db'}"
    db_echo: bool = False
    # 0 — схема создаётся автоматически (Base.metadata.create_all), как раньше;
    # 1 — схема управляется Alembic (при старте применяется alembic upgrade head).
    use_alembic: bool = False

    # --- очереди задач (Celery) ---
    redis_url: str = "redis://127.0.0.1:6379/0"
    # 1 — Redis используется как брокер Celery (compose: сервисы redis+worker);
    # 0 — брокер не задействован (одиночный сервер), проверка /health пропускается.
    redis_enabled: bool = False
    # 1 — задачи выполняются синхронно в процессе API (тесты, разработка без Redis)
    celery_task_always_eager: bool = False

    # --- каталог фоновых выгрузок (файлы задач экспорта) ---
    exports_dir: str = str(BASE_DIR / "data" / "exports")

    # --- электронная подпись ---
    # simple | gosuslugi | cryptopro (последние два — каркасы, см. signature_provider.py)
    signature_provider: str = "simple"

    # --- мониторинг ---
    sentry_dsn: str = ""            # пусто — Sentry не инициализируется
    telegram_bot_token: str = ""    # для scripts/telegram_alert.py и бота фотофиксации
    telegram_chat_id: str = ""

    # --- хранилище файлов (архив фото) ---
    storage_backend: str = "filesystem"      # filesystem | minio
    storage_dir: str = str(BASE_DIR / "data" / "storage")
    minio_endpoint: str = "minio:9000"
    minio_access_key: str = "veles"
    minio_secret_key: str = "veles-secret-key"
    minio_bucket: str = "veles"
    minio_secure: bool = False

    # --- фронтенд (раздача собранного SPA) ---
    frontend_dist: str = str(ROOT_DIR / "frontend" / "dist")

    # --- данные ---
    demo_data: bool = False                  # DEMO_DATA=1 — операционные демо-данные
    # DEMO_USERS=1 (по умолчанию) — сиды создают демо-учётки (пароль demo123).
    # В проде DEMO_USERS=0: создаётся только админ со случайным паролем и
    # принудительной сменой при первом входе (см. app/seed.py bootstrap_admin).
    demo_users: bool = True
    # RUN_SCHEDULER=0 отключает встроенный планировщик рассылок в API-процессе
    # (для отдельного юнита deploy/veles-scheduler.service или нескольких воркеров)
    run_scheduler: bool = True
    imports_dir: str = str(BASE_DIR / "imports")
    max_upload_mb: int = 10                  # фотофиксация ≤ 10 МБ (архив)

    # --- отчётность / дедлайны (docs/DAILY_REPORT.md) ---
    day_shift_deadline: str = "08:30"        # отчёт за ночную смену
    night_shift_deadline: str = "20:00"      # отчёт за дневную смену
    rollcall_timezone: str = "Asia/Barnaul"
    rollcall_day_deadline: str = "09:00"
    rollcall_night_deadline: str = "21:00"
    # нормативная длительность смены, часов (SHIFT_HOURS). Перекличка больше не
    # показывает столбцы «Часы»/«Работа»: система ПОМНИТ этот норматив и сама
    # применяет его в расчётах (табель, своды, выгрузки) для вышедших на смену.
    shift_hours: float = Field(default=10.0, ge=0, le=24)
    report_mail_from: str = "noreply@velesstroy.local"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""

    # --- безопасность: перебор паролей (этап B) ---
    # LOGIN_RATE_LIMIT=0 отключает ограничение (например, для нагрузочных тестов)
    login_rate_limit: bool = True
    login_max_attempts: int = 10        # неудачных попыток на учётку за окно
    login_ip_max_attempts: int = 100    # неудачных попыток на IP за окно
    login_lockout_minutes: int = 15     # окно блокировки, минут

    # --- наблюдаемость (этап B) ---
    # LOG_JSON=1 — структурированные JSON-логи c request_id (journalctl | jq)
    log_json: bool = False
    client_error_rate_limit: int = 10   # телеметрия SPA: сообщений в минуту с IP

    # --- CORS ---
    # Пусто — same-origin (SPA раздаётся этим же приложением), заголовок
    # Access-Control-Allow-Origin не выдаётся вовсе. "*" вместе с
    # allow_credentials запрещён спецификацией и в production недопустим:
    # укажите явный список, например CORS_ORIGINS=https://app.anatolydolganov.ru
    cors_origins: str = ""

    # --- документация API (Swagger/ReDoc/OpenAPI) ---
    # В production выключена по умолчанию: схема раскрывает контракт приватного
    # API и упрощает разведку. DEV_DOCS=1 — включить на дев-стенде.
    dev_docs: bool = False

    # --- /metrics и /healthz: сетевой доступ ---
    # Prometheus скрейпит метрики внутри docker-сети / с localhost, поэтому
    # наружу метрики отдаются только перечисленным IP (CIDR через запятую).
    # Пусто = только loopback (127.0.0.1/8, ::1/128).
    metrics_allow_cidrs: str = ""
    # true — разрешить /metrics без авторизации любому (не рекомендуется;
    # метрики содержат версии ПО и структуру эндпоинтов)
    metrics_public: bool = False

    # --- пароли (этап безопасности 2026-12) ---
    password_min_length: int = 8             # для новых паролей и создания пользователей
    password_block_common: bool = True       # отклонять распространённые пароли (demo123, admin123…)

    @model_validator(mode="after")
    def _check_secrets(self) -> "Settings":
        """Защита от деплоя с дефолтными секретами (аудит кибербезопасности).

        Исключение — тестовый контур (VELES_TEST_MODE=1 в scripts/run_tests.sh):
        там допустимы демо-секреты и короткие пароли.
        """
        log = logging.getLogger("veles.config")
        insecure = self.secret_key in INSECURE_SECRET_KEYS or len(self.secret_key) < 32
        if self.environment == "production" and insecure and not self.test_mode:
            raise RuntimeError(
                "SECRET_KEY: production-запуск с дефолтным/коротким секретом запрещён. "
                "Сгенерируйте ключ: `openssl rand -hex 32` и задайте SECRET_KEY в .env "
                "(или ENVIRONMENT=development для локальной разработки)."
            )
        if insecure:
            log.warning("SECRET_KEY выглядит как development-заглушка — "
                        "для production обязательно замените его (openssl rand -hex 32)")
        if (self.storage_backend == "minio" and self.minio_secret_key == "veles-secret-key"
                and not self.test_mode):
            log.warning("MINIO_SECRET_KEY не изменён из примера — замените перед продакшеном")
        return self

    # --- автозаполнение погоды (открытый источник Open-Meteo, без ключа) ---
    # Место выполнения работ: Аэровокзальный комплекс «Аэропорт Горно-Алтайск»,
    # с. Майма (Республика Алтай). Координаты площадки — аэропорт/Майма.
    weather_auto: bool = True                # WEATHER_AUTO=0 — только ручной ввод
    weather_lat: float = 51.9049             # аэропорт Горно-Алтайск (с. Майма)
    weather_lon: float = 85.8882
    weather_place: str = "с. Майма (Аэропорт Горно-Алтайск)"
    weather_timezone: str = "Asia/Barnaul"   # часовой пояс площадки (UTC+7)
    weather_timeout: int = 6                 # секунд на запрос к открытому API

    @computed_field  # служебный флаг: тестовый контур (VELES_TEST_MODE=1)
    @property
    def test_mode(self) -> bool:
        return self.environment == "test" or os.environ.get("VELES_TEST_MODE") == "1"

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def ensure_dirs(self) -> None:
        Path(self.storage_dir).mkdir(parents=True, exist_ok=True)
        if self.database_url.startswith("sqlite"):
            Path(self.database_url.split("sqlite:///")[-1]).parent.mkdir(
                parents=True, exist_ok=True
            )


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.ensure_dirs()
    return s


settings = get_settings()
