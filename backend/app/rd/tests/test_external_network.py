"""Наружные сети: парсер-утилиты, импорт плана в альбом и учёт прогресса в рапорте прораба."""
from datetime import date
from types import SimpleNamespace

import pymupdf
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import (
    AlbumConstruction, AlbumMaterialItem, AlbumWorkItem, DrawingAlbum, Material, ShiftReport,
    Site, Unit, User, WorkFact, WorkLocation, WorkType,
)
from app.rd.network import (
    EXTERNAL_WORK_SPECS, build_network_plan, select_so_materials, strip_watermark,
)
from app.routers import reports as reports_router
from app.security import current_user
from app.services import rd_album_import as imp
from app.services.network_catalog import ensure_network_catalog
from app.services.network_progress import catalog_for_site


def test_external_work_specs_cover_requested_catalog():
    assert len(EXTERNAL_WORK_SPECS) == 10
    names = [n for _, n, _ in EXTERNAL_WORK_SPECS]
    assert len(set(names)) == 10
    by_code = {c: (n, u) for c, n, u in EXTERNAL_WORK_SPECS}
    assert by_code["pipe_gravity"][1] == "м"
    assert by_code["pipe_pressure"][1] == "м"
    assert by_code["wells"][1] == "шт"
    assert by_code["sand_bedding"][0] != by_code["sand_backfill"][0]
    assert by_code["backfill"] == ("Обратная засыпка с уплотнением", "м3")


def test_strip_watermark_preserves_substring_dash():
    raw = 'Генеральный подрядчик ООО "Велесстрой" Входной контроль пройден для -для труб'
    assert strip_watermark(raw) == "-для труб"
    assert strip_watermark('ООО "Велесстрой" Устройство песчаного основания') == "Устройство песчаного основания"


def test_non_network_pdf_returns_none(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 50), "Общие данные. Конструкции железобетонные. КЖ-01.")
    path = tmp_path / "kj.pdf"
    doc.save(str(path))
    doc.close()
    assert build_network_plan(str(path)) is None


class _FakeProfPage:
    """Минимальная страница pdfplumber с линейной цепочкой точек профиля (N точек, N-1 длина)."""
    width = 1200

    def __init__(self):
        self.horizontal_edges = [{"top": y, "x0": 0, "x1": 1150} for y in (745, 765, 785, 805)]
        self.lines = []
        self.chars = []
        # Пары (подпись, центр по X)
        self._points = [("КНС-1", 220), ("УП1.1", 300), ("УП1.2", 400), ("УП1.3", 470), ("УП1.4", 560), ("К1.27", 600)]
        for label, cx in self._points:
            for i, ch in enumerate(label):
                x0 = cx - len(label) * 2 + i * 4
                self.chars.append({"text": ch, "top": 788, "bottom": 796, "x0": x0, "x1": x0 + 4})

    def extract_words(self, x_tolerance=1.5):
        xs = [p[1] for p in self._points]
        out = []
        for a, b in zip(xs, xs[1:]):
            cx = (a + b) / 2
            out.append({"text": f"{(b - a) * 0.1:.2f}".replace(".", ","), "x0": cx - 8, "x1": cx + 8, "top": 770, "bottom": 780})
        return out


def test_profile_chain_linear_between_points():
    from app.rd.network import extract_profile_segments
    segs = extract_profile_segments(_FakeProfPage())
    assert [(s["point_from"], s["point_to"]) for s in segs] == [
        ("КНС-1", "УП1.1"), ("УП1.1", "УП1.2"), ("УП1.2", "УП1.3"), ("УП1.3", "УП1.4"), ("УП1.4", "К1.27"),
    ]
    assert [float(s["length"].replace(",", ".")) for s in segs] == [8.0, 10.0, 7.0, 9.0, 4.0]
    assert all(not s["needs_review"] for s in segs)


