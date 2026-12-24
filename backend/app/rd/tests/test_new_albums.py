from collections import Counter
from decimal import Decimal as D
from io import BytesIO
from pathlib import Path

import pytest
import pymupdf
from openpyxl import load_workbook

from app.rd import repository
from app.rd.export import workbook
from app.rd.extract import Grid, Text, extract_spec, mark_preceding_beam_panels
from app.rd.pipeline import parse_document
from app.rd.schemas import Group, Provenance, Source, Table, TableKind
from app.rd.stamp_ocr import tesseract_command
from app.services.rd_album_import import eligible_rows, shop_positions, source_rows

ROOT = Path(__file__).resolve().parents[4]
VERTICAL_AMENDMENT = ROOT / "2026.12.17 АГА02-03226-001-КЖ-31-РД ИЗМ1.pdf"
STAIRS = ROOT / "2026.12.21 АГА02-03226-001-КЖ-11-РД-РЕВ02.pdf"
PREPARATION = ROOT / "АГА02-03226-034-КЖ-02-РД.pdf"
NETWORK = ROOT / "АГА02-03226-000-НВК-04-РД.pdf"
FOUNDATION_CHANGE = ROOT / "2026.12.17 АГА02-03226-001-КЖ-07-РД-ИЗМ1.pdf"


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


def test_foundation_amendment_reads_new_layouts_and_flags_conflicting_values(tmp_path):
    doc = parse_document(FOUNDATION_CHANGE)
    assert (doc.cipher_norm, doc.revision, len(doc.sheets)) == ("АГА02-03226-001-КЖ-07-РД", "01", 17)
    sheets = {sheet.sheet_no: sheet for sheet in doc.sheets}
    steel, summary = sheets[1].tables
    assert len(steel.vrs) == 45
    assert [row.volume_m3 for row in steel.rows] == [D("1844.64"), D("304.56"), D("329")]
    assert all(row.group == Group.materials for row in steel.rows + summary.rows)
    assert [(r.pos, r.diameter_mm, r.qty) for r in summary.rows] == [
        ("Мф1", 20, 652), ("Мф2", 25, 998), ("Мф3", 28, 605),
    ]
    conflict, = [i for i in doc.issues if i.code == "E116"]
    assert conflict.payload["coupler_quantities"] == {
        "20": {"summary": "652", "details": "702"},
        "25": {"summary": "998", "details": "455"},
        "28": {"summary": "605", "details": "1098"},
    }

    concrete, = sheets[2].tables
    volumes = {r.pos: r.volume_m3 for r in concrete.rows if not r.uncertain}
    assert volumes == {"БНм1": D("70.53"), "Пб1": D("329"), "Пм1": D("234.03"), "ФПм1": D("1844.64")}
    assert all(r.qty is None and r.prov.page == 3 and r.prov.bbox for r in concrete.rows)
    walls = [r for r in concrete.rows if r.uncertain]
    assert [r.pos for r in walls] == ["Ст1", "Ст2", "Ст3", "Ст4", "Ст5"]
    assert all(r.volume_m3 is None for r in walls)
    assert "44.06" in walls[0].prov.raw and "-" in walls[0].prov.raw
    unread, = [i for i in doc.issues if i.code == "E114"]
    assert unread.sheet_no == 2 and all(r.pos in unread.message for r in walls)

    frames, = sheets[5].tables
    frame, = frames.rows
    assert frames.kind == TableKind.spec_rebar
    assert (frame.qty, frame.unit, frame.mass_total_kg) == (D("3444.24"), "м", D("17324.53"))
    assert frame.length_is_total
    bars, = [t for t in sheets[8].tables if t.kind == TableKind.spec_rebar]
    assert [(r.pos, r.length_mm, r.qty, r.mass_total_kg) for r in bars.rows] == [
        ("Ск2", 3670, 362, D("2099.6")), ("Ск1", 3080, 909, D("4426.83")),
    ]

    detail_couplers = [(s.sheet_no, t) for s in doc.sheets for t in s.tables
                       if t.kind == TableKind.spec_coupler and t is not summary]
    source = []
    for table_id, (sheet, table) in enumerate([(1, summary), (2, concrete), (5, frames), (8, bars), *detail_couplers], 1):
        for r in table.rows:
            r.verified = True
            source.append((sheet, table.kind, dict(r.model_dump(), id=len(source) + 1, table_id=table_id)))
    assert {r["pos"] for _, kind, r in eligible_rows(source) if kind == TableKind.spec_concrete} == volumes.keys()
    _, plan, _ = source_rows(source)
    assert sum(p["amount"] for p in plan if p["family"] == "rebar") == D("23850.96")
    assert sum(p["amount"] for p in plan if p["family"] == "count") == 2255

    repository.initialize(tmp_path)
    with repository.connection(tmp_path, write=True) as db:
        revision_id = db.execute("INSERT INTO rd_revision(filename,file_sha256) VALUES (?,?)",
                                 (doc.filename, doc.file_sha256)).lastrowid
        repository.persist(db, revision_id, doc)
        revision = repository.revision(db, revision_id)
        assert load_workbook(BytesIO(workbook(db, revision, order_only=False)))["Муфты"].max_row == 9
        assert load_workbook(BytesIO(workbook(db, revision, order_only=True)))["Муфты"].max_row == 6


