"""Reference assertions from the issue handoff against the tracked vector PDF."""
from collections import Counter
from decimal import Decimal as D
from io import BytesIO
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import pymupdf
import pytest
from openpyxl import load_workbook
from PIL import Image

from app.rd import repository
from app.rd.export import workbook
from app.rd.extract import Grid, Text, trim_frame
from app.rd.pipeline import parse_document
from app.rd.schemas import TableKind
from app.rd.worker import render_sketch

RD_SAMPLE_ROOT = Path(__file__).resolve().parents[4]
archived_samples = TemporaryDirectory(prefix="rd-golden-")


def archived_sample(name, revision):
    existing = RD_SAMPLE_ROOT / name
    if existing.is_file():
        return existing
    try:
        pdf = subprocess.check_output(
            ["git", "cat-file", "blob", f"{revision}:{name}"], cwd=RD_SAMPLE_ROOT, stderr=subprocess.PIPE,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(
            f"Нужен архивный PDF «{name}» из {revision}. Используйте полную историю Git или положите PDF в корень."
        ) from exc
    output = Path(archived_samples.name) / name
    output.write_bytes(pdf)
    return output


SAMPLE = archived_sample("2026.11.19 АГА02-03226-001-КЖ-44-РД-РЕВ00.pdf", "758ef853f90cc85ed92f3ab194c02a6a6e6242e9")
VERTICAL_SAMPLE = archived_sample("2026.10.30 АГА02-03226-001-КЖ-40-РД.pdf", "685b49f765be094953244b45c65f21071a3e3d8f")
PLATE_SAMPLE = RD_SAMPLE_ROOT / "АГА02-03226-001-КЖ-41-РД.pdf"
ROUND_COLUMN_SAMPLE = RD_SAMPLE_ROOT / "АГА02-03226-001-КЖ-37-РД.pdf"
BEAM_SAMPLE = RD_SAMPLE_ROOT / "АГА02-03226-001-КЖ-33-РД.pdf"
FOUNDATION_SAMPLE = RD_SAMPLE_ROOT / "АГА02-03226-001-КЖ-05-РД.pdf"
FLOOR_R1_SAMPLE = RD_SAMPLE_ROOT / "2026.12.08 АГА02-03226-001-КЖ-42-РД-РЕВ01.pdf"
ROTATED_SAMPLE = RD_SAMPLE_ROOT / "2026.12.15 АГА02-03226-001-КЖ-45-РД-РЕВ00.pdf"
FACADE_FOUNDATIONS_SAMPLE = RD_SAMPLE_ROOT / "2026.12.15 АГА02-03226-001-КЖ-04-РД-РЕВ05.pdf"
STARRED_MARKS_SAMPLE = RD_SAMPLE_ROOT / "2026.12.11 АГА02-03226-001-КЖ-49-РД.pdf"


def test_foundation_change_reads_frame_parts_without_guessing_the_parent():
    doc = parse_document(RD_SAMPLE_ROOT / "2026.12.16 АГА02-03226-001-КЖ-05-РД-Изм.1.pdf")
    sheet, = [s for s in doc.sheets if s.stamp.sheet_label == "11.1"]
    table, = [t for t in sheet.tables if t.kind == "spec_rebar"]
    assert [(r.pos, r.qty, r.length_mm) for r in table.rows] == [
        ("а", 3, 1000), ("б", 6, 700), ("в", 3, 600),
    ]
    assert all(r.parent_pos == "Кр1" and r.uncertain for r in table.rows)
    assert any(i.sheet_no == sheet.sheet_no and "на схеме: Кр5" in i.message for i in doc.issues)
    assert not any(i.sheet_no == sheet.sheet_no and i.code == "E104" for i in doc.issues)


def test_starred_marks_keep_specifications_sketches_and_placement_labels():
    doc = parse_document(STARRED_MARKS_SAMPLE)
    assert len(doc.sheets) == 13
    assert not any(i.code == "E114" and i.sheet_no in (3, 8) for i in doc.issues)

    slab = {row.pos: row for row in spec(doc, 3, "spec_rebar")}
    assert set(slab) == {"П1", "П2", "П3", "П1*", "П1.1", "П1.1*", "Л1", "Л1.1"}
    assert (slab["П1*"].qty, slab["П1.1*"].qty) == (D("461.69"), D("253.68"))
    slab_sketches = {detail.pos: detail for detail in tables(doc, 3, "details")[0].details}
    assert slab_sketches.keys() == slab.keys()
    assert (slab_sketches["П1*"].params["A"], slab_sketches["П1*"].params["A'"]) == ("160", "210")
    assert slab_sketches["П1.1*"].params["A'"] == "160"
    slab_sheet = next(sheet for sheet in doc.sheets if sheet.sheet_no == 3)
    assert any(p.pos == "П1*" and p.spacing_mm == 200 for p in slab_sheet.placements)

    assert [(row.pos, row.qty, row.length_mm) for row in spec(doc, 8, "spec_rebar")] == [
        ("Г1*", 4, 1555), ("Г1", 19, 1735), ("Г2*", 3, 3215), ("Г2", 20, 3395),
    ]
    assert {d.pos: d.params["A"] for d in tables(doc, 8, "details")[0].details} == {
        "Г1": "1180", "Г1*": "1000", "Г2": "1180", "Г2*": "1000",
    }


def test_facade_foundations_revision_recovers_all_specifications():
    doc = parse_document(FACADE_FOUNDATIONS_SAMPLE)
    assert doc.revision == "05"
    assert len(doc.sheets) == 9
    assert any(s.sheet_no == 1 and s.stamp.title == "Общие данные" for s in doc.sheets)
    assert not any(i.code in ("E110", "E114") for i in doc.issues)
    assert [(r.pos, r.qty, r.volume_m3) for r in spec(doc, 2, "spec_concrete")] == [
        ("ФСм1", D(46), D("355.05")), ("ФСм2", D(1), D("13.43")),
    ]
    anchor, = spec(doc, 3, "spec_anchor")
    assert (anchor.pos, anchor.qty, anchor.unit, anchor.parent_pos) == ("АБ-1", D(100), "шт", None)
    assert len(spec(doc, 5, "spec_anchor")) == 9

    for sheet_label, mark, count, mesh_area, steel_total in (
        ("4.1", "ФСм1", 10, "7.96", "37901.9"), ("4.2", "ФСм2", 11, "24", "1329.5"),
    ):
        sheet, = [s for s in doc.sheets if s.stamp.sheet_label == sheet_label]
        parts, = [t for t in sheet.tables if t.kind == "spec_assembly"]
        assert len(parts.rows) == count
        assert {r.parent_pos for r in parts.rows} == {mark}
        mesh, = [r for r in parts.rows if r.pos == "С1"]
        assert (mesh.qty, mesh.unit) == (D(mesh_area), "м²")
        steel, = [t for t in sheet.tables if t.kind == "vrs"]
        assert [r.mass_kg for r in steel.vrs if r.subtotal_label == "Всего"] == [D(steel_total)]


def test_rotated_album_with_incomplete_unicode_map():
    doc = parse_document(ROTATED_SAMPLE)
    assert (doc.cipher_norm, doc.revision) == ("АГА02-03226-001-КЖ-45-РД", "00")
    assert [s.sheet_no for s in doc.sheets] == list(range(10))
    assert not doc.sheets[1].tables  # The listed specifications are references, not tables.
    assert not doc.sheets[9].tables  # The lightning protection drawing has no specification.

    concrete = spec(doc, 2, "spec_concrete") + spec(doc, 3, "spec_concrete")
    assert len(concrete) == 10
    assert (concrete[1].pos, concrete[1].qty, concrete[1].volume_m3) == ("К5", 5, D("4.23"))
    assert concrete[1].concrete_class is None and concrete[1].uncertain
    assert (concrete[4].pos, concrete[4].concrete_class, concrete[4].volume_m3) == ("Ст1", "В30", D("13.80"))
    assert any(i.sheet_no == 2 and "К5: класс бетона не указан" in i.message for i in doc.issues)

    assert [len(spec(doc, n, "spec_rebar")) for n in (4, 5, 6, 7, 8)] == [5, 7, 4, 5, 25]
    first = spec(doc, 4, "spec_rebar")[0]
    assert (first.pos, first.element_mark, first.qty, first.mass_total_kg) == ("Г1", "К4", 12, D("241.9"))
    coupler, = spec(doc, 8, "spec_coupler")
    assert (coupler.pos, coupler.qty) == ("Мф1", 174)
    assert {r.diameter_mm: r.mass_kg for r in vrs(doc, 4)} == {12: D("198.4"), 16: D("421.8"), 28: D("580.1")}

    details = tables(doc, 4, "details")[0].details
    assert len(details) == 5
    with pymupdf.open(ROTATED_SAMPLE) as pdf:
        page = pdf[4]
        assert page.rotation == 90
        box = pymupdf.Rect(details[0].sketch_bbox)
        assert box in page.rect and box.width > box.height
        with Image.open(BytesIO(render_sketch(page, box))) as image:
            assert image.width > image.height and image.convert("L").getextrema()[0] < 64


def test_floor_revision_recovers_concrete_beams_and_wall_starters():
    doc = parse_document(FLOOR_R1_SAMPLE)
    assert doc.revision == "01"
    concrete = spec(doc, 2, "spec_concrete")
    assert len(concrete) == 20
    assert sum(r.volume_m3 for r in concrete) == D("627.23")
    by_mark = {r.pos: r for r in concrete}
    assert (by_mark["Бм2.1"].concrete_class, by_mark["Бм2.1"].volume_m3) == ("В30", D("9.55"))
    unknown = by_mark["Бм2.15"]
    assert (unknown.concrete_class, unknown.volume_m3, unknown.uncertain) == (None, D("2.58"), True)
    finding, = [i for i in doc.issues if i.code == "E114"]
    assert finding.sheet_no == 2 and "Бм2.15: класс бетона не указан" in finding.message

    left, right = sorted(tables(doc, 9, "spec_rebar"), key=lambda t: t.prov.bbox[0])
    assert Counter(r.element_mark for r in left.rows) == {
        "Бм2.1": 11, "Бм2.2": 16, "Бм2.3": 4, "Бм2.4": 15, "Бм2.5": 3,
        "Бм2.6": 5, "Бм2.7": 5, "Бм2.8": 14, "Бм2.9": 5,
    }
    assert Counter(r.element_mark for r in right.rows) == {
        "Бм2.10": 19, "Бм2.11": 8, "Бм2.12": 6, "Бм2.13": 8, "Бм2.14": 5, "Бм2.15": 4,
    }
    assert [(r.pos, r.element_mark, r.qty, r.mass_total_kg) for r in left.rows[9:12]] == [
        ("Ш1.171", "Бм2.1", 180, D("131.4")),
        ("Ш1.17", "Бм2.1", 654, D("444.72")),
        ("2.1", "Бм2.2", D("848.1"), D("4099.72")),
    ]
    assert right.rows[0].qty == D("4988.46")
    assert len(tables(doc, 9, "spec_coupler")) == 1
    assert [r.pos for r in spec(doc, 11, "spec_rebar")] == ["Г1", "Г2", "Г3", "Г4"]


def test_foundation_album_material_schedules(tmp_path, monkeypatch):
    doc = parse_document(FOUNDATION_SAMPLE)
    concrete = spec(doc, 2, "spec_concrete")
    assert len(concrete) == 9
    assert sum(r.volume_m3 for r in concrete if r.volume_m3 is not None) == D("1372.65")
    assert {r.pos for r in concrete if r.volume_m3 is None and r.uncertain} == {"Ст1", "Ст2", "Ст3", "Ст4"}
    assert any(i.sheet_no == 2 and "Ст2: объём бетона" in i.message for i in doc.issues)
    assert not next(s for s in doc.sheets if s.page_index == 5).tables

    supports = spec(doc, 5, "spec_rebar")
    assert [(r.pos, r.element_mark, r.qty, r.unit, r.mass_total_kg) for r in supports] == [
        ("1", "КП1", D("7313.94"), "м", D("6509.41")), ("Л1", "Л1", 74, "шт", D("42.92")),
    ]
    assert {r.diameter_mm: r.mass_kg for r in vrs(doc, 5)} == {10: D("42.92"), 12: D("6509.41")}
    assert [r.pos for r in spec(doc, 8, "spec_rebar")] == ["СК2", "СК1", "СК3"]
    assert {r.diameter_mm: r.mass_kg for r in vrs(doc, 12)} == {6: D("2526.48"), 12: D("6573.79")}

    auxiliary = spec(doc, 14, "spec_aux")
    assert len(auxiliary) == 15
    assert (auxiliary[0].qty, auxiliary[0].unit, auxiliary[-1].qty) == (D("208.5"), "м3", D("176.2"))
    foundation = spec(doc, 15, "spec_rebar")
    assert len(foundation) == 11
    mesh = next(r for r in foundation if r.pos == "С1")
    assert (mesh.qty, mesh.unit, mesh.mass_total_kg) == (D("5.17"), "м²", D("5.9"))
    assert len(vrs(doc, 15)) == 4
    assert len(spec(doc, 16, "spec_rebar")) == 12
    assert not any(i.code == "E114" and "Не удалось разобрать таблицу" in i.message for i in doc.issues)
    numbered = {s.stamp.sheet_label: s for s in doc.sheets if s.stamp.sheet_label}
    assert {"2.1", "7.1", "7.2", "7.3", "15.1"} <= numbered.keys()
    assert len({numbered[k].sheet_no for k in ("7.1", "7.2", "7.3")}) == 3

    monkeypatch.setenv("RD_DATA_DIR", str(tmp_path / "rd"))
    repository.initialize(repository.root())
    with repository.connection(write=True) as db:
        rid = db.execute("INSERT INTO rd_revision(filename,file_sha256) VALUES (?,?)",
                         (doc.filename, doc.file_sha256)).lastrowid
        repository.persist(db, rid, doc)
        data = workbook(db, repository.revision(db, rid), order_only=False)
    export = load_workbook(BytesIO(data), read_only=True)
    assert export["Вспомогательные материалы"].max_row == 16
    assert any(row[2] == "7.1" for row in export["Паспорт"].values)
    export.close()


def test_beam_album_recovers_ruled_panels_and_visible_vrs():
    doc = parse_document(BEAM_SAMPLE)
    start, end = tables(doc, 3, "details")
    assert [r.pos for r in start.details] == ["П1", "П2", "П3", "П4", "П5", "Л1"]
    assert [r.pos for r in end.details] == ["Л2", "Л3", "Д1", "Д2", "Д3", "Д4", "Д5"]
    assert start.prov.bbox[2] <= end.prov.bbox[0]
    assert [len(t.details) for t in tables(doc, 6, "details")] == [31, 31, 25]

    floor, = tables(doc, 3, "spec_rebar")
    assert [r.pos for r in floor.rows] == [
        "1", "Д1", "Д2", "Д4", "Д3", "Д5", "П4", "П5", "П1", "П2", "П3", "Л1", "Л2", "Л3", "Кр1", "Кр2",
    ]
    assert [(r.qty, r.mass_total_kg) for r in floor.rows[-5:]] == [
        (1988, D("1361.52")), (4089, D("2169.75")), (1420, D("753.48")),
        (110, D("1348.60")), (67, D("802.66")),
    ]
    assert [r.pos for r in floor.rows if r.group == "Сборочные единицы"] == ["Кр1", "Кр2"]
    coupler_table, = tables(doc, 3, "spec_coupler")
    assert floor.prov.bbox[3] < coupler_table.prov.bbox[1]
    assert len(coupler_table.rows) == 1

    rows = spec(doc, 6, "spec_rebar")
    assert len(rows) == 87
    assert (rows[-1].pos, rows[-1].qty, rows[-1].mass_total_kg) == ("Ш12", 249, D("255.46"))
    coupler, = spec(doc, 7, "spec_coupler")
    assert (coupler.pos, coupler.diameter_mm, coupler.qty, coupler.mass_total_kg) == ("Мф4", 20, 30, D("7.350"))

    beams, = tables(doc, 6, "vrs")
    pits, = tables(doc, 9, "vrs")
    assert len(beams.vrs) == 191 and len(pits.vrs) == 20
    assert any(r.element_mark == "Бм1.2" and r.subtotal_label == "Итого"
               and r.mass_kg == D("2515.55") for r in beams.vrs)
    assert any(r.element_mark == "Пп1" and r.subtotal_label == "Всего"
               and r.mass_kg == D("3296.42") for r in pits.vrs)
    assert not any(r.element_mark == "Бм11" and r.steel_class == "А500СЕ"
                   and r.subtotal_label == "Итого" for r in beams.vrs)
    finding, = [i for i in doc.issues if i.code == "E114"]
    assert finding.sheet_no == 6 and "Бм11" in finding.message and "6817/03" in finding.message


def test_round_column_album_schedules():
    doc = parse_document(ROUND_COLUMN_SAMPLE)
    concrete = spec(doc, 2, "spec_concrete")
    assert len(concrete) == 11
    assert {r.pos: r.volume_m3 for r in concrete} == {
        "К4": D("4.94"), "К4.1": D("14.82"), "К5": D("24.70"), "К5.1": D("9.88"),
        "К6": D("6.24"), "К6а": D("3.60"), "К7": D("3.12"), "К7.1": D("6.24"),
        "К8": D("3.12"), "К9": D("8.58"), "Ст2": D("48.24"),
    }
    assert all((r.concrete_class, r.concrete_grade) == ("В30", "W8 F150") for r in concrete)
    assert next(r for r in concrete if r.pos == "Ст2").qty is None

    columns = ("К4", "К4.1", "К5", "К5.1", "К6", "К6а", "К7", "К7.1", "К8", "К9")
    for number, mark, count in zip(range(4, 14), columns, (4, 5, 6, 7, 4, 3, 4, 5, 4, 4)):
        schedule, = tables(doc, number, "spec_rebar")
        assert schedule.title_raw == f"Спецификация на колонну {mark}"
        assert len(schedule.rows) == count
        assert {r.element_mark for r in schedule.rows} == {mark}
    assert [(r.pos, r.qty, r.mass_total_kg) for r in spec(doc, 4, "spec_rebar")] == [
        ("1", 24, D("696.0")), ("Х1", 88, D("488.4")), ("Ш1", 44, D("50.2")), ("Ш2", 176, D("179.5")),
    ]
    assert [(r.pos, r.qty, r.mass_total_kg) for r in spec(doc, 5, "spec_rebar")] == [
        ("Г1", 12, D("285.4")), ("Г2", 12, D("381.7")), ("Х1", 88, D("488.4")),
        ("Ш1", 44, D("50.2")), ("Ш2", 176, D("179.5")),
    ]
    assert not any(i.code == "E114" for i in doc.issues)


@pytest.fixture(scope="module")
def plate_doc():
    return parse_document(PLATE_SAMPLE)


def test_plate_41_sheet3_schedules(plate_doc):
    doc = plate_doc
    rows = {r.pos: r for r in spec(doc, 3, "spec_rebar")}
    assert len(rows) == 15
    assert (rows["П1"].qty, rows["П1"].unit, rows["П1"].mass_total_kg) == (D("33626.42"), "м", D("53062.49"))
    assert (rows["Кр1"].qty, rows["Кр1"].mass_total_kg) == (100, D("1192.15"))
    assert [r.parent_pos for r in spec(doc, 3, "spec_assembly")] == ["Кр1"] * 3
    coupler, = spec(doc, 3, "spec_coupler")
    assert (coupler.pos, coupler.diameter_mm, coupler.qty) == ("Мф1", 25, 108)
    details = tables(doc, 3, "details")
    assert [len(t.details) for t in details] == [7, 7]
    assert [r.pos for r in details[-1].details[-2:]] == ["П1", "Л1"]
    assert {(r.element_mark, r.diameter_mm): r.mass_kg for r in vrs(doc, 3)} == {
        ("Пп1", 10): D("2966.44"), ("Пп1", 16): D("53255.12"),
        ("Пп2", 16): D("1192.15"), ("Пп2", 25): D("12807.02"),
    }
    schedule, = tables(doc, 3, "vrs")
    assert {r.element_mark: r.mass_kg for r in schedule.vrs if r.subtotal_label == "Всего"} == {
        "Пп1": D("56221.56"), "Пп2": D("13999.17"),
    }
    issues = [i for i in doc.issues if i.sheet_no == 3]
    assert not any(i.code in ("E104", "E114") for i in issues)
    assert {i.pos for i in issues if i.code == "E102"} == {"Л1", "Кр1"}


def test_plate_41_sheet6_beam_schedules(plate_doc):
    left, right = sorted(tables(plate_doc, 6, "spec_rebar"), key=lambda t: t.prov.bbox[0])
    assert left.title_raw == right.title_raw
    assert Counter(r.element_mark for r in left.rows) == {
        "Бм1.3": 4, "Бм1.4": 2, "Бм1.5": 1, "Бм2.3": 9, "Бм2.4": 8,
        "Бм4.2": 6, "Бм5.1": 4, "Бм6": 8, "Бм7": 5,
    }
    assert Counter(r.element_mark for r in right.rows) == {
        "Бм8.1": 3, "Бм9": 12, "Бм10": 3, "Бм11": 11, "Бм15.1": 5, "Бм12": 8, "Бм13": 9,
    }
    first = left.rows[0]
    assert (first.element_mark, first.pos, first.qty, first.unit, first.mass_unit_kg, first.mass_total_kg) == (
        "Бм1.3", "2", D("456.5"), "м", D("4.83"), D("2206.62"),
    )
    assert [(r.length_mm, r.qty) for r in right.rows if (r.element_mark, r.pos) == ("Бм9", "П21")] == [
        (4885, 3), (4890, 2),
    ]
    assert sum(r.mass_total_kg for r in left.rows) == D("73304.90")
    assert sum(r.mass_total_kg for r in right.rows) == D("43345.03")
    assert not any(i.sheet_no == 6 and i.code in ("E104", "E114") for i in plate_doc.issues)


def test_plate_41_sheet8_starter_bar_schedule(plate_doc):
    schedule, = tables(plate_doc, 8, "spec_rebar")
    assert [r.pos for r in schedule.rows] == ["Г1.1", "Г3", "Г4", "Г2.1", "Г5", "Г6"]
    assert all(r.diameter_mm == 28 and r.unit == "шт" for r in schedule.rows)
    assert sum(r.mass_total_kg for r in schedule.rows) == D("4214.92")
    assert not tables(plate_doc, 8, "spec_concrete")
    assert not any(i.sheet_no == 8 and i.code == "E114" for i in plate_doc.issues)


def test_plate_41_sheet6_vrs_class_bands(plate_doc):
    schedule, = tables(plate_doc, 6, "vrs")
    assert len(schedule.vrs) == 105
    assert {(r.diameter_mm, r.steel_class) for r in schedule.vrs if not r.is_subtotal} == {
        (10, "А240С"), (12, "А500СЕ"), (16, "А500СЕ"), (28, "А500СЕ"),
    }
    assert sum(r.mass_kg for r in schedule.vrs if r.subtotal_label == "Всего") == D("116649.93")
    assert not any(i.sheet_no == 6 and i.code == "W105" for i in plate_doc.issues)


def test_vertical_construction_schedules():
    doc = parse_document(VERTICAL_SAMPLE)
    concrete = spec(doc, 2, "spec_concrete")
    by_mark = {r.pos: r for r in concrete}
    assert len(concrete) == len(by_mark) == 15
    assert sum(r.volume_m3 for r in concrete) == D("152.98")
    assert (by_mark["Км6а"].qty, by_mark["Км6б"].volume_m3) == (3, D("3.60"))
    assert by_mark["Ст1"].qty is None and by_mark["Ст1"].volume_m3 == D("28.25")
    walls = spec(doc, 3, "spec_rebar")
    assert len(walls) == 21
    assert (walls[0].unit, walls[0].qty, walls[0].mass_total_kg) == ("м", D("5014.0"), D("7880.1"))
    columns = ("Км4", "Км4.1", "Км5", "Км5.1", "Км6", "Км6а", "Км6б",
               "Км7", "Км7.1", "Км8", "Км9", "Км10")
    counts = (4, 5, 6, 7, 4, 4, 3, 4, 5, 4, 6, 4)
    for number, mark, count in zip(range(4, 16), columns, counts):
        rows = spec(doc, number, "spec_rebar")
        assert len(rows) == count
        assert {r.element_mark for r in rows} == {mark}
    couplers = {s.sheet_no: [(r.pos, r.diameter_mm, r.qty) for r in t.rows]
                for s in doc.sheets for t in s.tables if t.kind == "spec_coupler"}
    assert couplers == {n: [("Мф2", 28, qty)] for n, qty in [(3, 166), (4, 24), (6, 36), (10, 26), (11, 36), (14, 48)]}
    assert not any(i.code == "E114" for i in doc.issues)


@pytest.fixture(scope="module")
def doc():
    return parse_document(SAMPLE)


def sheet(doc, number):
    return next(s for s in doc.sheets if s.sheet_no == number)


def tables(doc, number, kind):
    return [t for t in sheet(doc, number).tables if t.kind == kind]


def spec(doc, number, kind):
    return [r for t in tables(doc, number, kind) for r in t.rows]


def vrs(doc, number, scope="main"):
    return [r for t in tables(doc, number, "vrs" if scope == "main" else "vrs_opening")
            for r in t.vrs if not r.is_subtotal]


@pytest.mark.parametrize(("source", "page_index", "number", "kind", "caption"), [
    (ROUND_COLUMN_SAMPLE, 8, 4, "spec_rebar", ("Спецификация на колонну", "К4")),
    (PLATE_SAMPLE, 5, 3, "vrs", ("Ведомость", "расхода стали")),
])
def test_wrapped_schedule_captions_preserve_data(tmp_path, source, page_index, number, kind, caption):
    baseline = tmp_path / source.name
    updated = tmp_path / "wrapped" / source.name
    updated.parent.mkdir()
    with pymupdf.open(source) as original, pymupdf.open() as pdf:
        pdf.insert_pdf(original, from_page=page_index, to_page=page_index)
        pdf.save(baseline)
        page = pdf[0]
        rect, = page.search_for(" ".join(caption))
        page.add_redact_annot(rect, fill=False)
        page.apply_redactions(images=0, graphics=0)
        font_path = Path(__file__).resolve().parents[2] / "static/fonts/DejaVuSans.ttf"
        font = pymupdf.Font(fontfile=str(font_path))
        for offset, line in zip((-12, 4), caption):
            left = (rect.x0 + rect.x1 - font.text_length(line, fontsize=11)) / 2
            page.insert_text((left, rect.y1 + offset), line, fontname="cyr", fontfile=str(font_path), fontsize=11)
        pdf.save(updated)

    expected, = tables(parse_document(baseline), number, kind)
    parsed = parse_document(updated)
    actual, = tables(parsed, number, kind)
    assert actual.title_raw == expected.title_raw == " ".join(caption)
    assert actual.rows == expected.rows and actual.vrs == expected.vrs
    assert actual.prov.bbox == expected.prov.bbox
    assert not any(i.code == "E114" for i in parsed.issues)


def test_frame_rule_does_not_remove_a_column_with_data():
    grid = Grid([0, 1, 20, 40, 60, 80, 100, 120], [0, 10, 30])
    header = Text((8, 2, 12, 8), "Поз.")
    assert trim_frame(grid, TableKind.spec_rebar, [header]).box == (1, 0, 120, 30)
    content = Text((.2, 12, .8, 20), "1")
    assert trim_frame(grid, TableKind.spec_rebar, [header, content]) == grid


def test_concrete_total(doc):
    rows = spec(doc, 2, "spec_concrete")
    volumes = {r.pos: r.volume_m3 for r in rows}
    assert len(rows) == len(volumes) == 23
    assert sum(volumes.values()) == D("579.17")
    assert [volumes[k] for k in ("Пп1", "Пп3", "Бм3.5")] == [D("314.92"), D("81.02"), D("0.08")]
    assert any(i.code == "W109" and i.pos == "Бм3.5" for i in doc.issues)


@pytest.mark.parametrize("wrapped", [False, True])
def test_embedded_plate_schedule(doc, tmp_path, wrapped):
    parsed = doc
    if wrapped:
        path = tmp_path / SAMPLE.name
        with pymupdf.open(SAMPLE) as pdf:
            page = pdf[sheet(doc, 2).page_index]
            title = page.search_for("Спецификация на закладную деталь")[0]
            page.add_redact_annot(title, fill=False)
            page.apply_redactions(images=0, graphics=0)
            font = Path(__file__).resolve().parents[2] / "static/fonts/DejaVuSans.ttf"
            for y, line in ((657, "Спецификация на"), (675, "закладную деталь")):
                page.insert_text((title.x0, y), line, fontname="cyr", fontfile=str(font), fontsize=12)
            pdf.save(path)
        parsed = parse_document(path)

    schedule, = tables(parsed, 2, "spec_embedded")
    assert schedule.title_raw == "Спецификация на закладную деталь"
    assert [(r.parent_pos, r.pos, r.qty, r.unit, r.mass_total_kg) for r in schedule.rows] == [
        ("Зд1", "1", 1, "шт", D("67.8")), ("Зд1", "2", 5, "шт", D("4")),
    ]
    assert all(r.prov.bbox for r in schedule.rows)


def test_no_duplicates(doc):
    assert len(spec(doc, 2, "spec_concrete")) == 23
    assert sum(r.mass_kg for r in vrs(doc, 8) if r.element_mark == "Пп1" and r.diameter_mm == 28) == D("476.86")
    assert {2, 8} <= {i.sheet_no for i in doc.issues if i.code == "E001"}


def test_split_number_repair(doc):
    r = next(r for r in spec(doc, 3, "spec_rebar") if r.pos == "П4")
    assert (r.qty, r.mass_total_kg) == (D("13617.21"), D("21487.96"))


def test_row_arithmetic(doc):
    r = next(r for r in spec(doc, 6, "spec_rebar") if (r.pos, r.element_mark) == ("Х3", "Бм5.1"))
    assert (r.qty, r.mass_unit_kg, r.mass_total_kg) == (298, D("3"), D("894"))


def test_sheet6_has_both_rebar_panels_and_couplers(doc):
    panels = {t.title_elevation: t.rows for t in tables(doc, 6, "spec_rebar")}
    assert {level: len(rows) for level, rows in panels.items()} == {D("11.850"): 55, D("5.850"): 81}
    assert {r.element_mark for r in panels[D("11.850")]} == {
        "Бм1.1", "Бм1.2", "Бм1.3", "Бм1.4", "Бм2.1", "Бм2.2", "Бм2.3", "Бм2.4", "Бм2.5",
    }
    assert {r.element_mark for r in panels[D("5.850")]} == {
        "Бм2.6", "Бм3.1", "Бм3.2", "Бм3.3", "Бм3.4", "Бм4.1", "Бм4.2", "Бм5.1", "Бм5.2", "Бм5.3", "Бм5.4",
    }
    row, = spec(doc, 6, "spec_coupler")
    assert (row.pos, row.diameter_mm, row.qty, row.unit) == ("Мф2", 28, 1746, "шт")


def test_spec_vs_vrs_sheet3(doc):
    rows = spec(doc, 3, "spec_rebar")
    assert sum(r.mass_total_kg for r in rows if r.diameter_mm == 16) == D("22530.10")
    assert sum(r.mass_total_kg for r in rows if r.diameter_mm == 25) == D("10162.03")
    assert not any(i.code == "E104" and i.sheet_no == 3 for i in doc.issues)


def test_rebar_schedule_with_wrapped_title(doc, tmp_path):
    path = tmp_path / SAMPLE.name
    original, = tables(doc, 3, "spec_rebar")
    with pymupdf.open(SAMPLE) as pdf:
        page = pdf[sheet(doc, 3).page_index]
        rect = page.search_for(original.title_raw)[0]
        page.add_redact_annot(rect, fill=False)
        page.apply_redactions(images=0, graphics=0)
        font = Path(__file__).resolve().parents[2] / "static/fonts/DejaVuSans.ttf"
        for y, line in ((40, "Спецификация к схеме нижнего фонового"),
                        (57, "армирования плиты на отм. +5.850")):
            page.insert_text((rect.x0, y), line, fontname="cyr", fontfile=str(font), fontsize=11)
        pdf.save(path)

    parsed = parse_document(path)
    schedule, = tables(parsed, 3, "spec_rebar")
    assert schedule.title_raw == original.title_raw and schedule.title_elevation == D("5.850")
    assert len(schedule.rows) == 12 and schedule.rows == original.rows
    assert vrs(parsed, 3) == vrs(doc, 3)
    assert any(i.code == "W101" and i.sheet_no == 3 for i in parsed.issues)


def test_assembly(doc):
    k = next(r for r in spec(doc, 3, "spec_rebar") if r.pos == "Кр2")
    children = [r for r in spec(doc, 3, "spec_assembly") if r.parent_pos == k.pos]
    assert (k.mass_unit_kg, k.qty, k.mass_total_kg) == (D("11.98"), 123, D("1473.54"))
    assert len(children) == 3 and sum(c.qty * c.mass_unit_kg for c in children) == D("11.979")


def test_assembly_with_wrapped_mark(doc, tmp_path):
    path = tmp_path / SAMPLE.name
    schedule, = tables(doc, 3, "spec_assembly")
    with pymupdf.open(SAMPLE) as pdf:
        page = pdf[sheet(doc, 3).page_index]
        rect = page.search_for(schedule.title_raw)[0]
        page.add_redact_annot(rect, fill=False)
        page.apply_redactions(images=0, graphics=0)
        font = Path(__file__).resolve().parents[2] / "static/fonts/DejaVuSans.ttf"
        for y, line in ((1418, "Спецификация на каркас"), (1438, "К Р 2")):
            page.insert_text((rect.x0, y), line, fontname="cyr", fontfile=str(font), fontsize=13)
        pdf.save(path)
    parsed, = tables(parse_document(path), 3, "spec_assembly")
    assert parsed.rows == schedule.rows


def test_cross_sheet_total(doc):
    rows = [r for r in vrs(doc, 6) if r.element_mark == "Бм1.1"]
    columns = sum(r.mass_kg for r in rows)
    assert rows[0].declared_total == D("5864.31")
    assert columns == D("5393.97")
    assert rows[0].declared_total - columns == next(
        r.mass_kg for r in vrs(doc, 7) if r.element_mark == "Бм1.1" and r.diameter_mm == 25)
    assert not any(i.code == "W105" and i.sheet_no == 6 and i.pos == "Бм1.1" for i in doc.issues)


def test_vrs_scope_sheet7(doc):
    def total(diameter, scope):
        return sum(r.mass_kg for r in vrs(doc, 7, scope) if r.diameter_mm == diameter)
    assert total(16, "main") == D("23379.06")
    assert total(25, "main") == D("30273.01")
    assert total(16, "opening") == D("1622.27")
    assert total(20, "opening") == D("644.32")
    assert not any(i.code == "E104" and i.sheet_no == 7 for i in doc.issues)


def test_couplers_keyed_by_diameter(doc):
    counts = Counter()
    for s in doc.sheets:
        for row in spec(doc, s.sheet_no, "spec_coupler"):
            counts[row.pos, row.diameter_mm] += row.qty
    assert counts["Мф2", 25] == 176
    assert counts["Мф2", 28] == 1746


def test_sheet4_coupler_schedule_with_wrapped_title(doc, tmp_path):
    path = tmp_path / SAMPLE.name
    original, = tables(doc, 4, "spec_coupler")
    with pymupdf.open(SAMPLE) as pdf:
        page = pdf[sheet(doc, 4).page_index]
        rect = page.search_for(original.title_raw)[0]
        page.add_redact_annot(rect, fill=False)
        page.apply_redactions(images=0, graphics=0)
        font_path = Path(__file__).resolve().parents[2] / "static/fonts/DejaVuSans.ttf"
        font = pymupdf.Font(fontfile=str(font_path))
        for y, line in ((602, "Спецификация на"), (623, "муфты")):
            x = (rect.x0 + rect.x1 - font.text_length(line, fontsize=12)) / 2
            page.insert_text((x, y), line, fontname="cyr", fontfile=str(font_path), fontsize=12)
        pdf.save(path)

    parsed = parse_document(path)
    schedule, = tables(parsed, 4, "spec_coupler")
    row, = schedule.rows
    assert (row.pos, row.diameter_mm, row.qty, row.unit, row.mass_total_kg) == ("Мф2", 25, 98, "шт", D("38.024"))
    assert schedule.rows == original.rows
    assert vrs(parsed, 4) == vrs(doc, 4)


def test_elevation_from_stamp(doc):
    assert sheet(doc, 3).stamp.elevation == D("11.850")
    assert any(i.code == "W101" and i.sheet_no == 3 for i in doc.issues)


def test_uncertainty_flags(doc):
    assert next(r for r in spec(doc, 9, "spec_anchor") if r.pos == "АБ-1").uncertain
    assert any(i.code == "W108" and i.sheet_no == 9 for i in doc.issues)


def test_missing_sheet(doc):
    assert any(i.code == "E110" and i.payload["target_sheet"] == 1 for i in doc.issues)


def test_detail_params(doc):
    row = next(r for t in tables(doc, 3, "details") for r in t.details if r.pos == "Д5")
    assert row.params == {"A": "1185", "B": "265", "C": "1595", "D": "395", "E": "2755", "α": "90.00", "dоп": "200"}


def test_cipher_canon(doc):
    assert doc.cipher_norm == "АГА02-03226-001-КЖ-44-РД"
    assert "АГА02-03226-001-КЖ-40-РД" in sheet(doc, 5).refs
    assert "АГА02-03226-001-КЖ-48-РД" in sheet(doc, 8).refs
    classes = {r.steel_class_raw: r.steel_class for s in doc.sheets for t in s.tables for r in t.vrs}
    assert classes["A500СЕ"] == "А500СЕ"
    assert not any(i.code == "W112" for i in doc.issues)
    assert not any(i.code == "E114" for i in doc.issues)
