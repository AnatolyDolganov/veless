"""Модель данных системы учёта строительных работ «ВелесстройМонтаж».

Разделы:
  1. Справочники и персонал
  2. Структура объекта (зоны, места выполнения работ, альбомы РД)
  3. Работы, материалы, техника
  4. Арматура: свод позиций, журнал цеха
  5. Факт выполнения работ
  6. Ежедневный отчёт прораба (перекличка → дозаполнение → подпись)
  7. Уведомления, аудит, архив фото
  8. Центр отчётов (шаблоны, расписания, рассылка)

Полное описание логики отчёта — docs/DAILY_REPORT.md, модель данных и
обоснования — docs/ARCHITECTURE.md.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    and_,
    case,
    cast,
    event,
    func,
    or_,
    select,
    text,
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column, relationship, column_property

from .config import settings
from .database import Base


def utcnow() -> datetime:
    """Наивный UTC — единый формат времени в БД."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


# --------------------------------------------------------------------------- #
# 1. Справочники и персонал
# --------------------------------------------------------------------------- #
class DisplayBranding(Base):
    """Names shown on the login screen and in the application shell."""
    __tablename__ = "display_branding"
    __table_args__ = (CheckConstraint("id = 1", name="ck_display_branding_singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    short_title: Mapped[str] = mapped_column(String(255), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)


class Organization(Base):
    """Организация: генподряд + субподрядчики (4 по базе персонала)."""

    __tablename__ = "organizations"
    # оптимистичная блокировка (этап B): клиент в PATCH передаёт известную ему
    # версию; несовпадение → 409 «изменено другим пользователем»
    version: Mapped[int] = mapped_column(Integer, default=0,
                                         server_default=text("0"), nullable=False)
    # delta-синхронизация справочников (этап C): GET ?since=... вернёт только
    # записи, изменённые после указанной метки времени
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow,
                                                        onupdate=utcnow)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    inn: Mapped[str | None] = mapped_column(String(32))
    code_prefix: Mapped[str | None] = mapped_column(String(24))
    kind: Mapped[str] = mapped_column(String(16), default="subcontractor")  # general | subcontractor
    contact: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Position(Base):
    """Должность (штатная база персонала: «Фактическая должность»)."""

    __tablename__ = "positions"
    # оптимистичная блокировка (этап B): клиент в PATCH передаёт известную ему
    # версию; несовпадение → 409 «изменено другим пользователем»
    version: Mapped[int] = mapped_column(Integer, default=0,
                                         server_default=text("0"), nullable=False)
    # delta-синхронизация справочников (этап C): GET ?since=... вернёт только
    # записи, изменённые после указанной метки времени
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow,
                                                        onupdate=utcnow)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    kind: Mapped[str] = mapped_column(String(16), default="worker")  # worker | itr
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class UserCodeSequence(Base):
    """Last issued number by organization prefix and position series."""
    __tablename__ = "user_code_sequences"

    code_prefix: Mapped[str] = mapped_column(String(24), primary_key=True)
    series: Mapped[int] = mapped_column(Integer, primary_key=True)
    last_number: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class Speciality(Base):
    """Рабочая специальность (15 в базе персонала)."""

    __tablename__ = "specialities"
    # оптимистичная блокировка (этап B): клиент в PATCH передаёт известную ему
    # версию; несовпадение → 409 «изменено другим пользователем»
    version: Mapped[int] = mapped_column(Integer, default=0,
                                         server_default=text("0"), nullable=False)
    # delta-синхронизация справочников (этап C): GET ?since=... вернёт только
    # записи, изменённые после указанной метки времени
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow,
                                                        onupdate=utcnow)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    code: Mapped[str | None] = mapped_column(String(32))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Worker(Base):
    """Сотрудник. База загружается из imports/staff_workers.xlsx (652 чел.)."""

    __tablename__ = "workers"
    # оптимистичная блокировка (этап B): клиент в PATCH передаёт известную ему
    # версию; несовпадение → 409 «изменено другим пользователем»
    version: Mapped[int] = mapped_column(Integer, default=0,
                                         server_default=text("0"), nullable=False)
    # delta-синхронизация справочников (этап C): GET ?since=... вернёт только
    # записи, изменённые после указанной метки времени
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow,
                                                        onupdate=utcnow)

    id: Mapped[int] = mapped_column(primary_key=True)
    full_name: Mapped[str] = mapped_column(String(255), index=True)
    staff_kind: Mapped[str | None] = mapped_column(String(16))  # explicit itr; NULL uses legacy position type
    position_id: Mapped[int | None] = mapped_column(ForeignKey("positions.id"))
    speciality_id: Mapped[int | None] = mapped_column(ForeignKey("specialities.id"))
    organization_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id"))
    personnel_number: Mapped[str | None] = mapped_column(String(32), index=True)
    phone: Mapped[str | None] = mapped_column(String(32))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    source: Mapped[str] = mapped_column(String(16), default="import")  # import | manual
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    position: Mapped[Position | None] = relationship(lazy="joined")
    speciality: Mapped[Speciality | None] = relationship(lazy="joined")
    organization: Mapped[Organization | None] = relationship(lazy="joined")

    __table_args__ = (Index("ix_workers_active_name", "is_active", "full_name"),)


