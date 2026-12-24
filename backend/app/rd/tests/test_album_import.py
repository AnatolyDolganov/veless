"""RD publication writes to the shared album plan, not a second catalog."""
from collections import Counter
from decimal import Decimal
from datetime import date
from io import BytesIO
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
import pymupdf
import pytest
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import (
    AlbumConstruction, AlbumMaterialItem, AlbumRdPublication, AlbumWorkItem, AuditLog, ConcreteStructure, DrawingAlbum,
    ExcelHistoryBatch, ExcelHistoryRow, FactMaterial, Material, RebarPosition, Section, ShiftReport, Site,
    Unit, User, WorkbookCatalogLink, WorkFact, WorkType,
)
from app.rd import repository as staging
from app.rd.export import workbook
from app.rd.normalize import canon_cipher
from app.rd.pipeline import parse_document
from app.rd.router import router as rd_router
from app.rd.schemas import DetailSketch, SpecRow, Table
from app.rd.worker import render_sketch
from app.routers import concrete as concrete_router
from app.routers import excel_history, reports, shop, work_places
from app.security import current_user
from app.services.concrete import concrete_fact_buckets, concrete_view
from app.services.rebar import native_install_events, rebar_view
from app.services.rd_album_import import eligible_rows
from app.services.workbook_catalog import bind_rows

from test_golden import FLOOR_R1_SAMPLE, PLATE_SAMPLE, RD_SAMPLE_ROOT, SAMPLE


@pytest.fixture(scope="module")
def parsed():
    return parse_document(SAMPLE)


def save_revision(document, status, *, sha=None):
    with staging.connection(write=True) as store:
        rid = store.execute("INSERT INTO rd_revision(filename,file_sha256) VALUES (?,?)",
                            (document.filename, sha or document.file_sha256)).lastrowid
        staging.persist(store, rid, document)
        store.execute("UPDATE rd_revision SET status=? WHERE id=?", (status, rid))
    return rid


def test_column_schedules_keep_reference_concrete_out_of_quantities(tmp_path, monkeypatch):
    monkeypatch.setenv("RD_DATA_DIR", str(tmp_path / "rd"))
    staging.initialize(staging.root())
    doc = parse_document(RD_SAMPLE_ROOT / "АГА02-03226-001-КЖ-29-РД.pdf")
    marks = ("К1", "К2", "К3", "К4", "К5", "К6", "К6а", "К7", "К8")
    counts = (4, 3, 4, 4, 6, 3, 3, 4, 3)
    volumes = tuple(map(Decimal, ("3.20", "3.20", "3.69", "5.89", "5.80", "3.63", "4.05", "3.63", "3.20")))
    source = []
    for number, mark, count, volume in zip(range(4, 13), marks, counts, volumes):
        sheet = next(s for s in doc.sheets if s.sheet_no == number)
        table, = [t for t in sheet.tables if t.kind == "spec_rebar"]
        *steel, reference = table.rows
        assert len(steel) == count and all(r.element_mark == mark and r.diameter_mm for r in steel)
        assert (reference.pos, reference.group, reference.designation, reference.concrete_class, reference.volume_m3) == (
            mark, "Материалы", "ГОСТ 26633-2015", "В30", volume,
        )
        for row in table.rows:
            row.verified = True
            source.append((number, table.kind, row.model_dump()))
    assert len(list(eligible_rows(source))) == sum(counts)
    concrete, = [t for s in doc.sheets if s.sheet_no == 2 for t in s.tables if t.kind == "spec_concrete"]
    assert next(r for r in concrete.rows if r.pos == "К4").volume_m3 == Decimal("23.56")

    starters, = [t for s in doc.sheets if s.sheet_no == 14 for t in s.tables if t.kind == "spec_rebar"]
    assert len(starters.rows) == 28
    assert (starters.rows[0].pos, starters.rows[0].mass_total_kg) == ("Г44", Decimal("148.45"))
    assert (starters.rows[-1].pos, starters.rows[-1].mass_total_kg) == ("Г35", Decimal("124.65"))
    metal, = [t for s in doc.sheets if s.sheet_no == 16 for t in s.tables if t.kind == "spec_metal"]
    assert [(r.pos, r.note) for r in metal.rows] == [
        ("1", "Масса по ведомости: 0,048"), ("4", "Масса по ведомости: 0,105"),
        ("7", "Масса по ведомости: 0,008"),
    ]
    assert all(r.group == "Материалы" and r.mass_total_kg is None for r in metal.rows)
    assert not any(i.code == "E114" and i.sheet_no == 16 for i in doc.issues)

    revision = save_revision(doc, "committed")
    with staging.connection() as store:
        for order_only, reference_count in ((False, 9), (True, 0)):
            data = workbook(store, staging.revision(store, revision), order_only)
            export = load_workbook(BytesIO(data), read_only=True)
            if order_only:
                assert "Металлопрокат" not in export.sheetnames
            else:
                assert len(list(export["Металлопрокат"].values)) == 4
            rows = list(export["Арматура"].values)
            assert sum(row[2] == "Материалы" for row in rows) == reference_count
            export.close()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("RD_DATA_DIR", str(tmp_path / "rd"))
    staging.initialize(staging.root())
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Site(id=1, name="Тестовый объект"))
        db.add(Unit(id=1, name="м3"))
        db.add(Unit(id=2, name="кг"))
        db.add(Unit(id=3, name="шт"))
        db.add(WorkType(id=1, name="Бетонирование", unit_id=1, is_concrete=True))
        db.add(Material(id=1, name="Бетон B30", unit_id=1))
        db.add(DrawingAlbum(id=1, site_id=1, code="КЖ-44", kind="КЖ"))
        db.add(DrawingAlbum(id=2, site_id=1, code="КЖ-48", kind="КЖ"))
        db.commit()
    role = SimpleNamespace(id=1, username="test", effective_role="engineer")

    def local_db():
        with Session(engine, autoflush=False) as db:
            yield db

    app = FastAPI()
    app.include_router(work_places.router, prefix="/api")
    app.include_router(rd_router, prefix="/api")
    app.include_router(excel_history.router, prefix="/api")
    app.include_router(concrete_router.router, prefix="/api")
    app.include_router(shop.router, prefix="/api")
    app.include_router(reports.router, prefix="/api")
    app.dependency_overrides[get_db] = local_db
    app.dependency_overrides[current_user] = lambda: role
    with TestClient(app) as api:
        yield api, engine, role
    engine.dispose()


def route(revision, action, album=1):
    return f"/api/work-places/albums/{album}/rd-import/{revision}/{action}"


def test_confirmed_classless_concrete_creates_work_without_material(env, parsed):
    from app.rd.router import edited

    api, engine, _ = env
    doc = parsed.model_copy(deep=True)
    sheet = next(s for s in doc.sheets if any(t.kind == "spec_concrete" for t in s.tables))
    table = next(t for t in sheet.tables if t.kind == "spec_concrete")
    original = table.rows[0].model_dump(mode="json")
    row = edited(original, {"pos": "Км3.2", "name": "Колонна", "qty": "5", "unit": "шт",
                            "volume_m3": "5.81", "concrete_class": None, "concrete_grade": None,
                            "volume_basis": "per_unit", "volume_basis_reason": "Лист 2", "uncertain": False}, original["prov"])
    table.rows = [row]
    sheet.tables = [table]
    doc.sheets = [sheet]
    rid = save_revision(doc, "committed")
    opts = {"concrete_work_id": 1}
    preview = api.post(route(rid, "preview"), json=opts).raise_for_status().json()
    assert preview["can_apply"], preview
    assert preview["classless_concrete"] == 1
    works = [r for r in preview["rows"] if r["kind"] == "works"]
    assert len(works) == 1 and Decimal(works[0]["quantity"]) == Decimal("29.05")
    assert not [r for r in preview["rows"] if r["kind"] == "materials"]
    api.post(route(rid, "apply"), json={**opts, "token": preview["token"]}).raise_for_status()
    with Session(engine) as db:
        work, = db.scalars(select(AlbumWorkItem)).all()
        assert work.planned_volume == pytest.approx(29.05)
        assert db.scalar(select(func.count(AlbumMaterialItem.id))) == 0


def test_unconfirmed_recalculation_cannot_remove_a_published_plan(env, parsed):
    api, engine, _ = env
    doc = parsed.model_copy(deep=True)
    sheet = next(s for s in doc.sheets if any(t.kind == 'spec_concrete' for t in s.tables))
    table = next(t for t in sheet.tables if t.kind == 'spec_concrete')
    table.rows = table.rows[:1]
    sheet.tables = [table]
    doc.sheets = [sheet]
    row = table.rows[0]
    row.verified, row.uncertain, row.volume_needs_basis = True, False, False
    row.qty, row.unit = Decimal('5'), 'шт'
    first = save_revision(doc, 'committed')
    opts = {'concrete_work_id': 1}
    preview = api.post(route(first, 'preview'), json=opts).raise_for_status().json()
    assert preview['can_apply'], preview
    api.post(route(first, 'apply'), json={**opts, 'token': preview['token']}).raise_for_status()
    with Session(engine) as db:
        before = [(item.id, item.planned_volume, item.is_active) for item in db.scalars(select(AlbumWorkItem))]
    assert before

    doc.revision = sheet.stamp.revision = '01'
    row.volume_needs_basis, row.uncertain = True, True
    second = save_revision(doc, 'committed', sha='a' * 64)
    preview = api.post(route(second, 'preview'), json=opts).raise_for_status().json()
    assert not preview['can_apply']
    assert any('Подтвердите основание объёма' in issue for issue in preview['issues'])
    assert api.post(route(second, 'apply'), json={**opts, 'token': preview['token']}).status_code == 409
    with Session(engine) as db:
        assert [(item.id, item.planned_volume, item.is_active) for item in db.scalars(select(AlbumWorkItem))] == before


def test_untitled_frame_schedule_transfers_frame_counts_and_shop_parts(env, tmp_path):
    api, engine, _ = env
    with Session(engine) as db:
        db.get(DrawingAlbum, 1).code = "КЖ-42"
        db.commit()
    sample = tmp_path / FLOOR_R1_SAMPLE.name
    with pymupdf.open(FLOOR_R1_SAMPLE) as original, pymupdf.open() as pdf:
        pdf.insert_pdf(original, from_page=6, to_page=6)
        pdf.save(sample)
    doc = parse_document(sample)
    sheet, = doc.sheets
    frame, = [t for t in sheet.tables if t.kind == "spec_assembly"]
    assert sheet.sheet_no == 6
    assert [(r.pos, r.qty, r.mass_unit_kg) for r in frame.rows if r.parent_pos is None] == [
        ("Кр1", 54, Decimal("11.67")), ("Кр2", 73, Decimal("11.25")),
    ]
    assert [(r.parent_pos, r.pos, r.length_mm) for r in frame.rows if r.parent_pos] == [
        ("Кр1", "а", 1000), ("Кр1", "б", 505), ("Кр1", "в", 450),
        ("Кр2", "а", 1000), ("Кр2", "б", 460), ("Кр2", "в", 450),
    ]
    assert all(pymupdf.Rect(r.prov.bbox) in pymupdf.Rect(frame.prov.bbox) for r in frame.rows)
    assert not any(i.code in ("E106", "E114") for i in doc.issues)

    sheet.tables = [frame]  # Isolate the recovered source from the other tables on the drawing.
    for row in frame.rows:
        row.verified = True
    revision = save_revision(doc, "committed")
    sources = api.get(route(revision, "work-options")).raise_for_status().json()["sources"]
    source, = sources
    assert (source["unit"], Decimal(source["quantity"])) == ("шт", 127)
    work = api.post(route(revision, "work-types"),
                    json={"table_id": source["id"], "name": "Монтаж каркасов"}).raise_for_status().json()
    payload = {"work_bindings": {source["id"]: [work["id"]]}}
    plan = api.post(route(revision, "preview"), json=payload).raise_for_status().json()
    assert {r["position_no"]: r["total_count"] for r in plan["shop_positions"]} == {
        "Кр1/а": 162, "Кр1/б": 324, "Кр1/в": 162, "Кр2/а": 219, "Кр2/б": 438, "Кр2/в": 219,
    }
    api.post(route(revision, "apply"), json={**payload, "token": plan["token"]}).raise_for_status()
    with Session(engine) as db:
        assert db.scalar(select(AlbumWorkItem.planned_volume).where(AlbumWorkItem.work_type_id == work["id"])) == 127
        assert db.scalar(select(func.count()).select_from(AlbumMaterialItem)) == 0