def _fixture_plan():
    return {
        "kind": "external_network", "version": 1,
        "systems": [
            {"code": "К1", "title": "Канализация бытовая (К1)", "kind": "gravity"},
            {"code": "К1н", "title": "Канализация напорная (К1н)", "kind": "pressure"},
        ],
        "wells": [],
        "segments": [
            {"id": "seg-1", "system": "К1", "point_from": "К1.1", "point_to": "К1.2", "length_m": 10.0,
             "needs_review": False, "source_page": 10, "work_code": "pipe_gravity"},
            {"id": "seg-2", "system": "К1", "point_from": "К1.2", "point_to": "К1.3", "length_m": 12.0,
             "needs_review": False, "source_page": 10, "work_code": "pipe_gravity"},
            {"id": "seg-3", "system": "К1н", "point_from": "КНС-1", "point_to": "УП1.1", "length_m": 9.95,
             "needs_review": False, "source_page": 12, "work_code": "pipe_pressure"},
        ],
        "work_items": [
            {"key": "sys:К1:wells", "scope": "system", "system": "К1", "segment_id": None,
             "work_code": "wells", "name": "Монтаж колодцев", "unit": "шт", "quantity": 29.0,
             "note": "по .СО", "needs_confirmation": False},
            {"key": "sys:К1:sand_bedding", "scope": "system", "system": "К1", "segment_id": None,
             "work_code": "sand_bedding", "name": "Устройство песчаного основания", "unit": "м3",
             "quantity": 522.44, "note": "песок основание", "needs_confirmation": False},
            {"key": "sys:К1:sand_backfill", "scope": "system", "system": "К1", "segment_id": None,
             "work_code": "sand_backfill", "name": "Песчаная засыпка труб", "unit": "м3",
             "quantity": 3489.93, "note": "песок засыпка", "needs_confirmation": False},
        ],
        "warnings": ["Песок суммарно на систему"],
        "so_rows_count": 12,
    }


def _spec_network_source_row():
    return (16, "spec_network", {
        "id": 9001, "table_id": 501, "verified": True, "group": "Материалы", "uncertain": False,
        "length_variable": False, "pos": "1.", "parent_pos": None, "name": "Труба ПП DN/OD 160",
        "unit": "м", "qty": 60.0, "note": "К1", "element_mark": None,
    })


@pytest.fixture
def net_env(tmp_path, monkeypatch):
    monkeypatch.setenv("RD_DATA_DIR", str(tmp_path / "rd"))
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Site(id=1, name="Объект сетей"))
        for u in ("м", "м2", "м3", "шт", "кг"):
            db.add(Unit(name=u))
        db.add(User(id=1, username="foreman1", password_hash="x", full_name="Прораб", role="foreman"))
        db.add(DrawingAlbum(id=1, site_id=1, code="АГА02-03226-000-НК-02-РД", kind="НК", is_active=True))
        db.commit()
        album = db.get(DrawingAlbum, 1)
        record = {"id": 77, "cipher_norm": album.code, "file_sha256": "b" * 64, "revision": "1",
                  "stamp_section": "", "tables": [], "network_plan": _fixture_plan()}
        options = imp.ImportOptions()
        preview = imp.prepare(db, album, record, [_spec_network_source_row()], options)
        assert preview["can_apply"] and not preview["issues"]
        imp.apply(db, album, record, options, preview)
        db.commit()
        # Два отчёта одного прораба: вчерашний (накопленный) и сегодняшний (текущий).
        db.add(ShiftReport(id=10, site_id=1, foreman_id=1, report_date=date(2026, 12, 29), shift="day",
                           album_id=1, status="submitted"))
        db.add(ShiftReport(id=11, site_id=1, foreman_id=1, report_date=date(2026, 12, 30), shift="day",
                           album_id=1, status="draft"))
        db.commit()

    user = SimpleNamespace(id=1, username="foreman1", effective_role="foreman")

    def local_db():
        with Session(engine, autoflush=False) as db:
            yield db

    app = FastAPI()
    app.include_router(reports_router.router, prefix="/api")
    app.dependency_overrides[get_db] = local_db
    app.dependency_overrides[current_user] = lambda: user
    with TestClient(app) as client:
        yield client, engine, record, album_code("АГА02-03226-000-НК-02-РД")
    engine.dispose()


def album_code(code):
    return code