class User(Base):
    """Учётная запись. Прораб дополнительно привязан к работнику (бригада/табель)."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    full_name: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), index=True)  # foreman|engineer|manager|admin
    position: Mapped[str | None] = mapped_column(String(120))
    organization_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id"))
    worker_id: Mapped[int | None] = mapped_column(ForeignKey("workers.id"))
    section_id: Mapped[int | None] = mapped_column(ForeignKey("sections.id"))
    language: Mapped[str] = mapped_column(String(8), default="ru")  # ru|sr|kk|uz|tg|ky
    ui_mode: Mapped[str] = mapped_column(String(16), default="simple")  # simple | detailed
    theme: Mapped[str] = mapped_column(String(8), default="light")  # light | dark
    code: Mapped[str | None] = mapped_column(String(32), unique=True)  # шифр для «Отчёт за смену»
    is_shop_foreman: Mapped[bool | None] = mapped_column(Boolean)  # NULL: legacy ЦЕХ prefix
    phone: Mapped[str | None] = mapped_column(String(32))
    email: Mapped[str | None] = mapped_column(String(128))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # NULL is treated as false for databases upgraded by the legacy path.
    is_deleted: Mapped[bool | None] = mapped_column(Boolean, default=False)
    # принудительная смена пароля при первом входе (bootstrap-админ DEMO_USERS=0)
    must_change_password: Mapped[bool | None] = mapped_column(Boolean, default=False)
    # Nullable for databases upgraded through the legacy auto-migration path.
    token_version: Mapped[int | None] = mapped_column(Integer, default=0)
    # TOTP 2FA: секрет привязки (до enable хранит неподтверждённый секрет),
    # SHA-256 хеши одноразовых резервных кодов (JSON-список), последний использованный шаг.
    totp_secret: Mapped[str | None] = mapped_column(String(64))
    totp_enabled: Mapped[bool | None] = mapped_column(Boolean, default=False)
    totp_recovery_codes: Mapped[str | None] = mapped_column(Text)
    totp_last_step: Mapped[int | None] = mapped_column(Integer)
    assistant_reminders: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime)

    organization: Mapped[Organization | None] = relationship(lazy="joined")
    worker: Mapped[Worker | None] = relationship(lazy="joined")
    section: Mapped["Section | None"] = relationship(lazy="joined")


# --------------------------------------------------------------------------- #
# 2. Структура объекта
# --------------------------------------------------------------------------- #
class Site(Base):
    """Объект строительства (паспорт объекта с фото — фото в архиве)."""

    __tablename__ = "sites"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    code: Mapped[str | None] = mapped_column(String(32))
    address: Mapped[str | None] = mapped_column(String(255))
    customer: Mapped[str | None] = mapped_column(String(255))
    general_contractor: Mapped[str | None] = mapped_column(String(255))
    start_date: Mapped[datetime | None] = mapped_column(Date)
    end_date: Mapped[datetime | None] = mapped_column(Date)
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Project(Base):
    """Проект (4 демо-проекта аэровокзального комплекса)."""

    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    code: Mapped[str | None] = mapped_column(String(32))
    description: Mapped[str | None] = mapped_column(Text)
    start_date: Mapped[datetime | None] = mapped_column(Date)
    end_date: Mapped[datetime | None] = mapped_column(Date)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    site: Mapped[Site] = relationship(lazy="joined")

    __table_args__ = (UniqueConstraint("site_id", "name", name="uq_project_site_name"),)


class Contract(Base):
    """Договор. Финансовый учёт не ведётся — только справочные поля (по ТЗ)."""

    __tablename__ = "contracts"

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(64))
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"), index=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"))
    organization_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id"))
    subject: Mapped[str | None] = mapped_column(String(500))
    signed_at: Mapped[datetime | None] = mapped_column(Date)
    valid_until: Mapped[datetime | None] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    site: Mapped[Site] = relationship(lazy="joined")
    project: Mapped[Project | None] = relationship(lazy="joined")
    organization: Mapped[Organization | None] = relationship(lazy="joined")

    __table_args__ = (UniqueConstraint("site_id", "number", name="uq_contract_site_number"),)


class Zone(Base):
    """Дерево зон объекта (этап 2 — редактор дерева)."""

    __tablename__ = "zones"

    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"), index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("zones.id"))
    name: Mapped[str] = mapped_column(String(255))
    code: Mapped[str | None] = mapped_column(String(32))
    kind: Mapped[str | None] = mapped_column(String(32))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    children: Mapped[list[Zone]] = relationship(
        back_populates="parent", cascade="all, delete-orphan",
        foreign_keys="Zone.parent_id", order_by="Zone.sort_order",
    )
    parent: Mapped[Zone | None] = relationship(back_populates="children",
                                                foreign_keys="Zone.parent_id", remote_side=[id])


class Section(Base):
    """Секция / подобъект (секции 1–4 аэровокзального комплекса)."""

    __tablename__ = "sections"

    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"), index=True)
    zone_id: Mapped[int | None] = mapped_column(ForeignKey("zones.id"))
    name: Mapped[str] = mapped_column(String(120))
    code: Mapped[str | None] = mapped_column(String(32))
    is_subobject: Mapped[bool] = mapped_column(Boolean, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    zone: Mapped[Zone | None] = relationship(lazy="joined")

    __table_args__ = (UniqueConstraint("site_id", "name", name="uq_section_site_name"),)


class DrawingAlbum(Base):
    """Альбом РД с текущим и прежним шифром (КЖ-15.1 → КЖ-29…)."""

    __tablename__ = "drawing_albums"

    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"), index=True)
    section_id: Mapped[int | None] = mapped_column(ForeignKey("sections.id"))
    code: Mapped[str] = mapped_column(String(64))           # текущий шифр
    former_codes: Mapped[list | None] = mapped_column(JSON)  # прежние шифры
    name: Mapped[str | None] = mapped_column(String(255))
    kind: Mapped[str | None] = mapped_column(String(32))     # КЖ | КМ | АР …
    issued_at: Mapped[datetime | None] = mapped_column(Date)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    section: Mapped[Section | None] = relationship(lazy="joined")

    __table_args__ = (UniqueConstraint("site_id", "code", name="uq_album_site_code"),)


class AlbumProgressLayout(Base):
    """Shared progress view configured for one album."""

    __tablename__ = "album_progress_layouts"

    album_id: Mapped[int] = mapped_column(ForeignKey("drawing_albums.id", ondelete="CASCADE"), primary_key=True)
    columns: Mapped[list] = mapped_column(JSON)


class AlbumConstruction(Base):
    """A construction or a material specification group within one RD album."""

    __tablename__ = "album_constructions"

    id: Mapped[int] = mapped_column(primary_key=True)
    album_id: Mapped[int] = mapped_column(ForeignKey("drawing_albums.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(255))
    designation: Mapped[str] = mapped_column(String(64))
    designation_key: Mapped[str] = mapped_column(String(255))
    construction_type_id: Mapped[int | None] = mapped_column(ForeignKey("construction_types.id"), index=True)
    family_key: Mapped[str | None] = mapped_column(String(64), index=True)
    location_id: Mapped[int | None] = mapped_column(ForeignKey("work_locations.id"))
    is_group: Mapped[bool] = mapped_column(Boolean, default=False)

    construction_type: Mapped[ConstructionType | None] = relationship(lazy="selectin")

    __table_args__ = (UniqueConstraint("album_id", "designation_key", name="uq_album_construction_designation"),)


class AlbumConstructionMember(Base):
    __tablename__ = "album_construction_members"

    group_id: Mapped[int] = mapped_column(ForeignKey("album_constructions.id", ondelete="CASCADE"), primary_key=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("album_constructions.id", ondelete="CASCADE"), primary_key=True)


class AlbumWorkItem(Base):
    """Позиция ведомости объёмов работ альбома РД («набор работ» альбома).

    Факт определяется по альбому, виду работ и конструкции. Старые позиции
    без конструкции образуют отдельный разрез.
    """

    __tablename__ = "album_work_items"

    construction_id: Mapped[int | None] = mapped_column(ForeignKey("album_constructions.id"))
    construction: Mapped[AlbumConstruction | None] = relationship(lazy="joined")

    id: Mapped[int] = mapped_column(primary_key=True)
    album_id: Mapped[int] = mapped_column(ForeignKey("drawing_albums.id"), index=True)
    work_type_id: Mapped[int] = mapped_column(ForeignKey("work_types.id"))
    unit_id: Mapped[int | None] = mapped_column(ForeignKey("units.id"))  # иначе — единица вида работы
    planned_volume: Mapped[float] = mapped_column(Float, default=0.0)
    rd_sheet_sources: Mapped[list[dict] | None] = mapped_column(JSON(none_as_null=True))
    origin: Mapped[str] = mapped_column(String(16), server_default="manual")
    manual_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    location_id: Mapped[int | None] = mapped_column(ForeignKey("work_locations.id"), index=True)
    note: Mapped[str | None] = mapped_column(Text)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    album: Mapped[DrawingAlbum] = relationship(lazy="joined")
    work_type: Mapped[WorkType] = relationship(lazy="joined")
    unit: Mapped[Unit | None] = relationship(lazy="joined")

    __table_args__ = (
        UniqueConstraint("album_id", "work_type_id", "construction_id", name="uq_album_work_construction"),
        Index("uq_album_work_unscoped", "album_id", "work_type_id", unique=True,
              sqlite_where=text("construction_id IS NULL"), postgresql_where=text("construction_id IS NULL")),
    )


class AlbumMaterialItem(Base):
    __tablename__ = "album_material_items"

    construction_id: Mapped[int | None] = mapped_column(ForeignKey("album_constructions.id"))
    construction: Mapped[AlbumConstruction | None] = relationship(lazy="joined")

    id: Mapped[int] = mapped_column(primary_key=True)
    album_id: Mapped[int] = mapped_column(ForeignKey("drawing_albums.id", ondelete="CASCADE"))
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"))
    unit_id: Mapped[int] = mapped_column(ForeignKey("units.id"))
    planned_quantity: Mapped[float] = mapped_column(Float)
    origin: Mapped[str] = mapped_column(String(16), server_default="manual")
    manual_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    location_id: Mapped[int | None] = mapped_column(ForeignKey("work_locations.id"), index=True)
    note: Mapped[str | None] = mapped_column(Text)
    material: Mapped[Material] = relationship(lazy="joined")
    unit: Mapped[Unit] = relationship(lazy="joined")


    __table_args__ = (
        UniqueConstraint("album_id", "material_id", "construction_id", name="uq_album_material_construction"),
        Index("uq_album_material_unscoped", "album_id", "material_id", unique=True,
              sqlite_where=text("construction_id IS NULL"), postgresql_where=text("construction_id IS NULL")),
    )


class AlbumRdPublication(Base):
    """Import receipt and ownership pointers; plan quantities live in the album tables."""

    __tablename__ = "album_rd_publications"

    album_id: Mapped[int] = mapped_column(ForeignKey("drawing_albums.id", ondelete="CASCADE"), primary_key=True)
    cipher_norm: Mapped[str] = mapped_column(String(64), unique=True)
    file_sha256: Mapped[str] = mapped_column(String(64))
    revision: Mapped[str] = mapped_column(String(16))
    options: Mapped[dict] = mapped_column(JSON)
    managed: Mapped[list] = mapped_column(JSON)


class SiteCatalogWork(Base):
    __tablename__ = "site_catalog_works"

    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), primary_key=True)
    work_type_id: Mapped[int] = mapped_column(ForeignKey("work_types.id", ondelete="CASCADE"), primary_key=True)


class SiteCatalogMaterial(Base):
    __tablename__ = "site_catalog_materials"

    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), primary_key=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="CASCADE"), primary_key=True)


# --------------------------------------------------------------------------- #
# 3. Работы, материалы, техника
# --------------------------------------------------------------------------- #
class Unit(Base):
    __tablename__ = "units"
    # оптимистичная блокировка (этап B): клиент в PATCH передаёт известную ему
    # версию; несовпадение → 409 «изменено другим пользователем»
    version: Mapped[int] = mapped_column(Integer, default=0,
                                         server_default=text("0"), nullable=False)
    # delta-синхронизация справочников (этап C): GET ?since=... вернёт только
    # записи, изменённые после указанной метки времени
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow,
                                                        onupdate=utcnow)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(32), unique=True)   # м3, м2, т, кг, шт, м.п.
    code: Mapped[str | None] = mapped_column(String(16))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class WorkTypeCategory(Base):
    __tablename__ = "work_type_categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str | None] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(64), unique=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    requires_construction: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    version: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow,
                                                        onupdate=utcnow)


class WorkType(Base):
    """Вид работы. Флаги: скрытые работы (фото в архиве), армирование, цех."""

    __tablename__ = "work_types"
    # оптимистичная блокировка (этап B): клиент в PATCH передаёт известную ему
    # версию; несовпадение → 409 «изменено другим пользователем»
    version: Mapped[int] = mapped_column(Integer, default=0,
                                         server_default=text("0"), nullable=False)
    # delta-синхронизация справочников (этап C): GET ?since=... вернёт только
    # записи, изменённые после указанной метки времени
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow,
                                                        onupdate=utcnow)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    code: Mapped[str | None] = mapped_column(String(32), index=True)
    unit_id: Mapped[int | None] = mapped_column(ForeignKey("units.id"))
    category_id: Mapped[int | None] = mapped_column(ForeignKey("work_type_categories.id"), index=True)
    is_hidden: Mapped[bool] = mapped_column(Boolean, default=False)  # скрытые работы
    is_rebar: Mapped[bool] = mapped_column(Boolean, default=False)   # «Армирование»
    is_concrete: Mapped[bool] = mapped_column(Boolean, default=False)
    is_shop: Mapped[bool] = mapped_column(Boolean, default=False)    # «Изготовление арматурных деталей»
    norm_hours: Mapped[float | None] = mapped_column(Float)
    catalog_only: Mapped[bool | None] = mapped_column(Boolean)  # offered only on linked sites
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    unit: Mapped[Unit | None] = relationship(lazy="joined")
    category_ref: Mapped[WorkTypeCategory | None] = relationship(lazy="joined")

    @property
    def category(self) -> str | None:
        return self.category_ref.name if self.category_ref else None

    @property
    def requires_construction(self) -> bool:
        return bool(self.category_ref.requires_construction) if self.category_ref else False


class MaterialType(Base):
    __tablename__ = "material_types"
    # оптимистичная блокировка (этап B): клиент в PATCH передаёт известную ему
    # версию; несовпадение → 409 «изменено другим пользователем»
    version: Mapped[int] = mapped_column(Integer, default=0,
                                         server_default=text("0"), nullable=False)
    # delta-синхронизация справочников (этап C): GET ?since=... вернёт только
    # записи, изменённые после указанной метки времени
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow,
                                                        onupdate=utcnow)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)  # Арматура А500 Ø16 и т.д.
    is_rebar: Mapped[bool] = mapped_column(Boolean, default=False)
    diameter: Mapped[float | None] = mapped_column(Float)        # Ø, мм
    grade: Mapped[str | None] = mapped_column(String(16))        # А500 / А240
    weight_per_meter: Mapped[float | None] = mapped_column(Float)  # кг/м
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Material(Base):
    """Материал (движение материалов — этап 2)."""

    __tablename__ = "materials"
    # оптимистичная блокировка (этап B): клиент в PATCH передаёт известную ему
    # версию; несовпадение → 409 «изменено другим пользователем»
    version: Mapped[int] = mapped_column(Integer, default=0,
                                         server_default=text("0"), nullable=False)
    # delta-синхронизация справочников (этап C): GET ?since=... вернёт только
    # записи, изменённые после указанной метки времени
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow,
                                                        onupdate=utcnow)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    material_type_id: Mapped[int | None] = mapped_column(ForeignKey("material_types.id"))
    unit_id: Mapped[int | None] = mapped_column(ForeignKey("units.id"))
    code: Mapped[str | None] = mapped_column(String(32))
    catalog_only: Mapped[bool | None] = mapped_column(Boolean)  # offered only on linked sites
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    material_type: Mapped[MaterialType | None] = relationship(lazy="joined")
    unit: Mapped[Unit | None] = relationship(lazy="joined")

    __table_args__ = (UniqueConstraint("name", name="uq_material_name"),)


class MachineryType(Base):
    __tablename__ = "machinery_types"
    # оптимистичная блокировка (этап B): клиент в PATCH передаёт известную ему
    # версию; несовпадение → 409 «изменено другим пользователем»
    version: Mapped[int] = mapped_column(Integer, default=0,
                                         server_default=text("0"), nullable=False)
    # delta-синхронизация справочников (этап C): GET ?since=... вернёт только
    # записи, изменённые после указанной метки времени
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow,
                                                        onupdate=utcnow)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Machinery(Base):
    """Единица техники (12 в демо-парке)."""

    __tablename__ = "machinery"
    # оптимистичная блокировка (этап B): клиент в PATCH передаёт известную ему
    # версию; несовпадение → 409 «изменено другим пользователем»
    version: Mapped[int] = mapped_column(Integer, default=0,
                                         server_default=text("0"), nullable=False)
    # delta-синхронизация справочников (этап C): GET ?since=... вернёт только
    # записи, изменённые после указанной метки времени
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow,
                                                        onupdate=utcnow)

    id: Mapped[int] = mapped_column(primary_key=True)
    machinery_type_id: Mapped[int | None] = mapped_column(ForeignKey("machinery_types.id"))
    organization_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id"))
    plate_number: Mapped[str] = mapped_column(String(32), index=True)  # гос. номер
    model: Mapped[str | None] = mapped_column(String(120))
    inventory_number: Mapped[str | None] = mapped_column(String(32))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    machinery_type: Mapped[MachineryType | None] = relationship(lazy="joined")
    organization: Mapped[Organization | None] = relationship(lazy="joined")

    __table_args__ = (UniqueConstraint("plate_number", name="uq_machinery_plate"),)


# --------------------------------------------------------------------------- #
# 4. Арматура: свод позиций и журнал цеха
# --------------------------------------------------------------------------- #
class RebarPosition(Base):
    """Позиция свода армирования (2018 позиций, 18 альбомов РД).

    Вес позиции = total_count × length × weight_per_meter (кг).
    """

    __tablename__ = "rebar_positions"

    id: Mapped[int] = mapped_column(primary_key=True)
    album_id: Mapped[int | None] = mapped_column(ForeignKey("drawing_albums.id"), index=True)
    album_code: Mapped[str | None] = mapped_column(String(64), index=True)  # нормализованный шифр
    section_id: Mapped[int | None] = mapped_column(ForeignKey("sections.id"), index=True)
    construct: Mapped[str | None] = mapped_column(String(255))  # конструктив
    element: Mapped[str | None] = mapped_column(String(255))    # элемент
    position_no: Mapped[str | None] = mapped_column(String(32))  # позиция
    diameter: Mapped[float | None] = mapped_column(Float)       # Ø, мм
    grade: Mapped[str | None] = mapped_column(String(16))       # А500 / А240
    material_type_id: Mapped[int | None] = mapped_column(ForeignKey("material_types.id"))
    length: Mapped[float | None] = mapped_column(Float)         # длина, м
    count_per_unit: Mapped[float | None] = mapped_column(Float)  # шт на единицу
    total_count: Mapped[float | None] = mapped_column(Float)    # всего шт
    weight_per_meter: Mapped[float | None] = mapped_column(Float)
    planned_weight: Mapped[float] = mapped_column(Float, default=0.0)
    manufactured_weight: Mapped[float] = mapped_column(Float, default=0.0)  # изготовлено (цех)
    installed_weight: Mapped[float] = mapped_column(Float, default=0.0)     # смонтировано (линия)
    source: Mapped[str] = mapped_column(String(16), default="import")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    album: Mapped[DrawingAlbum | None] = relationship(lazy="joined")
    section: Mapped[Section | None] = relationship(lazy="joined")
    material_type: Mapped[MaterialType | None] = relationship(lazy="joined")

    __table_args__ = (
        Index("ix_rebar_key", "album_code", "construct", "element", "position_no", "diameter", "grade"),
    )

    @property
    def remaining_weight(self) -> float | None:
        if self.planned_weight is None:
            return None
        return round(self.planned_weight - self.installed_weight, 3)


class ShopRecord(Base):
    """Журнал изготовления арматурных изделий (лист «Цех», 503 записи).

    source='import' заменяются при перезагрузке файла; source='manual' сохраняются.
    """

    __tablename__ = "shop_records"

    id: Mapped[int] = mapped_column(primary_key=True)
    record_date: Mapped[datetime] = mapped_column(Date, index=True)
    position_id: Mapped[int | None] = mapped_column(ForeignKey("rebar_positions.id"), index=True)
    album_code: Mapped[str | None] = mapped_column(String(64), index=True)
    construct: Mapped[str | None] = mapped_column(String(255))
    element: Mapped[str | None] = mapped_column(String(255))
    position_no: Mapped[str | None] = mapped_column(String(32))
    diameter: Mapped[float | None] = mapped_column(Float)
    grade: Mapped[str | None] = mapped_column(String(16))
    material_type_id: Mapped[int | None] = mapped_column(ForeignKey("material_types.id"))
    count: Mapped[float] = mapped_column(Float, default=0.0)          # шт
    length: Mapped[float | None] = mapped_column(Float)               # м (при отклонении от свода)
    weight_per_meter: Mapped[float | None] = mapped_column(Float)     # кг/м (при отклонении)
    weight: Mapped[float] = mapped_column(Float, default=0.0)         # кг — считает сервер
    brigade: Mapped[str | None] = mapped_column(String(120))
    shift: Mapped[str | None] = mapped_column(String(8))
    source: Mapped[str] = mapped_column(String(16), default="import")  # import | manual
    linked: Mapped[bool] = mapped_column(Boolean, default=True)        # привязана к позиции свода
    note: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    client_uid: Mapped[str | None] = mapped_column(String(64), index=True)  # дедупликация офлайн-очереди

    position: Mapped[RebarPosition | None] = relationship(lazy="joined")
    created_by: Mapped[User | None] = relationship(lazy="joined")

    __table_args__ = (
        Index("ix_shop_date_creator", "record_date", "created_by_id"),
        UniqueConstraint("client_uid", name="uq_shop_client_uid"),
    )


# --------------------------------------------------------------------------- #
# 5. Факт выполнения работ
# --------------------------------------------------------------------------- #
class WorkPlan(Base):
    """Планирование работ (выдача сменных заданий)."""

    __tablename__ = "work_plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"))
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"))
    work_type_id: Mapped[int] = mapped_column(ForeignKey("work_types.id"))
    section_id: Mapped[int | None] = mapped_column(ForeignKey("sections.id"))
    album_id: Mapped[int | None] = mapped_column(ForeignKey("drawing_albums.id"))
    zone_id: Mapped[int | None] = mapped_column(ForeignKey("zones.id"))
    foreman_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    plan_date: Mapped[datetime] = mapped_column(Date, index=True)
    planned_volume: Mapped[float] = mapped_column(Float, default=0.0)
    location_id: Mapped[int | None] = mapped_column(ForeignKey("work_locations.id"), index=True)
    construction_id: Mapped[int | None] = mapped_column(ForeignKey("album_constructions.id"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="planned")  # planned|done|cancelled
    note: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    work_type: Mapped[WorkType] = relationship(lazy="joined")
    section: Mapped[Section | None] = relationship(lazy="joined")
    album: Mapped[DrawingAlbum | None] = relationship(lazy="joined")
    zone: Mapped[Zone | None] = relationship(lazy="joined")
    foreman: Mapped[User | None] = relationship(lazy="joined")
    location: Mapped["WorkLocation | None"] = relationship(lazy="selectin")
    construction: Mapped[AlbumConstruction | None] = relationship(lazy="selectin")


class WorkFact(Base):
    """Факт выполнения работы (форма 5.2–5.7)."""

    __tablename__ = "work_facts"

    construction_id: Mapped[int | None] = mapped_column(ForeignKey("album_constructions.id"))
    construction: Mapped[AlbumConstruction | None] = relationship(lazy="joined")
    location_id: Mapped[int | None] = mapped_column(ForeignKey("work_locations.id"), index=True)
    location: Mapped["WorkLocation | None"] = relationship(lazy="selectin")

    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"))
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"))
    contract_id: Mapped[int | None] = mapped_column(ForeignKey("contracts.id"))
    work_type_id: Mapped[int] = mapped_column(ForeignKey("work_types.id"))
    plan_id: Mapped[int | None] = mapped_column(ForeignKey("work_plans.id"))
    report_id: Mapped[int | None] = mapped_column(ForeignKey("shift_reports.id"), index=True)
    foreman_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    fact_date: Mapped[datetime] = mapped_column(Date, index=True)
    shift: Mapped[str] = mapped_column(String(8), default="day")     # day | night
    # место выполнения работ: секция и/или альбом РД
    section_id: Mapped[int | None] = mapped_column(ForeignKey("sections.id"), index=True)
    album_id: Mapped[int | None] = mapped_column(ForeignKey("drawing_albums.id"), index=True)
    zone_id: Mapped[int | None] = mapped_column(ForeignKey("zones.id"))
    volume: Mapped[float] = mapped_column(Float, default=0.0)        # объём факта
    planned_volume: Mapped[float | None] = mapped_column(Float)
    percent: Mapped[float | None] = mapped_column(Float)             # % выполнения/готовности
    status: Mapped[str] = mapped_column(String(24), default="in_progress")
    # in_progress | done | accepted | rejected
    is_hidden: Mapped[bool] = mapped_column(Boolean, default=False)  # скрытые работы
    weather: Mapped[str | None] = mapped_column(String(32))
    temperature: Mapped[float | None] = mapped_column(Float)
    deviation_reason: Mapped[str | None] = mapped_column(Text)       # примечание к объёму; историческое имя поля
    description: Mapped[str | None] = mapped_column(Text)
    is_auto: Mapped[bool] = mapped_column(Boolean, default=False)    # авто-факт из журнала цеха
    source: Mapped[str] = mapped_column(String(16), default="manual")  # manual|offline|auto
    client_uid: Mapped[str | None] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    work_type: Mapped[WorkType] = relationship(lazy="joined")
    section: Mapped[Section | None] = relationship(lazy="joined")
    album: Mapped[DrawingAlbum | None] = relationship(lazy="joined")
    zone: Mapped[Zone | None] = relationship(lazy="joined")
    project: Mapped[Project | None] = relationship(lazy="joined")
    foreman: Mapped[User] = relationship(lazy="joined")
    machinery: Mapped[list["FactMachinery"]] = relationship(
        back_populates="fact", cascade="all, delete-orphan", lazy="selectin"
    )
    workers: Mapped[list["FactWorker"]] = relationship(
        back_populates="fact", cascade="all, delete-orphan", lazy="selectin"
    )
    materials: Mapped[list["FactMaterial"]] = relationship(
        back_populates="fact", cascade="all, delete-orphan", lazy="selectin"
    )
    rebar_items: Mapped[list["FactRebarItem"]] = relationship(
        back_populates="fact", cascade="all, delete-orphan", lazy="selectin"
    )
    photos: Mapped[list["Photo"]] = relationship(back_populates="fact", lazy="selectin")

    __table_args__ = (
        Index("ix_fact_date_foreman", "fact_date", "foreman_id"),
        UniqueConstraint("client_uid", name="uq_fact_client_uid"),
    )


class FactMachinery(Base):
    """Техника в факте: часы работы и простоя (5.3)."""

    __tablename__ = "fact_machinery"

    id: Mapped[int] = mapped_column(primary_key=True)
    fact_id: Mapped[int] = mapped_column(ForeignKey("work_facts.id", ondelete="CASCADE"), index=True)
    machinery_id: Mapped[int] = mapped_column(ForeignKey("machinery.id"))
    hours_work: Mapped[float] = mapped_column(Float, default=0.0)     # машино-часы работы
    hours_idle: Mapped[float] = mapped_column(Float, default=0.0)     # простой
    idle_reason: Mapped[str | None] = mapped_column(String(255))
    driver_id: Mapped[int | None] = mapped_column(ForeignKey("workers.id"))
    note: Mapped[str | None] = mapped_column(String(255))

    fact: Mapped[WorkFact] = relationship(back_populates="machinery")
    machinery: Mapped[Machinery] = relationship(lazy="joined")
    driver: Mapped[Worker | None] = relationship(lazy="joined")


class FactWorker(Base):
    """Исполнители факта (табель 5.4 с явкой и часами)."""

    __tablename__ = "fact_workers"

    id: Mapped[int] = mapped_column(primary_key=True)
    fact_id: Mapped[int] = mapped_column(ForeignKey("work_facts.id", ondelete="CASCADE"), index=True)
    worker_id: Mapped[int] = mapped_column(ForeignKey("workers.id"))
    hours: Mapped[float] = mapped_column(Float, default=0.0)
    attendance: Mapped[str] = mapped_column(String(16), default="present")  # present|absent|sick|leave
    note: Mapped[str | None] = mapped_column(String(255))

    fact: Mapped[WorkFact] = relationship(back_populates="workers")
    worker: Mapped[Worker] = relationship(lazy="joined")

    __table_args__ = (UniqueConstraint("fact_id", "worker_id", name="uq_fact_worker"),)


class FactMaterial(Base):
    """Материалы в факте."""

    __tablename__ = "fact_materials"

    id: Mapped[int] = mapped_column(primary_key=True)
    fact_id: Mapped[int] = mapped_column(ForeignKey("work_facts.id", ondelete="CASCADE"), index=True)
    material_id: Mapped[int | None] = mapped_column(ForeignKey("materials.id"))
    material_type_id: Mapped[int | None] = mapped_column(ForeignKey("material_types.id"))
    quantity: Mapped[float] = mapped_column(Float, default=0.0)
    unit_id: Mapped[int | None] = mapped_column(ForeignKey("units.id"))
    note: Mapped[str | None] = mapped_column(String(255))

    fact: Mapped[WorkFact] = relationship(back_populates="materials")
    material: Mapped[Material | None] = relationship(lazy="joined")
    material_type: Mapped[MaterialType | None] = relationship(lazy="joined")
    unit: Mapped[Unit | None] = relationship(lazy="joined")


class FactRebarItem(Base):
    """Арматурные позиции в факте: ввод в штуках или кг, серверный пересчёт веса."""

    __tablename__ = "fact_rebar_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    fact_id: Mapped[int] = mapped_column(ForeignKey("work_facts.id", ondelete="CASCADE"), index=True)
    position_id: Mapped[int | None] = mapped_column(ForeignKey("rebar_positions.id"))
    count: Mapped[float] = mapped_column(Float, default=0.0)         # шт
    length: Mapped[float | None] = mapped_column(Float)              # м (при отклонении)
    weight_per_meter: Mapped[float | None] = mapped_column(Float)    # кг/м (при отклонении)
    weight: Mapped[float] = mapped_column(Float, default=0.0)        # кг — считает сервер

    fact: Mapped[WorkFact] = relationship(back_populates="rebar_items")
    position: Mapped[RebarPosition | None] = relationship(lazy="joined")


class ConcreteStructure(Base):
    """Конструкции и объёмы бетонирования (вкладка «Свод»: 253 конструкции)."""

    __tablename__ = "concrete_structures"

    id: Mapped[int] = mapped_column(primary_key=True)
    album_id: Mapped[int | None] = mapped_column(ForeignKey("drawing_albums.id"), index=True)
    album_code: Mapped[str | None] = mapped_column(String(64), index=True)
    section_id: Mapped[int | None] = mapped_column(ForeignKey("sections.id"), index=True)
    name: Mapped[str | None] = mapped_column(String(255))
    element: Mapped[str | None] = mapped_column(String(255))
    mark: Mapped[str | None] = mapped_column(String(64))            # марка бетона
    volume: Mapped[float] = mapped_column(Float, default=0.0)         # м3 по своду
    work_type_id: Mapped[int | None] = mapped_column(ForeignKey("work_types.id"))
    works_count: Mapped[int] = mapped_column(Integer, default=1)      # всего 267 работ
    poured_volume: Mapped[float] = mapped_column(Float, default=0.0)  # уложено (из фактов)
    source: Mapped[str] = mapped_column(String(16), default="import")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    album: Mapped[DrawingAlbum | None] = relationship(lazy="joined")
    section: Mapped[Section | None] = relationship(lazy="joined")


# --------------------------------------------------------------------------- #
# 6. Ежедневный отчёт прораба
# --------------------------------------------------------------------------- #
class ShiftReport(Base):
    """Ежедневный отчёт прораба (docs/DAILY_REPORT.md).

    Жизненный цикл: draft → submitted → (verified | returned) → draft …
    Заполняется за два и более подхода; промежуточные сохранения — на сервере.
    """

    __tablename__ = "shift_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"))
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"))
    contract_id: Mapped[int | None] = mapped_column(ForeignKey("contracts.id"))
    foreman_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    report_date: Mapped[datetime] = mapped_column(Date, index=True)
    shift: Mapped[str] = mapped_column(String(8), default="day")  # day | night
    # место выполнения работ по отчёту: секция и альбом РД (выбор в шапке страницы)
    section_id: Mapped[int | None] = mapped_column(ForeignKey("sections.id"), index=True)
    album_id: Mapped[int | None] = mapped_column(ForeignKey("drawing_albums.id"), index=True)
    zone_id: Mapped[int | None] = mapped_column(ForeignKey("zones.id"))
    location_id: Mapped[int | None] = mapped_column(ForeignKey("work_locations.id"), index=True)
    location: Mapped["WorkLocation | None"] = relationship(lazy="selectin")
    weather: Mapped[str | None] = mapped_column(String(32))
    met_weather: Mapped[dict | None] = mapped_column(JSON)
    temperature_min: Mapped[float | None] = mapped_column(Float)
    temperature_max: Mapped[float | None] = mapped_column(Float)
    wind: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16), default="draft", index=True)
    rollcall_at: Mapped[datetime | None] = mapped_column(DateTime)  # «перекличка» подана
    rollcall_updated_at: Mapped[datetime | None] = mapped_column(DateTime)
    rollcall_front: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    verified_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    returned_at: Mapped[datetime | None] = mapped_column(DateTime)
    returned_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    return_reason: Mapped[str | None] = mapped_column(Text)
    return_count: Mapped[int] = mapped_column(Integer, default=0)
    signature: Mapped[dict | None] = mapped_column(JSON)     # простая ЭП прораба
    office_signature: Mapped[dict | None] = mapped_column(JSON)  # подпись офиса при проверке
    note: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(16), default="web")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    foreman: Mapped[User] = relationship(lazy="joined", foreign_keys=[foreman_id])
    section: Mapped[Section | None] = relationship(lazy="joined")
    album: Mapped[DrawingAlbum | None] = relationship(lazy="joined")
    zone: Mapped[Zone | None] = relationship(lazy="joined")
    verified_by: Mapped[User | None] = relationship(lazy="joined", foreign_keys=[verified_by_id])
    returned_by: Mapped[User | None] = relationship(lazy="joined", foreign_keys=[returned_by_id])
    site: Mapped[Site] = relationship(lazy="joined")
    project: Mapped[Project | None] = relationship(lazy="joined")
    contract: Mapped[Contract | None] = relationship(lazy="joined")

    rollcall: Mapped[list["ShiftRollcall"]] = relationship(
        back_populates="report", cascade="all, delete-orphan", lazy="selectin"
    )
    work_items: Mapped[list["ShiftWorkItem"]] = relationship(
        back_populates="report", cascade="all, delete-orphan", lazy="selectin",
        order_by="ShiftWorkItem.sort_order",
    )
    material_items: Mapped[list["ShiftMaterialItem"]] = relationship(
        back_populates="report", cascade="all, delete-orphan", lazy="selectin"
    )
    machinery_items: Mapped[list["ShiftMachineryItem"]] = relationship(
        back_populates="report", cascade="all, delete-orphan", lazy="selectin"
    )

    __table_args__ = (
        UniqueConstraint("foreman_id", "report_date", "shift", name="uq_report_foreman_date_shift"),
        Index("ix_report_date_status", "report_date", "status"),
    )


class ShiftRollcall(Base):
    """Перекличка в начале смены: бригада набирается выбором из базы сотрудников.

    Здесь же живёт табель (часы по людям с привязкой к работам).
    """

    __tablename__ = "shift_rollcall"

    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("shift_reports.id", ondelete="CASCADE"), index=True)
    worker_id: Mapped[int] = mapped_column(ForeignKey("workers.id"))
    present: Mapped[bool] = mapped_column(Boolean, default=True)   # вышел / не вышел
    absence_reason: Mapped[str | None] = mapped_column(String(255))
    hours: Mapped[float | None] = mapped_column(Float)             # отработано часов за смену
    hours_manual: Mapped[bool | None] = mapped_column(Boolean)  # None: legacy row
    # место работ: номер секции и/или альбом РД
    section_id: Mapped[int | None] = mapped_column(ForeignKey("sections.id"))
    album_id: Mapped[int | None] = mapped_column(ForeignKey("drawing_albums.id"))
    inherits_place: Mapped[bool | None] = mapped_column(Boolean)
    zone_id: Mapped[int | None] = mapped_column(ForeignKey("zones.id"))
    work_item_id: Mapped[int | None] = mapped_column(ForeignKey("shift_work_items.id"))
    note: Mapped[str | None] = mapped_column(String(255))

    report: Mapped[ShiftReport] = relationship(back_populates="rollcall")
    worker: Mapped[Worker] = relationship(lazy="joined")
    section: Mapped[Section | None] = relationship(lazy="joined")
    album: Mapped[DrawingAlbum | None] = relationship(lazy="joined")
    zone: Mapped[Zone | None] = relationship(lazy="joined")
    work_item: Mapped[ShiftWorkItem | None] = relationship()

    __table_args__ = (UniqueConstraint("report_id", "worker_id", name="uq_rollcall_worker"),)

    @property
    def automatic_hours(self) -> bool:
        return self.hours_manual is False or (self.hours_manual is None and self.hours == settings.shift_hours)

    @hybrid_property
    def effective_hours(self) -> float:
        if not self.present:
            return 0.0
        if self.automatic_hours:
            items = self.report.work_items
            entries = [w.hours or 0 for item in items
                       for w in item.workers if w.worker_id == self.worker_id]
            if self.report.foreman.role == "reinforcement":
                if any(item.is_auto and item.work_type and item.work_type.is_shop for item in items):
                    return 10.0
                return min(10.0, sum(entries) if entries else float(self.hours or 0))
            if entries:
                return sum(entries)
        return float(self.hours or 0)

    @effective_hours.expression
    @classmethod
    def effective_hours(cls):
        work_hours = (
            select(func.sum(ShiftWorkWorker.hours))
            .join(ShiftWorkItem, ShiftWorkItem.id == ShiftWorkWorker.work_item_id)
            .where(ShiftWorkItem.report_id == cls.report_id, ShiftWorkWorker.worker_id == cls.worker_id)
            .correlate(cls)
            .scalar_subquery()
        )
        automatic = or_(cls.hours_manual.is_(False),
                        and_(cls.hours_manual.is_(None), cls.hours == settings.shift_hours))
        workshop = (
            select(User.role).select_from(ShiftReport).join(User, User.id == ShiftReport.foreman_id)
            .where(ShiftReport.id == cls.report_id).correlate(cls).scalar_subquery() == "reinforcement"
        )
        has_fabrication = (
            select(ShiftWorkItem.id).join(WorkType, WorkType.id == ShiftWorkItem.work_type_id)
            .where(ShiftWorkItem.report_id == cls.report_id, ShiftWorkItem.is_auto.is_(True),
                   WorkType.is_shop.is_(True)).correlate(cls).exists()
        )
        total = func.coalesce(work_hours, cls.hours, 0.0)
        return case(
            (cls.present.is_(False), 0.0),
            (automatic & workshop, case((has_fabrication | (total > 10), 10.0), else_=total)),
            (automatic, total),
            else_=func.coalesce(cls.hours, 0.0),
        )


class ShiftWorkItem(Base):
    """Работа в отчёте. Объём может собираться из подпозиций-деталей (арматура)."""

    __tablename__ = "shift_work_items"

    construction_id: Mapped[int | None] = mapped_column(ForeignKey("album_constructions.id"))
    construction: Mapped[AlbumConstruction | None] = relationship(lazy="joined")
    location_id: Mapped[int | None] = mapped_column(ForeignKey("work_locations.id"), index=True)

    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("shift_reports.id", ondelete="CASCADE"), index=True)
    work_type_id: Mapped[int | None] = mapped_column(ForeignKey("work_types.id"))
    manual_name: Mapped[str | None] = mapped_column(String(255))
    manual_unit_id: Mapped[int | None] = mapped_column(ForeignKey("units.id"))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    verified_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    review_rejection: Mapped[str | None] = mapped_column(Text)
    manual_unit: Mapped[Unit | None] = relationship(lazy="joined")
    fact_id: Mapped[int | None] = mapped_column(ForeignKey("work_facts.id"))
    section_id: Mapped[int | None] = mapped_column(ForeignKey("sections.id"))
    album_id: Mapped[int | None] = mapped_column(ForeignKey("drawing_albums.id"))
    inherits_place: Mapped[bool | None] = mapped_column(Boolean)
    zone_id: Mapped[int | None] = mapped_column(ForeignKey("zones.id"))
    volume: Mapped[float] = mapped_column(Float, default=0.0)
    planned_volume: Mapped[float | None] = mapped_column(Float)
    percent: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(24), default="in_progress")
    is_hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    deviation_reason: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    hours: Mapped[float | None] = mapped_column(Float)      # отраб. часы за смену
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_auto: Mapped[bool] = mapped_column(Boolean, default=False)  # авто-позиция цеха

    report: Mapped[ShiftReport] = relationship(back_populates="work_items")
    work_type: Mapped[WorkType | None] = relationship(lazy="joined")
    section: Mapped[Section | None] = relationship(lazy="joined")
    album: Mapped[DrawingAlbum | None] = relationship(lazy="joined")
    zone: Mapped[Zone | None] = relationship(lazy="joined")
    location: Mapped["WorkLocation | None"] = relationship(lazy="selectin")
    fact: Mapped[WorkFact | None] = relationship()
    rebar_items: Mapped[list["ShiftWorkRebarItem"]] = relationship(
        back_populates="work_item", cascade="all, delete-orphan", lazy="selectin"
    )
    workers: Mapped[list["ShiftWorkWorker"]] = relationship(
        back_populates="work_item", cascade="all, delete-orphan", lazy="selectin"
    )


class ShiftWorkRebarItem(Base):
    """Подпозиция-деталь: «Ф16 А500 = 2170 кг (поз., альбом, шт)»."""

    __tablename__ = "shift_work_rebar_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    work_item_id: Mapped[int] = mapped_column(
        ForeignKey("shift_work_items.id", ondelete="CASCADE"), index=True
    )
    position_id: Mapped[int | None] = mapped_column(ForeignKey("rebar_positions.id"))
    count: Mapped[float] = mapped_column(Float, default=0.0)        # шт
    length: Mapped[float | None] = mapped_column(Float)
    weight_per_meter: Mapped[float | None] = mapped_column(Float)
    weight: Mapped[float] = mapped_column(Float, default=0.0)       # кг

    work_item: Mapped[ShiftWorkItem] = relationship(back_populates="rebar_items")
    position: Mapped[RebarPosition | None] = relationship(lazy="joined")


class ShiftWorkWorker(Base):
    """Матрица занятости рабочих по номерам работ (Excel «Отчёт за смену»)."""

    __tablename__ = "shift_work_workers"

    id: Mapped[int] = mapped_column(primary_key=True)
    work_item_id: Mapped[int] = mapped_column(
        ForeignKey("shift_work_items.id", ondelete="CASCADE"), index=True
    )
    worker_id: Mapped[int] = mapped_column(ForeignKey("workers.id"))
    hours: Mapped[float] = mapped_column(Float, default=0.0)

    work_item: Mapped[ShiftWorkItem] = relationship(back_populates="workers")
    worker: Mapped[Worker] = relationship(lazy="joined")

    __table_args__ = (UniqueConstraint("work_item_id", "worker_id", name="uq_work_worker"),)


class ShiftMaterialItem(Base):
    """Материалы отчёта (свод материалов по типам)."""

    __tablename__ = "shift_material_items"

    construction_id: Mapped[int | None] = mapped_column(ForeignKey("album_constructions.id"))
    construction: Mapped[AlbumConstruction | None] = relationship(lazy="joined")
    location_id: Mapped[int | None] = mapped_column(ForeignKey("work_locations.id"), index=True)

    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("shift_reports.id", ondelete="CASCADE"), index=True)
    work_item_id: Mapped[int | None] = mapped_column(ForeignKey("shift_work_items.id"))
    material_id: Mapped[int | None] = mapped_column(ForeignKey("materials.id"))
    material_type_id: Mapped[int | None] = mapped_column(ForeignKey("material_types.id"))
    quantity: Mapped[float] = mapped_column(Float, default=0.0)
    unit_id: Mapped[int | None] = mapped_column(ForeignKey("units.id"))
    note: Mapped[str | None] = mapped_column(String(255))
    # ручная запись материала прорабом (материала нет в базе «Материалы»):
    # в справочник попадает только после проверки инженером (verified_at)
    manual_name: Mapped[str | None] = mapped_column(String(255))
    review_rejection: Mapped[str | None] = mapped_column(Text)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    verified_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    report: Mapped[ShiftReport] = relationship(back_populates="material_items")
    material: Mapped[Material | None] = relationship(lazy="joined")
    material_type: Mapped[MaterialType | None] = relationship(lazy="joined")
    unit: Mapped[Unit | None] = relationship(lazy="joined")
    location: Mapped["WorkLocation | None"] = relationship(lazy="selectin")


class ShiftMachineryItem(Base):
    """Техника отчёта: тип, гос. номер, машино-часы, простой."""

    __tablename__ = "shift_machinery_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("shift_reports.id", ondelete="CASCADE"), index=True)
    machinery_id: Mapped[int] = mapped_column(ForeignKey("machinery.id"))
    fact_id: Mapped[int | None] = mapped_column(ForeignKey("work_facts.id"))
    hours_work: Mapped[float] = mapped_column(Float, default=0.0)
    hours_idle: Mapped[float] = mapped_column(Float, default=0.0)
    idle_reason: Mapped[str | None] = mapped_column(String(255))
    driver_id: Mapped[int | None] = mapped_column(ForeignKey("workers.id"))
    note: Mapped[str | None] = mapped_column(String(255))

    report: Mapped[ShiftReport] = relationship(back_populates="machinery_items")
    machinery: Mapped[Machinery] = relationship(lazy="joined")
    driver: Mapped[Worker | None] = relationship(lazy="joined")

    __table_args__ = (UniqueConstraint("report_id", "machinery_id", name="uq_report_machinery"),)


# --------------------------------------------------------------------------- #
# 7. Уведомления, аудит, архив фото
# --------------------------------------------------------------------------- #
class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32), default="info")
    title: Mapped[str] = mapped_column(String(255))
    body: Mapped[str | None] = mapped_column(Text)
    link: Mapped[str | None] = mapped_column(String(255))
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

    user: Mapped[User] = relationship(lazy="joined")


class AuditLog(Base):
    """Журнал аудита (/api/audit): все значимые действия + подписи."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    username: Mapped[str | None] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64), index=True)
    entity: Mapped[str | None] = mapped_column(String(64))
    entity_id: Mapped[int | None] = mapped_column(String(64))
    detail: Mapped[dict | None] = mapped_column(JSON)
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(255))

    user: Mapped[User | None] = relationship(lazy="joined")