def test_generic_monolith_spec_reads_beam_sections_and_underlined_numbers():
    # Reproduce the section headers and underlined source cells from the separately issued sheet 5.
    values = [
        ("Поз.", "Обозначение", "Наименование", "Кол.", "Масса ед., кг", "Примечание"),
        ("Бм1.1", "", "Д̲е̲т̲а̲л̲и̲", "", "", ""),
        ("1", "ГОСТ 34028-2016", "Ø 28 А500СЕ Lобщ(мп)", "206.46", "4.834", "998.03"),
        ("Д1", "ГОСТ 34028-2016", "Ø 12 А500СЕ L = 2355", "224", "2.1", "470.4̲"),
        ("Бм1.2̲", "", "Детали", "", "", ""),
        ("1", "ГОСТ 34028-2016", "Ø 28 А500СЕ Lобщ(мп)", "483", "4.834", "2334.82"),
        ("Ш6", "ГОСТ 34028-2016", "Ø 10 А240 L = 755", "234", "0.47", "109.98̲"),
    ]
    grid = Grid(list(range(0, 601, 100)), list(range(0, (len(values) + 1) * 10, 10)))
    words = [Text((x + 3, y + 2, x + 20, y + 6), raw)
             for y, row in zip(grid.ys, values) for x, raw in zip(grid.xs, row) if raw]
    table = Table(kind=TableKind.spec_rebar,
                  title_raw="Спецификация к схеме армирования монолитной жб конструкции",
                  prov=Provenance(page=0, bbox=grid.box))
    unread = []
    assert extract_spec(table, grid, words, [], unread)
    assert not unread
    assert [(r.element_mark, r.pos, r.qty, r.mass_total_kg) for r in table.rows] == [
        ("Бм1.1", "1", D("206.46"), D("998.03")), ("Бм1.1", "Д1", 224, D("470.4")),
        ("Бм1.2", "1", 483, D("2334.82")), ("Бм1.2", "Ш6", 234, D("109.98")),
    ]
    assert all(r.group == Group.details and r.prov.bbox and not r.uncertain for r in table.rows)
    assert "470.4̲" in table.rows[1].prov.raw

    # A nearby source note says the entire table is per one beam. Verification
    # alone must not turn those values into the quantities of all beams.
    note = Text((0, grid.ys[-1] + 3, 95, grid.ys[-1] + 10), "Спецификация элементов приведена на 1шт.")
    unread = []
    assert extract_spec(table, grid, words, [note], unread)
    assert any("одно изделие" in finding for finding in unread)
    assert all(r.assembly_count_required and r.uncertain for r in table.rows)
    first = dict(table.rows[0].model_dump(), verified=True, id=1, table_id=1)
    assert not list(eligible_rows([(5, table.kind, first)]))
    first["uncertain"] = False
    assert not list(eligible_rows([(5, table.kind, first)]))
    first["assembly_count"] = 5
    assert len(list(eligible_rows([(5, table.kind, first)]))) == 1
    other = dict(table.rows[2].model_dump(), verified=True, id=2, table_id=1)
    assert [r["element_mark"] for _, _, r in eligible_rows([(5, table.kind, first), (5, table.kind, other)])] == ["Бм1.1"]
    _, plan, _ = source_rows([(5, table.kind, first), (5, table.kind, other)])
    assert [p["amount"] for p in plan] == [D("4990.15")]


