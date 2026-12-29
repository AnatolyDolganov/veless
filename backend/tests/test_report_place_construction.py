"""Задача 3: место и конструкция в сменном отчёте и фактах.

Проверяет реальный путь через API и тестовую БД: сохранение черновика,
отправку, проверку инженером и запись `work_facts.location_id` /
`construction_id`.
"""
from datetime import date, datetime
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import (
    AlbumConstruction,
    DrawingAlbum,
    ShiftReport,
    ShiftRollcall,
    Site,
    Unit,
    User,
    Worker,
    WorkFact,
    WorkLocation,
    WorkType,
    WorkTypeCategory,
)
from app.routers import facts, reports
from app.security import current_user


def _user(user_id: int, role: str) -> SimpleNamespace:
    names = {1: ("foreman", "Прораб"), 2: ("engineer", "Инженер")}
    username, full_name = names[user_id]
    return SimpleNamespace(id=user_id, username=username, full_name=full_name,
                           role=role, effective_role=role)


def _report(engine, day: date, shift: str = "day") -> int:
    with Session(engine) as db:
        report = ShiftReport(
            site_id=1, foreman_id=1, report_date=day, shift=shift, status="draft",
            rollcall_at=datetime.combine(day, datetime.min.time()).replace(hour=8),
        )
        db.add(report)
        db.flush()
        db.add(ShiftRollcall(report_id=report.id, worker_id=1, present=True, hours=8))
        db.commit()
        return report.id


def _sign_and_submit(client, rid: int):
    signed = client.post(f"/api/reports/{rid}/sign", json={})
    assert signed.status_code == 200, signed.text
    return client.post(f"/api/reports/{rid}/submit")


def _setup():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            Site(id=1, name="Объект"),
            Unit(id=1, name="м3", code="м3"),
            WorkTypeCategory(id=1, name="Бетонные работы", code="concrete",
                             sort_order=30, requires_construction=True),
            WorkTypeCategory(id=2, name="Отделочные работы", code="finishing",
                             sort_order=110, requires_construction=False),
            WorkTypeCategory(id=3, name="Армирование", code="rebar",
                             sort_order=50, requires_construction=True),
            WorkType(id=1, name="Бетонирование", unit_id=1, category_id=1, is_concrete=True),
            WorkType(id=2, name="Отделка стен", unit_id=1, category_id=2),
            WorkType(id=3, name="Монтаж арматуры", unit_id=1, category_id=3, is_rebar=True),
            User(id=1, username="foreman", full_name="Прораб", password_hash="!",
                 role="foreman"),
            User(id=2, username="engineer", full_name="Инженер", password_hash="!",
                 role="engineer"),
            Worker(id=1, full_name="Рабочий Один"),
            DrawingAlbum(id=1, site_id=1, code="КЖ-1", name="Альбом РД", kind="КЖ"),
            AlbumConstruction(id=1, album_id=1, name="Колонна", designation="Км1.1",
                              designation_key="км1.1"),
            WorkLocation(id=1, site_id=1, kind="room", name="Помещение 12 А", code="12А",
                         is_active=True),
            WorkLocation(id=2, site_id=1, kind="network_segment", name="Участок сети",
                         system_label="К1", point_from="КОЛ-12", point_to="КОЛ-13",
                         is_active=True),
        ])
        db.commit()

    app = FastAPI()
    app.include_router(reports.router, prefix="/api")
    app.include_router(facts.router, prefix="/api")
    current = _user(1, "foreman")

    def local_db():
        with Session(engine, autoflush=False) as db:
            yield db

    app.dependency_overrides[get_db] = local_db
    app.dependency_overrides[current_user] = lambda: current
    client = TestClient(app)
    return engine, client, current