class AssistantChat(Base):
    """Виртуальный помощник: история «вопросов к данным» (этап 1-LLM).

    Контекст вопроса обезличен шлюзом (ФИО → «сотрудник №N»), хранится только
    дайджест секций контекста; вопрос/ответ — в пределах scope пользователя.
    """

    __tablename__ = "assistant_chats"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    role: Mapped[str | None] = mapped_column(String(16))
    question: Mapped[str] = mapped_column(String(2000))
    answer: Mapped[str] = mapped_column(String(4000), default="")
    context_digest: Mapped[str | None] = mapped_column(String(255))
    model: Mapped[str | None] = mapped_column(String(64))
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    user: Mapped[User | None] = relationship(lazy="joined")


class AssistantReminder(Base):
    """Проактивные напоминания помощника (этап 3): журнал отправок по каналам.

    Дедупликация: уникально по (user, kind, occasion_key, channel) — не более
    одного напоминания на повод и канал; суточный лимит на пользователя —
    settings.assistant_reminder_daily_cap. Отказ — users.assistant_reminders.
    """

    __tablename__ = "assistant_reminders"
    __table_args__ = (
        UniqueConstraint("user_id", "kind", "occasion_key", "channel",
                         name="uq_assistant_reminder_occasion"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    occasion_key: Mapped[str] = mapped_column(String(128))
    channel: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="ok")
    title: Mapped[str] = mapped_column(String(255))
    sent_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    ack_at: Mapped[datetime | None] = mapped_column(DateTime)

    user: Mapped[User | None] = relationship(lazy="joined")


class Photo(Base):
    """Архив фотофиксации.

    Фотофиксация ИСКЛЮЧЕНА из веб-приложения решением заказчика: таблица
    сохранена как архив, UI/отчёты фото не содержат. API валидирует размер
    (≤10 МБ) и правило «скрытые работы без фото не отправляются» для
    совместимости с офлайн-очередью прежних версий.
    """

    __tablename__ = "photos_archive"

    id: Mapped[int] = mapped_column(primary_key=True)
    fact_id: Mapped[int | None] = mapped_column(ForeignKey("work_facts.id"), index=True)
    report_id: Mapped[int | None] = mapped_column(ForeignKey("shift_reports.id"))
    filename: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(String(255))
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    mime: Mapped[str | None] = mapped_column(String(64))
    caption: Mapped[str | None] = mapped_column(String(255))
    is_hidden_work: Mapped[bool] = mapped_column(Boolean, default=False)
    archived: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    fact: Mapped[WorkFact | None] = relationship(back_populates="photos")
    created_by: Mapped[User | None] = relationship()


# --------------------------------------------------------------------------- #
# 8. Центр отчётов
# --------------------------------------------------------------------------- #
class ReportTemplate(Base):
    """Шаблон конструктора отчёта (личный или общий)."""

    __tablename__ = "report_templates"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    report_code: Mapped[str] = mapped_column(String(64), index=True)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))  # NULL = общий
    is_shared: Mapped[bool] = mapped_column(Boolean, default=False)
    config: Mapped[dict | None] = mapped_column(JSON)  # {groupings, filters, columns}
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    owner: Mapped[User | None] = relationship(lazy="joined")


