from collections import Counter
from decimal import Decimal as D
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import load_workbook

from app.rd import repository
from app.rd.export import workbook
from app.rd.pipeline import parse_document
from app.rd.schemas import Source, TableKind
from app.rd.stamp_ocr import tesseract_command
from app.services.rd_album_import import eligible_rows, shop_positions, source_rows

ROOT = Path(__file__).resolve().parents[4]
STAIRS = ROOT / "2026.12.21 АГА02-03226-001-КЖ-11-РД-РЕВ02.pdf"
PREPARATION = ROOT / "АГА02-03226-034-КЖ-02-РД.pdf"
NETWORK = ROOT / "АГА02-03226-000-НВК-04-РД.pdf"


@pytest.fixture(scope="module")
def stairs():
    return parse_document(STAIRS, ocr_stamps=True, ocr_tables=True)


def test_stair_masses_use_printed_repetition_and_mesh_is_not_counted_twice(stairs):
    assert sum(t.kind == TableKind.spec_rebar and bool(t.rows) for s in stairs.sheets for t in s.tables) == 26
    sheet = next(sheet for sheet in stairs.sheets if sheet.stamp.sheet_label == "3.2")
    rebar = next(t for t in sheet.tables if t.kind == TableKind.spec_rebar)
    row = next(r for r in rebar.rows if r.pos == "1*")
    assert (row.element_mark, row.qty, row.mass_total_kg, row.assembly_count) == ("ЛМ1.2", 9, D("54.99"), 4)
    mesh = next(t for t in sheet.tables if t.kind == TableKind.spec_assembly)
    assert [(r.parent_pos, r.qty) for r in mesh.rows] == [("С1*", 4), ("С1*", 9)]
    assert not any(i.code == "E104" and i.sheet_no == sheet.sheet_no for i in stairs.issues)

    result = []
    for idx, r in enumerate(rebar.rows):
        if r.pos in ("1*", "С1*"):
            result.append((sheet.sheet_no, rebar.kind, dict(r.model_dump(), id=idx + 1, table_id=1, verified=True)))
    for idx, r in enumerate(mesh.rows):
        result.append((sheet.sheet_no, mesh.kind, dict(r.model_dump(), id=idx + 20, table_id=2, verified=True)))
    _, plan, _ = source_rows(result)
    assert {p["steel"][1]: p["amount"] for p in plan} == {16: D("219.96"), 8: D("196.00")}
    counts = {r["position_no"]: r["total_count"] for r in shop_positions(result)}
    assert counts["1*"] == 36 and counts["С1*/1"] == 160
    assert any("ЛП6.6" in finding.message and "ЛП4.6" in finding.message for finding in stairs.issues)


@pytest.mark.skipif(tesseract_command() is None, reason="Tesseract rus+eng is unavailable")
def test_outline_stamp_coupler_and_reference_concrete(stairs):
    sheet = next(s for s in stairs.sheets if s.sheet_no == 1)
    assert (sheet.page_index, sheet.stamp.sheets_total, sheet.stamp.prov.source) == (3, 30, Source.ocr)
    steel, coupler = sheet.tables
    assert len(steel.vrs) == 16
    assert [row.volume_m3 for row in steel.rows] == [D("39.47"), D("39.47")]
    assert [(row.diameter_mm, row.qty) for row in coupler.rows] == [(20, 48)]
    assert not any(i.code == "E110" and i.payload.get("target_sheet") == 1 for i in stairs.issues)


def test_concrete_preparation_retains_volume_and_requires_class_confirmation():
    doc = parse_document(PREPARATION)
    row, = next(s for s in doc.sheets if s.sheet_no == 2).tables[0].rows
    assert doc.cipher_norm == "АГА02-03226-034-КЖ-02-РД"
    assert (row.name, row.plate_thickness_mm, row.volume_m3) == ("Бетонная подготовка t=100", 100, D("132.24"))
    assert row.qty is None and row.concrete_class is None and row.uncertain
    assert row.prov.page == 4 and row.prov.bbox


