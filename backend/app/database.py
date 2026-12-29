"""Подключение к БД: SQLite (локально) / PostgreSQL (прод-контур)."""
from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings


class Base(DeclarativeBase):
    pass


_connect_args = {}
if settings.database_url.startswith("sqlite"):
    _connect_args["check_same_thread"] = False

engine = create_engine(
    settings.database_url,
    echo=settings.db_echo,
    future=True,
    pool_pre_ping=True,
    connect_args=_connect_args,
)


if settings.database_url.startswith("sqlite"):

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):  # pragma: no cover - инфраструктура
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Создание/актуализация схемы (первый старт).

    USE_ALEMBIC=0 (по умолчанию) — прежнее поведение: create_all + лёгкая
    авто-миграция: недостающие колонки моделей добавляются в существующие
    таблицы через ALTER TABLE (create_all новые колонки НЕ добавляет).
    USE_ALEMBIC=1 — схема управляется миграциями: alembic upgrade head.
    """
    from . import catalog_translations, models  # noqa: F401  (регистрация таблиц)

    if settings.use_alembic:
        import pathlib

        from alembic import command
        from alembic.config import Config

        ini = pathlib.Path(__file__).resolve().parents[1] / "alembic.ini"
        cfg = Config(str(ini))
        cfg.set_main_option("sqlalchemy.url", settings.database_url)
        command.upgrade(cfg, "head")
        return
    Base.metadata.create_all(bind=engine)
    _upgrade_legacy_work_categories()
    _upgrade_manual_work_nullability()
    _upgrade_album_constructions()
    _upgrade_project_model_schema()
    _auto_add_missing_columns()
    from .page_mode_upgrade import upgrade_page_modes
    with engine.begin() as conn:
        upgrade_page_modes(conn)


def _upgrade_legacy_work_categories() -> None:
    """Preserve category names for installations that start without Alembic."""
    from sqlalchemy import inspect, text

    with engine.begin() as conn:
        columns = {column["name"] for column in inspect(conn).get_columns("work_types")}
        if "category_id" in columns or "category" not in columns:
            return
        conn.execute(text("ALTER TABLE work_types ADD COLUMN category_id "
                          "INTEGER REFERENCES work_type_categories(id)"))
        conn.execute(text("CREATE INDEX ix_work_types_category_id ON work_types (category_id)"))
        conn.execute(text("""
            INSERT INTO work_type_categories (name, updated_at)
            SELECT DISTINCT w.category, CURRENT_TIMESTAMP FROM work_types w
            WHERE w.category IS NOT NULL AND w.category <> ''
              AND NOT EXISTS (SELECT 1 FROM work_type_categories c WHERE c.name = w.category)
        """))
        conn.execute(text("""
            UPDATE work_types SET category_id = (
                SELECT id FROM work_type_categories WHERE name = work_types.category
            )
        """))


def _upgrade_manual_work_nullability() -> None:
    """Allow report-only work rows on existing installs without Alembic."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import Integer, inspect
    from sqlalchemy.engine import Connection

    def alter(conn: Connection) -> None:
        ops = Operations(MigrationContext.configure(conn))
        with ops.batch_alter_table("shift_work_items") as batch:
            batch.alter_column("work_type_id", existing_type=Integer(), nullable=True)

    col = next(c for c in inspect(engine).get_columns("shift_work_items") if c["name"] == "work_type_id")
    if col["nullable"]:
        return
    if engine.dialect.name != "sqlite":
        with engine.begin() as conn:
            alter(conn)
        return
    # SQLite table replacement must preserve rows in referencing tables.
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            alter(conn)
            conn.commit()
        finally:
            conn.rollback()
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")


def _upgrade_album_constructions() -> None:
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect

    from .album_construction_schema import upgrade_scopes

    with engine.begin() as conn:
        if "construction_id" in {c["name"] for c in inspect(conn).get_columns("album_work_items")}:
            return
        if engine.dialect.name == "sqlite":
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        upgrade_scopes(Operations(MigrationContext.configure(conn)))


def _auto_add_missing_columns() -> None:
    """Добавляет в существующие таблицы колонки, появившиеся в моделях.

    create_all создаёт только отсутствующие ТАБЛИЦЫ, но не новые КОЛОНКИ в
    уже существующих таблицах. Без этого шага после обновления кода на старой
    базе любой запрос к такой таблице падает с OperationalError
    («no such column …») → на сайте «Internal Server Error».
    """
    from sqlalchemy import inspect as sa_inspect, text

    insp = sa_inspect(engine)
    existing_tables = set(insp.get_table_names())
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue  # create_all её уже создал со всеми колонками
            db_cols = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in db_cols:
                    continue
                try:
                    coltype = col.type.compile(dialect=engine.dialect)
                except Exception:
                    coltype = "TEXT"
                conn.execute(text(
                    f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {coltype}'))

def _upgrade_project_model_schema() -> None:
    """Auto-update project model schema (locations, types, rules, sources)."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from .project_model_schema import upgrade_project_model_schema

    with engine.begin() as conn:
        if conn.dialect.name == "sqlite":
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        ops = Operations(MigrationContext.configure(conn))
        upgrade_project_model_schema(ops)