class ReportSchedule(Base):
    """Рассылка отчёта по расписанию (ежедневно/недельно)."""

    __tablename__ = "report_schedules"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    report_code: Mapped[str] = mapped_column(String(64))
    config: Mapped[dict | None] = mapped_column(JSON)
    frequency: Mapped[str] = mapped_column(String(16), default="daily")  # daily | weekly
    weekday: Mapped[int | None] = mapped_column(Integer)                 # 0=пн … 6=вс
    time: Mapped[str] = mapped_column(String(5), default="08:00")
    recipients: Mapped[list | None] = mapped_column(JSON)   # e-mail адресаты
    roles: Mapped[list | None] = mapped_column(JSON)        # роли-получатели
    formats: Mapped[list | None] = mapped_column(JSON)      # ["xlsx","pdf"]
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    created_by: Mapped[User | None] = relationship(lazy="joined")


class ReportDelivery(Base):
    """Факт рассылки (лог планировщика)."""

    __tablename__ = "report_deliveries"

    id: Mapped[int] = mapped_column(primary_key=True)
    schedule_id: Mapped[int | None] = mapped_column(
        ForeignKey("report_schedules.id", ondelete="SET NULL"), index=True)
    report_code: Mapped[str | None] = mapped_column(String(64))
    ran_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    status: Mapped[str] = mapped_column(String(16), default="ok")  # ok | error | skipped
    recipients: Mapped[list | None] = mapped_column(JSON)
    formats: Mapped[list | None] = mapped_column(JSON)
    message: Mapped[str | None] = mapped_column(Text)

    schedule: Mapped[ReportSchedule | None] = relationship(lazy="joined")