def test_reapply_foundation_revision_adds_auxiliary_materials(env):
    api, engine, _ = env
    path = RD_SAMPLE_ROOT / "2026.12.16 АГА02-03226-001-КЖ-05-РД-Изм.1.pdf"
    doc = parse_document(path)
    sheet, = [s for s in doc.sheets if s.sheet_no == 14]
    table, = [t for t in sheet.tables if t.kind == "spec_aux"]
    assert len(table.rows) == 15
    doc.sheets = [sheet]
    sheet.tables = [table]
    for row in table.rows:
        row.verified = True
    revision = save_revision(doc, "committed")
    with Session(engine) as db:
        db.get(DrawingAlbum, 1).code = "КЖ-05"
        db.add(Unit(name="м²"))
        db.add(AlbumRdPublication(album_id=1, cipher_norm=doc.cipher_norm, file_sha256=doc.file_sha256,
                                  revision=doc.revision, managed=[], options={"rd_revision_id": revision,
                                  "pdf_plan_rows": [], "shop_positions_synced": True}))
        db.commit()

    preview = api.post(route(revision, "preview"), json={}).raise_for_status().json()
    assert preview["can_apply"] and len(preview["rows"]) == 15
    assert {r["kind"] for r in preview["rows"]} == {"materials"}
    api.post(route(revision, "apply"), json={"token": preview["token"]}).raise_for_status()
    with Session(engine) as db:
        rows = list(db.scalars(select(AlbumMaterialItem).where(AlbumMaterialItem.album_id == 1)))
        assert len(rows) == 15
        primer, = [r for r in rows if r.material.name.startswith("Праймер")]
        assert (primer.planned_quantity, primer.unit.name, primer.note) == (176.2, "м²", "на 1 слой")
        profile, = [r for r in rows if r.material.name.startswith("Профиль набухающий")]
        assert (profile.planned_quantity, profile.unit.name) == (150, "м.п.")
        assert not db.scalar(select(func.count(AlbumWorkItem.id)))
    assert api.post(route(revision, "preview"), json={}).json()["already_applied"]

    options = api.get(route(revision, "work-options")).raise_for_status().json()
    assert len(options["auxiliary_sources"]) == 15
    coating, = [r for r in options["auxiliary_sources"] if r["name"].startswith("Обмазочная гидроизоляция")]
    assert (coating["qty"], coating["unit"], coating["note"]) == ("352.4", "м2", "на 2 слоя")
    create = {"table_id": coating["table_id"], "auxiliary_source_id": coating["id"], "name": "Гидроизоляция"}
    work = api.post(route(revision, "work-types"), json=create).raise_for_status().json()
    assert work["created"] and work["unit"] == "м²" and not work["is_concrete"] and not work["is_rebar"]

    rule = {"source_id": coating["id"], "factor": "0.5"}
    invalid = api.post(route(revision, "preview"), json={"auxiliary_work_rules": {1: rule}}).raise_for_status().json()
    assert not invalid["can_apply"] and any("той же единицей" in issue for issue in invalid["issues"])
    payload = {"auxiliary_work_rules": {work["id"]: rule}}
    preview = api.post(route(revision, "preview"), json=payload).raise_for_status().json()
    result, = [r for r in preview["rows"] if r["kind"] == "works"]
    assert preview["can_apply"] and Decimal(result["quantity"]) == Decimal("176.2")
    assert result["source_ids"] == [coating["id"]] and "352.4 м2 × 0.5 = 176.2 м²" in result["note"]
    assert api.post(route(revision, "apply"), json={
        "auxiliary_work_rules": {work["id"]: rule | {"factor": "1"}}, "token": preview["token"],
    }).status_code == 409
    api.post(route(revision, "apply"), json=payload | {"token": preview["token"]}).raise_for_status()
    with Session(engine) as db:
        planned = db.scalar(select(AlbumWorkItem).where(AlbumWorkItem.album_id == 1))
        assert (planned.work_type_id, planned.planned_volume) == (work["id"], 176.2)
        assert db.scalar(select(func.count(AlbumMaterialItem.id))) == 15
        coating_plan = db.scalar(select(AlbumMaterialItem).join(Material).where(
            Material.name.startswith("Обмазочная гидроизоляция")))
        assert (coating_plan.planned_quantity, coating_plan.note) == (352.4, "на 2 слоя")
    assert api.post(route(revision, "preview"), json={}).json()["already_applied"]

    # Manual changes to an existing work plan cannot be overwritten implicitly.
    with Session(engine) as db:
        planned = db.scalar(select(AlbumWorkItem).where(AlbumWorkItem.album_id == 1))
        planned.planned_volume = 200
        planned.note = "Согласованный объём"
        db.commit()
    changed = {"auxiliary_work_rules": {work["id"]: rule | {"factor": "0.75"}}}
    preview = api.post(route(revision, "preview"), json=changed).raise_for_status().json()
    work_row, = [r for r in preview["rows"] if r["kind"] == "works"]
    assert work_row["action"] == "skip" and work_row["before"]["quantity"] == "200.0"
    api.post(route(revision, "apply"), json=changed | {"token": preview["token"]}).raise_for_status()
    with Session(engine) as db:
        planned = db.scalar(select(AlbumWorkItem).where(AlbumWorkItem.album_id == 1))
        assert (planned.planned_volume, planned.note) == (200, "Согласованный объём")


def test_approved_pdf_populates_shared_tabs_and_summaries(env, parsed):
    api, engine, role = env
    doc = parsed.model_copy(deep=True)
    concrete = next(t for s in doc.sheets for t in s.tables if t.kind == "spec_concrete")
    # Two structures with one declared volume: the plan must not scale the volume by the count.
    concrete.rows[0].qty = Decimal("2")
    concrete.rows[0].unit = "шт"
    for s in doc.sheets:
        for t in s.tables:
            for row in t.rows:
                row.verified = True
    revision = save_revision(doc, "review")
    with staging.connection(write=True) as store, pymupdf.open(SAMPLE) as pdf:
        detail = store.execute("""SELECT d.id,d.sheet_id,d.payload_json FROM rd_detail d
                                  JOIN rd_sheet s ON s.id=d.sheet_id WHERE s.revision_id=?
                                  AND s.sheet_no=3 AND d.pos='Д5'""", (revision,)).fetchone()
        sketch = DetailSketch.model_validate_json(detail["payload_json"])
        staging.link_sketch(store, detail["sheet_id"], detail["id"], sketch.sketch_bbox,
                            render_sketch(pdf[sketch.prov.page], sketch.sketch_bbox))
    sketches_url = "/api/work-places/albums/1/rd-sketches"
    assert api.get(sketches_url).json() == []
    opts = {"concrete_work_id": 1}
    assert api.post(route(revision, "preview"), json=opts).status_code == 409
    with staging.connection(write=True) as store:
        store.execute("UPDATE rd_revision SET status='committed' WHERE id=?", (revision,))
    before = api.get("/api/work-places/albums/1").json()
    assert before["rd_rebar_status"] == "ready" and before["rebar_positions"] == 0
    sketches = api.get(sketches_url).json()
    assert any(not row["has_image"] and row["sheet_id"] for row in sketches)
    sketch = next(row for row in sketches if row["pos"] == "Д5" and row["has_image"])
    assert api.get(f"/api/rd/details/{sketch['id']}/image").headers["content-type"] == "image/webp"
    for bad in ("foreman", "manager"):
        role.effective_role = bad
        assert api.post(route(revision, "preview"), json=opts).status_code == 403
        assert api.post(route(revision, "apply"), json={"token": "0" * 64}).status_code == 403
    role.effective_role = "engineer"
    assert api.post(route(revision, "preview", 2), json=opts).status_code == 409
    pending = api.post(route(revision, "preview"), json=opts).json()
    assert pending["can_apply"], pending
    assert pending["excluded"]["uncertain"] and pending["excluded"]["assembly_detail"] == 3
    assert {row["kind"] for row in pending["rows"]} == {"constructions", "materials", "works"}
    assert api.post(route(revision, "apply"), json=dict(opts, token="0" * 64)).status_code == 409
    with Session(engine) as db:
        assert not db.scalar(select(func.count(AlbumMaterialItem.id)))
    saved = api.post(route(revision, "apply"), json=dict(opts, token=pending["token"]))
    assert saved.status_code == 200, saved.text
    assert api.get(sketches_url).json() == sketches
    assert (sketch["pos"], sketch["sheet_no"], sketch["revision"]) == ("Д5", 3, "00")
    assert api.get(sketches_url.replace("/1/", "/2/")).json() == []
    again = api.post(route(revision, "apply"), json=dict(opts, token=pending["token"])).json()
    assert again["already_applied"] is True
    role.effective_role = "admin"
    assert api.post(route(revision, "preview"), json=opts).json()["already_applied"] is True
    data = api.get("/api/work-places/albums/1").json()
    assert data["concrete_volume"] == 579.17
    assert data["rebar_positions"] and data["rebar_planned"] > 0
    assert data["boq"] and data["materials"] and data["constructions"]
    assert data["excel_history"]["rebar_plan"] == data["rebar_planned"]
    work, = data["progress"]["work_rows"]
    assert work["name"] == "Бетонирование" and work["plan"] == pytest.approx(579.17)
    with Session(engine) as db:
        count = Counter((p.material_id, p.construction_id) for p in db.scalars(select(AlbumMaterialItem)))
        assert max(count.values()) == 1
        assert db.scalar(select(func.count(AlbumRdPublication.album_id))) == 1
        assert db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "album_rd_import")) == 1
        assert db.scalar(select(func.count(Material.id)).where(Material.name.ilike("Бетон%"))) == 1
        assert sum(row.volume for row in concrete_view(db)[0]) == pytest.approx(579.17)
        assert sum(row.planned_weight for row in rebar_view(db)) == pytest.approx(data["rebar_planned"], abs=0.05)
        couplers = {p.material.name: p.planned_quantity for p in db.scalars(select(AlbumMaterialItem))
                    if p.material.name.startswith("Муфта")}
        assert couplers["Муфта Мф2 Ø25"] == 176 and couplers["Муфта Мф2 Ø28"] == 1746
        embedded = {p.material.name.split(":", 1)[0]: p.planned_quantity
                    for p in db.scalars(select(AlbumMaterialItem)) if p.material.name.startswith("Закладная Зд1")}
        assert embedded == {"Закладная Зд1 · 1": 1, "Закладная Зд1 · 2": 5}
        assert not any(p.material.name.startswith("Анкерный блок") for p in db.scalars(select(AlbumMaterialItem)))


def test_publish_with_errors_then_manage_album_comments(env, parsed):
    api, _, role = env
    rid = save_revision(parsed, "review")
    comments = "/api/work-places/albums/1/rd-comments"
    revision = f"/api/rd/revisions/{rid}"
    errors = api.get("/api/rd/issues", params={"revision_id": rid, "severity": "error"}).json()
    open_errors = {row["id"] for row in errors if not row["resolved"]}
    assert open_errors
    assert api.get(comments).json() == []
    assert api.post(f"{revision}/commit").status_code == 409
    for sheet in api.get(f"{revision}/sheets").json():
        assert api.post(f"/api/rd/sheets/{sheet['id']}/accept").status_code == 200
    assert api.post(f"{revision}/commit").json()["status"] == "committed"
    assert {row["id"] for row in api.get(comments).json() if not row["resolved"]} == open_errors
    assert api.post(f"{revision}/commit").status_code == 200
    assert api.get(f"{revision}/export.xlsx", params={"order_only": True}).status_code == 409
    first = sorted(open_errors)[0]
    url = f"{comments}/{first}"
    assert api.patch(url.replace("/albums/1/", "/albums/2/"), json={"note": "Правка"}).status_code == 404
    role.effective_role = "foreman"
    assert api.get(comments).status_code == 403
    assert api.patch(url, json={"note": "Правка"}).status_code == 403
    assert api.delete(url).status_code == 403
    role.effective_role = "engineer"
    updated = api.patch(url, json={"note": "Сверено с исходным листом"}).json()
    assert not updated["resolved"] and updated["resolution_note"] == "Сверено с исходным листом"
    for issue_id in open_errors:
        assert api.delete(f"{comments}/{issue_id}").json()["resolved"]
    assert api.delete(url).status_code == 200
    closed = next(row for row in api.get(comments).json() if row["id"] == first)
    assert closed["message"] == updated["message"] and closed["resolution_note"] == updated["resolution_note"]
    assert api.get(revision).json()["issue_counts"].get("error", 0) == 0
    assert api.get(f"{revision}/export.xlsx", params={"order_only": True}).status_code == 200
    with staging.connection() as store:
        actions = store.execute("SELECT action FROM rd_audit WHERE entity_id=? AND action LIKE '%album_issue'",
                                (first,)).fetchall()
        assert [r[0] for r in actions] == ["edit_album_issue", "close_album_issue"]


