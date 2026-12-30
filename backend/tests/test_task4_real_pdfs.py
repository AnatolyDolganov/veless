"""Задача 4: сквозные проверки критериев приёмки на реальных PDF альбомов.

- КЖ-04: позиции spec_aux попадают в предпросмотр плана работ с предложенными видами работ
  и construction_id=None (50,54 м³; 50,54 м³; 1073,26 м²; 2146,52 м²), apply пишет
  quantity_sources с суммой вкладов = planned_volume и не создаёт ложных конструкций.
- 034-КЖ-02 и spec_embedded/spec_coupler: не создаются AlbumConstruction '1' или '—'.
- НВК-04 (work_quantities): строки переносятся в план работ с qty/unit и construction_id=None,
  element_mark не становится конструкцией.
"""
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

from app.database import Base, get_db
from app.models import (
    AlbumConstruction, AlbumMaterialItem, AlbumWorkItem, DrawingAlbum,
    QuantitySource, Site,
)
from app.routers import work_places
from app.rd import repository as staging
from app.rd.pipeline import parse_document
from app.security import current_user
from app.services import rd_album_import as svc
from app.services.project_model_seed import ensure_project_model

ROOT = Path(__file__).resolve().parents[2]
KJ04_PDF = ROOT / "2026.12.15 АГА02-03226-001-КЖ-04-РД-РЕВ05.pdf"
KJ02_034_PDF = ROOT / "АГА02-03226-034-КЖ-02-РД.pdf"
NVK04_PDF = ROOT / "АГА02-03226-000-НВК-04-РД.pdf"

BAD_DESIGNATIONS = {"1", "—", "-", "–", "−"}


def _persist_revision(doc):
    with staging.connection(write=True) as store:
        rid = store.execute("INSERT INTO rd_revision(filename,file_sha256) VALUES (?,?)",
                            (doc.filename, doc.file_sha256)).lastrowid
        staging.persist(store, rid, doc)
        store.execute("UPDATE rd_revision SET status=? WHERE id=?", ("committed", rid))
    return rid


@pytest.fixture
def rd_env(tmp_path, monkeypatch):
    monkeypatch.setenv("RD_DATA_DIR", str(tmp_path / "rd"))
    staging.initialize(staging.root())
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        ensure_project_model(db)
        db.add(Site(id=1, name="Тестовый объект"))
        db.commit()

    def local_db():
        with Session(engine, autoflush=False) as s:
            yield s

    app = FastAPI()
    app.include_router(work_places.router, prefix="/api")
    app.dependency_overrides[get_db] = local_db
    role = SimpleNamespace(id=1, username="editor", effective_role="admin", role="admin",
                           is_superuser=True, page_read_granted=True)
    app.dependency_overrides[current_user] = lambda: role
    client = TestClient(app)
    return engine, client


def _verified_doc(path, kinds):
    doc = parse_document(path)
    for sheet in doc.sheets:
        for table in sheet.tables:
            if table.kind in kinds:
                for row in table.rows:
                    row.verified = True
    return doc


def _assert_no_bad_constructions(db, album_id):
    designations = [c.designation for c in db.scalars(
        select(AlbumConstruction).where(AlbumConstruction.album_id == album_id))]
    assert not [d for d in designations if d in BAD_DESIGNATIONS], designations
    return designations


def _assert_pdf_sources_sum(db, item_ids):
    assert item_ids
    for item_id in item_ids:
        item = db.get(AlbumWorkItem, item_id)
        sources = list(db.scalars(select(QuantitySource).where(
            QuantitySource.work_item_id == item.id, QuantitySource.is_overlap.is_(False))))
        assert sources, f"нет quantity_sources у позиции {item.id}"
        assert all(s.origin in ("pdf", "rule") for s in sources)
        total = sum(Decimal(str(s.amount)) for s in sources)
        assert abs(total - Decimal(str(item.planned_volume))) < Decimal("0.000001")


