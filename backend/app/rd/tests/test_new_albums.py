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