def test_revision_keeps_ids_and_checks_changed_preview(env, parsed):
    api, engine, _ = env
    doc = parsed.model_copy(deep=True)
    s2 = next(s for s in doc.sheets if s.sheet_no == 2)
    doc.sheets = [s2]
    t = next(t for t in s2.tables if t.kind == "spec_concrete")
    s2.tables = [t]
    t.rows = t.rows[:2]
    for r in t.rows:
        r.verified = True
    first = save_revision(doc, "committed")
    opts = {"concrete_work_id": 1}
    p = api.post(route(first, "preview"), json=opts).json()
    assert api.post(route(first, "apply"), json=dict(opts, token=p["token"])).status_code == 200
    with Session(engine) as db:
        first_id = db.scalar(select(AlbumMaterialItem.id).order_by(AlbumMaterialItem.id))
        old_constructions = db.scalar(select(func.count(AlbumConstruction.id)))
    doc.revision = "01"
    s2.stamp.revision = "01"
    t.rows[0].volume_m3 = Decimal("12.03")
    t.rows.pop()
    second = save_revision(doc, "committed", sha="a" * 64)
    p = api.post(route(second, "preview"), json=opts).json()
    assert p["counts"]["update"] == 2 and p["counts"]["remove"] == 2
    with Session(engine) as db:
        db.get(AlbumMaterialItem, first_id).note = "Правка после предпросмотра"
        db.commit()
    assert api.post(route(second, "apply"), json=dict(opts, token=p["token"])).status_code == 409
    opts["replace_existing"] = True
    p = api.post(route(second, "preview"), json=opts).json()
    assert api.post(route(second, "apply"), json=dict(opts, token=p["token"])).status_code == 200
    with Session(engine) as db:
        item = db.scalar(select(AlbumMaterialItem))
        assert item.id == first_id
        assert item.planned_quantity == 12.03 and item.note == "Правка после предпросмотра"
        assert db.scalar(select(func.count(AlbumMaterialItem.id))) == 1
        assert db.scalar(select(func.count(AlbumConstruction.id))) == old_constructions
        assert db.scalar(select(func.count(AlbumWorkItem.id))) == 1
    assert api.post(route(first, "preview"), json=opts).status_code == 409


def test_full_pdf_cipher_matches_album_created_in_tree(env):
    api, engine, _ = env
    parsed = parse_document(PLATE_SAMPLE)
    album = api.post("/api/work-places/albums", json={"code": parsed.cipher_norm, "kind": "КЖ"})
    assert album.status_code == 201
    album_id = album.json()["id"]
    assert album.json()["code"] != parsed.cipher_norm
    revision = save_revision(parsed, "committed")
    assert api.post(route(revision, "preview", album=album_id), json={}).status_code == 200

    with Session(engine) as db:
        db.get(DrawingAlbum, 1).code = "КЖ-41"
        db.commit()
    assert api.post(route(revision, "preview", album=album_id), json={}).status_code == 409



@pytest.mark.parametrize(("pdf_code", "album_code", "former"), [
    ("АГА02-03226-123-ОВ-08-РД", "ОВ-08", []),
    ("N26/14-HVAC-A", "Текущий-15", ["N26/14-HVAC-A"]),
])
def test_import_pdf_with_unlisted_discipline_or_format(env, parsed, pdf_code, album_code, former):
    api, engine, _ = env
    doc = parsed.model_copy(deep=True, update={"cipher_norm": canon_cipher(pdf_code)})
    for sheet in doc.sheets:
        sheet.stamp.cipher = pdf_code
        sheet.stamp.cipher_norm = doc.cipher_norm
    with Session(engine) as db:
        album = db.get(DrawingAlbum, 1)
        album.code, album.former_codes = album_code, former
        db.commit()
    revision = save_revision(doc, "committed")
    response = api.post(route(revision, "preview"), json={})
    assert response.status_code == 200, response.text

    with Session(engine) as db:
        db.add(DrawingAlbum(site_id=1, code=pdf_code))
        db.commit()
    assert api.post(route(revision, "preview"), json={}).status_code == 409


def test_duplicate_album_cipher_requires_one_target(env, parsed):
    api, engine, _ = env
    revision = save_revision(parsed, "committed")
    with Session(engine) as db:
        db.add(DrawingAlbum(id=3, site_id=1, code=parsed.cipher_norm))
        db.commit()
    assert api.get(f"/api/work-places/rd/{revision}/import-album").status_code == 409
    response = api.post(route(revision, "preview"), json={})
    assert response.status_code == 409
    assert api.get("/api/work-places/albums/1/rd-import").json()["revisions"] == []


@pytest.mark.parametrize("excel_first", [True, False])
def test_shared_concrete_reference_regardless_of_upload_order(env, parsed, excel_first):
    api, engine, _ = env
    doc = parsed.model_copy(deep=True)
    for s in doc.sheets:
        for t in s.tables:
            for row in t.rows:
                row.verified = True
    revision = save_revision(doc, "committed")
    with Session(engine) as db:
        db.add(Section(id=1, site_id=1, name="Секция 4"))
        db.get(DrawingAlbum, 1).section_id = 1
        if excel_first:
            db.add(ConcreteStructure(album_id=1, album_code="КЖ-44", name="Балка", element="Бм1.1",
                                     mark="B30", volume=50, source="Excel"))
        if not excel_first:
            db.delete(db.get(Material, 1))
        db.commit()

    def add_excel_plan():
        with Session(engine) as db:
            db.add(ExcelHistoryBatch(id=1, site_id=1, kind="concrete", filename="Бетон.xlsx", digest="0" * 64,
                                     applied_by_id=1, issues=[]))
            db.add(ExcelHistoryRow(id=1, batch_id=1, album_id=1, stream="concrete_plan", sheet="Свод", row_no=10,
                                   amount=99, details={"construct": "Балка", "position": "Бм1.1", "grade": "B30",
                                                         "plan": 99, "axis": "", "level": "", "work": "Бетонирование"}))
            db.add(ExcelHistoryRow(id=2, batch_id=1, album_id=1, stream="concrete_fact", sheet="Факт", row_no=12,
                                   record_date=date(2026, 1, 2), amount=1.5,
                                   details={"construct": "Балка", "position": "Бм1.1", "grade": "B30",
                                            "axis": "", "level": "", "work": "Бетонирование", "plan_row": 10}))
            bind_rows(db)
            db.commit()

    if excel_first:
        add_excel_plan()
    assert api.get("/api/work-places/albums/1").json()["rebar_positions"] == 0
    opts = {"concrete_work_id": 1, "replace_existing": True}
    preview = api.post(route(revision, "preview"), json=opts).json()
    same = [r for r in preview["rows"] if r["kind"] == "materials" and r["scope"] == "Бм1.1" and r["name"].startswith("Бетон ")]
    assert len(same) == 1
    assert same[0]["family"] == "concrete"
    if excel_first:
        assert same[0]["action"] == "create"
        assert same[0]["excel_overlaps"] == [{"id": 1, "sheet": "Свод", "row_no": 10, "amount": 99}]
    assert api.post(route(revision, "apply"), json=dict(opts, token=preview["token"])).status_code == 200
    album = api.get("/api/work-places/albums/1").json()
    assert album["rebar_positions"] > 0 and album["rebar_planned"] > 0
    if not excel_first:
        add_excel_plan()
    with Session(engine) as db:
        link = db.get(WorkbookCatalogLink, 1)
        material_ids = [m.id for m in db.scalars(select(Material)) if m.name.startswith("Бетон ")]
        assert material_ids == [link.material_id]
        item = db.scalar(select(AlbumMaterialItem).where(
            AlbumMaterialItem.construction_id == link.construction_id, AlbumMaterialItem.material_id == link.material_id))
        assert item.planned_quantity == pytest.approx(8.68)
        db.add(WorkType(id=100, name="Устройство бетонирования", unit_id=1, is_concrete=True))
        for work_id, construction_id, volume in [(100, None, 10), (1, link.construction_id, 2), (1, None, 3)]:
            db.add(WorkFact(site_id=1, album_id=1, construction_id=construction_id,
                            work_type_id=work_id, foreman_id=1, fact_date=date(2026, 1, 3), volume=volume))
        db.commit()
        concrete = concrete_view(db)[0]
        assert sum(r.volume or 0 for r in concrete) == pytest.approx(579.17)
        assert sum(r.poured_volume for r in concrete if r.volume is not None) == pytest.approx(3.5)
        assert sum(r.poured_volume for r in concrete if r.volume is None) == pytest.approx(13)
    detail = api.get("/api/work-places/albums/1").json()
    progress = detail["progress"]
    assert detail["excel_history"]["concrete_plan"] == pytest.approx(579.17)
    work, = progress["work_rows"]
    assert (work["plan"], work["web"], work["excel"], work["balance"]) == pytest.approx((579.17, 2, 1.5, 575.67))
    assert {(r["name"], r["web"]) for r in progress["unlinked_rows"]} == {
        ("Устройство бетонирования", 10), ("Бетонирование", 3)}
    conflict, = progress["excel_overlaps"]
    candidate, = conflict["pdf"]
    assert (conflict["row_no"], conflict["amount"], candidate["scope"], candidate["quantity"]) == (10, 99, "Бм1.1", 8.68)
    journal = api.get("/api/imports/history", params={"kind": "concrete", "stream": "concrete_plan"}).json()
    assert journal["rows"][0]["pdf_plan"] is True

    from app.services.album_import import HEADERS

    book = Workbook()
    book.active.title = "Работы"
    book.active.append(HEADERS)
    book.active.append([None, "Бетонирование", "м3", 999, None, "КЖ-44", "Балка", "Бм1.1", "Конструкция"])
    buffer = BytesIO()
    book.save(buffer)
    files = {"file": ("ведомость.xlsx", buffer.getvalue())}
    path = "/api/work-places/albums/1/import"
    compare = api.post(path + "/preview", files=files, params={"update": True}).json()
    assert compare["review_only"] is True and compare["can_apply"] is False
    row, = compare["rows"]
    assert row["pdf_overlap"] is True and row["before"] == pytest.approx(8.68)
    assert api.post(path + "/apply", files=files, params={"token": compare["token"], "update": True}).status_code == 409
    assert api.get("/api/work-places/albums/1").json()["progress"]["work_rows"][0]["plan"] == pytest.approx(579.17)

    # An overlapping section fact cannot be allocated to a particular PDF album.
    with Session(engine) as db:
        db.add(WorkFact(site_id=1, section_id=1, work_type_id=1, foreman_id=1,
                        fact_date=date(2026, 1, 2), volume=1.5))
        db.commit()
    rows = api.get("/api/concrete", params={"album_id": 1}).json()["items"]
    beam, = (row for row in rows if row["element"] == "Бм1.1")
    assert beam["source"] == "РД" and beam["overlap"] and beam["remaining"] is None
    summary = api.get("/api/concrete/summary", params={"by": "album"}).json()
    album, = (row for row in summary["items"] if row["id"] == 1)
    assert album["volume"] == pytest.approx(579.17)
    assert album["remaining"] is None and album["unallocated_overlap"]