class BackgroundTask(Base):
    """Фоновая задача (Celery): рассылка по расписанию, тяжёлый экспорт.

    Состояния: queued → running → success | failure. Строки живёт до ротации;
    статус и файл выгрузки отдаются через /api/tasks/{id}.
    """

    __tablename__ = "background_tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)   # mailing | export:*
    state: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    params: Mapped[dict | None] = mapped_column(JSON)
    result: Mapped[dict | None] = mapped_column(JSON)           # filename/path/size/rows
    error: Mapped[str | None] = mapped_column(Text)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.now(timezone.utc))
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class TelegramLink(Base):
    """Маппинг telegram_id → пользователь системы (бот фотофиксации)."""

    __tablename__ = "telegram_links"

    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.now(timezone.utc))

    user: Mapped[User] = relationship()


class TelegramLinkCode(Base):
    """Одноразовый код привязки телеграма (выдаёт администратор через CLI)."""

    __tablename__ = "telegram_link_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime)


class SignatureCertificate(Base):
    """Сертификат подписи пользователя: simple (текущая простая ЭП) | uep | kep.

    Каркас под будущую интеграцию с Госуслугами/КриптоПро: данные сертификата
    или ссылка на него, срок действия, статус.
    """

    __tablename__ = "signature_certificates"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="simple")  # simple|uep|kep
    data: Mapped[dict | None] = mapped_column(JSON)      # payload или ссылка на сертификат
    valid_until: Mapped[datetime | None] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(16), default="active")  # active|revoked|expired
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.now(timezone.utc))

    user: Mapped[User] = relationship()