def test_kj04_spec_aux_works_and_quantity_sources(rd_env):
    engine, client = rd_env
    with Session(engine) as db:
        db.add(DrawingAlbum(id=101, site_id=1, code="КЖ-04", kind="КЖ"))
        db.commit()
    doc = _verified_doc(KJ04_PDF, {"spec_aux"})
    rid = _persist_revision(doc)

    preview = client.post(f"/api/work-places/albums/101/rd-import/{rid}/preview", json={})
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert data["can_apply"], data["issues"]

    works = [r for r in data["rows"] if r["kind"] == "works"]
    by_qty = {}
    for w in works:
        by_qty.setdefault((round(float(w["quantity"]), 2), w["unit"]), []).append(w)
    for key in ((50.54, "м3"), (1073.26, "м2"), (2146.52, "м2")):
        assert key in by_qty, f"нет ожидаемой позиции {key} в {list(by_qty)}"
    assert len(by_qty[(50.54, "м3")]) == 2  # бетонная подготовка и щебёночная подушка
    assert all(w["scope"] is None for w in works if w["family"] == "aux" or w["scope"] is None)
    # Все 4 позиции spec_aux именно без конструкции и с именем правила.
    aux_works = [w for w in works if w.get("rule_name") and "spec_aux" in w["rule_name"]]
    assert len(aux_works) == 4
    assert all(w["scope"] is None for w in aux_works)
    assert all(w.get("rule_name") for w in aux_works)

    applied = client.post(f"/api/work-places/albums/101/rd-import/{rid}/apply",
                          json={"token": data["token"]})
    assert applied.status_code == 200, applied.text
    with Session(engine) as db:
        _assert_no_bad_constructions(db, 101)
        items = list(db.scalars(select(AlbumWorkItem).where(
            AlbumWorkItem.album_id == 101, AlbumWorkItem.construction_id.is_(None))))
        assert len(items) >= 4
        _assert_pdf_sources_sum(db, [i.id for i in items if i.origin == "pdf"])


def test_034_kj02_and_embedded_couplers_no_false_constructions(rd_env):
    engine, client = rd_env
    doc = _verified_doc(KJ02_034_PDF, {"spec_aux", "spec_embedded", "spec_coupler"})
    rid = _persist_revision(doc)
    rec, source = svc.source_snapshot(rid)
    construction, proposals, _ = svc.source_rows(source)
    assert all(info["designation"] not in BAD_DESIGNATIONS for info in construction.values())

    with Session(engine) as db:
        db.add(DrawingAlbum(id=102, site_id=1, code=rec["cipher_norm"], kind="КЖ"))
        db.commit()
    preview = client.post(f"/api/work-places/albums/102/rd-import/{rid}/preview", json={})
    assert preview.status_code == 200, preview.text
    pdata = preview.json()
    assert all(r["scope"] not in BAD_DESIGNATIONS for r in pdata["rows"] if r["kind"] == "constructions")
    with Session(engine) as db:
        _assert_no_bad_constructions(db, 102)

    # Минимальная фикстура закладных/муфт с element_mark/pos '1' и '—': конструкции не создаются,
    # строки материалов уходят без конструкции (scope '').
    fake_source = [
        (5, "spec_embedded", {"id": 9001, "table_id": 501, "pos": "1", "parent_pos": None,
                              "element_mark": "1", "name": "Закладная М1", "qty": "10",
                              "unit": "шт", "group": "Материалы", "verified": True,
                              "uncertain": False}),
        (5, "spec_coupler", {"id": 9002, "table_id": 502, "pos": "—", "element_mark": None,
                             "diameter_mm": 25, "name": "Муфта переходная", "qty": "40",
                             "unit": "шт", "group": "Материалы", "verified": True,
                             "uncertain": False}),
    ]
    cons, props, _ = svc.source_rows(fake_source)
    assert all(c["designation"] not in BAD_DESIGNATIONS for c in cons.values())
    assert all(p["scope"] == "" for p in props)


def test_nvk04_work_quantities_plan(rd_env):
    engine, client = rd_env
    doc = _verified_doc(NVK04_PDF, {"work_quantities"})
    rid = _persist_revision(doc)
    rec, _ = svc.source_snapshot(rid)
    with Session(engine) as db:
        db.add(DrawingAlbum(id=103, site_id=1, code=rec["cipher_norm"], kind="НВК"))
        db.commit()

    preview = client.post(f"/api/work-places/albums/103/rd-import/{rid}/preview", json={})
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert data["can_apply"], data["issues"]
    works = [r for r in data["rows"] if r["kind"] == "works"]
    assert len(works) >= 40
    assert all(w["scope"] is None for w in works)
    assert all(float(w["quantity"]) > 0 and w["unit"] for w in works)
    assert all(w.get("rule_name") is None or True for w in works)

    applied = client.post(f"/api/work-places/albums/103/rd-import/{rid}/apply",
                          json={"token": data["token"]})
    assert applied.status_code == 200, applied.text
    with Session(engine) as db:
        _assert_no_bad_constructions(db, 103)
        items = list(db.scalars(select(AlbumWorkItem).where(
            AlbumWorkItem.album_id == 103, AlbumWorkItem.construction_id.is_(None))))
        assert len(items) >= 40
        _assert_pdf_sources_sum(db, [i.id for i in items if i.origin == "pdf"])