def test_explicit_work_survives_excel_material_overlap(env, parsed):
    api, engine, _ = env
    doc = parsed.model_copy(deep=True)
    for sheet in doc.sheets:
        for table in sheet.tables:
            for row in table.rows:
                row.verified = True
    revision = save_revision(doc, "committed")
    with Session(engine) as db:
        db.add(Section(id=1, site_id=1, name="Секция 4"))
        db.get(DrawingAlbum, 1).section_id = 1
        db.add(WorkType(id=2, name="Уход за бетоном", unit_id=1))
        db.add(ExcelHistoryBatch(id=1, site_id=1, kind="concrete", filename="Бетон.xlsx", digest="0" * 64,
                                 applied_by_id=1, issues=[]))
        db.add(ExcelHistoryRow(id=1, batch_id=1, album_id=1, stream="concrete_plan", sheet="Свод", row_no=10,
                               amount=8.68, details={"construct": "Балка", "position": "Бм1.1", "grade": "B30",
                                                     "plan": 8.68, "axis": "", "level": "", "work": "Бетонирование"}))
        bind_rows(db)
        db.commit()
    sources = api.get(route(revision, "work-options")).json()["sources"]
    concrete = next(source for source in sources if source["kind"] == "spec_concrete")
    # Simulate a saved assignment whose additional work has not been created.
    initial_options = {"work_bindings": {concrete["id"]: [1]}}
    initial = api.post(route(revision, "preview"), json=initial_options).json()
    assert api.post(route(revision, "apply"), json={**initial_options, "token": initial["token"]}).status_code == 200
    with Session(engine) as db:
        publication = db.get(AlbumRdPublication, 1)
        publication.options = {**publication.options, "work_bindings": {str(concrete["id"]): [1, 2]}}
        assert not db.scalar(select(func.count()).select_from(AlbumWorkItem).where(AlbumWorkItem.work_type_id == 2))
        db.commit()

    options = {"work_bindings": {concrete["id"]: [1, 2]}}
    preview = api.post(route(revision, "preview"), json=options).json()
    assert preview["can_apply"]
    assert not preview["work_warnings"]
    assert any(row.get("excel_overlaps") for row in preview["rows"])
    beam_works = [row for row in preview["rows"] if row["kind"] == "works" and row["scope"] == "Бм1.1"]
    assert {(r["name"], r["action"], Decimal(r["quantity"])) for r in beam_works} == {
        ("Бетонирование", "skip", Decimal("8.68")), ("Уход за бетоном", "create", Decimal("8.68")),
    }
    assert api.post(route(revision, "apply"), json={**options, "token": preview["token"]}).status_code == 200
    with Session(engine) as db:
        count = db.scalar(select(func.count()).select_from(AlbumWorkItem).where(AlbumWorkItem.work_type_id == 2))
        assert count > 0
        assert sum(row.volume for row in concrete_view(db)[0]) == pytest.approx(579.17)
    retry = api.post(route(revision, "preview"), json=options).json()
    assert not any(row["kind"] == "works" and row["action"] == "create" for row in retry["rows"])


def test_assign_and_create_several_works_from_individual_specifications(env, parsed):
    api, engine, role = env
    doc = parsed.model_copy(deep=True)
    for sheet in doc.sheets:
        for table in sheet.tables:
            for row in table.rows:
                row.verified = True
    revision = save_revision(doc, "committed")
    target = f"/api/work-places/rd/{revision}/import-album"
    assert api.get(target).raise_for_status().json() == {"id": 1, "code": "КЖ-44"}
    legacy = {"concrete_work_id": 1}
    initial = api.post(route(revision, "preview"), json=legacy).json()
    assert api.post(route(revision, "apply"), json={**legacy, "token": initial["token"]}).status_code == 200

    assert api.get(target).raise_for_status().json()["id"] == 1
    items = api.get(route(revision, "work-options")).json()
    assert items["same_file"] and items["options"]["concrete_work_id"] == 1
    couplers = [s for s in items["sources"] if s["kind"] == "spec_coupler"]
    assert [(s["sheet_no"], Decimal(s["quantity"])) for s in couplers] == [(3, 78), (4, 98), (6, 1746)]
    frame, = [s for s in items["sources"] if s["kind"] == "spec_assembly"]
    assert (frame["sheet_no"], frame["unit"], Decimal(frame["quantity"])) == (3, "шт", 123)
    assert all(s["quantity"] == "0" for s in items["sources"] if s["kind"] in ("spec_embedded", "spec_anchor"))
    assert api.get(route(revision, "work-options", 2)).status_code == 409

    create = route(revision, "work-types")
    first = {"table_id": frame["id"], "name": "Изготовление каркасов"}
    role.effective_role = "foreman"
    assert api.post(create, json=first).status_code == 403
    role.effective_role = "engineer"
    fabrication = api.post(create, json=first).json()
    assert fabrication["unit"] == "шт" and fabrication["created"]
    reuse = api.post(create, json={**first, "name": "  изготовление  каркасов "}).json()
    assert reuse["id"] == fabrication["id"] and not reuse["created"]
    assert api.post(create, json={**first, "name": "Бетонирование"}).status_code == 409
    install = api.post(create, json={**first, "name": "Монтаж каркасов"}).json()
    fittings = api.post(create, json={"table_id": couplers[0]["id"], "name": "Установка муфт"}).json()

    concrete, = [s for s in items["sources"] if s["kind"] == "spec_concrete"]
    rebar = next(s for s in items["sources"] if s["kind"] == "spec_rebar")
    concrete_work = api.post(create, json={"table_id": concrete["id"], "name": "Укладка бетона",
                                           "counts_in_summary": True}).json()
    assert concrete_work["is_concrete"] and not concrete_work["is_rebar"]
    rebar_work = api.post(create, json={"table_id": rebar["id"], "name": "Монтаж стержней",
                                        "counts_in_summary": True}).json()
    assert rebar_work["is_rebar"] and not rebar_work["is_concrete"]
    plain_work = api.post(create, json={"table_id": rebar["id"], "name": "Подготовка стержней"}).json()
    assert not plain_work["is_rebar"]
    assert api.post(create, json={"table_id": rebar["id"], "name": "Подготовка стержней",
                                  "counts_in_summary": True}).status_code == 409
    assert api.post(create, json={**first, "name": "Учёт каркаса", "counts_in_summary": True}).status_code == 422
    available = api.get(route(revision, "work-options")).json()["works"]
    assert next(w for w in available if w["id"] == concrete_work["id"])["is_concrete"]
    assert next(w for w in available if w["id"] == rebar_work["id"])["is_rebar"]

    invalid = api.post(route(revision, "preview"), json={"work_bindings": {frame["id"]: [1]}}).json()
    assert not invalid["can_apply"] and invalid["issues"]
    invalid = api.post(route(revision, "preview"), json={"work_bindings": {999999: [install["id"]]}}).json()
    assert not invalid["can_apply"] and invalid["issues"]

    opts = {**legacy, "work_bindings": {
        frame["id"]: [fabrication["id"], install["id"], install["id"]],
        couplers[0]["id"]: [fittings["id"]], couplers[1]["id"]: [fittings["id"]],
    }}
    preview = api.post(route(revision, "preview"), json=opts).json()
    assert preview["can_apply"], preview["issues"]
    expected = {"Изготовление каркасов": 123, "Монтаж каркасов": 123, "Установка муфт": 176}
    works = {row["name"]: Decimal(row["quantity"]) for row in preview["rows"]
             if row["kind"] == "works" and row["unit"] == "шт" and row["action"] == "create"}
    assert works == expected  # The unassigned sheet 6 must not be included.
    assert api.post(route(revision, "apply"), json={**opts, "token": preview["token"]}).status_code == 200
    assert api.post(route(revision, "preview"), json=opts).json()["already_applied"]
    saved = api.get(route(revision, "work-options")).json()
    assert len(saved["options"]["work_bindings"][str(frame["id"])]) == 2
    with Session(engine) as db:
        rows = list(db.scalars(select(AlbumWorkItem).join(WorkType).where(
            WorkType.id.in_([fabrication["id"], install["id"], fittings["id"]]))))
        assert {row.work_type.name: row.planned_volume for row in rows} == expected
        assert len(rows) == len(expected)
        assert all(row.unit.name == "шт" and not row.work_type.is_rebar for row in rows)
        assert db.scalar(select(func.count(AlbumWorkItem.id)).where(AlbumWorkItem.work_type_id == 1)) > 0
        node = db.scalar(select(AlbumConstruction).where(AlbumConstruction.album_id == 1))
        for work_id, volume in [(concrete_work["id"], 10), (rebar_work["id"], 100),
                                (plain_work["id"], 200)]:
            db.add(WorkFact(site_id=1, work_type_id=work_id, foreman_id=1, fact_date=date(2026, 1, 1),
                            album_id=1, construction_id=node.id, volume=volume))
        db.flush()
        assert sum(row[-1] for row in concrete_fact_buckets(db)) == 10
        assert sum(row[-2] for row in native_install_events(db)) == 100



def test_album_progress_layout_permissions_and_fact_without_plan(env):
    api, engine, role = env
    path = "/api/work-places/albums/1"
    with Session(engine) as db:
        work = WorkType(name="Монтаж", unit_id=3)
        db.add(work)
        db.flush()
        for album, volume in [(1, 4), (2, 9)]:
            db.add(WorkFact(site_id=1, work_type_id=work.id, foreman_id=1,
                            fact_date=date(2026, 1, 1), album_id=album, volume=volume))
        db.commit()
    base = api.get(path).json()["progress"]
    assert base["work_rows"][0]["web"] == 4
    assert base["work_rows"][0]["editable_item_ids"] == []
    assert base["work_rows"][0]["plan"] is None and base["work_rows"][0]["balance"] is None
    custom = {"columns": [{"source": "web", "title": "Факт на площадке"},
                          {"source": "name", "title": "Операция"}]}
    for user_role in ("foreman", "manager"):
        role.effective_role = user_role
        assert api.put(f"{path}/progress", json=custom).status_code == 403
    role.effective_role = "engineer"
    assert api.put(f"{path}/progress", json=custom).json() == custom
    role.effective_role = "admin"
    assert api.get(path).json()["progress"]["columns"] == custom["columns"]
    assert api.get(path.replace("/1", "/2")).json()["progress"]["columns"] == base["columns"]
    invalid = {"columns": [{"source": "work_facts.volume", "title": "Факт"}]}
    assert api.put(f"{path}/progress", json=invalid).status_code == 422
    reset = {"columns": base["sources"]}
    assert api.put(f"{path}/progress", json=reset).json() == reset


def test_progress_work_edit_uses_underlying_album_positions(env):
    api, engine, role = env
    with Session(engine) as db:
        node = AlbumConstruction(album_id=1, name="Балка", designation="Б1", designation_key="б1")
        db.add(node)
        db.flush()
        db.add_all([
            AlbumWorkItem(id=1, album_id=1, work_type_id=1, unit_id=1, planned_volume=1.125),
            AlbumWorkItem(id=2, album_id=1, construction_id=node.id, work_type_id=1, unit_id=1, planned_volume=2),
            AlbumWorkItem(id=3, album_id=2, work_type_id=1, unit_id=1, planned_volume=10),
            WorkFact(site_id=1, work_type_id=1, foreman_id=1, fact_date=date(2026, 1, 1), album_id=1, volume=1),
        ])
        db.commit()
    path = "/api/work-places/albums/1"
    work, = api.get(path).json()["progress"]["work_rows"]
    assert work["editable_item_ids"] == [1, 2] and work["plan"] == 3.125
    edit = "/api/work-places/album-work-items/1"
    payload = {"work_type_id": 1, "unit_id": 1, "planned_volume": 3.125}
    for unauthorized in ("foreman", "manager"):
        role.effective_role = unauthorized
        assert api.patch(edit, json=payload).status_code == 403
    role.effective_role = "engineer"
    assert api.patch(edit, json=payload).status_code == 200
    work, = api.get(path).json()["progress"]["work_rows"]
    assert (work["plan"], work["web"], work["balance"]) == (5.125, 1, 4.125)
    role.effective_role = "admin"
    assert api.patch(edit, json={**payload, "planned_volume": 4}).status_code == 200
    with Session(engine) as db:
        db.get(DrawingAlbum, 1).is_active = False
        db.commit()
    assert api.patch(edit, json=payload).status_code == 409


