"""Pydantic-схемы запросов (ответы сериализуются вручную — см. app/deps.py)."""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SHIFT = Literal["day", "night"]
LANGS = Literal["ru", "sr", "kk", "uz", "tg", "ky"]

# --- политика паролей (аудит кибербезопасности, 2026-12) ---------------------- #
# Распространённые/предсказуемые пароли этого проекта и типовые словари.
COMMON_PASSWORDS = frozenset({
    "demo123", "admin123", "password", "passw0rd", "123456", "12345678",
    "qwerty", "qwerty123", "111111", "123123", "admin", "administrator",
    "letmein", "iloveyou", "abc123", "monkey", "dragon", "sunshine",
    "princess", "football", "welcome", "login", "master", "hello",
    "veles123", "velesstroy", "change-me", "changeme", "secret",
})


def validate_password_strength(raw: str, *, min_length: int | None = None) -> str:
    """Минимальная стойкость пароля: длина, разнообразие, чёрный список.

    В тестовом контуре (VELES_TEST_MODE=1) проверки ослаблены — наборы
    scripts/tests работают с короткими демо-паролями.
    """
    from .config import settings

    if settings.test_mode:
        return raw
    length = min_length or settings.password_min_length
    if len(raw) < length:
        raise ValueError(f"Пароль должен быть не короче {length} символов")
    if settings.password_block_common:
        norm = re.sub(r"[\s_\-\.]+", "", raw.lower())
        if norm in COMMON_PASSWORDS or raw.lower() in COMMON_PASSWORDS:
            raise ValueError("Пароль слишком распространён — используйте уникальный")
        # пароль не должен совпадать с частыми «имя+число» схемами
        if re.fullmatch(r"(?:password|passwd|qwerty|admin|user|veles)\d{1,6}",
                        raw.lower()):
            raise ValueError("Пароль слишком предсказуем — используйте уникальный")
    classes = sum(bool(re.search(p, raw)) for p in (
        r"[a-zA-Zа-яА-ЯёЁ]", r"\d", r"[^a-zA-Zа-яА-ЯёЁ\d\s]"))
    if classes < 2:
        raise ValueError("Пароль должен содержать минимум два типа символов "
                         "(буквы, цифры, спецсимволы)")
    return raw


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- авторизация ------------------------------------------------------------ #
class LoginIn(BaseModel):
    username: str
    password: str
    language: LANGS | None = None


class TwoFactorChallengeIn(BaseModel):
    challenge_token: str = Field(min_length=10, max_length=4096)
    code: str = Field(min_length=4, max_length=32)


class TwoFactorSetupIn(BaseModel):
    challenge_token: str | None = Field(default=None, max_length=4096)


class TwoFactorEnableIn(BaseModel):
    code: str = Field(min_length=4, max_length=32)
    challenge_token: str | None = Field(default=None, max_length=4096)


class TwoFactorDisableIn(BaseModel):
    password: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=4, max_length=32)


class ProfileIn(BaseModel):
    full_name: str | None = None
    language: LANGS | None = None
    ui_mode: Literal["simple", "detailed"] | None = None
    theme: Literal["light", "dark"] | None = None
    phone: str | None = None
    email: str | None = None


class PasswordIn(BaseModel):
    current_password: str = ""
    new_password: str = Field(min_length=6, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _strong(cls, v: str) -> str:
        return validate_password_strength(v)


class UserCodeLetterModel(BaseModel):
    code_letter: str | None = None

    @field_validator("code_letter", mode="before")
    @classmethod
    def _validate_code_letter(cls, value):
        from .services.staff_codes import normalize_code_letter
        return normalize_code_letter(value)


class UserIn(UserCodeLetterModel):
    username: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=6, max_length=128)
    full_name: str
    role: str = Field(min_length=2, max_length=16)
    position: str | None = None
    organization_id: int | None = None
    worker_id: int | None = None
    section_id: int | None = None
    language: LANGS = "ru"
    ui_mode: Literal["simple", "detailed"] = "simple"
    code: str | None = None          # шифр для формы «Отчёт за смену»
    is_shop_foreman: bool | None = None
    code_series: int | None = Field(default=None, ge=1, le=7)
    phone: str | None = None
    email: str | None = None

    @field_validator("password")
    @classmethod
    def _strong(cls, v: str) -> str:
        return validate_password_strength(v)