def test_import_creates_catalog_locations_and_is_idempotent(net_env):
    api, engine, record, _ = net_env
    with Session(engine) as db:
        # Сырые строки .СО (без явного списка materials в плане сетей) не попадают в материалы альбома.
        assert db.scalar(select(func.count(AlbumMaterialItem.id))) == 0
        cat, works = ensure_network_catalog(db)
        assert cat.name == "Наружные сети" and cat.code == "ext_network"
        assert len(works) == 10

        album = db.get(DrawingAlbum, 1)
        prev = imp.prepare(db, album, record, [_spec_network_source_row()], imp.ImportOptions())
        imp.apply(db, album, record, imp.ImportOptions(), prev)
        db.commit()

        locs_before = db.scalar(select(func.count(WorkLocation.id)))
        constr_before = db.scalar(select(func.count(AlbumConstruction.id)))
        items_before = db.scalar(select(func.count(AlbumWorkItem.id)))
        assert locs_before == 1 + 2 + 3  # корень + 2 системы + 3 участка
        # 5 конструкций (2 системы + 3 участка); плановые работы: 3 трубы + 3 системные.
        assert items_before == 6
        # Повторный prepare с пустым списком или с теми же правками не плодит дубли.
        assert db.scalar(select(func.count(AlbumWorkItem.id))) == 6

        kinds = dict((l.name, l.kind) for l in db.scalars(select(WorkLocation)))
        assert kinds.get("К1.1 → К1.2") == "network_segment"
        segs = list(db.scalars(select(WorkLocation).where(WorkLocation.kind == "network_segment")))
        assert all(s.point_from and s.point_to and s.system_label for s in segs)

    r = api.get("/api/reports/11/catalog")
    assert r.status_code == 200
    body = r.json()
    assert len(body["network_plan_items"]) == 6
    assert len(body["network_locations"]) == locs_before
    # Все 10 видов работ в категории «Наружные сети» доступны в общем каталоге работ альбома.
    net_works = [w for w in body["works"] if w["category"] == "Наружные сети"]
    assert len(net_works) == 10
    pipe_work = next(w for w in body["works"] if w["name"] == "Монтаж трубопровода самотечного")
    assert pipe_work["album_ids"] == [1]
    assert {s["construction_id"] for s in pipe_work["scopes"]}  # scopes заполнены для выбора конструкции


def test_network_overrides_and_progress_with_soft_overplan(net_env):
    api, engine, record, _ = net_env
    r = api.get("/api/reports/11/catalog")
    plans = r.json()["network_plan_items"]
    seg1 = next(p for p in plans if p["scope"] == "segment" and p["label"].endswith("К1.1 → К1.2"))
    wells = next(p for p in plans if p["work_name"] == "Монтаж колодцев")
    assert seg1["planned_volume"] == 10.0 and seg1["done_before"] == 0.0

    # 1) Прораб выбирает место участка в шапке смены (inherits_place для новых строк).
    resp = api.patch("/api/reports/11", json={"location_id": seg1["location_id"], "album_id": 1})
    assert resp.status_code == 200, resp.text

    # 2) Добавляет первую работу за смену: 7 м трубы. inherits_place=True берёт место из шапки.
    body = {
        "work_type_id": seg1["work_type_id"], "volume": 7.0, "planned_volume": seg1["planned_volume"],
        "inherits_place": True, "construction_id": seg1["construction_id"],
    }
    r1 = api.post("/api/reports/11/work-items", json=body)
    assert r1.status_code == 201, r1.text

    # 3) Превышение плана с причиной — сервер НЕ блокирует (201).
    over = {
        "work_type_id": seg1["work_type_id"], "volume": 6.0, "planned_volume": seg1["planned_volume"],
        "inherits_place": True, "construction_id": seg1["construction_id"],
        "deviation_reason": "Допобъём по РГИ №14", "location_id": seg1["location_id"],
    }
    r2 = api.post("/api/reports/11/work-items", json=over)
    assert r2.status_code == 201, r2.text
    # И даже БЕЗ указания причины сервер не отдаёт жёсткий 4xx по объёму.
    r3 = api.post("/api/reports/11/work-items", json={**over, "volume": 20.0, "deviation_reason": None})
    assert r3.status_code == 201, r3.text

    # В каталоге текущего отчёта его собственные факты НЕ попадают в done_before.
    cat_now = api.get("/api/reports/11/catalog").json()
    seg1_now = next(p for p in cat_now["network_plan_items"] if p["id"] == seg1["id"])
    assert seg1_now["done_before"] == 0.0 and seg1_now["remaining"] == 10.0

    # В другом (следующем) отчёте вчерашние/сегодняшние чужие факты накапливаются.
    with Session(engine) as db:
        db.add(ShiftReport(id=12, site_id=1, foreman_id=1, report_date=date(2026, 12, 31), shift="day",
                           album_id=1, status="draft"))
        db.commit()
    cat_next = api.get("/api/reports/12/catalog").json()
    seg1_next = next(p for p in cat_next["network_plan_items"] if p["id"] == seg1["id"])
    assert seg1_next["done_before"] == 33.0  # 7 + 6 + 20
    assert seg1_next["remaining"] == -23.0

    # Факт по колодцам, введённый на месте участка, суммируется в системную позицию колодцев.
    r_w = api.post("/api/reports/12/work-items", json={
        "work_type_id": wells["work_type_id"], "volume": 4.0, "location_id": seg1["location_id"],
        "inherits_place": False, "album_id": 1, "construction_id": seg1["construction_id"],
    })
    assert r_w.status_code == 201, r_w.text
    cat_after_wells = api.get("/api/reports/13/catalog")  # отчёта 13 нет — 404 ожидаемо
    assert cat_after_wells.status_code == 404
    with Session(engine) as db:
        cat_db = catalog_for_site(db, 1)
        w_row = next(p for p in cat_db["network_plan_items"] if p["work_name"] == "Монтаж колодцев")
        assert w_row["done_before"] == 4.0 and w_row["remaining"] == 25.0
        # Rejected и скрытые факты не учитываются.
        db.add(WorkFact(site_id=1, work_type_id=wells["work_type_id"], foreman_id=1,
                        fact_date=date(2026, 12, 25), volume=99, status="rejected", location_id=seg1["location_id"]))
        db.add(WorkFact(site_id=1, work_type_id=wells["work_type_id"], foreman_id=1,
                        fact_date=date(2026, 12, 25), volume=99, is_hidden=True, location_id=seg1["location_id"]))
        db.commit()
        w_row2 = next(p for p in catalog_for_site(db, 1)["network_plan_items"] if p["work_name"] == "Монтаж колодцев")
        assert w_row2["done_before"] == 4.0


