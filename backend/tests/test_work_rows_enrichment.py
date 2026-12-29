"""Задача 4: обогащение строк работ (work rows) с origin, construction_type, location, family_key.

Проверяет rd_work_rows с фильтрами и новыми полями.
"""
from datetime import datetime
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import (
    AlbumConstruction,
    AlbumWorkItem,
    AlbumRdPublication,
    DrawingAlbum,
    ExcelHistoryBatch,
    Section,
    Site,
    Unit,
    WorkFact,
    WorkLocation,
    WorkType,
    WorkTypeCategory,
    User,
)
from app.routers import dashboard
from app.security import current_user


def _user(user_id: int, role: str) -> SimpleNamespace:
    names = {1: ("foreman", "Прораб"), 2: ("engineer", "Инженер")}
    username, full_name = names[user_id]
    return SimpleNamespace(id=user_id, username=username, full_name=full_name,
                           role=role, effective_role=role)


def _setup():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            Site(id=1, name="Объект"),
            Unit(id=1, name="м3", code="м3"),
            Unit(id=2, name="кг", code="кг"),
            WorkTypeCategory(id=1, name="Бетонные работы", code="concrete",
                             sort_order=30, requires_construction=True),
            WorkTypeCategory(id=2, name="Армирование", code="rebar",
                             sort_order=50, requires_construction=True),
            WorkType(id=1, name="Бетонирование", unit_id=1, category_id=1,
                     is_concrete=True, family_key="concrete"),
            WorkType(id=2, name="Монтаж арматуры", unit_id=2, category_id=2,
                     is_rebar=True, family_key="rebar"),
            WorkType(id=3, name="Щебень", unit_id=1, category_id=1,
                     is_active=True, family_key="mech"),
            User(id=1, username="foreman", full_name="Прораб", password_hash="!",
                 role="foreman"),
            User(id=2, username="engineer", full_name="Инженер", password_hash="!",
                 role="engineer"),
            DrawingAlbum(id=1, site_id=1, section_id=1, code="КЖ-1", name="Альбом РД", kind="КЖ"),
            DrawingAlbum(id=2, site_id=1, section_id=2, code="КЖ-2", name="Альбом РД 2", kind="КЖ"),
            Section(id=1, site_id=1, zone_id=1, name="Секция 1"),
            Section(id=2, site_id=1, zone_id=1, name="Секция 2"),
            Section(id=3, site_id=1, zone_id=1, name="Секция 3"),
            AlbumConstruction(id=1, album_id=1, name="Колонна 1.1", designation="Км1.1",
                              designation_key="км1.1", construction_type_id=1),
            AlbumConstruction(id=2, album_id=1, name="Колонна 1.2", designation="Км1.2",
                              designation_key="км1.2", construction_type_id=1),
            AlbumConstruction(id=3, album_id=2, name="Стена 2.1", designation="Ст1.1",
                              designation_key="ст1.1", construction_type_id=1),
            WorkLocation(id=1, site_id=1, kind="room", name="Пом. 12 А", code="12А",
                         is_active=True),
            WorkLocation(id=2, site_id=1, kind="room", name="Пом. 12 Б", code="12Б",
                         is_active=True),
            # Album используется только для тестирования, в реальности DrawingAlbum

        ])
        db.commit()

    app = FastAPI()
    app.include_router(dashboard.router)
    current = _user(1, "foreman")

    def local_db():
        with Session(engine, autoflush=False) as db:
            yield db

    app.dependency_overrides[get_db] = local_db
    app.dependency_overrides[current_user] = lambda: current
    client = TestClient(app)
    return engine, client, current


def test_work_rows_have_origin_field():
    """Проверяет, что rd_work_rows включает поле origin."""
    engine, client, current = _setup()
    try:
        # Create work items with different origins
        with Session(engine) as db:
            db.add_all([
                AlbumWorkItem(
                    album_id=1, work_type_id=1, construction_id=1,
                    planned_volume=10.0, origin="pdf", location_id=1,
                ),
                AlbumWorkItem(
                    album_id=1, work_type_id=2, construction_id=1,
                    planned_volume=20.0, origin="excel", location_id=1,
                ),
                AlbumWorkItem(
                    album_id=1, work_type_id=3, construction_id=None,
                    planned_volume=5.0, origin="fact", location_id=None,
                ),
            ])
            db.commit()

        # Call rd_work_rows endpoint
        response = client.get("/api/rd/work-rows?album_id=1")
        assert response.status_code == 200, response.text

        data = response.json()
        assert len(data) == 3

        # Verify origin field
        for row in data:
            assert "origin" in row
            assert row["origin"] in ["pdf", "excel", "fact"]
    finally:
        engine.dispose()


