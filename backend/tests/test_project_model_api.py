from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import (
    AccessRole,
    AlbumConstruction,
    AuditLog,
    ConstructionType,
    DrawingAlbum,
    RdWorkRule,
    ShiftReport,
    Site,
    Unit,
    User,
    WorkFact,
    WorkLocation,
    WorkType,
    WorkTypeCategory,
)
from app.routers import project_model, refs, work_places
from app.security import create_token


@pytest.fixture
def api():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            AccessRole(code="admin", title="Admin", permissions=[], page_modes={}, revision=1),
            AccessRole(code="engineer", title="Engineer", permissions=[], page_modes={}, revision=1),
            AccessRole(code="foreman", title="Foreman", permissions=[], page_modes={}, revision=1),
            User(id=1, username="admin", full_name="Admin", password_hash="!", role="admin"),
            User(id=2, username="engineer", full_name="Engineer", password_hash="!", role="engineer"),
            User(id=3, username="foreman", full_name="Foreman", password_hash="!", role="foreman"),
            Site(id=1, name="Объект"),
            Unit(id=1, name="м3"),
            WorkTypeCategory(id=1, name="Бетонные работы", code="concrete",
                             sort_order=30, requires_construction=True),
            WorkTypeCategory(id=2, name="Подготовительные работы", code="prep", sort_order=20),
            WorkType(id=1, name="Бетонирование", unit_id=1, category_id=1),
            WorkType(id=2, name="Подготовка", unit_id=1, category_id=2),
            DrawingAlbum(id=1, code="КЖ-1", site_id=1),
            AlbumConstruction(id=1, album_id=1, name="Колонна", designation="Км1.1",
                              designation_key="км1.1"),
        ])
        db.commit()
    app = FastAPI()
    app.include_router(project_model.router, prefix="/api")
    app.include_router(refs.router, prefix="/api")
    app.include_router(work_places.router, prefix="/api")

    def local_db():
        with Session(engine, autoflush=False) as db:
            yield db

    app.dependency_overrides[get_db] = local_db
    tokens = {
        name: {"Authorization": "Bearer " + create_token(uid, name, name, 0)}
        for uid, name in ((1, "admin"), (2, "engineer"), (3, "foreman"))
    }
    with TestClient(app) as client:
        yield engine, client, tokens
    engine.dispose()


def test_work_locations_crud_rbac_and_tree(api):
    engine, client, tokens = api
    foreman, engineer = tokens["foreman"], tokens["engineer"]
    payload = {"data": {"site_id": 1, "kind": "level", "name": "Отметка -3.750",
                        "elevation_label": "-3.750", "elevation_m": -3.75}}
    assert client.post("/api/work-locations", json=payload, headers=foreman).status_code == 403
    created = client.post("/api/work-locations", json=payload, headers=engineer)
    assert created.status_code == 201, created.text
    level_id = created.json()["id"]
    assert created.json()["label"] == "Отметка -3.750"

    room = client.post("/api/work-locations", json={"data": {
        "site_id": 1, "kind": "room", "name": "Помещение 12 А", "code": "12А",
        "parent_id": level_id}}, headers=engineer)
    assert room.status_code == 201, room.text
    room_id = room.json()["id"]

    tree = client.get("/api/work-locations/tree", params={"site_id": 1}, headers=foreman)
    assert tree.status_code == 200
    roots = tree.json()["items"]
    assert roots and roots[0]["id"] == level_id
    assert roots[0]["children"][0]["id"] == room_id

    bad = client.post("/api/work-locations", json={"data": {
        "site_id": 1, "kind": "unknown", "name": "X"}}, headers=engineer)
    assert bad.status_code == 422
    bad_pk = client.post("/api/work-locations", json={"data": {
        "site_id": 1, "kind": "network_segment", "name": "Участок",
        "pk_from_m": 10, "pk_to_m": 5}}, headers=engineer)
    assert bad_pk.status_code == 422

    patched = client.patch(f"/api/work-locations/{room_id}",
                           json={"data": {"name": "Помещение 12"}}, headers=engineer)
    assert patched.status_code == 200 and patched.json()["name"] == "Помещение 12"

    # использование делает удаление мягкой деактивацией
    with Session(engine) as db:
        db.add(ShiftReport(id=1, site_id=1, foreman_id=3, report_date=date(2026, 12, 1), location_id=room_id))
        db.commit()
    deleted = client.delete(f"/api/work-locations/{room_id}", headers=engineer)
    assert deleted.status_code == 409
    with Session(engine) as db:
        assert db.get(WorkLocation, room_id).is_active is False
        assert db.scalar(select(AuditLog).where(AuditLog.action == "work_location_deactivate"))


