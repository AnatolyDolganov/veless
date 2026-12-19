from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import DrawingAlbum, Section, ShiftReport, ShiftRollcall, Site, User, Worker, Zone
from app.routers import reports
from app.security import current_user
from app.services.rollcall_message import format_rollcall
from app.services.work_location import place_path

CONFIRM = "/api/reports/1/rollcall/confirm"


def test_message_shortens_each_location_and_keeps_short_paths():
    root = Zone(id=1, name="Аэровокзальный комплекс")
    building = Zone(id=2, name="Основное здание", parent=root)
    section = Section(id=1, name="Секция 1", zone=building)
    album = DrawingAlbum(id=1, code="КЖ-33", section=section)
    other = Section(id=2, name="Секция 2")
    report = SimpleNamespace(
        shift="day", report_date=date(2026, 6, 1), foreman=SimpleNamespace(full_name="Прораб"),
        site=SimpleNamespace(name="Аэропорт"), section=section, album=album, zone=building,
        rollcall_front=None,
        rollcall=[
            SimpleNamespace(present=True, inherits_place=True),
            SimpleNamespace(present=True, inherits_place=False, section=other, album=None, zone=None),
            SimpleNamespace(present=True, inherits_place=True),
        ],
    )

    message = format_rollcall(report, correction=False)
    assert "Место работ: Основное здание → Секция 1 → КЖ-33 / Секция 2\n" in message
    assert "Аэропорт" not in message
    assert "Аэровокзальный комплекс" not in message


def test_message_treats_arrow_in_name_as_part_of_branch():
    root = Zone(id=1, name="Корень")
    building = Zone(id=2, name="Основное здание", parent=root)
    section = Section(id=1, name="Секция 1 → запад", zone=building)
    album = DrawingAlbum(id=1, code="КЖ-33", section=section)
    report = SimpleNamespace(
        shift="day", report_date=date(2026, 6, 1), foreman=SimpleNamespace(full_name="Прораб"),
        site=SimpleNamespace(name="Аэропорт"), section=section, album=album, zone=building,
        rollcall_front=None, rollcall=[],
    )
    assert "Место работ: Основное здание → Секция 1 → запад → КЖ-33\n" in format_rollcall(
        report, correction=False
    )
    assert place_path(section, album, building) == (
        "Корень → Основное здание → Секция 1 → запад → КЖ-33"
    )


@pytest.fixture
def rollcall(request):
    role, effective_role = getattr(request, "param", ("foreman", "foreman"))
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            Site(id=1, name="Учебная площадка"),
            User(id=1, username="foreman", full_name="Иванов Иван Иванович", password_hash="none", role=role),
            Worker(id=1, full_name="Петров Пётр Петрович"),
            Worker(id=2, full_name="Сидоров Степан Семёнович"),
            ShiftReport(id=1, site_id=1, foreman_id=1, report_date=date(2026, 6, 1), shift="day"),
            ShiftRollcall(report_id=1, worker_id=1, present=True),
            ShiftRollcall(report_id=1, worker_id=2, present=False, absence_reason="Медосмотр"),
        ])
        db.commit()

    actor = SimpleNamespace(id=1, username="foreman", role=role, effective_role=effective_role, work_mode="foreman")
    def local_db():
        with Session(engine, autoflush=False) as db:
            yield db

    app = FastAPI()
    app.include_router(reports.router, prefix="/api")
    app.dependency_overrides.update({get_db: local_db, current_user: lambda: actor})
    with TestClient(app) as client:
        yield client, actor
    engine.dispose()


def test_confirmation_returns_saved_counts_and_absences(rollcall):
    client, _ = rollcall
    result = client.post(CONFIRM, json={"front": "Монтаж опалубки"}).raise_for_status().json()
    text = result["rollcall_message"]
    for line in (
        "Перекличка · 01.06.2026 · Дневная смена",
        "Прораб: Иванов Иван Иванович",
        "По табелю: 2 · На выходе: 1",
        "Место работ: Учебная площадка",
        "Фронт работ: Монтаж опалубки",
        "Сидоров Степан Семёнович — Медосмотр",
    ):
        assert line in text
    assert "Петров" not in text

    stored = client.get("/api/reports/1").raise_for_status().json()
    assert stored["rollcall_at"] == result["rollcall_at"]
    assert stored["rollcall_front"] == "Монтаж опалубки"


def test_correction_keeps_first_submission_and_returns_latest_front(rollcall):
    client, _ = rollcall
    result = client.post(CONFIRM, json={"front": "Монтаж"}).raise_for_status().json()
    front = "А" * 4000
    revised = client.post(CONFIRM, json={"front": front}).raise_for_status().json()
    assert revised["rollcall_at"] == result["rollcall_at"]
    assert revised["rollcall_updated_at"]
    text = revised["rollcall_message"]
    assert text.startswith("Уточнение переклички")
    assert front in text
    assert "Сидоров Степан Семёнович — Медосмотр" in text


def test_rejected_and_admin_submissions_do_not_provide_copy_text(rollcall):
    client, actor = rollcall
    rejected = client.post(CONFIRM, json={"front": ""})
    assert rejected.status_code == 422
    assert "rollcall_message" not in rejected.json()

    actor.id = 2
    forbidden = client.post(CONFIRM, json={"front": "Монтаж"})
    assert forbidden.status_code == 403
    assert "rollcall_message" not in forbidden.json()

    actor.role = actor.effective_role = "admin"
    result = client.post(CONFIRM, json={"front": "Монтаж"}).raise_for_status().json()
    assert result["rollcall_at"]
    assert "rollcall_message" not in result


@pytest.mark.parametrize("rollcall", [
    ("reinforcement", "reinforcement"),
    ("reinforcement", "foreman"),
], indirect=True)
def test_reinforcement_foreman_can_copy_own_rollcall_without_front(rollcall):
    client, actor = rollcall
    confirmed = client.post(CONFIRM, json={}).raise_for_status().json()
    text = confirmed["rollcall_message"]
    assert confirmed["rollcall_at"]
    assert confirmed["rollcall_front"] is None
    for expected in (
        "Перекличка · 01.06.2026 · Дневная смена",
        "Прораб: Иванов Иван Иванович",
        "По табелю: 2 · На выходе: 1",
        "Место работ: Учебная площадка",
        "Фронт работ: не указан",
        "Сидоров Степан Семёнович — Медосмотр",
    ):
        assert expected in text

    client.patch("/api/reports/1", json={"rollcall_front": "Изготовление каркасов"}).raise_for_status()
    revised = client.post(CONFIRM, json={}).raise_for_status().json()
    assert revised["rollcall_at"] == confirmed["rollcall_at"]
    assert revised["rollcall_updated_at"]
    assert revised["rollcall_front"] == "Изготовление каркасов"
    assert revised["rollcall_message"].startswith("Уточнение переклички")
    assert "Фронт работ: Изготовление каркасов" in revised["rollcall_message"]

    actor.id = 2
    assert client.post(CONFIRM, json={}).status_code == 403
    actor.role = actor.effective_role = "admin"
    assert "rollcall_message" not in client.post(CONFIRM, json={}).raise_for_status().json()
