"""Задача 4: строки работ (rd_work_rows) и источники объёмов (quantity_sources).

Проверяет поля обогащения, фильтры (SQL и Python), сопоставление факта без конструкции,
HTTP-маршруты /dashboard/progress и /work-places/.../sources, а также идемпотентность
и раздельность единиц в quantity_sources.
"""
from datetime import date, datetime, timezone
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import (
    AlbumConstruction,
    AlbumMaterialItem,
    AlbumWorkItem,
    ConstructionType,
    DrawingAlbum,
    ExcelHistoryBatch,
    ExcelHistoryRow,
    Material,
    QuantitySource,
    Section,
    Site,
    Unit,
    WorkFact,
    WorkLocation,
    WorkType,
    WorkTypeCategory,
    WorkbookCatalogLink,
)
from app.routers import dashboard, work_places
from app.security import current_user
from app.services.album_accounting import rd_work_rows
from app.services.quantity_sources import migrate_excel_plans, sync_pdf_sources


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
            ConstructionType(id=1, code="column", name="Колонна", sort_order=1),
            ConstructionType(id=2, code="beam", name="Балка", sort_order=2),
            WorkType(id=1, name="Бетонирование", unit_id=1, category_id=1,
                     is_concrete=True, is_active=True),
            WorkType(id=2, name="Монтаж арматуры", unit_id=2, category_id=2,
                     is_rebar=True, is_active=True),
            WorkType(id=3, name="Устройство щебня", unit_id=1, category_id=1,
                     is_active=True),
            Section(id=1, site_id=1, name="Секция 1"),
            Section(id=2, site_id=1, name="Секция 2"),
            DrawingAlbum(id=1, site_id=1, section_id=1, code="КЖ-1", name="Альбом РД 1"),
            DrawingAlbum(id=2, site_id=1, section_id=2, code="КЖ-2", name="Альбом РД 2"),
            AlbumConstruction(id=1, album_id=1, name="Балка Бм2.1", designation="Бм2.1",
                              designation_key="бм2.1", construction_type_id=2, family_key="Бм2"),
            AlbumConstruction(id=2, album_id=2, name="Колонна Км1.1", designation="Км1.1",
                              designation_key="км1.1", construction_type_id=1, family_key="Км1"),
            WorkLocation(id=1, site_id=1, kind="room", name="Помещение 12А", code="12А",
                         is_active=True),
            Material(id=1, name="Бетон В30", unit_id=1, is_active=True),
        ])
        db.commit()

    app = FastAPI()
    app.include_router(dashboard.router, prefix="/api")
    app.include_router(work_places.router, prefix="/api")
    user = SimpleNamespace(id=1, username="engineer", full_name="Инженер",
                           role="engineer", effective_role="engineer",
                           page_read_granted=False)

    def local_db():
        with Session(engine, autoflush=False) as db:
            yield db

    app.dependency_overrides[get_db] = local_db
    app.dependency_overrides[current_user] = lambda: user
    return engine, TestClient(app)


def _seed_items(db):
    db.add_all([
        AlbumWorkItem(id=101, album_id=1, work_type_id=1, construction_id=1, unit_id=1,
                      planned_volume=10.0, origin="pdf", location_id=1, is_active=True),
        AlbumWorkItem(id=102, album_id=1, work_type_id=2, construction_id=1, unit_id=2,
                      planned_volume=200.0, origin="excel", is_active=True),
        AlbumWorkItem(id=103, album_id=1, work_type_id=3, construction_id=None, unit_id=1,
                      planned_volume=5.0, origin="pdf", is_active=True),
        AlbumWorkItem(id=104, album_id=2, work_type_id=1, construction_id=2, unit_id=1,
                      planned_volume=15.0, origin="pdf", is_active=True),
    ])
    db.flush()


def test_work_rows_fields_and_fact_without_construction():
    engine, _ = _setup()
    try:
        with Session(engine) as db:
            _seed_items(db)
            db.add(WorkFact(site_id=1, album_id=1, work_type_id=3, construction_id=None,
                            foreman_id=1, fact_date=date(2026, 12, 1), shift="day",
                            volume=2.5, status="verified", is_hidden=False, is_auto=False,
                            source="manual"))
            db.commit()

            rows = rd_work_rows(db, album_id=1)
            assert len(rows) == 3
            by_item = {r["work_item_id"]: r for r in rows}

            r101 = by_item[101]
            assert r101["origin"] == "pdf"
            assert r101["construction"] == "Бм2.1"
            assert r101["construction_type_id"] == 2
            assert r101["construction_type"] == "Балка"
            assert r101["family_key"] == "Бм2"
            assert r101["location_id"] == 1
            assert r101["location_label"] == "Пом. 12А"
            assert r101["section_id"] == 1
            assert r101["work_type_category_id"] == 1
            assert r101["work_type_category"] == "Бетонные работы"

            r102 = by_item[102]
            assert r102["origin"] == "excel"
            assert r102["rd_volume"] == 200.0
            assert r102["unit"] == "кг"
            assert r102["location_id"] is None and r102["location_label"] is None

            # Факт без конструкции сопоставляется с позицией без конструкции.
            r103 = by_item[103]
            assert r103["construction"] is None
            assert r103["construction_type_id"] is None
            assert r103["family_key"] is None
            assert r103["actual"] == 2.5
            assert r103["rd_volume"] == 5.0
    finally:
        engine.dispose()