def test_work_rows_have_construction_type_fields():
    """Проверяет, что rd_work_rows включает construction_type_id и construction_type."""
    engine, client, current = _setup()
    try:
        # Create work items with different construction types
        with Session(engine) as db:
            db.add_all([
                AlbumWorkItem(
                    album_id=1, work_type_id=1, construction_id=1,
                    planned_volume=10.0, origin="pdf", location_id=1,
                ),
                AlbumWorkItem(
                    album_id=2, work_type_id=1, construction_id=3,
                    planned_volume=15.0, origin="pdf", location_id=1,
                ),
            ])
            db.commit()

        # Call rd_work_rows endpoint
        response = client.get("/api/rd/work-rows?album_id=1")
        assert response.status_code == 200, response.text

        data = response.json()
        assert len(data) == 2

        # Verify construction_type fields
        for row in data:
            assert "construction_type_id" in row
            assert "construction_type" in row
            if row["construction_id"]:
                assert row["construction_type_id"] == 1
                assert row["construction_type"] == "Бетонные работы"
            else:
                assert row["construction_type_id"] is None
                assert row["construction_type"] is None
    finally:
        engine.dispose()


def test_work_rows_have_family_key_field():
    """Проверяет, что rd_work_rows включает family_key."""
    engine, client, current = _setup()
    try:
        # Create work items with different family keys
        with Session(engine) as db:
            db.add_all([
                AlbumWorkItem(
                    album_id=1, work_type_id=1, construction_id=1,
                    planned_volume=10.0, origin="pdf", location_id=1,
                ),
                AlbumWorkItem(
                    album_id=1, work_type_id=2, construction_id=1,
                    planned_volume=20.0, origin="excel", location_id=1,
                ),
                AlbumWorkItem(
                    album_id=1, work_type_id=3, construction_id=None,
                    planned_volume=5.0, origin="fact", location_id=None,
                ),
            ])
            db.commit()

        # Call rd_work_rows endpoint
        response = client.get("/api/rd/work-rows?album_id=1")
        assert response.status_code == 200, response.text

        data = response.json()
        assert len(data) == 3

        # Verify family_key field
        for row in data:
            assert "family_key" in row
            if row["work_type_id"] == 1:
                assert row["family_key"] == "concrete"
            elif row["work_type_id"] == 2:
                assert row["family_key"] == "rebar"
            elif row["work_type_id"] == 3:
                assert row["family_key"] == "mech"
    finally:
        engine.dispose()


def test_work_rows_have_location_fields():
    """Проверяет, что rd_work_rows включает location_id и location_label."""
    engine, client, current = _setup()
    try:
        # Create work items with different locations
        with Session(engine) as db:
            db.add_all([
                AlbumWorkItem(
                    album_id=1, work_type_id=1, construction_id=1,
                    planned_volume=10.0, origin="pdf", location_id=1,
                ),
                AlbumWorkItem(
                    album_id=1, work_type_id=1, construction_id=None,
                    planned_volume=5.0, origin="fact", location_id=None,
                ),
            ])
            db.commit()

        # Call rd_work_rows endpoint
        response = client.get("/api/rd/work-rows?album_id=1")
        assert response.status_code == 200, response.text

        data = response.json()
        assert len(data) == 2

        # Verify location fields
        for row in data:
            assert "location_id" in row
            assert "location_label" in row
            if row["location_id"]:
                assert row["location_label"] == "Пом. 12 А"
            else:
                assert row["location_id"] is None
                assert row["location_label"] is None
    finally:
        engine.dispose()