def test_network_appendices_preserve_quantity_units_and_ignore_contractor_stamp(tmp_path):
    doc = parse_document(NETWORK, ocr_tables=True)
    assert doc.cipher_norm == "АГА02-03226-000-НВК-04-РД"
    assert next(s.stamp.title for s in doc.sheets if s.sheet_no == 1) == "Общие данные"
    tables = {s.stamp.sheet_label: s.tables[0] for s in doc.sheets if s.tables}
    assert {label: len(table.rows) for label, table in tables.items()} == {
        "СО · 1": 23, "СО · 2": 17, "ВОР · 1": 13, "ВОР · 2": 16, "ВОР · 3": 18,
    }
    spec = tables["СО · 1"].rows
    assert [(r.qty, r.unit) for r in spec if r.pos == "1"] == [(D("6.6"), "м"), (D("13.3"), "м")]
    pipe, valve = [r for r in spec if r.pos == "8"]
    assert (pipe.qty, pipe.unit, pipe.uncertain) == (D("0.64"), "шт", True)
    source = [(13, TableKind.spec_network, dict(r.model_dump(), verified=True)) for r in (pipe, valve)]
    assert [r["name"] for _, _, r in eligible_rows(source)] == [valve.name]
    assert tables["СО · 2"].rows[0].element_mark == "Хозяйственно-питьевой водопровод, В1"
    work = [row for label, t in tables.items() if label.startswith("ВОР") for row in t.rows]
    assert [row.pos for row in work] == [str(i) for i in range(1, 48)]
    assert (work[9].qty, work[9].unit) == (D("79"), "шт")
    assert (work[-1].name, work[-1].qty, work[-1].unit) == ("Вывоз лишнего грунта", D("35.02"), "м3")
    assert all("Велесстрой" not in row.name and row.prov.bbox for row in work)
    assert Counter(i.code for i in doc.issues)["E114"] == 0

    spec[0].verified = work[-1].verified = True
    path = tmp_path / "rd"
    repository.initialize(path)
    with repository.connection(path, write=True) as db:
        revision_id = db.execute("INSERT INTO rd_revision(filename,file_sha256) VALUES (?,?)",
                                 (doc.filename, doc.file_sha256)).lastrowid
        repository.persist(db, revision_id, doc)
        revision = repository.revision(db, revision_id)
        book = load_workbook(BytesIO(workbook(db, revision, order_only=False)))
        order = load_workbook(BytesIO(workbook(db, revision, order_only=True)))
    assert book["Материалы НВК"].max_row == 41
    assert book["Ведомость работ"].max_row == 48
    assert order["Материалы НВК"].max_row == 2
    assert "Ведомость работ" not in order.sheetnames


def test_foundation_change_recovers_tables_even_with_mixed_vrs_classes():
    path = ROOT / "2026.12.16 АГА02-03226-001-КЖ-06-РД-ИЗМ1.pdf"
    doc = parse_document(path)
    sheets = {s.stamp.sheet_label or str(s.sheet_no): s for s in doc.sheets}
    overview = sheets["1"]
    steel, = [t for t in overview.tables if t.kind == TableKind.vrs]
    assert len(steel.vrs) == 36
    assert next(r for r in steel.vrs if r.element_mark == "ФПм1" and r.diameter_mm == 16).mass_kg == D("10866.69")
    assert {r.steel_class for r in steel.vrs if r.diameter_mm} == {"А240С", "А500СЕ"}
    assert any(r.steel_class_raw == "A500СЕ" and r.steel_class == "А500СЕ" for r in steel.vrs)
    assert not any(i.code == "W112" for i in doc.issues)
    materials, = [t for t in overview.tables if t.kind == TableKind.spec_aux]
    assert len(materials.rows) == 15
    assert [r.qty for r in materials.rows[:4]] == [418, 584, 522, D("221.8")]
    assert not list(eligible_rows([(1, materials.kind, dict(r.model_dump(), verified=True)) for r in materials.rows]))
    concrete, = [t for t in sheets["2"].tables if t.kind == TableKind.spec_concrete]
    assert next(r for r in concrete.rows if r.pos == "ФПм1").volume_m3 == D("1263.98")
    expected = {"3": 1, "4": 19, "8": 1, "9": 1, "10": 22}
    for label, count in expected.items():
        rebar, = [t for t in sheets[label].tables if t.kind == TableKind.spec_rebar]
        assert len(rebar.rows) == count
    upper, = [t for t in sheets["10"].tables if t.kind == TableKind.spec_rebar]
    last = upper.rows[-1]
    assert (last.pos, last.length_mm, last.qty, last.mass_total_kg) == ("22", 2460, 76, D("295.64"))
    assert not any(i.sheet_no == 10 and i.code == "E104" for i in doc.issues)
    assert any(i.sheet_no == 14 and i.code == "E102" for i in doc.issues)
    banks, = [t for t in sheets["11"].tables if t.kind == TableKind.spec_rebar]
    assert {r.element_mark for r in banks.rows} == {"Бм1.1", "Бм1.2"}
    assert {i.sheet_no for i in doc.issues if i.code == "E114"} == {2}