def test_delete_duplicate_work_plan_keeps_excel_and_fact(env):
    api, engine, role = env
    with Session(engine) as db:
        db.add(Section(id=1, site_id=1, name="Секция 4"))
        db.get(DrawingAlbum, 1).section_id = 1
        db.add(WorkType(id=2, name="Бетонирование из РД", unit_id=1, is_concrete=True))
        db.add(ExcelHistoryBatch(id=1, site_id=1, kind="concrete", filename="Бетон.xlsx", digest="0" * 64,
                                 applied_by_id=1, issues=[]))
        db.add(ExcelHistoryRow(id=1, batch_id=1, album_id=1, stream="concrete_plan", sheet="Свод", row_no=10,
                               amount=8.68, details={"construct": "Балка", "position": "Бм1.1", "grade": "B30",
                                                     "plan": 8.68, "axis": "", "level": "", "work": "Бетонирование"}))
        bind_rows(db)
        cid = db.get(WorkbookCatalogLink, 1).construction_id
        db.add_all([
            AlbumWorkItem(id=1, album_id=1, work_type_id=2, unit_id=1, planned_volume=3),
            AlbumWorkItem(id=2, album_id=1, work_type_id=2, construction_id=cid, unit_id=1, planned_volume=5),
            AlbumWorkItem(id=3, album_id=2, work_type_id=2, unit_id=1, planned_volume=10),
            AlbumWorkItem(id=4, album_id=1, work_type_id=1, construction_id=cid, unit_id=1, planned_volume=1),
            WorkFact(site_id=1, work_type_id=2, foreman_id=1, fact_date=date(2026, 1, 1), album_id=1, volume=2),
            AlbumRdPublication(album_id=1, cipher_norm="КЖ-44", file_sha256="0" * 64, revision="0",
                               options={}, managed=[{"kind": "works", "id": i, "hash": "old"} for i in (1, 2)]),
        ])
        db.commit()

    path = "/api/work-places/albums/1"
    by_name = {r["name"]: r for r in api.get(path).json()["progress"]["work_rows"]}
    assert "Бетонирование" not in by_name
    assert by_name["Бетонирование из РД"]["editable_item_ids"] == [1, 2]
    remove = f"{path}/boq/remove"
    role.effective_role = "foreman"
    assert api.post(remove, json={"item_ids": [1, 2]}).status_code == 403
    role.effective_role = "engineer"
    assert api.post(remove, json={"item_ids": [1, 3]}).status_code == 409
    assert api.post(remove, json={"item_ids": [1, 2]}).json()["deleted"] == [1, 2]
    by_name = {r["name"]: r for r in api.get(path).json()["progress"]["work_rows"]}
    assert by_name == {}
    fact, = api.get(path).json()["progress"]["unlinked_rows"]
    assert fact["name"] == "Бетонирование из РД" and fact["web"] == 2
    with Session(engine) as db:
        assert db.get(AlbumWorkItem, 3)
        assert db.get(AlbumWorkItem, 4)
        assert db.get(ExcelHistoryRow, 1).amount == 8.68
        assert db.get(AlbumRdPublication, 1).managed == []
        assert db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "album_boq_delete")) == 2


def test_correct_excel_plan_and_fact_then_reimport(env):
    api, engine, role = env
    with Session(engine) as db:
        db.add(Section(id=1, site_id=1, name="Секция 4"))
        db.get(DrawingAlbum, 1).section_id = 1
        db.commit()

    def book(extra=False, original_plan=10):
        wb = Workbook()
        plan = wb.active
        plan.title = "Свод"
        plan.append(["Раздел", "Конструктив", "Позиция", "Работа", "Ось", "Отметка", "Класс",
                     "Проект_м3", "Выполнение_м3"])
        plan.append(["КЖ-44", "Балка", "Бм1.1", "Бетонирование", "", "", "B30", original_plan, 2])
        if extra:
            plan.append(["КЖ-44", "Стена", "Ст1", "Бетонирование", "", "", "B30", 7, 0])
        fact = wb.create_sheet("Факт")
        fact.append(["Раздел", "Конструктив", "Позиция", "Работа", "Ось", "Отметка", "Класс", "Дата",
                     "День/ночь", "м3 по РД", "м3 по накладным", "Прораб", "Примечание"])
        fact.append(["КЖ-44", "Балка", "Бм1.1", "Бетонирование", "", "", "B30", date(2025, 1, 3),
                     "День", 2, 2, "", ""])
        out = BytesIO()
        wb.save(out)
        return out.getvalue()

    base = "/api/imports/history"
    def upload(action, data, **params):
        return api.post(f"{base}/{action}", params={"kind": "concrete", **params},
                        files={"file": ("history.xlsx", data)}).raise_for_status().json()

    def journal():
        return {r["stream"]: r for r in api.get(base, params={"kind": "concrete"}).raise_for_status().json()["rows"]}

    def correct(row, values=None, excluded=None, album=1):
        return api.patch(f"{base}/albums/{album}/rows/{row['id']}", json={"version": row["version"],
                         "reason": "Сверка РД", "values": values or {}, "excluded": excluded})

    original = book()
    upload("apply", original, token=upload("preview", original)["token"], confirm_mapping=True)
    plan = journal()["concrete_plan"]
    role.effective_role = "foreman"
    assert correct(plan, excluded=True).status_code == 403
    role.effective_role = "engineer"
    assert correct(plan, excluded=True, album=2).status_code == 404
    assert correct(plan, {"plan": -1}).status_code == 422
    assert correct(plan, {"plan": 12, "work": "Основное бетонирование"}).status_code == 200
    assert correct(plan, excluded=True).status_code == 409
    corrected = journal()
    assert corrected["concrete_plan"]["original"]["details"]["plan"] == 10
    with Session(engine) as db:
        stored = db.get(ExcelHistoryRow, plan["id"])
        assert stored.amount == stored.details["plan"] == 12
        assert stored.catalog.work_type_id
        assert db.get(WorkType, stored.catalog.work_type_id).name == "Основное бетонирование"
        assert sum(r.volume or 0 for r in concrete_view(db)[0]) == 12
    detail = api.get("/api/work-places/albums/1").json()
    assert any(r["name"] == "Бетон B30" and r["planned_quantity"] == 12 for r in detail["materials"])
    assert any(r["work_type"] == "Основное бетонирование" and r["planned_volume"] == 12 for r in detail["boq"])
    assert correct(corrected["concrete_fact"], {"volume": 3, "day": "2025-01-04"}).status_code == 200
    role.effective_role = "admin"
    assert correct(journal()["concrete_plan"], excluded=True).status_code == 200
    with Session(engine) as db:
        rows = concrete_view(db)[0]
        assert [r.volume for r in rows] == [None]
        assert rows[0].poured_volume == 3
    assert upload("preview", original)["unchanged"]
    next_book = book(extra=True)
    preview = upload("preview", next_book)
    assert preview["carried_corrections"] == 2
    upload("apply", next_book, token=preview["token"], confirm_mapping=True)
    first = api.get(base, params={"kind": "concrete", "stream": "concrete_plan"}).json()["rows"][0]
    assert first["excluded"] and first["amount"] == 12
    assert correct(first, excluded=False).status_code == 200
    with Session(engine) as db:
        assert sum(r.volume or 0 for r in concrete_view(db)[0]) == 19
        assert db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "excel_history_correct")) == 4

    # A changed source row cannot silently erase the engineer's correction.
    changed_book = book(extra=True, original_plan=11)
    preview = upload("preview", changed_book)
    assert preview["not_carried_corrections"] == 1
    assert preview["unmatched_corrections"][0]["effective"]["amount"] == 12
    def try_apply(token, confirm=False):
        return api.post(f"{base}/apply", params={"kind": "concrete", "token": token,
                        "confirm_mapping": True, "confirm_discard_corrections": confirm},
                        files={"file": ("history.xlsx", changed_book)})
    assert try_apply(preview["token"]).status_code == 409
    current = api.get(base, params={"kind": "concrete", "stream": "concrete_plan"}).json()["rows"][0]
    assert correct(current, {"plan": 13}).status_code == 200
    assert try_apply(preview["token"], confirm=True).status_code == 409
    preview = upload("preview", changed_book)
    assert preview["unmatched_corrections"][0]["effective"]["amount"] == 13
    assert try_apply(preview["token"], confirm=True).status_code == 200
    with Session(engine) as db:
        assert sum(r.volume or 0 for r in concrete_view(db)[0]) == 18
        audit = db.scalar(select(AuditLog).where(AuditLog.action == "excel_history_apply").order_by(AuditLog.id.desc()))
        assert audit.detail["discarded_corrections"][0]["effective"]["amount"] == 13


def test_excluded_rd_work_returns_only_on_explicit_restore(env, parsed):
    api, engine, _ = env
    doc = parsed.model_copy(deep=True)
    for sheet in doc.sheets:
        for table in sheet.tables:
            for row in table.rows:
                row.verified = True
    revision = save_revision(doc, "committed")
    opts = {"concrete_work_id": 1}
    preview = api.post(route(revision, "preview"), json=opts).json()
    assert api.post(route(revision, "apply"), json={**opts, "token": preview["token"]}).status_code == 200
    path = "/api/work-places/albums/1"
    work, = api.get(path).json()["progress"]["work_rows"]
    assert api.post(f"{path}/boq/remove", json={"item_ids": work["editable_item_ids"]}).status_code == 200
    replay = api.post(route(revision, "preview"), json={**opts, "replace_existing": True}).json()
    assert not any(row["kind"] == "works" and row["action"] == "create" for row in replay["rows"])
    restore = {**opts, "restore_removed_works": True}
    preview = api.post(route(revision, "preview"), json=restore).json()
    assert any(row["kind"] == "works" and row["action"] == "create" for row in preview["rows"])
    assert api.post(route(revision, "apply"), json={**restore, "token": preview["token"]}).status_code == 200
    assert api.get(path).json()["progress"]["work_rows"][0]["plan"] == work["plan"]


def test_manual_finished_product_quantity_is_verified_and_audited(env, parsed):
    api, engine, role = env
    doc = parsed.model_copy(deep=True)
    for sheet in doc.sheets:
        for table in sheet.tables:
            for row in table.rows:
                row.verified = True
    rid = save_revision(doc, "committed")
    options = api.get(route(rid, "work-options")).json()
    embedded, = [item for item in options["sources"] if item["kind"] == "spec_embedded"]
    coupler = next(item for item in options["sources"] if item["kind"] == "spec_coupler")
    assert embedded["manual_allowed"] and embedded["quantity"] == "0"
    assert not coupler["manual_allowed"]

    manual = {"quantity": 7, "reason": "Согласованный чертёж Зд1"}
    creation = {"table_id": embedded["id"], "name": "Установка закладных", "manual_quantity": manual}
    role.effective_role = "foreman"
    assert api.post(route(rid, "work-types"), json=creation).status_code == 403
    assert api.post(route(rid, "preview"), json={"manual_quantities": {embedded["id"]: manual}}).status_code == 403
    role.effective_role = "engineer"
    for invalid in ({"quantity": 0, "reason": "РД"}, {"quantity": -1, "reason": "РД"},
                    {"quantity": 1.5, "reason": "РД"}, {"quantity": 1, "reason": "  "}):
        assert api.post(route(rid, "work-types"), json={**creation, "manual_quantity": invalid}).status_code == 422
    assert api.post(route(rid, "work-types"), json={**creation, "table_id": coupler["id"]}).status_code == 422
    assert api.post(route(rid, "work-types"), json={**creation, "table_id": 999999}).status_code == 422
    work = api.post(route(rid, "work-types"), json=creation)
    assert work.status_code == 200, work.text
    work_id = work.json()["id"]
    second = api.post(route(rid, "work-types"), json={**creation, "name": "Изготовление закладных"})
    assert second.status_code == 200
    second_id = second.json()["id"]
    opts = {"work_bindings": {embedded["id"]: [work_id, second_id]}, "manual_quantities": {embedded["id"]: manual}}
    preview = api.post(route(rid, "preview"), json=opts).json()
    assert preview["can_apply"], preview
    row, = [row for row in preview["rows"] if row["kind"] == "works" and row["ref_id"] == work_id]
    assert Decimal(row["quantity"]) == 7 and row["unit"] == "шт"
    assert "Ручной ввод:" in row["note"] and manual["reason"] in row["note"]
    second_row, = [row for row in preview["rows"] if row["kind"] == "works" and row["ref_id"] == second_id]
    assert Decimal(second_row["quantity"]) == 7 and second_row["unit"] == "шт"
    assert api.post(route(rid, "preview"), json={"manual_quantities": {embedded["id"]: manual}}).status_code == 422
    changed = {**opts, "manual_quantities": {embedded["id"]: {**manual, "quantity": 8}}}
    assert api.post(route(rid, "apply"), json={**changed, "token": preview["token"]}).status_code == 409
    assert api.post(route(rid, "apply"), json={**opts, "token": preview["token"]}).status_code == 200
    assert api.post(route(rid, "preview"), json=opts).json()["already_applied"]
    again = api.get(route(rid, "work-options")).json()
    assert again["options"]["manual_quantities"][str(embedded["id"])] == {"quantity": "7", "reason": manual["reason"]}
    with Session(engine) as db:
        saved, = list(db.scalars(select(AlbumWorkItem).where(AlbumWorkItem.work_type_id == work_id)))
        assert saved.planned_volume == 7 and manual["reason"] in saved.note
        assert db.scalar(select(AlbumWorkItem.planned_volume).where(AlbumWorkItem.work_type_id == second_id)) == 7
        materials = {r.material.name: r.planned_quantity for r in db.scalars(select(AlbumMaterialItem))
                     if r.material.name.startswith("Закладная Зд1")}
        assert sorted(materials.values()) == [1, 5]
        event = db.scalar(select(AuditLog).where(AuditLog.action == "album_rd_import"))
        assert event.detail["manual_quantities_before"] == {}
        assert event.detail["manual_quantities_after"][str(embedded["id"])] == {"quantity": "7", "reason": manual["reason"]}

    revised = {**manual, "reason": "Уточнение по ведомости"}
    opts["manual_quantities"][embedded["id"]] = revised
    preview = api.post(route(rid, "preview"), json=opts).json()
    row, = [row for row in preview["rows"] if row["kind"] == "works" and row.get("ref_id") == work_id]
    assert row["action"] == "update"
    assert api.post(route(rid, "apply"), json={**opts, "token": preview["token"]}).status_code == 200
    with Session(engine) as db:
        saved, = list(db.scalars(select(AlbumWorkItem).where(AlbumWorkItem.work_type_id == work_id)))
        assert revised["reason"] in saved.note and saved.planned_volume == 7
        latest = db.scalar(select(AuditLog).where(AuditLog.action == "album_rd_import").order_by(AuditLog.id.desc()))
        assert latest.detail["manual_quantities_before"][str(embedded["id"])] == {"quantity": "7", "reason": manual["reason"]}
        assert latest.detail["manual_quantities_after"][str(embedded["id"])] == {"quantity": "7", "reason": revised["reason"]}