def test_construction_types_and_rules_crud_rbac(api):
    engine, client, tokens = api
    foreman, engineer = tokens["foreman"], tokens["engineer"]

    assert client.get("/api/construction-types", headers=foreman).status_code == 200
    body = {"data": {"code": "column", "name": "Колонна", "sort_order": 10}}
    assert client.post("/api/construction-types", json=body, headers=foreman).status_code == 403
    created = client.post("/api/construction-types", json=body, headers=engineer)
    assert created.status_code == 201, created.text
    ct_id = created.json()["id"]
    assert client.post("/api/construction-types", json=body, headers=engineer).status_code == 409
    patched = client.patch(f"/api/construction-types/{ct_id}",
                           json={"data": {"name": "Колонны"}}, headers=engineer)
    assert patched.status_code == 200 and patched.json()["name"] == "Колонны"

    rules = client.get("/api/rd-work-rules", headers=foreman)
    assert rules.status_code == 200
    rule_body = {"data": {"name": "Бетон", "source_kind": "spec_concrete",
                          "work_type_id": 1, "quantity_factor": 1.0, "scope_mode": "auto"}}
    assert client.post("/api/rd-work-rules", json=rule_body, headers=foreman).status_code == 403
    created_rule = client.post("/api/rd-work-rules", json=rule_body, headers=engineer)
    assert created_rule.status_code == 201, created_rule.text
    rule_id = created_rule.json()["id"]
    assert created_rule.json()["work_type_name"] == "Бетонирование"
    bad = client.post("/api/rd-work-rules", json={"data": {
        "name": "Плохое", "source_kind": "nope", "work_type_id": 1}}, headers=engineer)
    assert bad.status_code == 422
    bad_factor = client.post("/api/rd-work-rules", json={"data": {
        "name": "Ноль", "source_kind": "spec_aux", "work_type_id": 1,
        "quantity_factor": 0}}, headers=engineer)
    assert bad_factor.status_code == 422
    deleted = client.delete(f"/api/rd-work-rules/{rule_id}", headers=engineer)
    assert deleted.status_code == 200
    with Session(engine) as db:
        assert db.get(RdWorkRule, rule_id) is None


def test_work_type_categories_flags_and_work_types_response(api):
    _, client, tokens = api
    engineer, foreman = tokens["engineer"], tokens["foreman"]
    categories = client.get("/api/refs/work-type-categories", headers=foreman)
    assert categories.status_code == 200
    concrete = next(c for c in categories.json()["items"] if c["id"] == 1)
    assert concrete["code"] == "concrete" and concrete["requires_construction"] is True

    created = client.post("/api/refs/work-type-categories",
                          json={"data": {"name": "Новая категория", "code": "newcat",
                                         "sort_order": 5, "requires_construction": True}},
                          headers=engineer)
    assert created.status_code == 201, created.text
    assert created.json()["requires_construction"] is True
    assert created.json()["code"] == "newcat" and created.json()["sort_order"] == 5

    work_types = client.get("/api/refs/work-types", headers=foreman)
    assert work_types.status_code == 200
    row = next(w for w in work_types.json()["items"] if w["id"] == 1)
    assert row["category_id"] == 1
    assert row["category_name"] == "Бетонные работы"
    assert row["requires_construction"] is True
    assert row["category"] == "Бетонные работы"


def test_construction_classification_fields_and_patch(api):
    engine, client, tokens = api
    engineer, foreman = tokens["engineer"], tokens["foreman"]
    listed = client.get("/api/work-places/constructions", params={"album_id": 1}, headers=foreman)
    assert listed.status_code == 200
    row = listed.json()["items"][0]
    assert row["designation"] == "Км1.1"
    assert "construction_type_id" in row and "family_key" in row and "location_id" in row

    # переклассификация инженером, прорабу запрещена
    with Session(engine) as db:
        ctype = db.scalar(select(ConstructionType).where(ConstructionType.code == "column"))
        if ctype is None:
            ctype = ConstructionType(code="column", name="Колонна")
            db.add(ctype)
            db.commit()
            ctype = db.scalar(select(ConstructionType).where(ConstructionType.code == "column"))
        cid = ctype.id
    assert client.patch("/api/work-places/constructions/1",
                        json={"construction_type_id": cid}, headers=foreman).status_code == 403
    patched = client.patch("/api/work-places/constructions/1",
                           json={"construction_type_id": cid}, headers=engineer)
    assert patched.status_code == 200, patched.text
    assert patched.json()["construction_type_id"] == cid
    assert patched.json()["construction_type"]["code"] == "column"
    filtered = client.get("/api/work-places/constructions",
                          params={"album_id": 1, "construction_type_id": cid}, headers=foreman)
    assert [i["id"] for i in filtered.json()["items"]] == [1]
    empty = client.get("/api/work-places/constructions",
                       params={"album_id": 1, "construction_type_id": 9999}, headers=foreman)
    assert empty.json()["items"] == []
    assert client.patch("/api/work-places/constructions/1",
                        json={"construction_type_id": 9999}, headers=engineer).status_code == 422