class SignatureHistory(Base):
    """История подписей: кто, что (entity+id), каким провайдером, хэш данных."""

    __tablename__ = "signature_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    entity: Mapped[str] = mapped_column(String(40), index=True)     # shift_report | fact | …
    entity_id: Mapped[int] = mapped_column(index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="foreman")  # foreman | office
    provider: Mapped[str] = mapped_column(String(32), default="simple")
    data_hash: Mapped[str] = mapped_column(String(64))   # sha256 каноничного среза данных
    # хеш-цепочка: chain_hash = sha256(data_hash + prev_hash) в рамках entity+entity_id
    prev_hash: Mapped[str | None] = mapped_column(String(64))
    chain_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    signature: Mapped[dict | None] = mapped_column(JSON)
    certificate_id: Mapped[int | None] = mapped_column(ForeignKey("signature_certificates.id"))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.now(timezone.utc))


@event.listens_for(ShiftReport, "before_insert")
def _keep_sqlite_report_ids_unique(mapper, connection, report):
    if connection.dialect.name != "sqlite" or report.id is not None:
        return
    # SQLite can reuse the highest deleted row ID. Audits and signatures outlive reports.
    # Compute the ID inside INSERT so concurrent writes cannot select the same ID.
    live = select(func.max(ShiftReport.id)).scalar_subquery()
    deleted = select(func.max(cast(AuditLog.entity_id, Integer))).where(
        AuditLog.entity == "shift_report", AuditLog.action == "report_delete").scalar_subquery()
    signed = select(func.max(SignatureHistory.entity_id)).where(
        SignatureHistory.entity == "shift_report").scalar_subquery()
    report.id = func.max(func.coalesce(live, 0), func.coalesce(deleted, 0), func.coalesce(signed, 0)) + 1