def test_beam_schedule_keeps_shared_marks_and_checks_wrapped_quantities():
    grid = Grid([0, 50, 150, 250, 300, 350, 400], [0, 30, 60, 90, 120, 150, 180])
    linear = "Ø 28 А500СЕ Lобщ(мп)"
    values = [
        ("Поз.", "Обозначение", "Наименование", "Кол.", "Масса ед., кг", "Примечание"),
        ("Бм2.6", "", "Детали", "", "", ""),
        ("Ск1,2,3,4 Ск", "ГОСТ 34028-2016", linear, ("152.63", "75"), "4.834", "737.85"),
        ("Г2", "ГОСТ 34028-2016", linear, ("561.44", "625"), "4.834", "2714.03"),
        ("Д64", "ГОСТ 34028-2016", "Ø 12 А500СЕ L = 1940", "5", "1.73", "7.79"),
        ("Г3", "ГОСТ 34028-2016", linear, ("561.44", "625"), "4.834", "3000"),
    ]
    words = []
    for y, row in zip(grid.ys, values):
        for x, cell in zip(grid.xs, row):
            for dy, raw in enumerate(cell if isinstance(cell, tuple) else (cell,)):
                if raw:
                    words.append(Text((x + 2, y + 2 + 10 * dy, x + 15, y + 6 + 10 * dy), raw))
    words.append(Text((280, 122, 292, 126), "4.5"))
    table = Table(kind=TableKind.spec_rebar,
                  title_raw="Спецификация к схеме армирования монолитной жб конструкции",
                  prov=Provenance(page=0, bbox=grid.box))
    unread = []
    assert extract_spec(table, grid, words, [], unread)
    shared, readable, overlaid, unsupported = table.rows
    assert (shared.pos, shared.qty, shared.mass_total_kg, shared.uncertain) == (
        "Ск1,2,3,4", D("152.6375"), D("737.85"), True)
    assert shared.prov.raw.startswith("Ск1,2,3,4 Ск |")
    assert (readable.pos, readable.qty, readable.uncertain) == ("Г2", D("561.44625"), False)
    assert [(r.pos, r.qty, r.uncertain) for r in (overlaid, unsupported)] == [
        ("Д64", None, True), ("Г3", None, True),
    ]
    assert any("несколько марок" in message for message in unread)

    # The note belongs to the preceding panel only when the layout and the
    # uninterrupted sequence of beam marks identify a continuation.
    right = table.model_copy(deep=True)
    right.prov.bbox = (414, 0, 814, 100)
    right.rows = [right.rows[0]]
    right.rows[0].assembly_count_required = True
    right.rows[0].element_mark = "Бм2.8"
    assert not list(mark_preceding_beam_panels([table, right]))
    right.rows[0].element_mark = "Бм2.7"
    assert list(mark_preceding_beam_panels([table, right])) == [table]
    assert all(r.assembly_count_required and r.uncertain for r in table.rows)
    recovered = dict(readable.model_dump(), verified=True, uncertain=False, id=1, table_id=1)
    assert not list(eligible_rows([(8, table.kind, recovered)]))


def test_floor35_recovers_independent_panels_and_rows_next_to_conflicts():
    doc = parse_document(ROOT / "АГА02-03226-001-КЖ-35-РД.pdf")
    assert (doc.cipher_norm, doc.revision, len(doc.sheets)) == ("АГА02-03226-001-КЖ-35-РД", "04", 17)
    sheets = {sheet.sheet_no: sheet for sheet in doc.sheets}

    parts, = [t for t in sheets[3].tables if t.kind == TableKind.spec_assembly]
    assert [(r.pos, r.parent_pos, r.qty, r.length_mm, r.mass_unit_kg) for r in parts.rows] == [
        ("а", "Кр1", 3, 1000, D("1.578")), ("б", "Кр1", 6, 515, D("0.813")),
        ("в", "Кр1", 3, 500, D("0.789")),
    ]
    steel, = [t for t in sheets[3].tables if t.kind == TableKind.vrs]
    assert len(steel.vrs) == 23
    assert next(r for r in steel.vrs if r.element_mark == "Пп1" and r.diameter_mm == 16).mass_kg == D("36613.31")
    assert not any(r.element_mark == "Пп1" and r.is_subtotal and r.mass_kg for r in steel.vrs)
    assert any(i.sheet_no == 3 and "36613,31 1" in i.message for i in doc.issues)

    beams, = [t for t in sheets[5].tables if t.kind == TableKind.spec_rebar]
    assert len(beams.rows) == 30
    bar = next(r for r in beams.rows if r.pos == "Ш")
    assert (bar.element_mark, bar.length_mm, bar.qty, bar.mass_total_kg) == ("Бм1.2", 755, 1410, D("662.7"))

    left, right = [t for t in sheets[11].tables if t.kind == TableKind.spec_rebar]
    assert left.prov.bbox[2] == right.prov.bbox[0]
    assert (len(left.rows), len(right.rows)) == (38, 20)
    assert (left.rows[0].qty, left.rows[1].qty) == (D("11986.53"), D("6515.775"))
    assert (left.rows[-1].pos, left.rows[-1].qty, left.rows[-1].mass_total_kg) == ("Д8", 18, D("120.6"))
    assert (right.rows[0].pos, right.rows[0].qty, right.rows[-1].pos) == ("Д9", 6, "Вп10")
    assert not any("Не удалось разобрать таблицу" in i.message for i in doc.issues)