def test_manual_volume_when_concrete_table_has_no_usable_quantity(env, parsed):
    api, engine, _ = env
    doc = parsed.model_copy(deep=True)
    sheet = next(sheet for sheet in doc.sheets if sheet.sheet_no == 2)
    concrete = next(table for table in sheet.tables if table.kind == "spec_concrete")
    sheet.tables = [concrete]
    doc.sheets = [sheet]
    for row in concrete.rows:
        row.verified = True
        row.volume_m3 = None
    rid = save_revision(doc, "committed")
    source, = api.get(route(rid, "work-options")).json()["sources"]
    assert source["manual_allowed"] and source["unit"] == "м3"
    with Session(engine) as db:
        explicit = WorkType(name="Укладка бетона", unit_id=1, is_concrete=True)
        db.add(explicit)
        db.flush()
        explicit_id = explicit.id
        db.commit()
    opts = {"concrete_work_id": 1, "work_bindings": {source["id"]: [explicit_id]},
            "manual_quantities": {source["id"]: {"quantity": "12.375", "reason": "Ведомость объёмов"}}}
    preview = api.post(route(rid, "preview"), json=opts).json()
    assert preview["can_apply"], preview
    row, = [r for r in preview["rows"] if r["kind"] == "works"]
    assert row["ref_id"] == explicit_id
    assert Decimal(row["quantity"]) == Decimal("12.375")
    assert api.post(route(rid, "apply"), json={**opts, "token": preview["token"]}).status_code == 200
    with Session(engine) as db:
        row, = db.scalars(select(AlbumWorkItem)).all()
        assert row.planned_volume == pytest.approx(12.375)
        assert row.construction_id is None
        assert db.scalar(select(func.count(AlbumMaterialItem.id))) == 0
        db.add(AlbumMaterialItem(album_id=1, material_id=1, unit_id=1, planned_quantity=12.375))
        db.commit()
    opts["manual_quantities"][source["id"]]["quantity"] = "13"
    overlap = api.post(route(rid, "preview"), json=opts).json()
    assert not overlap["can_apply"]
    assert any("уже есть объём по РД для бетона" in issue for issue in overlap["issues"])


@pytest.mark.parametrize("typed", [True, False])
def test_published_rebar_plan_keeps_excel_execution_and_rejects_excel_plan(env, typed):
    api, engine, _ = env
    from app.services.rebar import ensure_rebar_material

    with Session(engine) as db:
        db.add(Section(id=1, site_id=1, name="Секция 4"))
        album = db.get(DrawingAlbum, 1)
        album.section_id = 1
        steel = ensure_rebar_material(db, 16, "А500С")
        node = AlbumConstruction(album_id=1, designation="Пп1", designation_key="пп1", name="Плита")
        material = Material(name=steel.name, unit_id=2, material_type_id=steel.id)
        db.add_all([node, material])
        db.flush()
        plan = AlbumMaterialItem(album_id=1, construction_id=node.id, material_id=material.id, unit_id=2,
                                 planned_quantity=100)
        batch = ExcelHistoryBatch(site_id=1, kind="rebar", filename="Арматура.xlsx", digest="0" * 64,
                                  applied_by_id=1, issues=[])
        db.add_all([plan, batch])
        db.flush()
        db.add(AlbumRdPublication(album_id=1, cipher_norm="КЖ-44", file_sha256="a" * 64, revision="00", managed=[],
                                  options={"pdf_plan_rows": [{"kind": "materials", "id": plan.id}]}))
        values = {"construct": "Плита", "element": "Пп1", "position": "1", "diameter": 16, "grade": "А500С",
                  "length": 2, "plan": 999, "bar_count": 1, "assembly_count": 20}
        for i, (stream, day, amount) in enumerate((
            ("rebar_plan", None, 999), ("rebar_shop", date(2026, 1, 1), 30),
            ("rebar_install", date(2026, 1, 2), 10),
        ), start=1):
            db.add(ExcelHistoryRow(batch_id=batch.id, album_id=1, stream=stream, sheet="Лист",
                                   row_no=i, record_date=day, amount=amount,
                                   details=values | ({"plan_row": 1, "quantity": 1} if day else {})))
        bind_rows(db)
        if not typed:
            material.material_type_id = None
        db.commit()
        row, = rebar_view(db)
        assert (row.planned_weight, row.manufactured_weight, row.installed_weight, row.remaining_weight) == (100, 30, 10, 90)
    data = api.get("/api/work-places/albums/1").json()
    assert data["rebar_positions"] == 1 and data["rebar_planned"] == 100
    conflict, = data["progress"]["excel_overlaps"]
    assert conflict["amount"] == 999 and conflict["pdf"][0]["quantity"] == 100
    with Session(engine) as db:
        plan_row = db.scalar(select(ExcelHistoryRow).where(ExcelHistoryRow.stream == "rebar_plan"))
        plan_row.is_excluded = True
        db.commit()
    catalog = api.get("/api/rebar/shop/position-catalog").raise_for_status().json()["albums"]
    assert [(row["id"], row["section_id"]) for row in catalog] == [(1, 1)]
    positions = api.get("/api/rebar/shop/positions-search", params={"album_id": 1}).raise_for_status().json()["items"]
    assert [row["position_no"] for row in positions] == ["1"]


def test_background_export_supports_old_column_labels(env, monkeypatch):
    from app.services import report_center
    from app.tasks import exports

    _, engine, _ = env
    captured = {}
    monkeypatch.setattr(exports, "SessionLocal", lambda: Session(engine))
    monkeypatch.setattr(exports, "_touch", lambda *args, **kwargs: None)
    monkeypatch.setattr(exports, "_save", lambda task, ext, data: captured.update(ext=ext, data=data) or {})
    monkeypatch.setattr(report_center, "run_report", lambda *args, **kwargs: [{report_center.RD_WORK_WEIGHT: 42}])
    result = exports.build_export.run("test", "report_center", {
        "report_code": "rebar_registry", "format": "csv", "columns": [report_center.LEGACY_RD_WEIGHT],
    })
    assert result["rows"] == 1 and captured["ext"] == "csv"
    assert "42" in captured["data"].decode("utf-8-sig")


def test_unscoped_pdf_work_matches_only_the_same_work_type(env):
    api, engine, _ = env
    with Session(engine) as db:
        db.add(Section(id=1, site_id=1, name="Секция"))
        db.get(DrawingAlbum, 1).section_id = 1
        db.add(WorkType(id=2, name="Другие бетонные работы", unit_id=1, is_concrete=True))
        db.add(Material(id=2, name="Раствор", unit_id=1))
        work = AlbumWorkItem(album_id=1, work_type_id=1, unit_id=1, planned_volume=20)
        db.add(work)
        db.flush()
        db.add(AlbumRdPublication(album_id=1, cipher_norm="КЖ-44", file_sha256="a" * 64, revision="00",
                                  managed=[], options={"pdf_plan_rows": [{"kind": "works", "id": work.id}]}))
        fact = WorkFact(site_id=1, album_id=1, work_type_id=1, foreman_id=1,
                        fact_date=date(2026, 1, 1), volume=4)
        fact.materials.append(FactMaterial(material_id=2, unit_id=1, quantity=7))
        db.add(fact)
        db.add(WorkFact(site_id=1, album_id=1, work_type_id=2, foreman_id=1,
                        fact_date=date(2026, 1, 1), volume=3))
        batch = ExcelHistoryBatch(site_id=1, kind="concrete", filename="Бетон.xlsx", digest="0" * 64,
                                  applied_by_id=1, issues=[])
        db.add(batch)
        db.flush()
        row = ExcelHistoryRow(batch_id=batch.id, album_id=1, stream="concrete_fact", sheet="Факт", row_no=2,
                              record_date=date(2026, 1, 2), amount=2,
                              details={"construct": "", "position": "", "grade": "", "axis": "", "level": "", "work": "Бетонирование"})
        db.add(row)
        db.flush()
        db.add(WorkbookCatalogLink(row_id=row.id, work_type_id=1))
        db.commit()
        register, _ = concrete_view(db)
        planned, = [r for r in register if r.volume is not None]
        assert (planned.volume, planned.poured_volume) == (20, 6)
        unlinked, = [r for r in register if r.volume is None]
        assert unlinked.poured_volume == 3
        # The same work ID is insufficient when its unit differs from cubic metres.
        db.get(WorkType, 1).unit_id = 2
        db.flush()
        db.expire_all()
        register, _ = concrete_view(db)
        assert sum(r.poured_volume for r in register if r.volume is not None) == 0
        assert sum(r.poured_volume for r in register if r.volume is None) == 9
    detail = api.get("/api/work-places/albums/1").json()
    used, = [r for r in detail["materials"] if r["material_id"] == 2]
    assert used["planned_quantity"] is None and used["used_quantity"] == 7


def test_pdf_only_tree_shows_work_volumes(env):
    api, engine, _ = env
    with Session(engine) as db:
        db.add(Section(id=1, site_id=1, name="Секция"))
        db.get(DrawingAlbum, 1).section_id = 1
        work = AlbumWorkItem(album_id=1, work_type_id=1, unit_id=1, planned_volume=20)
        db.add(work)
        db.flush()
        db.add(AlbumRdPublication(album_id=1, cipher_norm="КЖ-44", file_sha256="a" * 64, revision="00",
                                  managed=[], options={"pdf_plan_rows": [{"kind": "works", "id": work.id}]}))
        db.commit()
    tree = api.get("/api/object-tree").json()
    section, = [n for n in tree["unattached"] if n["type"] == "section"]
    album, = section["children"]
    assert album["excel_history"]["concrete_plan"] == 20
    assert section["excel_history"]["concrete_plan"] == 20


