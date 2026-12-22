from datetime import date
from types import SimpleNamespace

import pytest
import fitz
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import AccessRole, DrawingAlbum, Section, ShiftReport, ShiftRollcall, Site, Speciality, User, Worker, Zone
from app.routers import reports
from app.security import create_token, current_user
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
            Worker(id=1, full_name="Петров Пётр Петрович", personnel_number="T-1234567",
                   speciality=Speciality(name="Монтажник")),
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


@pytest.mark.parametrize("rollcall", [("foreman", "foreman"), ("reinforcement", "foreman")], indirect=True)
def test_rollcall_pdf_requires_confirmation_and_respects_report_access(rollcall):
    client, actor = rollcall
    url = "/api/reports/1/rollcall.pdf"
    assert client.get(url).status_code == 409
    client.post(CONFIRM, json={"front": "Монтаж"}).raise_for_status()
    response = client.get(url).raise_for_status()
    assert response.headers["content-type"] == "application/pdf"
    assert "no-store" in response.headers["cache-control"]
    assert "2026-06-01_day.pdf" in response.headers["content-disposition"]
    with fitz.open(stream=response.content, filetype="pdf") as document:
        text = "\n".join(page.get_text() for page in document)
        for page in document:
            assert page.rect.width < page.rect.height  # A4 portrait
            assert abs(page.rect.width - 595.28) < 1 and abs(page.rect.height - 841.89) < 1
            assert all(word[0] >= 0 and word[2] <= page.rect.width for word in page.get_text("words"))
        spans = [span for block in document[0].get_text("dict")["blocks"] if "lines" in block
                 for line in block["lines"] for span in line["spans"]]
        assert any(span["text"] == "ФИО" and span["color"] == 0xffffff for span in spans)
    for expected in ("Табель на начало смены", "Иванов Иван Иванович", "Петров Пётр Петрович",
                     "Сидоров Степан Семёнович", "Медосмотр", "Учебная площадка", "ФИО", "Явка", "Место работ"):
        assert expected in text
    for omitted in ("Фронт работ", "Монтаж", "Табельный №", "Специальность", "T-1234567", "Монтажник"):
        assert omitted not in text
    actor.id = 2
    assert client.get(url).status_code == 403


def test_rollcall_pdf_handles_multiple_pages(rollcall):
    client, _ = rollcall
    client.post(CONFIRM, json={"front": "Монтаж " * 500}).raise_for_status()
    # Populate through the same database fixture used by the endpoint.
    db_generator = client.app.dependency_overrides[get_db]()
    db = next(db_generator)
    try:
        for index in range(3, 90):
            db.add(Worker(id=index, full_name=f"Работник номер {index}"))
            db.add(ShiftRollcall(report_id=1, worker_id=index, present=True))
        db.commit()
    finally:
        db_generator.close()
    response = client.get("/api/reports/1/rollcall.pdf").raise_for_status()
    with fitz.open(stream=response.content, filetype="pdf") as document:
        assert len(document) > 1
        assert all(page.rect.width < page.rect.height for page in document)
        assert all(word[0] >= 0 and word[2] <= page.rect.width
                   for page in document for word in page.get_text("words"))
        text = "\n".join(page.get_text() for page in document)
    assert "Работник номер 89" in text
    assert "По списку: 89" in text


def test_custom_foreman_pdf_access_uses_page_grants_and_ownership(rollcall):
    client, _ = rollcall
    client.post(CONFIRM, json={"front": "Монтаж"}).raise_for_status()
    db_generator = client.app.dependency_overrides[get_db]()
    db = next(db_generator)
    try:
        db.add(AccessRole(code="custom", title="Прораб", permissions=[], page_modes={"/daily-report": "menu"},
                          work_mode="foreman"))
        db.add(User(id=2, username="other", full_name="Другой прораб", password_hash="none", role="custom"))
        db.get(User, 1).role = "custom"
        db.commit()
        client.app.dependency_overrides.pop(current_user)
        token = create_token(1, "foreman", "custom", 0)
        other_token = create_token(2, "other", "custom", 0)
        url = "/api/reports/1/rollcall.pdf"
        assert client.get(url, headers={"Authorization": f"Bearer {token}"}).status_code == 200
        assert client.get(url, headers={"Authorization": f"Bearer {other_token}"}).status_code == 403
        db.get(AccessRole, "custom").page_modes = {"/daily-report": "closed"}
        db.commit()
        assert client.get(url, headers={"Authorization": f"Bearer {token}"}).status_code == 403
    finally:
        db_generator.close()