class AssistantEvent(Base):
    """Виртуальный помощник: события подсказок и обратной связи (аудит/метрики)."""

    __tablename__ = "assistant_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    role: Mapped[str | None] = mapped_column(String(16))
    scenario: Mapped[str | None] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(32), default="feedback")
    item_key: Mapped[str] = mapped_column(String(128))
    target: Mapped[str | None] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(16), default="rules")
    accepted: Mapped[bool | None] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    user: Mapped[User | None] = relationship(lazy="joined")


class ExcelHistoryBatch(Base):
    """Current confirmed edition of one workbook type on a site."""

    __tablename__ = "excel_history_batches"
    __table_args__ = (UniqueConstraint("site_id", "kind", name="uq_excel_history_site_kind"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    filename: Mapped[str] = mapped_column(String(255))
    digest: Mapped[str] = mapped_column(String(64))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    applied_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    applied_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    issues: Mapped[list] = mapped_column(JSON)


class ExcelHistoryRow(Base):
    """Validated position or dated operation, with its original worksheet coordinates."""

    __tablename__ = "excel_history_rows"
    __table_args__ = (
        UniqueConstraint("batch_id", "stream", "row_no", name="uq_excel_history_source_row"),
        Index("ix_excel_history_album_stream_date", "album_id", "stream", "record_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("excel_history_batches.id", ondelete="CASCADE"), index=True)
    album_id: Mapped[int] = mapped_column(ForeignKey("drawing_albums.id"))
    stream: Mapped[str] = mapped_column(String(16))
    sheet: Mapped[str] = mapped_column(String(64))
    row_no: Mapped[int] = mapped_column(Integer)
    record_date: Mapped[datetime | None] = mapped_column(Date)
    amount: Mapped[float] = mapped_column(Float)
    details: Mapped[dict] = mapped_column(JSON)
    original_values: Mapped[dict | None] = mapped_column(JSON)
    is_excluded: Mapped[bool | None] = mapped_column(Boolean)
    catalog: Mapped["WorkbookCatalogLink | None"] = relationship(lazy="joined", passive_deletes=True)


class WorkbookCatalogLink(Base):
    """Shared editable identities of a source row. Quantities live only in the source."""
    __tablename__ = "workbook_catalog_links"
    row_id: Mapped[int] = mapped_column(ForeignKey("excel_history_rows.id", ondelete="CASCADE"), primary_key=True)
    construction_id: Mapped[int | None] = mapped_column(ForeignKey("album_constructions.id"))
    material_id: Mapped[int | None] = mapped_column(ForeignKey("materials.id"))
    work_type_id: Mapped[int | None] = mapped_column(ForeignKey("work_types.id"))
    position_id: Mapped[int | None] = mapped_column(ForeignKey("rebar_positions.id"), index=True)


class AccessRole(Base):
    __tablename__ = "access_roles"

    code: Mapped[str] = mapped_column(String(16), primary_key=True)
    title: Mapped[str] = mapped_column(String(100))
    permissions: Mapped[list] = mapped_column(JSON)
    page_modes: Mapped[dict] = mapped_column(JSON)
    start_page: Mapped[str | None] = mapped_column(String(55))
    base_role: Mapped[str | None] = mapped_column(String(16))
    work_mode: Mapped[str | None] = mapped_column(String(7))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    # NULL is active for databases upgraded via the legacy auto-add path.
    is_deleted: Mapped[bool | None] = mapped_column(Boolean, default=False, server_default=text("false"))


# Keep the assigned code for audit, page rules and explicitly addressed mailings.
# Use the effective role for action checks and workflow recipient queries.
User.effective_role = column_property(func.coalesce(
    select(AccessRole.base_role).where(AccessRole.code == User.role,
                                       AccessRole.is_deleted.is_not(True))
    .correlate_except(AccessRole).scalar_subquery(), User.role))



class WorkLocation(Base):
    """Места выполнения работ — независимая иерархия: секция/зона + этаж/отметка, помещение, участок/захватка, участок сети."""

    __tablename__ = "work_locations"

    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"), index=True)
    section_id: Mapped[int | None] = mapped_column(ForeignKey("sections.id"), index=True)
    zone_id: Mapped[int | None] = mapped_column(ForeignKey("zones.id"))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("work_locations.id"))
    kind: Mapped[str] = mapped_column(String(24), server_default="area")
    name: Mapped[str] = mapped_column(String(255))
    code: Mapped[str | None] = mapped_column(String(64))
    elevation_label: Mapped[str | None] = mapped_column(String(64))
    elevation_m: Mapped[float | None] = mapped_column(Float)
    axes: Mapped[str | None] = mapped_column(String(120))
    site_part: Mapped[str | None] = mapped_column(String(120))
    system_label: Mapped[str | None] = mapped_column(String(64))
    point_from: Mapped[str | None] = mapped_column(String(120))
    point_to: Mapped[str | None] = mapped_column(String(120))
    pk_from_m: Mapped[float | None] = mapped_column(Float)
    pk_to_m: Mapped[float | None] = mapped_column(Float)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    site: Mapped[Site] = relationship(lazy="joined")
    section: Mapped[Section | None] = relationship(lazy="joined")
    zone: Mapped[Zone | None] = relationship(lazy="joined")
    parent: Mapped[WorkLocation | None] = relationship(
        back_populates="children", cascade="all, delete-orphan", lazy="selectin",
        foreign_keys="WorkLocation.parent_id", remote_side=[id], single_parent=True)
    children: Mapped[list["WorkLocation"]] = relationship(
        back_populates="parent", cascade="all, delete-orphan", lazy="selectin",
        foreign_keys="WorkLocation.parent_id", order_by="WorkLocation.sort_order")


class ConstructionType(Base):
    """Типы конструкций: колонна, балка, стена, фундамент, плита, лестница и т.д."""

    __tablename__ = "construction_types"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("construction_types.id"))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    parent: Mapped[ConstructionType | None] = relationship(
        back_populates="children", cascade="all, delete-orphan", lazy="selectin",
        foreign_keys="ConstructionType.parent_id", remote_side=[id], single_parent=True)
    children: Mapped[list["ConstructionType"]] = relationship(
        back_populates="parent", cascade="all, delete-orphan", lazy="selectin",
        foreign_keys="ConstructionType.parent_id", order_by="ConstructionType.sort_order")


class WorkTypeConstructionType(Base):
    """Связь вида работ с типом конструкции — ограничивает подбор в UI."""

    __tablename__ = "work_type_construction_types"

    work_type_id: Mapped[int] = mapped_column(ForeignKey("work_types.id", ondelete="CASCADE"), primary_key=True)
    construction_type_id: Mapped[int] = mapped_column(ForeignKey("construction_types.id", ondelete="CASCADE"), primary_key=True)


class RdWorkRule(Base):
    """Правила переноса РД → план работ и материалов."""

    __tablename__ = "rd_work_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    name_pattern: Mapped[str | None] = mapped_column(String(255))
    concrete_class: Mapped[str | None] = mapped_column(String(32))
    construction_type_id: Mapped[int | None] = mapped_column(ForeignKey("construction_types.id"))
    work_type_id: Mapped[int] = mapped_column(ForeignKey("work_types.id"), nullable=False)
    quantity_factor: Mapped[float] = mapped_column(Float, default=1.0)
    scope_mode: Mapped[str] = mapped_column(String(16), server_default="auto")
    auto_apply: Mapped[bool] = mapped_column(Boolean, default=True)

    work_type: Mapped[WorkType] = relationship(lazy="joined")
    construction_type: Mapped[ConstructionType | None] = relationship(lazy="joined")


class QuantitySource(Base):
    """Источники объёма для позиций плана работ/материалов."""

    __tablename__ = "quantity_sources"

    id: Mapped[int] = mapped_column(primary_key=True)
    work_item_id: Mapped[int | None] = mapped_column(ForeignKey("album_work_items.id", ondelete="CASCADE"), index=True)
    material_item_id: Mapped[int | None] = mapped_column(ForeignKey("album_material_items.id", ondelete="CASCADE"), index=True)
    origin: Mapped[str] = mapped_column(String(16), nullable=False)
    album_id: Mapped[int | None] = mapped_column(ForeignKey("drawing_albums.id", ondelete="CASCADE"), index=True)
    rd_revision_id: Mapped[str | None] = mapped_column(String(64))
    sheet_no: Mapped[int | None] = mapped_column(Integer)
    table_id: Mapped[str | None] = mapped_column(String(64))
    source_row_id: Mapped[str | None] = mapped_column(String(64))
    excel_row_id: Mapped[int | None] = mapped_column(ForeignKey("excel_history_rows.id", ondelete="SET NULL"))
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("rd_work_rules.id", ondelete="SET NULL"))
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    is_overlap: Mapped[bool] = mapped_column(Boolean, default=False)
    dedupe_key: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)