def test_network_overrides_edit_and_exclude_segments(net_env):
    _, engine, record, _ = net_env
    with Session(engine) as db:
        album = db.get(DrawingAlbum, 1)
        opts = imp.ImportOptions(network_overrides={
            "segments": [
                {"id": "seg-1", "system": "К1", "point_from": "К1.1", "point_to": "К1.5", "length_m": 45.5},
            ],
            "quantities": {"sys:К1:wells": 31},
        })
        prev = imp.prepare(db, album, record, [], opts)
        assert prev["can_apply"]
        imp.apply(db, album, record, opts, prev)
        db.commit()

        pipe_rows = [p for p in catalog_for_site(db, 1)["network_plan_items"]
                     if p["work_name"] == "Монтаж трубопровода самотечного"]
        assert len(pipe_rows) == 1 and pipe_rows[0]["planned_volume"] == 45.5
        assert "К1.5" in pipe_rows[0]["label"]
        wells = [p for p in catalog_for_site(db, 1)["network_plan_items"] if p["work_name"] == "Монтаж колодцев"]
        assert wells[0]["planned_volume"] == 31.0


def _so_row(pos, name, unit, qty, system="К1", note="", page=18):
    return {"pos": pos, "name": name, "unit": unit, "qty": str(qty), "system": system,
            "note": note, "page": page}


def test_select_so_materials_leaf_only_no_double_count():
    so_rows = [
        _so_row("1.", "Колодец DN1000 (комплект) в том числе:", "шт", 20),
        _so_row("1.1.", "Колодец DN1000 h=2,5 в том числе:", "шт", 4),
        _so_row("-", "Колодец DN1000 h=2,5", "шт", 1, note="К1.1"),
        _so_row("-", "Колодец DN1000 h=2,5", "шт", 1, note="К1.2"),
        _so_row("2.", "Труба НПВХ DN/OD 110 SN8", "м", 60),
        _so_row("22.", "Песок карьерный (фр. 1,6-2,4) в том числе:", "м3", 7721.49),
        _so_row("-", "-для устройства основания под трубопровод", "м3", 522.44),
        _so_row("-", "-для песчаной засыпки труб", "м3", 3489.93),
        _so_row("30.", "Разработка грунта траншей", "м3", 5000),
        _so_row("-", "-вручную", "м3", 400),
        _so_row("31.", "Бетонные упоры", "шт/м3", "12/6"),
    ]
    mats = select_so_materials(so_rows)
    names = [m["name"] for m in mats]
    assert not any("в том числе:" in n.lower() for n in names)
    assert not any("разработка грунта" in n.lower() or n.endswith("вручную") for n in names)
    assert not any("упор" in n.lower() for n in names)
    assert "Труба НПВХ DN/OD 110 SN8" in names
    # Дефисные строки колодцев попадают отдельными позициями и суммируются импортом по имени
    well_leaves = [m for m in mats if m["name"] == "Колодец DN1000 h=2,5"]
    assert len(well_leaves) == 2 and sum(m["quantity"] for m in well_leaves) == 2
    sand = [m for m in mats if "Песок" in m["name"]]
    assert len(sand) == 2
    assert not any(abs(m["quantity"] - 7721.49) < 0.01 for m in sand)
    assert sorted(m["quantity"] for m in sand) == [522.44, 3489.93]