def test_column_amendment_keeps_valid_rows_around_ambiguous_cells_and_sections():
    path = ROOT / "2026.12.17 АГА02-03226-001-КЖ-30-РД ИЗМ1.pdf"
    doc = parse_document(path)
    sheets = {s.sheet_no: s for s in doc.sheets}
    assert len(sheets) == 18
    overview, = [t for t in sheets[1].tables if t.kind == TableKind.vrs]
    assert [r.volume_m3 for r in overview.rows] == [D("103.15"), D("214.67")]
    assert {r.element_mark: r.mass_kg for r in overview.vrs if r.subtotal_label == "Всего"} == {
        "Колонны<варианты>": D("26147.08"), "Стены<варианты>": D("70588.61"),
    }
    assert len([r for r in overview.vrs if not r.is_subtotal]) == 16
    assert any(i.sheet_no == 1 and "закладных и проката" in i.message for i in doc.issues)

    concrete, = [t for t in sheets[2].tables if t.kind == TableKind.spec_concrete]
    rows = {r.pos: r for r in concrete.rows}
    assert len(rows) == 13
    assert (rows["Км3.3"].volume_m3, rows["Км3.3"].uncertain) == (None, True)
    assert {"5,75", "29.03"} <= set(rows["Км3.3"].prov.raw.split())
    assert (rows["Ст1"].qty, rows["Ст1"].volume_m3, rows["Ст1"].uncertain) == (None, D("110.68"), True)
    assert (rows["Ст4"].volume_m3, rows["Ст4"].uncertain) == (D("18.36"), False)
    verified = [(2, concrete.kind, dict(row.model_dump(), verified=True)) for row in rows.values()]
    assert {row["pos"] for _, _, row in eligible_rows(verified)} == set(rows) - {"Км3.3", "Ст1"}

    starters, = [t for t in sheets[16].tables if t.kind == TableKind.spec_rebar]
    assert [r.pos for r in starters.rows] == [f"Гс{i}" for i in range(1, 9)]
    assert [(r.qty, r.unit, r.length_is_total) for r in starters.rows[:3]] == [
        (D("70.2"), "м", True), (D("77.4"), "м", True), (8, "шт", False),
    ]
    assert {i.sheet_no for i in doc.issues if i.code == "E114"} == {1, 2}