def test_room_work_without_construction_submits_verifies_and_fact_keeps_location():
    engine, client, current = _setup()
    try:
        rid = _report(engine, date(2026, 12, 1))
        response = client.post(f"/api/reports/{rid}/work-items", json={
            "work_type_id": 2, "volume": 5, "hours": 8, "status": "done",
            "location_id": 1,
        })
        assert response.status_code == 201, response.text
        item = response.json()["work_items"][-1]
        assert item["construction_id"] is None and item["album_id"] is None
        assert item["location_id"] == 1
        assert item["location_label"] == "Пом. 12А"

        response = _sign_and_submit(client, rid)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "submitted"

        current.__dict__.update(_user(2, "engineer").__dict__)
        response = client.post(f"/api/reports/{rid}/verify")
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "verified"

        response = client.get(f"/api/facts/{item['fact_id']}")
        assert response.status_code == 200, response.text
        fact = response.json()
        assert fact["location_id"] == 1
        assert fact["location_label"] == "Пом. 12А"
        assert fact["construction_id"] is None
        with Session(engine) as db:
            row = db.get(WorkFact, item["fact_id"])
            assert row is not None
            assert (row.location_id, row.construction_id, row.report_id) == (1, None, rid)
    finally:
        engine.dispose()


def test_network_segment_work_without_construction_submits_and_keeps_location():
    engine, client, current = _setup()
    try:
        rid = _report(engine, date(2026, 12, 2))
        response = client.post(f"/api/reports/{rid}/work-items", json={
            "work_type_id": 2, "volume": 10, "hours": 8, "status": "done",
            "location_id": 2,
        })
        assert response.status_code == 201, response.text
        item = response.json()["work_items"][-1]
        assert item["construction_id"] is None and item["album_id"] is None
        assert item["location_id"] == 2
        assert item["location_label"] == "К1: КОЛ-12 → КОЛ-13"

        response = _sign_and_submit(client, rid)
        assert response.status_code == 200, response.text
        current.__dict__.update(_user(2, "engineer").__dict__)
        response = client.post(f"/api/reports/{rid}/verify")
        assert response.status_code == 200, response.text

        with Session(engine) as db:
            row = db.get(WorkFact, item["fact_id"])
            assert row is not None and row.location_id == 2
            assert row.construction_id is None and row.album_id is None
    finally:
        engine.dispose()


def test_requires_construction_blocks_submit_until_real_construction_selected():
    engine, client, current = _setup()
    try:
        rid = _report(engine, date(2026, 12, 3))
        response = client.post(f"/api/reports/{rid}/work-items", json={
            "work_type_id": 1, "volume": 5, "hours": 8, "status": "done",
            "location_id": 1,
        })
        assert response.status_code == 201, response.text
        item = response.json()["work_items"][-1]
        assert item["construction_id"] is None

        response = _sign_and_submit(client, rid)
        assert response.status_code == 422, response.text
        assert "конструкцию" in response.json()["detail"]

        response = client.patch(f"/api/reports/{rid}/work-items/{item['id']}", json={
            "work_type_id": 1, "volume": 5, "construction_id": 1, "location_id": 1,
        })
        assert response.status_code == 200, response.text
        fixed = next(x for x in response.json()["work_items"] if x["id"] == item["id"])
        assert fixed["construction_id"] == 1
        assert fixed["album_id"] == 1

        response = _sign_and_submit(client, rid)
        assert response.status_code == 200, response.text
        current.__dict__.update(_user(2, "engineer").__dict__)
        response = client.post(f"/api/reports/{rid}/verify")
        assert response.status_code == 200, response.text

        with Session(engine) as db:
            row = db.get(WorkFact, fixed["fact_id"])
            assert row is not None
            assert (row.construction_id, row.location_id) == (1, 1)
    finally:
        engine.dispose()


def test_place_is_required_on_submit_even_for_category_without_construction():
    engine, client, current = _setup()
    try:
        rid = _report(engine, date(2026, 12, 4))
        response = client.post(f"/api/reports/{rid}/work-items", json={
            "work_type_id": 2, "volume": 1, "hours": 8, "status": "done",
        })
        assert response.status_code == 201, response.text
        item = response.json()["work_items"][-1]
        assert item["location_id"] is None

        response = _sign_and_submit(client, rid)
        assert response.status_code == 422, response.text
        assert "укажите место" in response.json()["detail"]

        response = client.patch(f"/api/reports/{rid}/work-items/{item['id']}", json={
            "work_type_id": 2, "volume": 1, "location_id": 1,
        })
        assert response.status_code == 200, response.text
        response = _sign_and_submit(client, rid)
        assert response.status_code == 200, response.text
    finally:
        engine.dispose()