def test_reimport_keeps_pdf_work_when_material_was_edited(env, parsed):
    api, engine, _ = env
    doc = parsed.model_copy(deep=True)
    sheet = next(s for s in doc.sheets if s.sheet_no == 2)
    doc.sheets = [sheet]
    table = next(t for t in sheet.tables if t.kind == "spec_concrete")
    sheet.tables = [table]
    table.rows = table.rows[:1]
    table.rows[0].verified = True
    first = save_revision(doc, "committed")
    options = {"concrete_work_id": 1}
    preview = api.post(route(first, "preview"), json=options).json()
    assert api.post(route(first, "apply"), json={**options, "token": preview["token"]}).status_code == 200
    with Session(engine) as db:
        material = db.scalar(select(AlbumMaterialItem))
        material.planned_quantity += 1
        work_id = db.scalar(select(AlbumWorkItem.id))
        db.commit()
    doc.revision = "01"
    sheet.stamp.revision = "01"
    table.rows[0].volume_m3 += Decimal(2)
    second = save_revision(doc, "committed", sha="a" * 64)
    preview = api.post(route(second, "preview"), json=options).json()
    assert preview["can_apply"] and preview["work_warnings"]
    assert api.post(route(second, "apply"), json={**options, "token": preview["token"]}).status_code == 200
    with Session(engine) as db:
        assert {"kind": "works", "id": work_id} in db.get(AlbumRdPublication, 1).options["pdf_plan_rows"]
    assert api.get("/api/work-places/albums/1").json()["progress"]["work_rows"]


def test_plate_41_shop_search_includes_beam_details(env):
    api, engine, _ = env
    with Session(engine) as db:
        db.get(DrawingAlbum, 1).code = "КЖ-41"
        db.commit()
    doc = parse_document(PLATE_SAMPLE)
    for sheet in doc.sheets:
        for table in sheet.tables:
            for row in table.rows:
                row.verified = True
    revision = save_revision(doc, "committed")
    pending = api.post(route(revision, "preview"), json={}).raise_for_status().json()
    api.post(route(revision, "apply"), json={"token": pending["token"]}).raise_for_status()

    with Session(engine) as db:
        rows = list(db.scalars(select(RebarPosition).where(
            RebarPosition.album_id == 1, RebarPosition.source == "rd_pdf", RebarPosition.is_active.is_(True))))
        assert len(rows) == 127
        assert any(r.position_no == "Х21" and r.construct == "Бм1.3" and r.total_count == 260 for r in rows)
        assert not any(r.position_no in {"Д4", "Д5"} and r.construct == "Бм13" for r in rows)

    def search(**params):
        return api.get("/api/rebar/shop/positions-search", params={"album_id": 1, **params}).raise_for_status().json()

    assert {r["position_no"] for r in search(q="Х", construct="Арматурные детали")["items"]} == {"Х2.14", "Х2.15"}
    first, second = search(q="X", limit=15), search(q="Х", limit=15, offset=15)
    assert first["total"] == second["total"] == 30
    a, b = ({r["id"] for r in page["items"]} for page in (first, second))
    assert len(a) == len(b) == 15 and not a & b
    assert {r.id for r in rows if r.position_no.startswith("Х")} == a | b
    assert {r["position_no"] for r in search(q="Kp1")["items"]} == {"Кр1/а", "Кр1/б", "Кр1/в"}


def test_pdf_shop_catalog_uses_published_piece_specifications(env, parsed):
    api, engine, role = env
    with Session(engine) as db:
        db.add(Section(id=1, site_id=1, name="Секция"))
        db.flush()
        db.get(DrawingAlbum, 1).section_id = 1
        db.commit()
    doc = parsed.model_copy(deep=True)
    sheet = next(sheet for sheet in doc.sheets if sheet.sheet_no > 0)
    doc.sheets = [sheet]
    source = sheet.stamp.prov
    piece = SpecRow(pos="Д77", name="Ø12 А500С L=2250", element_mark="Б99",
                    diameter_mm=12, steel_class="А500С", length_mm=2250,
                    qty=8, unit="шт", mass_unit_kg=Decimal("1.998"),
                    mass_total_kg=Decimal("15.984"), prov=source, verified=True)
    sheet.tables = [Table(kind="spec_rebar", title_raw="Арматурные детали", prov=source, rows=[
        piece, piece.model_copy(update={"pos": "Д78", "length_variable": True}),
        piece.model_copy(update={"pos": "Д79", "verified": False}),
    ])]
    revision = save_revision(doc, "committed")
    pending = api.post(route(revision, "preview"), json={}).raise_for_status().json()
    assert [row["position_no"] for row in pending["shop_positions"]] == ["Д77"]
    api.post(route(revision, "apply"), json={"token": pending["token"]}).raise_for_status()

    with Session(engine) as db:
        node = db.scalar(select(AlbumConstruction).where(AlbumConstruction.designation == "Б99"))
        other = AlbumConstruction(album_id=1, designation="Б100", designation_key="б100", name="Б100")
        db.add_all([other, User(id=1, username="foreman", password_hash="test", full_name="Прораб", role="foreman"),
                    WorkType(id=2, name="Монтаж арматуры", unit_id=2, is_rebar=True),
                    ShiftReport(id=1, site_id=1, section_id=1, album_id=1, foreman_id=1, report_date=date(2025, 1, 1))])
        db.flush()
        node_id, other_id = node.id, other.id
        db.commit()

    def report_positions(construction_id):
        return api.get(f"/api/reports/1/constructions/{construction_id}/rebar").raise_for_status().json()["positions"]

    def catalog():
        previous_role = role.effective_role
        role.effective_role = "foreman"
        try:
            return api.get("/api/rebar/shop/positions-search", params={"album_id": 1}).raise_for_status().json()["items"]
        finally:
            role.effective_role = previous_role

    selected, = catalog()
    assert (selected["album_id"], selected["position_no"], selected["total_count"]) == (1, "Д77", 8)
    assert (selected["length"], selected["diameter"], selected["grade"], selected["weight_per_meter"]) == (2.25, 12, "А500С", 0.888)
    role.effective_role = "foreman"
    assert [p["id"] for p in report_positions(node_id)] == [selected["id"]]
    assert report_positions(other_id) == []
    role.effective_role = "engineer"
    with Session(engine) as db:
        assert sum(row.planned_weight or 0 for row in rebar_view(db)) == pytest.approx(15.984)

    # An older published PDF has only the plan, no selectable positions.
    from app.services.rd_album_import import backfill_published_shop_positions

    with Session(engine) as db:
        publication = db.get(AlbumRdPublication, 1)
        saved_plan = publication.options["pdf_plan_rows"]
        publication.options = {"pdf_plan_rows": saved_plan}
        db.execute(delete(RebarPosition).where(RebarPosition.album_id == 1))
        db.commit()
    assert catalog() == []
    with Session(engine) as db:
        backfill_published_shop_positions(db)
        backfill_published_shop_positions(db)
        db.commit()
        assert db.get(AlbumRdPublication, 1).options["pdf_plan_rows"] == saved_plan
        assert sum(row.planned_weight or 0 for row in rebar_view(db)) == pytest.approx(15.984)
    selected, = catalog()
    assert (selected["position_no"], selected["total_count"]) == ("Д77", 8)
    role.effective_role = "foreman"
    assert [p["id"] for p in report_positions(node_id)] == [selected["id"]]
    saved = api.post("/api/reports/1/work-items", json={"work_type_id": 2, "album_id": 1,
                     "construction_id": node_id, "rebar_items": [{"position_id": selected["id"], "count": 3}]})
    assert saved.status_code == 201, saved.text
    work = saved.json()["work_items"][-1]
    assert work["volume"] == pytest.approx(5.994)
    assert work["rebar_items"][0]["position_id"] == selected["id"]
    role.effective_role = "engineer"

    doc.revision = "01"
    sheet.tables[0].rows = [piece.model_copy(update={"pos": "Д80", "qty": Decimal("9"),
                                                     "mass_total_kg": Decimal("17.982")})]
    revision = save_revision(doc, "committed", sha="f" * 64)
    pending = api.post(route(revision, "preview"), json={}).raise_for_status().json()
    api.post(route(revision, "apply"), json={"token": pending["token"]}).raise_for_status()
    current, = catalog()
    assert (current["position_no"], current["total_count"]) == ("Д80", 9)
    assert current["id"] != selected["id"]
    role.effective_role = "foreman"
    assert [p["id"] for p in report_positions(node_id)] == [current["id"]]
    assert report_positions(other_id) == []

    # A foreman can record production directly from the PDF catalog. The old
    # position stays in the database for historical records but cannot be used for new ones.
    journal = "/api/rebar/shop/records"
    assert api.post(journal, json={"position_id": selected["id"], "count": 1}).status_code == 422
    record = api.post(journal, json={"position_id": current["id"], "count": 3}).raise_for_status().json()
    assert (record["position_id"], record["position_no"], record["album_code"], record["count"]) == (
        current["id"], "Д80", "КЖ-44", 3,
    )
    assert record["weight"] == pytest.approx(5.994)


def test_archive_published_pdf_keeps_applied_album_and_its_source(env):
    api, engine, role = env
    doc = parse_document(PLATE_SAMPLE)
    with Session(engine) as db:
        album = db.get(DrawingAlbum, 1)
        album.code = "КЖ-41"
        db.commit()
    for sheet in doc.sheets:
        for table in sheet.tables:
            for row in table.rows:
                row.verified = True
    rid = save_revision(doc, "committed")
    rd_url = f"/api/rd/revisions/{rid}"
    album_url = "/api/work-places/albums/1"
    pdf_url = album_url + "/rd-pdf"
    stored_pdf = staging.pdf_path(doc.file_sha256)
    stored_pdf.parent.mkdir(parents=True, exist_ok=True)
    stored_pdf.write_bytes(PLATE_SAMPLE.read_bytes())
    assert api.get(pdf_url).status_code == 404
    sources = album_url + "/rd-import"
    assert api.get(sources).json()["revisions"][0]["id"] == rid
    opts = {"concrete_work_id": 1}
    preview = api.post(route(rid, "preview"), json=opts).json()
    assert preview["can_apply"], preview
    assert api.post(route(rid, "apply"), json=dict(opts, token=preview["token"])).status_code == 200
    assert api.get(pdf_url).content == PLATE_SAMPLE.read_bytes()
    before = api.get(album_url).json()
    sketches = api.get(album_url + "/rd-sketches").json()
    comments = api.get(album_url + "/rd-comments").json()
    assert before["boq"] and before["materials"] and before["rebar_positions"] and sketches

    role.effective_role = "foreman"
    assert api.post(rd_url + "/archive").status_code == 403
    role.effective_role = "engineer"
    assert api.post(rd_url + "/archive").json() == {"archived": True}
    assert api.get(pdf_url).content == PLATE_SAMPLE.read_bytes()
    assert api.post(rd_url + "/archive").json() == {"archived": True}
    assert api.get("/api/rd/documents").json() == []
    assert api.get("/api/rd/documents", params={"archived": True}).json()[0]["id"] == rid
    assert api.get(sources).json()["revisions"] == []
    assert api.post(route(rid, "preview"), json=opts).status_code == 409
    assert api.post(route(rid, "apply"), json=dict(opts, token=preview["token"])).status_code == 409
    assert api.get(rd_url + "/export.xlsx").status_code == 200
    assert api.get(rd_url + "/export.xlsx", params={"order_only": True}).status_code == 409
    assert api.get(album_url).json() == before
    assert api.get(album_url + "/rd-sketches").json() == sketches
    assert api.get(album_url + "/rd-comments").json() == comments
    assert api.post("/api/rd/documents", files={"file": (PLATE_SAMPLE.name, PLATE_SAMPLE.read_bytes())}).status_code == 409
    with staging.connection() as store:
        assert store.execute("SELECT count(*) FROM rd_audit WHERE action='archive_revision'").fetchone()[0] == 1
        assert store.execute("PRAGMA foreign_key_check").fetchall() == []

    assert api.post(rd_url + "/unarchive").json() == {"archived": False}
    assert api.get(sources).json()["revisions"][0]["id"] == rid
    assert api.post(route(rid, "preview"), json=opts).json()["already_applied"] is True

    with staging.connection(write=True) as store:
        digest = store.execute("SELECT file_sha256 FROM rd_revision WHERE id=?", (rid,)).fetchone()[0]
        draft_id = store.execute("""INSERT INTO rd_revision(filename,file_sha256,reparse_of)
            VALUES(?,?,?)""", (doc.filename, digest, rid)).lastrowid
        row = next(row for sheet in doc.sheets for table in sheet.tables if table.kind == "spec_concrete"
                   for row in table.rows if row.volume_m3 is not None)
        row.volume_m3 += 1
        staging.persist(store, draft_id, doc)
        store.execute("UPDATE rd_revision SET status='committed' WHERE id=?", (draft_id,))
    updated = api.post(route(draft_id, "preview"), json=opts).json()
    assert not updated["already_applied"]
    assert updated["can_apply"], updated
    assert api.post(route(draft_id, "apply"), json=dict(opts, token=updated["token"])).status_code == 200
    with Session(engine) as db:
        assert db.get(AlbumRdPublication, 1).options["rd_revision_id"] == draft_id