class UserPatch(UserCodeLetterModel):
    full_name: str | None = None
    role: str | None = Field(default=None, min_length=2, max_length=16)
    position: str | None = None
    organization_id: int | None = None
    worker_id: int | None = None
    section_id: int | None = None
    language: LANGS | None = None
    ui_mode: Literal["simple", "detailed"] | None = None
    code: str | None = None
    is_shop_foreman: bool | None = None
    phone: str | None = None
    email: str | None = None
    is_active: bool | None = None


class ResetPasswordIn(BaseModel):
    new_password: str = Field(min_length=6, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _strong(cls, v: str) -> str:
        return validate_password_strength(v)


# --- справочники ------------------------------------------------------------ #
class RefIn(BaseModel):
    """Универсальная схема CRUD справочника (поля проверяются по реестру)."""

    data: dict[str, Any] = Field(default_factory=dict)


class ZoneIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    parent_id: int | None = None
    code: str | None = None
    kind: str | None = None
    sort_order: int = 0


class SiteUpdateIn(BaseModel):
    """Паспорт площадки: частичное обновление (только администратор)."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    code: str | None = Field(default=None, max_length=32)
    address: str | None = Field(default=None, max_length=255)
    customer: str | None = Field(default=None, max_length=255)
    general_contractor: str | None = Field(default=None, max_length=255)
    start_date: date | None = None
    end_date: date | None = None
    description: str | None = None
    is_active: bool | None = None


class SectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    code: str | None = None
    zone_id: int | None = None
    is_subobject: bool = False
    sort_order: int = 0
    is_active: bool = True


class AlbumIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    name: str | None = None
    section_id: int | None = None
    former_codes: list[str] | None = None
    kind: str | None = None
    issued_at: date | None = None
    sort_order: int = 0
    is_active: bool = True


class AlbumWorkItemIn(BaseModel):
    """Позиция ведомости объёмов работ альбома РД."""

    construction_id: int | None = None
    work_type_id: int
    unit_id: int | None = None
    planned_volume: float = 0.0
    note: str | None = None
    sort_order: int = 0
    is_active: bool = True
    location_id: int | None = None


class AlbumReferenceIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    code: str | None = Field(default=None, max_length=32)
    unit_id: int


class AlbumWorkCreate(AlbumWorkItemIn):
    work_type_id: int | None = None
    reference: AlbumReferenceIn | None = None


# --- место выполнения работ / бетон ----------------------------------------- #
class ConcreteWorkIn(BaseModel):
    structure_id: int | None = None
    fact_id: int | None = None
    volume: float = Field(gt=0)
    work_date: date | None = None


# --- факты ------------------------------------------------------------------ #
class FactMachineryIn(BaseModel):
    machinery_id: int
    hours_work: float = Field(default=0, ge=0, le=24)
    hours_idle: float = Field(default=0, ge=0, le=24)
    idle_reason: str | None = None
    driver_id: int | None = None
    note: str | None = None


class FactWorkerIn(BaseModel):
    worker_id: int
    hours: float = Field(default=0, ge=0, le=24)
    attendance: Literal["present", "absent", "sick", "leave"] = "present"
    note: str | None = None


class FactMaterialIn(BaseModel):
    material_id: int | None = None
    material_type_id: int | None = None
    quantity: float = Field(default=0, ge=0)
    unit_id: int | None = None
    note: str | None = None


class FactRebarIn(BaseModel):
    position_id: int | None = None
    count: float = Field(default=0, ge=0)          # штуки
    length: float | None = Field(default=None, ge=0)
    weight_per_meter: float | None = Field(default=None, ge=0)
    weight: float | None = Field(default=None, ge=0)   # может прийти в кг — пересчитаем


class FactIn(BaseModel):
    construction_id: int | None = None
    location_id: int | None = None
    work_type_id: int
    fact_date: date | None = None
    shift: SHIFT = "day"
    section_id: int | None = None
    album_id: int | None = None
    zone_id: int | None = None
    project_id: int | None = None
    volume: float = Field(default=0, ge=0)
    planned_volume: float | None = None
    percent: float | None = Field(default=None, ge=0, le=1000)
    status: Literal["in_progress", "done", "accepted", "rejected"] = "in_progress"
    is_hidden: bool | None = None
    weather: str | None = None
    temperature: float | None = None
    deviation_reason: str | None = None
    description: str | None = None
    client_uid: str | None = None
    machinery: list[FactMachineryIn] = Field(default_factory=list)
    workers: list[FactWorkerIn] = Field(default_factory=list)
    materials: list[FactMaterialIn] = Field(default_factory=list)
    rebar_items: list[FactRebarIn] = Field(default_factory=list)

    @field_validator("deviation_reason")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v


class SyncIn(BaseModel):
    """Офлайн-очередь PWA: пакет фактов с client_uid (дедупликация)."""

    facts: list[FactIn] = Field(default_factory=list)
    shop_records: list[dict[str, Any]] = Field(default_factory=list)


# --- ежедневный отчёт ------------------------------------------------------- #
class RollcallItemIn(BaseModel):
    worker_id: int
    present: bool = True
    absence_reason: str | None = None
    section_id: int | None = None
    album_id: int | None = None
    zone_id: int | None = None
    hours: float | None = Field(default=None, ge=0, le=24)
    note: str | None = None


class RollcallIn(BaseModel):
    day: date | None = None          # дата смены (по умолчанию — сегодня)
    shift: SHIFT = "day"
    weather: str | None = None
    temperature_min: float | None = None
    temperature_max: float | None = None
    wind: float | None = None
    section_id: int | None = None
    album_id: int | None = None
    brigade: list[RollcallItemIn] = Field(default_factory=list)
    note: str | None = None


class ReportPatch(BaseModel):
    rollcall_front: str | None = Field(default=None, max_length=4000)
    location_id: int | None = None
    zone_id: int | None = None
    shift: SHIFT | None = None
    section_id: int | None = None
    album_id: int | None = None
    weather: str | None = None
    temperature_min: float | None = None
    temperature_max: float | None = None
    wind: float | None = None
    project_id: int | None = None
    contract_id: int | None = None
    note: str | None = None


class WorkItemIn(BaseModel):
    construction_id: int | None = None
    location_id: int | None = None
    inherits_place: bool | None = None
    work_type_id: int | None = None
    manual_name: str | None = Field(default=None, max_length=255)
    manual_unit_id: int | None = None
    fact_id: int | None = None
    section_id: int | None = None
    album_id: int | None = None
    zone_id: int | None = None
    volume: float = Field(default=0, ge=0)
    planned_volume: float | None = None
    percent: float | None = None
    status: Literal["in_progress", "done", "accepted", "rejected"] = "in_progress"
    is_hidden: bool | None = None
    deviation_reason: str | None = None
    description: str | None = None
    hours: float | None = Field(default=None, ge=0, le=24)
    sort_order: int | None = None
    rebar_items: list[FactRebarIn] = Field(default_factory=list)
    clear_rebar_items: bool = False  # PATCH: explicit removal; legacy empty lists are no-ops
    workers: list[FactWorkerIn] = Field(default_factory=list)


class FactPatch(BaseModel):
    """Частичная правка факта (PATCH): незаполненные поля не трогаем."""

    construction_id: int | None = None
    location_id: int | None = None
    work_type_id: int | None = None
    fact_date: date | None = None
    shift: SHIFT | None = None
    section_id: int | None = None
    album_id: int | None = None
    zone_id: int | None = None
    project_id: int | None = None
    volume: float | None = Field(default=None, ge=0)
    planned_volume: float | None = None
    percent: float | None = Field(default=None, ge=0, le=1000)
    status: Literal["in_progress", "done", "accepted", "rejected"] | None = None
    is_hidden: bool | None = None
    weather: str | None = None
    temperature: float | None = None
    deviation_reason: str | None = None
    description: str | None = None
    machinery: list[FactMachineryIn] | None = None
    workers: list[FactWorkerIn] | None = None
    materials: list[FactMaterialIn] | None = None
    rebar_items: list[FactRebarIn] | None = None


class RollcallPatch(BaseModel):
    inherits_place: bool | None = None
    present: bool | None = None
    absence_reason: str | None = None
    hours: float | None = Field(default=None, ge=0, le=24)
    section_id: int | None = None
    album_id: int | None = None
    zone_id: int | None = None
    work_item_id: int | None = None
    note: str | None = None


class MachineryItemIn(BaseModel):
    machinery_id: int
    hours_work: float = Field(default=0, ge=0, le=24)
    hours_idle: float = Field(default=0, ge=0, le=24)
    idle_reason: str | None = None
    driver_id: int | None = None
    note: str | None = None


class MaterialItemIn(BaseModel):
    construction_id: int | None = None
    location_id: int | None = None
    work_item_id: int | None = None
    material_id: int | None = None
    material_type_id: int | None = None
    quantity: float = Field(default=0, ge=0)
    unit_id: int | None = None
    note: str | None = None
    # ручная запись материала прорабом, если его нет в базе «Материалы»
    manual_name: str | None = Field(default=None, max_length=255)


class SignIn(BaseModel):
    full_name: str | None = None       # по умолчанию — ФИО из профиля
    note: str | None = None


class ReturnIn(BaseModel):
    reason: str = Field(min_length=3, max_length=2000)


class WorkerQuickIn(BaseModel):
    """Быстрое добавление нового сотрудника в базу прямо из подбора бригады."""

    full_name: str = Field(min_length=3, max_length=255)
    position: str | None = None
    speciality: str | None = None
    organization: str | None = None
    personnel_number: str | None = None
    phone: str | None = None


# --- цех -------------------------------------------------------------------- #
class ShopRecordIn(BaseModel):
    record_date: date | None = None
    position_id: int | None = None
    count: float = Field(default=0, ge=0)
    length: float | None = Field(default=None, ge=0)
    weight_per_meter: float | None = Field(default=None, ge=0)
    brigade: str | None = None
    shift: SHIFT | None = None
    note: str | None = None
    client_uid: str | None = None


# --- центр отчётов ---------------------------------------------------------- #
class ReportRunIn(BaseModel):
    filters: dict[str, Any] = Field(default_factory=dict)
    groupings: list[str] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
    search: str | None = None
    limit: int | None = Field(default=None, ge=1, le=100000)


class TemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    report_code: str
    config: dict[str, Any] = Field(default_factory=dict)
    is_shared: bool = False


class ScheduleIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    report_code: str
    config: dict[str, Any] = Field(default_factory=dict)
    frequency: Literal["daily", "weekly"] = "daily"
    weekday: int | None = Field(default=None, ge=0, le=6)
    time: str = "08:00"
    recipients: list[str] = Field(default_factory=list)
    roles: list[str] = Field(default_factory=list)
    formats: list[Literal["xlsx", "csv", "pdf"]] = Field(default_factory=lambda: ["xlsx"])
    is_active: bool = True


# --- импорт Excel ----------------------------------------------------------- #
class ImportApplyIn(BaseModel):
    resource: str
    mode: Literal["skip", "update", "delete"] = "skip"
    # сопоставление колонок: заголовки (mapping) или их индексы (mapping_indexes)
    mapping: dict[str, str | int] = Field(default_factory=dict)
    rows: list[dict[str, Any]] = Field(default_factory=list)