def test_work_rows_filters_by_construction_type():
    """Проверяет фильтр construction_type_id в rd_work_rows."""
    engine, client, current = _setup()
    try:
        # Create work items in different construction types
        with Session(engine) as db:
            db.add_all([
                AlbumWorkItem(
                    album_id=1, work_type_id=1, construction_id=1,
                    planned_volume=10.0, origin="pdf", location_id=1,
                ),
                AlbumWorkItem(
                    album_id=1, work_type_id=2, construction_id=1,
                    planned_volume=20.0, origin="excel", location_id=1,
                ),
                AlbumWorkItem(
                    album_id=2, work_type_id=1, construction_id=3,
                    planned_volume=15.0, origin="pdf", location_id=1,
                ),
            ])
            db.commit()

        # Filter by construction_type_id=1 (concrete)
        response = client.get("/api/rd/work-rows?construction_type_id=1")
        assert response.status_code == 200, response.text

        data = response.json()
        assert len(data) == 2
        for row in data:
            assert row["construction_type_id"] == 1
            assert row["construction_type"] == "Бетонные работы"

        # Filter by construction_type_id=2 (rebar)
        response = client.get("/api/rd/work-rows?construction_type_id=2")
        assert response.status_code == 200, response.text

        data = response.json()
        assert len(data) == 1
        assert data[0]["construction_type_id"] == 2
        assert data[0]["construction_type"] == "Армирование"
    finally:
        engine.dispose()


def test_work_rows_filters_by_category():
    """Проверяет фильтр category_id в rd_work_rows."""
    engine, client, current = _setup()
    try:
        # Create work items in different categories
        with Session(engine) as db:
            db.add_all([
                AlbumWorkItem(
                    album_id=1, work_type_id=1, construction_id=1,
                    planned_volume=10.0, origin="pdf", location_id=1,
                ),
                AlbumWorkItem(
                    album_id=1, work_type_id=2, construction_id=1,
                    planned_volume=20.0, origin="excel", location_id=1,
                ),
            ])
            db.commit()

        # Filter by category_id=1 (concrete)
        response = client.get("/api/rd/work-rows?category_id=1")
        assert response.status_code == 200, response.text

        data = response.json()
        assert len(data) == 1
        assert data[0]["work_type_id"] == 1

        # Filter by category_id=2 (rebar)
        response = client.get("/api/rd/work-rows?category_id=2")
        assert response.status_code == 200, response.text

        data = response.json()
        assert len(data) == 1
        assert data[0]["work_type_id"] == 2
    finally:
        engine.dispose()


def test_work_rows_filters_by_album():
    """Проверяет фильтр album_id в rd_work_rows."""
    engine, client, current = _setup()
    try:
        # Create work items in different albums
        with Session(engine) as db:
            db.add_all([
                AlbumWorkItem(
                    album_id=1, work_type_id=1, construction_id=1,
                    planned_volume=10.0, origin="pdf", location_id=1,
                ),
                AlbumWorkItem(
                    album_id=2, work_type_id=1, construction_id=3,
                    planned_volume=15.0, origin="excel", location_id=1,
                ),
            ])
            db.commit()

        # Filter by album_id=1
        response = client.get("/api/rd/work-rows?album_id=1")
        assert response.status_code == 200, response.text

        data = response.json()
        assert len(data) == 1
        assert data[0]["album"] == "Альбом 1"

        # Filter by album_id=2
        response = client.get("/api/rd/work-rows?album_id=2")
        assert response.status_code == 200, response.text

        data = response.json()
        assert len(data) == 1
        assert data[0]["album"] == "Альбом 2"
    finally:
        engine.dispose()


def test_work_rows_filter_by_query():
    """Проверяет фильтр q (search) в rd_work_rows."""
    engine, client, current = _setup()
    try:
        # Create work items with different names
        with Session(engine) as db:
            db.add_all([
                AlbumWorkItem(
                    album_id=1, work_type_id=1, construction_id=1,
                    planned_volume=10.0, origin="pdf", location_id=1,
                ),
                AlbumWorkItem(
                    album_id=1, work_type_id=2, construction_id=1,
                    planned_volume=20.0, origin="excel", location_id=1,
                ),
            ])
            db.commit()

        # Search by work type name
        response = client.get("/api/rd/work-rows?q=Бетонирование")
        assert response.status_code == 200, response.text

        data = response.json()
        assert len(data) == 1
        assert data[0]["work_type"] == "Бетонирование"

        # Search by construction designation
        response = client.get("/api/rd/work-rows?q=Км1.1")
        assert response.status_code == 200, response.text

        data = response.json()
        assert len(data) == 1
        assert data[0]["construction"] == "Км1.1"
    finally:
        engine.dispose()