def test_add_work_by_sheet_before_and_after_publication(env, parsed):
    api, engine, role = env
    revision = save_revision(parsed, "review")
    assert api.get(f"/api/work-places/rd/{revision}/import-album").status_code == 409
    with staging.connection() as store:
        sheets = staging.sheets(store, revision)
        before = [dict(s) for s in sheets]
    first, second = sheets[:2]

    def endpoint(sheet):
        return f"/api/work-places/rd/{revision}/sheets/{sheet['id']}/works"

    payload = {"album_id": 1, "work_type_id": 1, "quantity": "2.75", "reason": "По чертежу"}
    assert api.get(endpoint(first)).raise_for_status().json()["album"]["id"] == 1
    assert api.post(endpoint(first), json={**payload, "album_id": 2}).status_code == 409
    assert api.post(f"/api/work-places/rd/{revision}/sheets/999999/works", json=payload).status_code == 404
    role.effective_role = "foreman"
    assert api.post(endpoint(first), json=payload).status_code == 403
    role.effective_role = "engineer"

    created = api.post(endpoint(first), json=payload).raise_for_status().json()
    assert created["planned_volume"] == 2.75
    assert api.post(endpoint(first), json=payload).status_code == 409
    with staging.connection(write=True) as store:
        store.execute("UPDATE rd_revision SET status='committed' WHERE id=?", (revision,))

    existing = api.post(endpoint(second), json={**payload, "quantity": "3.25"}).raise_for_status().json()
    assert (existing["id"], existing["planned_volume"]) == (created["id"], 6)
    first_row, = api.get(endpoint(first), params={"album_id": 1}).raise_for_status().json()["rows"]
    assert first_row["quantity"] == "2.75" and first_row["page"] == first["page_index"] + 1
    with staging.connection() as store:
        assert [dict(s) for s in staging.sheets(store, revision)] == before
    with Session(engine) as db:
        row = db.get(AlbumWorkItem, created["id"])
        assert len(row.rd_sheet_sources) == 2
    assert api.patch(f"/api/work-places/album-work-items/{created['id']}", json={
        "work_type_id": 1, "unit_id": 1, "planned_volume": 5, "is_active": True,
    }).status_code == 409



def test_pdf_replacement_preserves_work_with_manual_sheet_volume(env, parsed):
    api, engine, _ = env
    with Session(engine) as db:
        db.add(WorkType(id=2, name="Монтаж муфт", unit_id=3))
        db.commit()
    doc = parsed.model_copy(deep=True)
    sheet = doc.sheets[0]
    prov = sheet.stamp.prov
    sheet.tables.append(Table(kind="spec_coupler", title_raw="Ручная ведомость муфт", prov=prov,
                              rows=[SpecRow(pos="М1", name="Муфта", diameter_mm=20, qty=4,
                                            unit="шт", prov=prov, verified=True)]))
    revision = save_revision(doc, "committed")
    with staging.connection() as store:
        first = staging.sheets(store, revision)[0]
        table = next(t for t in staging.sheet_tables(store, first["id"]) if t["title_raw"] == "Ручная ведомость муфт")
    endpoint = f"/api/work-places/rd/{revision}/sheets/{first['id']}/works"
    created = api.post(endpoint, json={"album_id": 1, "work_type_id": 2, "quantity": 3,
                                       "reason": "Работа по листу"}).raise_for_status().json()
    options = {"work_bindings": {str(table["id"]): [2]}, "replace_existing": True}
    preview = api.post(route(revision, "preview"), json=options).raise_for_status().json()
    row, = [row for row in preview["rows"] if row["kind"] == "works" and row.get("ref_id") == 2]
    assert row["action"] == "skip" and row["before"]["id"] == created["id"]
    api.post(route(revision, "apply"), json={**options, "token": preview["token"]}).raise_for_status()
    with Session(engine) as db:
        assert db.get(AlbumWorkItem, created["id"]).planned_volume == 3


def test_published_amendment_mislabelled_zero_can_assign_and_apply_works(env, parsed):
    api, engine, _ = env
    base = parsed.model_copy(deep=True, update={"revision": "01", "file_sha256": "a" * 64})
    base_id = save_revision(base, "committed")
    with Session(engine) as db:
        db.add(AlbumRdPublication(album_id=1, cipher_norm=base.cipher_norm, revision="01",
                                  file_sha256=base.file_sha256, options={"rd_revision_id": base_id}, managed=[]))
        db.commit()

    amended = parsed.model_copy(deep=True, update={
        "filename": "2026.12.21 АГА02-03226-001-КЖ-44-РД-ИЗМ2.pdf",
        "file_sha256": "b" * 64, "revision": "00",
    })
    for sheet in amended.sheets:
        for table in sheet.tables:
            for row in table.rows:
                row.verified = True
    amended_id = save_revision(amended, "committed")
    assert api.get(f"/api/rd/revisions/{amended_id}").raise_for_status().json()["revision"] == "02"
    assert api.get(f"/api/work-places/rd/{amended_id}/import-album").raise_for_status().json()["id"] == 1
    options = api.get(route(amended_id, "work-options")).raise_for_status().json()
    source = next(s for s in options["sources"] if s["kind"] == "spec_assembly")
    work = api.post(route(amended_id, "work-types"), json={
        "name": "Монтаж каркасов по изменению", "table_id": source["id"],
    }).raise_for_status().json()
    bindings = {"work_bindings": {str(source["id"]): [work["id"]]}}
    preview = api.post(route(amended_id, "preview"), json=bindings).raise_for_status().json()
    assert preview["can_apply"]
    api.post(route(amended_id, "apply"), json={**bindings, "token": preview["token"]}).raise_for_status()

    with Session(engine) as db:
        publication = db.get(AlbumRdPublication, 1)
        assert publication.revision == "02"
        item = db.scalar(select(AlbumWorkItem).where(AlbumWorkItem.work_type_id == work["id"]))
        assert item.planned_volume == 123
        # An earlier worker may also have saved the wrong revision on the album.
        publication.revision = "00"
        db.commit()
    assert api.get("/api/work-places/albums/1/rd-import").json()["publication"]["revision"] == "02"
    assert api.get(route(base_id, "work-options")).status_code == 409
    with staging.connection() as store:
        assert store.execute("SELECT revision FROM rd_revision WHERE id=?", (amended_id,)).fetchone()[0] == "00"


def test_kzh06_accept_creates_materials_then_assigns_existing_work(env, monkeypatch):
    api, engine, _ = env
    path = RD_SAMPLE_ROOT / "2026.12.16 АГА02-03226-001-КЖ-06-РД-ИЗМ1.pdf"
    doc = parse_document(path)
    doc.sheets = [s for s in doc.sheets if s.sheet_no == 13]
    sheet, = doc.sheets
    table, = sheet.tables
    preparation = table.rows[0]
    assert (preparation.concrete_class, preparation.qty, preparation.unit) == ("В10", Decimal("221.8"), "м3")
    profile = next(r for r in table.rows if r.pos == "10")
    assert (profile.qty, profile.unit) == (80, "шт.")
    no_quantity = preparation.model_copy(deep=True, update={
        "pos": "99", "name": "Материал без количества", "qty": None, "concrete_class": None,
    })
    table.rows.append(no_quantity)
    revision = save_revision(doc, "review")
    with Session(engine) as db:
        db.get(DrawingAlbum, 1).code = "КЖ-06"
        db.add(WorkType(id=2, name="Устройство бетонной подготовки", unit_id=1, is_concrete=True, is_hidden=True))
        db.add(WorkType(id=3, name="Монтаж подготовки по массе", unit_id=2))
        db.add(WorkType(id=4, name="Цеховая операция", unit_id=2, is_shop=True))
        db.add(Material(name=profile.name, unit_id=2))
        db.commit()
        assert not db.scalar(select(Material).where(Material.name == preparation.name))

    sid = api.get(f"/api/rd/revisions/{revision}/sheets").raise_for_status().json()[0]["id"]
    accept = f"/api/rd/sheets/{sid}/accept"
    def fail_catalog_commit(_session):
        raise RuntimeError("catalog unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(Session, "commit", fail_catalog_commit)
        with pytest.raises(RuntimeError, match="catalog unavailable"):
            api.post(accept)
    assert not api.get(f"/api/rd/revisions/{revision}/sheets").json()[0]["accepted"]
    with Session(engine) as db:
        assert not db.scalar(select(Material).where(Material.name == preparation.name))
    assert api.post(accept).raise_for_status().json()["materials_added"] == 12
    assert api.post(accept).raise_for_status().json()["materials_added"] == 0
    with Session(engine) as db:
        assert db.scalar(select(Material).where(Material.name == preparation.name)).unit.name == "м3"
        assert db.scalar(select(Material).where(Material.name == no_quantity.name)).unit.name == "м3"
        assert db.scalar(select(Material).where(Material.name == profile.name)).unit.name == "кг"
        logs = list(db.scalars(select(AuditLog).where(AuditLog.action == "rd_sheet_materials_create")))
        assert len(logs) == 1 and logs[0].detail["revision_id"] == revision
        assert len(logs[0].detail["material_ids"]) == 12
        assert not db.scalar(select(AlbumMaterialItem.id))
        assert not db.scalar(select(AlbumWorkItem.id))

    api.post(f"/api/rd/revisions/{revision}/commit").raise_for_status()
    conflict = api.post(route(revision, "preview"), json={}).raise_for_status().json()
    assert not conflict["can_apply"]
    assert any(profile.name in issue and "«кг»" in issue and "«шт»" in issue for issue in conflict["issues"])
    with Session(engine) as db:
        db.scalar(select(Material).where(Material.name == profile.name)).unit_id = 3
        db.commit()
    options = api.get(route(revision, "work-options")).raise_for_status().json()
    source = next(r for r in options["auxiliary_sources"] if r["pos"] == "1")
    assert 2 in source["work_ids"] and 3 not in source["work_ids"]
    units = {w["id"]: w["auxiliary_unit"] for w in options["works"] if w["auxiliary_available"]}
    assert (units[2], units[3], units[4]) == ("м3", "кг", "кг")
    assert next(w for w in options["works"] if w["id"] == 4)["is_shop"]
    work = api.post(route(revision, "work-types"), json={
        "table_id": source["table_id"], "auxiliary_source_id": source["id"], "name": "Устройство бетонной подготовки",
    }).raise_for_status().json()
    assert work["id"] == 2 and not work["created"] and work["is_concrete"]

    rule = {"source_id": source["id"], "factor": "1"}
    incompatible = api.post(route(revision, "preview"), json={"auxiliary_work_rules": {3: rule}}).raise_for_status().json()
    assert not incompatible["can_apply"] and any("укажите объём вручную" in item for item in incompatible["issues"])
    payload = {"auxiliary_work_rules": {2: rule, 3: {"source_id": source["id"],
               "manual": {"quantity": "530", "reason": "Объём по ведомости работ"}}, 4: {
               "source_id": source["id"], "manual": {"quantity": "20", "reason": "Ведомость цеха"}}}}
    preview = api.post(route(revision, "preview"), json=payload).raise_for_status().json()
    assert preview["can_apply"], preview["issues"]
    work_rows = {r["ref_id"]: r for r in preview["rows"] if r["kind"] == "works"}
    assert Decimal(work_rows[2]["quantity"]) == Decimal("221.8")
    assert Decimal(work_rows[3]["quantity"]) == Decimal(530)
    assert Decimal(work_rows[4]["quantity"]) == Decimal(20)
    assert "лист 13, поз. 1" in work_rows[2]["note"]
    assert "Объём по ведомости работ" in work_rows[3]["note"]
    api.post(route(revision, "apply"), json={**payload, "token": preview["token"]}).raise_for_status()
    with Session(engine) as db:
        assert db.get(WorkType, 2).is_concrete
        assert db.scalar(select(AlbumWorkItem).where(AlbumWorkItem.work_type_id == 2)).planned_volume == 221.8
        assert db.scalar(select(AlbumWorkItem).where(AlbumWorkItem.work_type_id == 3)).planned_volume == 530
        assert db.get(WorkType, 4).is_shop
        assert db.scalar(select(AlbumWorkItem).where(AlbumWorkItem.work_type_id == 4)).planned_volume == 20