class ConstructionSource(Base):
    """Источники конструкции — альбом или Excel."""

    __tablename__ = "construction_sources"

    id: Mapped[int] = mapped_column(primary_key=True)
    construction_id: Mapped[int] = mapped_column(ForeignKey("album_constructions.id", ondelete="CASCADE"), index=True, nullable=False)
    album_id: Mapped[int | None] = mapped_column(ForeignKey("drawing_albums.id", ondelete="CASCADE"), index=True)
    sheet_no: Mapped[int | None] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)

    construction: Mapped[AlbumConstruction] = relationship(lazy="joined")

class CustomPage(Base):
    __tablename__ = "custom_pages"

    slug: Mapped[str] = mapped_column(String(48), primary_key=True)
    draft: Mapped[dict] = mapped_column(JSON)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    published: Mapped[int | None] = mapped_column(Integer)


class CustomPageVersion(Base):
    __tablename__ = "custom_page_versions"

    slug: Mapped[str] = mapped_column(ForeignKey("custom_pages.slug"), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    content: Mapped[dict] = mapped_column(JSON)
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AiBridgeProposal(Base):
    """Черновик предложения ИИ-моста для импорта РД. Применяется только человеком через preview/apply."""

    __tablename__ = "ai_bridge_proposals"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), default="tree_import", nullable=False)
    album_id: Mapped[int] = mapped_column(ForeignKey("drawing_albums.id", ondelete="CASCADE"), index=True, nullable=False)
    revision_id: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="draft", nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    summary: Mapped[str | None] = mapped_column(Text)
    source_tag: Mapped[str] = mapped_column(String(64), default="ИИ-агент", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)