def test_slab_revision_recovers_rebar_panels_and_frame_without_guessing_marks():
    path = ROOT / "2026.12.21 АГА02-03226-001-КЖ-34-РД-ИЗМ1.pdf"
    doc = parse_document(path)
    sheets = {sheet.sheet_no: sheet for sheet in doc.sheets}
    assert len(doc.sheets) == 17

    def rebar(sheet):
        return [table for table in sheets[sheet].tables if table.kind == TableKind.spec_rebar]

    base, = rebar(3)
    stock, _ = base.rows
    assert (stock.pos, stock.qty, stock.unit, stock.mass_total_kg) == ("П", D("16616.36"), "м", D("26220.62"))
    extra, = rebar(4)
    assert (len(extra.rows), extra.title_elevation) == (11, D("4.800"))
    beams, = rebar(5)
    assert len(beams.rows) == 22
    assert beams.rows[0].element_mark == "Бм1.1"
    assert sum(t.kind == TableKind.vrs for t in sheets[5].tables) == 1

    slab, = rebar(9)
    assert len(slab.rows) == 46
    assert any(r.pos == "Д1.3в" and r.qty == 20 for r in slab.rows)
    assert any(r.pos == "Кр1" and r.qty == 97 for r in slab.rows)
    frame, = [t for t in sheets[9].tables if t.kind == TableKind.spec_assembly]
    assert [(r.pos, r.parent_pos, r.qty) for r in frame.rows] == [("а", "Кр1", 3), ("б", "Кр1", 6), ("в", "Кр1", 3)]

    first, continuation = rebar(13)
    assert (len(first.rows), len(continuation.rows)) == (72, 24)
    assert continuation.rows[0].element_mark == "Бм2.11"
    assert (continuation.rows[0].pos, continuation.rows[0].qty) == ("11.1", D("1507.8"))
    assert first.prov.bbox[2] < continuation.prov.bbox[0]
    assert sum(t.kind == TableKind.vrs for t in sheets[13].tables) == 1
    uncertain = {"Строка14", "Гс2.12,Гс2.13", "Гс4.10,Гс4.11", "П6.2"}
    assert {r.pos for r in first.rows if r.uncertain} == uncertain
    accepted = [(13, first.kind, dict(r.model_dump(), verified=True)) for r in first.rows]
    assert not uncertain.intersection(row["pos"] for _, _, row in eligible_rows(accepted))

    overview, = [t for t in sheets[1].tables if t.kind == TableKind.vrs]
    assert [row.volume_m3 for row in overview.rows] == [D("522.14"), D("681.14")]
    assert [r.mass_kg for r in overview.vrs if r.subtotal_label == "Всего"] == [D("180364.12"), D("168061.5")]
    assert any(i.sheet_no == 1 and "закладных и проката" in i.message for i in doc.issues)


def test_column_revision_links_generic_specs_only_when_caption_matches_schedule():
    path = ROOT / "2026.11.03 АГА02-03226-001-КЖ-38-РД-РЕВ01.pdf"
    doc = parse_document(path)
    sheets = {s.sheet_no: s for s in doc.sheets}
    assert len(doc.sheets) == 15
    for sheet_no, mark, count in ((10, "Км2.7", 6), (11, "Км2.8", 7), (12, "Км2.9", 4)):
        spec, = [t for t in sheets[sheet_no].tables if t.kind == TableKind.spec_rebar]
        assert len(spec.rows) == count
        assert {r.element_mark for r in spec.rows} == {mark}
    wall, = [t for t in sheets[13].tables if t.kind == TableKind.spec_rebar]
    assert len(wall.rows) == 21 and all(r.element_mark is None for r in wall.rows)
    spec, = [t for t in sheets[3].tables if t.kind == TableKind.spec_rebar]
    assert spec.rows[0].mass_total_kg == D("35.13")
    assert any(i.sheet_no == 3 and i.code == "E104" for i in doc.issues)


def test_outlined_general_sheet_with_no_printed_total():
    if not tesseract_command():
        pytest.skip("Tesseract with rus and eng is required for real stamp OCR")
    path = ROOT / "2026.11.03 АГА02-03226-001-КЖ-38-РД-РЕВ01.pdf"
    doc = parse_document(path, ocr_stamps=True)
    first, = [s for s in doc.sheets if s.sheet_no == 1]
    assert (first.page_index, first.stamp.title, first.stamp.prov.source) == (1, "Общие данные", Source.ocr)
    assert first.stamp.sheets_total is None
    assert not any(i.code == "E110" and "Лист 1 " in i.message for i in doc.issues)



def test_rebar_spec_reads_final_marked_row_closed_by_the_sheet_frame():
    path = ROOT / "2026.11.03 АГА02-03226-001-КЖ-38-РД-РЕВ01.pdf"
    doc = parse_document(path)
    expected = {
        6: ("Ш3", 94, "14.1"),
        8: ("Ш4", 90, "67.5"),
        9: ("Х2", 45, "117.9"),
        10: ("Ш3", 180, "145.8"),
        11: ("Ш4", 92, "84.64"),
    }
    for sheet in doc.sheets:
        if sheet.sheet_no not in expected:
            continue
        spec, = [t for t in sheet.tables if t.kind == TableKind.spec_rebar]
        row = spec.rows[-1]
        mark, qty, mass = expected.pop(sheet.sheet_no)
        assert (row.pos, row.qty, row.mass_total_kg) == (mark, qty, D(mass))
    assert not expected
    assert sum(len(t.rows) for sheet in doc.sheets for t in sheet.tables) == 94