def test_vertical_amendment_preserves_printed_volumes_and_unambiguous_cells():
    doc = parse_document(VERTICAL_AMENDMENT)
    assert (doc.revision, len(doc.sheets)) == ("01", 20)
    sheets = {s.sheet_no: s for s in doc.sheets}
    material, steel, couplers = sheets[1].tables
    assert [t.kind for t in (material, steel, couplers)] == [TableKind.spec_aux, TableKind.vrs, TableKind.spec_coupler]
    strip, = material.rows
    assert ("40x5" in strip.name or "40х5" in strip.name)
    assert (strip.mass_total_kg, strip.group) == (D("24.8"), Group.materials)
    assert [(r.pos, r.qty, r.uncertain) for r in couplers.rows] == [
        ("Мф1", 250, False), ("Мф2", None, True), ("Мф3", 215, False),
    ]

    concrete, = sheets[2].tables
    assert len(concrete.rows) == 14
    by_mark = {r.pos: r for r in concrete.rows}
    column = by_mark["Км3.2"]
    assert (column.qty, column.volume_m3, column.mass_unit_kg, column.concrete_class, column.uncertain) == (
        5, D("5.81"), None, None, True,
    )
    from app.rd.router import edited
    confirmed = edited(column.model_dump(mode="json"), {
        "volume_basis": "per_unit", "volume_basis_reason": "Подтверждено по листу 2", "uncertain": False,
    }, column.prov.model_dump())
    assert confirmed.volume_unit_m3 == D("5.81") and confirmed.volume_total_m3 == D("29.05")
    assert (by_mark["Ст2"].qty, by_mark["Ст2"].volume_m3, by_mark["Ст2"].concrete_class) == (
        None, D("71.29"), "В30",
    )
    rows = [(2, concrete.kind, dict(r.model_dump(), verified=True)) for r in concrete.rows]
    assert [r["pos"] for _, _, r in eligible_rows(rows)] == ["Ст1", "Ст2", "Ст3", "Ст4", "Ст5"]

    for number, weight in ((4, "1506.4"), (11, "1197.6")):
        vrs, = [t for t in sheets[number].tables if t.kind == TableKind.vrs]
        row, = vrs.vrs
        assert (row.diameter_mm, row.mass_kg) == (25, D(weight))
        assert any(i.sheet_no == number and "Ø12" in i.message and "неоднозначно" in i.message
                   for i in doc.issues)
    assert [len(t.rows) for t in sheets[14].tables if t.kind == TableKind.spec_rebar] == [25, 25]
    assert not any(i.code == "E114" and "Не удалось разобрать таблицу" in i.message for i in doc.issues)


def test_damaged_quantity_does_not_drop_other_rebar_positions(tmp_path):
    damaged = tmp_path / FOUNDATION_CHANGE.name
    with pymupdf.open(FOUNDATION_CHANGE) as source, pymupdf.open() as pdf:
        pdf.insert_pdf(source, from_page=12, to_page=12)
        page = pdf[0]
        # Simulate a missing quantity cell on the first row of the original sheet 8.
        cell = pymupdf.Rect(1546, 95, 1570, 111) * page.derotation_matrix
        page.add_redact_annot(cell, fill=False)
        page.apply_redactions(images=0, graphics=0)
        pdf.save(damaged)

    doc = parse_document(damaged)
    sheet, = doc.sheets
    table, = [t for t in sheet.tables if t.kind == TableKind.spec_rebar]
    assert [(r.pos, r.qty, r.mass_total_kg, r.uncertain) for r in table.rows] == [
        ("Ск2", None, D("2099.6"), True), ("Ск1", 909, D("4426.83"), False),
    ]
    assert any(i.code == "E114" and "Ск2" in i.message and "количество" in i.message for i in doc.issues)
    verified = [(8, table.kind, dict(row.model_dump(), verified=True)) for row in table.rows]
    assert [row["pos"] for _, _, row in eligible_rows(verified)] == ["Ск1"]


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