def test_network_materials_imported_to_album_and_idempotent(net_env):
    api, engine, record, _ = net_env
    plan = dict(record["network_plan"])
    plan["materials"] = [
        {"system": "К1", "pos": "1.", "name": "Труба НПВХ DN/OD 110 SN8", "unit": "м", "quantity": 60.0, "note": ""},
        {"system": "К3", "pos": "1.", "name": "Труба НПВХ DN/OD 110 SN8", "unit": "м", "quantity": 36.0, "note": ""},
        {"system": "К1", "pos": "-", "name": "Песок карьерный — для устройства основания", "unit": "м3", "quantity": 522.44, "note": ""},
    ]
    with Session(engine) as db:
        album = db.get(DrawingAlbum, 1)
        rec = {**record, "network_plan": plan,
               "tables": [{"id": "501", "sheet_no": 16, "kind": "spec_network", "title": "СО"}]}
        opts = imp.ImportOptions()
        # Передаём и сырую строку .СО — она НЕ должна дать дубль материала «Труба ПП DN/OD 160»
        prev = imp.prepare(db, album, rec, [_spec_network_source_row()], opts)
        assert prev["can_apply"], prev["issues"]
        mrows = [r for r in prev["rows"] if r["kind"] == "materials" and r["action"] == "create"]
        assert sorted(float(r["quantity"]) for r in mrows) == sorted([96.0, 522.44])
        assert all(r["name"] != "Труба ПП DN/OD 160" for r in mrows)
        imp.apply(db, album, rec, opts, prev)
        db.commit()

        mats = list(db.scalars(select(AlbumMaterialItem)))
        assert len(mats) == 2
        by_name = {it.material.name: it for it in mats}
        assert by_name["Труба НПВХ DN/OD 110 SN8"].planned_quantity == 96.0
        assert by_name["Песок карьерный — для устройства основания"].planned_quantity == 522.44
        assert db.scalar(select(func.count(Material.id)).where(Material.name == "Труба ПП DN/OD 160")) == 0

        # Повторный перенос не плодит дублей ни материалов справочника, ни позиций альбома
        prev2 = imp.prepare(db, album, rec, [_spec_network_source_row()], opts)
        imp.apply(db, album, rec, opts, prev2)
        db.commit()
        assert db.scalar(select(func.count(AlbumMaterialItem.id))) == 2
def test_network_plan_endpoint_async_cache_and_review_availability(tmp_path, monkeypatch):
    """Эндпоинт доступен до публикации ревизии и не ждёт первичный парсинг синхронно (лимит 15 с фронта)."""
    import json as _json
    from app.rd import repository as rd, router as rtr
    from app.services import rd_album_import as rai

    monkeypatch.setenv("RD_DATA_DIR", str(tmp_path))
    rd.initialize(tmp_path)
    sha = "d" * 64
    with rd.connection(tmp_path, write=True) as db:
        db.execute("INSERT INTO rd_document (id, cipher_norm, cipher_raw) VALUES (1, 'NK-EP', 'NK-EP')")
        db.execute("INSERT INTO rd_revision (id, document_id, revision, filename, file_sha256, status) "
                   "VALUES (3, 1, 1, 'nk.pdf', ?, 'review')", (sha,))

    fake_plan = {"kind": "external_network", "systems": [{"code": "К1", "wells_count_so": 29}],
                 "wells": [{"mark": "К1.1"}], "segments": [{"id": "s1", "point_from": "К1.1", "point_to": "К1.2"}]}

    def fake_build(record):
        assert record["file_sha256"] == sha
        cache_dir = tmp_path / "network_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / f"{sha}.json").write_text(
            _json.dumps({"version": rai._NETWORK_CACHE_VERSION, "sha256": sha, "plan": fake_plan}),
            encoding="utf-8")
        return fake_plan

    monkeypatch.setattr(rai, "network_plan_for_record", fake_build)
    rtr._NET_PLAN_JOBS.clear()

    r1 = rtr.revision_network_plan(3, tmp_path)
    assert r1["status"] in ("building", "ready")
    for _ in range(50):
        r = rtr.revision_network_plan(3, tmp_path)
        if r["status"] == "ready":
            break
        import time as _t
        _t.sleep(0.05)
    assert r["status"] == "ready" and r["plan"]["wells"][0]["mark"] == "К1.1"
    # Повторное чтение идёт из кэша мгновенно
    assert rtr.revision_network_plan(3, tmp_path)["status"] == "ready"