def test_work_rows_filters():
    engine, _ = _setup()
    try:
        with Session(engine) as db:
            _seed_items(db)
            db.commit()

            assert {r["album_id"] for r in rd_work_rows(db, album_id=1)} == {1}
            assert {r["album_id"] for r in rd_work_rows(db, section_id=2)} == {2}
            assert len(rd_work_rows(db, construction_type_id=2)) == 2  # Бм2.1 бетон + арматура
            assert [r["work_item_id"] for r in rd_work_rows(db, category_id=2)] == [102]
            assert {r["work_item_id"] for r in rd_work_rows(db, q="бетонирование")} == {101, 104}
            assert [r["work_item_id"] for r in rd_work_rows(db, q="Км1.1")] == [104]
            assert [r["work_item_id"] for r in rd_work_rows(db, q="Пом. 12А")] == [101]
            # Комбинация фильтров
            assert rd_work_rows(db, album_id=2, category_id=2) == []
    finally:
        engine.dispose()


def test_progress_and_sources_endpoints():
    engine, client = _setup()
    try:
        with Session(engine) as db:
            _seed_items(db)
            db.add(AlbumMaterialItem(id=201, album_id=1, material_id=1, unit_id=1,
                                     planned_quantity=12.0, origin="pdf", manual_locked=False))
            db.commit()

        resp = client.get("/api/dashboard/progress", params={"album_id": 1, "category_id": 2})
        assert resp.status_code == 200, resp.text
        rd_work = resp.json()["rd_work"]
        assert [r["work_item_id"] for r in rd_work] == [102]

        resp = client.get("/api/work-places/work-items/101/sources")
        assert resp.status_code == 200, resp.text
        assert resp.json() == []

        resp = client.get("/api/work-places/material-items/201/sources")
        assert resp.status_code == 200, resp.text
        assert resp.json() == []
        assert client.get("/api/work-items/101/sources").status_code == 200
        assert client.get("/api/material-items/201/sources").status_code == 200
        assert client.get("/api/work-places/work-items/999/sources").status_code == 404
    finally:
        engine.dispose()


def test_sync_pdf_sources_dedupe_and_stale_cleanup():
    engine, _ = _setup()
    try:
        with Session(engine) as db:
            _seed_items(db)
            db.commit()
            album = db.get(DrawingAlbum, 1)
            item = db.get(AlbumWorkItem, 101)
            parts = [
                {"table_id": "t1", "source_row_id": "r1", "sheet_no": 5, "amount": 4.0},
                {"table_id": "t1", "source_row_id": "r2", "sheet_no": 5, "amount": 6.0},
            ]
            sync_pdf_sources(db, album, "works", item, parts, 10)
            sync_pdf_sources(db, album, "works", item, parts, 11)  # повтор — без дублей
            pdf_rows = list(db.scalars(select(QuantitySource).where(QuantitySource.work_item_id == item.id)))
            assert len(pdf_rows) == 2
            assert sum(r.amount for r in pdf_rows) == 10.0
            assert all(r.rd_revision_id == "11" for r in pdf_rows)

            # Дубликат ключа в одном пакете суммируется, а не затирается
            sync_pdf_sources(db, album, "works", item, [parts[0], {**parts[0], "amount": 1.0}], 12)
            pdf_rows = list(db.scalars(select(QuantitySource).where(QuantitySource.work_item_id == item.id)))
            assert len(pdf_rows) == 1
            assert pdf_rows[0].amount == 5.0

            # Пустой список удаляет все PDF-источники позиции
            sync_pdf_sources(db, album, "works", item, [], 13)
            assert list(db.scalars(select(QuantitySource).where(QuantitySource.work_item_id == item.id))) == []
    finally:
        engine.dispose()


def test_migrate_excel_plans_idempotent_and_unit_safe():
    engine, _ = _setup()
    try:
        with Session(engine) as db:
            # Существующая позиция вида работ #4 в м3 не должна подбираться для плана в кг.
            db.add(WorkType(id=4, name="Сварка каркасов", unit_id=1, category_id=2, is_active=True))
            db.flush()
            db.add(AlbumWorkItem(id=105, album_id=1, work_type_id=4, construction_id=1, unit_id=1,
                                 planned_volume=7.0, origin="manual", is_active=True))
            batch = ExcelHistoryBatch(site_id=1, kind="rebar", filename="a.xlsx", digest="d1",
                                      revision=1, applied_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
                                      applied_by_id=1, issues=[])
            db.add(batch)
            db.flush()
            row = ExcelHistoryRow(batch_id=batch.id, album_id=1, stream="rebar_plan",
                                  sheet="План", row_no=1, record_date=date(2026, 12, 1),
                                  amount=500.0, details={"plan": 500.0}, is_excluded=False)
            db.add(row)
            db.flush()
            db.add(WorkbookCatalogLink(row_id=row.id, work_type_id=4, construction_id=1))
            db.commit()

            res1 = migrate_excel_plans(db)
            db.commit()
            res2 = migrate_excel_plans(db)
            db.commit()

            # Дубль позиции в другой единице не создан, planned_volume позиции в м3 не изменился.
            assert db.get(AlbumWorkItem, 105).planned_volume == 7.0
            all_for_wt4 = list(db.scalars(select(AlbumWorkItem).where(
                AlbumWorkItem.album_id == 1, AlbumWorkItem.work_type_id == 4)))
            assert len(all_for_wt4) == 1
            assert res1["created_items"] == 0 and res1["overlaps"] == 1
            assert res2["created_items"] == 0 and res2["overlaps"] == 1

            sources = list(db.scalars(select(QuantitySource).where(
                QuantitySource.work_item_id == 105)))
            assert len(sources) == 1
            assert sources[0].origin == "excel" and sources[0].is_overlap is True
            assert sources[0].amount == 500.0
    finally:
        engine.dispose()
