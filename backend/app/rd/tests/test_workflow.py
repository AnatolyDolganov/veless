from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
import pymupdf
import pytest

from app.database import Base, get_db
from app.rd.repository import connection, pdf_path
from app.rd.router import router
from app.rd.stamp_ocr import read_general_data_stamp, tesseract_command
from app.rd.schemas import Provenance, Stamp
from app.security import current_user
from app.services.rd_album_import import source_rows, source_snapshot, work_sources

from test_golden import FLOOR_R1_SAMPLE, SAMPLE, VERTICAL_SAMPLE


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("RD_DATA_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(id=42, effective_role="engineer")
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

    def local_catalog():
        with Session(engine, autoflush=False) as db:
            yield db

    app.dependency_overrides[get_db] = local_catalog
    with TestClient(app, base_url="http://testserver/api/rd") as api:
        yield api, app
    engine.dispose()


def run_worker():
    subprocess.run([sys.executable, "-m", "app.rd.worker", "--once"], check=True, timeout=60)


def test_worker_recovers_general_data_sheet_and_reports_ocr_on_comparison(client, tmp_path, monkeypatch):
    if not tesseract_command():
        pytest.skip("Tesseract with rus and eng is required for real stamp OCR")
    api, _ = client
    sample = tmp_path / FLOOR_R1_SAMPLE.name
    with pymupdf.open(FLOOR_R1_SAMPLE) as original, pymupdf.open() as pdf:
        pdf.insert_pdf(original, from_page=1, to_page=2)
        pdf.save(sample)
    with sample.open("rb") as file:
        monkeypatch.setenv("RD_OCR_STAMPS", "0")
        rid = api.post("documents", files={"file": (sample.name, file)}).raise_for_status().json()["revision_id"]
    run_worker()
    path = f"revisions/{rid}"
    before, other = api.get(f"{path}/sheets").raise_for_status().json()
    assert (before["sheet_no"], other["sheet_no"]) == (0, 2)
    assert any(i["code"] == "E110" for i in api.get("issues", params={"revision_id": rid}).json())

    monkeypatch.setenv("RD_OCR_STAMPS", "1")
    with sample.open("rb") as file:
        api.post("documents", params={"compare": True},
                 files={"file": (sample.name, file)}).raise_for_status()
    run_worker()
    report = api.get(path).raise_for_status().json()["comparison"]["report"]
    assert report["ocr_sheets"] == [{"page_index": 0, "sheet_no": 1}]
    assert not report["changes"]
    assert api.get(f"{path}/sheets").json() == [before, other]

    api.post(f"{path}/reparse").raise_for_status()
    run_worker()
    recovered, unaffected = api.get(f"{path}/sheets").raise_for_status().json()
    assert (recovered["sheet_no"], recovered["title"], recovered["accepted"]) == (1, "Общие данные", 0)
    assert (recovered["stamp"]["prov"]["source"], recovered["stamp"]["sheets_total"]) == ("ocr", 12)
    assert unaffected["stamp"] == other["stamp"]
    assert not any(i["code"] == "E110" for i in api.get("issues", params={"revision_id": rid}).json())


def test_stamp_ocr_does_not_assign_a_sheet_from_a_different_album():
    if not (exe := tesseract_command()):
        pytest.skip("Tesseract with rus and eng is required for real stamp OCR")
    code = "АГА02-03226-001-КЖ-49-РД"
    expected = Stamp(cipher=code, cipher_norm=code, sheet_no=0, title="", prov=Provenance(page=1))
    with pymupdf.open(FLOOR_R1_SAMPLE) as pdf:
        assert read_general_data_stamp(exe, pdf[1], expected, "01") is None


def test_ocr_reads_outlined_revision_before_assigning_the_first_sheet():
    if not (exe := tesseract_command()):
        pytest.skip("Tesseract with rus and eng is required for real stamp OCR")
    sample = FLOOR_R1_SAMPLE.with_name("АГА02-03226-001-КЖ-29-РД.pdf")
    code = "АГА02-03226-001-КЖ-29-РД"
    expected = Stamp(cipher=code, cipher_norm=code, sheet_no=-5, title="", prov=Provenance(page=5))
    with pymupdf.open(sample) as pdf:
        assert read_general_data_stamp(exe, pdf[5], expected, "00") is None
        recovered = read_general_data_stamp(exe, pdf[5], expected, "01")
        assert recovered and (recovered.sheet_no, recovered.revision, recovered.sheets_total) == (1, "01", 16)


def test_import_image_only_pdf_and_verify_scanned_table_rows(client, tmp_path, monkeypatch):
    if not tesseract_command():
        pytest.skip("Tesseract with rus and eng is required for scan OCR")
    monkeypatch.setenv("RD_OCR_TABLES", "1")
    api, _ = client
    sample = tmp_path / FLOOR_R1_SAMPLE.name
    with pymupdf.open(FLOOR_R1_SAMPLE) as src, pymupdf.open() as scan:
        for index in (1, 6):
            page = src[index]
            scale = min(3, (18_000_000 / page.rect.get_area()) ** .5)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False)
            target = scan.new_page(width=page.rect.width, height=page.rect.height)
            target.insert_image(target.rect, pixmap=pix)
            assert not target.get_text().strip() and not target.get_drawings()
        scan.save(sample, deflate=True)
    with sample.open("rb") as file:
        result = api.post("documents", files={"file": (sample.name, file)}).raise_for_status().json()
    rid = result["revision_id"]
    run_worker()
    path = f"revisions/{rid}"
    assert api.get(path).raise_for_status().json()["status"] == "review"
    first, drawing = api.get(f"{path}/sheets").raise_for_status().json()
    assert (first["sheet_no"], drawing["sheet_no"]) == (1, 6)
    assert all(s["stamp"]["prov"]["source"] == "ocr" for s in (first, drawing))
    data = api.get(f"sheets/{drawing['id']}/items").raise_for_status().json()
    frames, = [t for t in data["tables"] if t["kind"] == "spec_assembly"]
    row = next(r for r in frames["rows"] if r["pos"] == "Кр2")
    assert (Decimal(str(row["qty"])), Decimal(str(row["mass_unit_kg"]))) == (73, Decimal("11.25"))
    assert row["prov"]["source"] == "ocr" and not row["verified"]
    assert not row["uncertain"]
    assert pymupdf.Rect(row["prov"]["bbox"]) in pymupdf.Rect(frames["bbox"])
    assert api.post(f"sheets/{drawing['id']}/accept").status_code == 409
    assert api.post(f"{path}/commit").status_code == 409
    for table in data["tables"]:
        for item in table["rows"]:
            api.post(f"items/{item['id']}/verify").raise_for_status()
    for sheet in (first, drawing):
        api.post(f"sheets/{sheet['id']}/accept").raise_for_status()
    api.post(f"{path}/commit").raise_for_status()
    record, source = source_snapshot(rid)
    construction, materials, _ = source_rows(source)
    planned = work_sources(record, source, materials, construction)
    assert sum(amount for _, item_id, amount in planned[frames["id"]]["parts"] if item_id == row["id"]) == 73
    assert api.get(f"{path}/export.xlsx").status_code == 200


def test_reparse_review_is_atomic_and_preserves_checked_data(client, tmp_path):
    api, app = client
    part = tmp_path / VERTICAL_SAMPLE.name
    with pymupdf.open(VERTICAL_SAMPLE) as original, pymupdf.open() as pdf:
        pdf.insert_pdf(original, from_page=2, to_page=2)
        pdf.save(part)
    rid = api.post("documents", files={"file": (part.name, part.read_bytes())}).json()["revision_id"]
    run_worker()
    path = f"revisions/{rid}"
    sheet_id = api.get(f"{path}/sheets").json()[0]["id"]
    table = api.get(f"sheets/{sheet_id}/items").json()["tables"][0]
    assert len(table["rows"]) == 15
    # Simulate an incomplete parse with one old row and an open E114.
    old_item = table["rows"][0]["id"]
    with connection(write=True) as db:
        db.execute("DELETE FROM rd_item WHERE table_id=? AND id<>?", (table["id"], old_item))
        old_issue = db.execute("""INSERT INTO rd_issue(revision_id,sheet_no,code,severity,message,payload_json)
                                 VALUES(?,2,'E114','error','Не разобрано','{}')""", (rid,)).lastrowid
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(id=44, effective_role="foreman")
    assert api.post(f"{path}/reparse").status_code == 403
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(id=42, effective_role="engineer")
    assert api.post(f"{path}/reparse").json()["status"] == "queued"
    assert api.post(f"{path}/reparse").status_code == 409
    # Failure keeps the existing result and allows another attempt.
    digest = api.get(path).json()["file_sha256"]
    saved = pdf_path(digest)
    hidden = saved.with_suffix(".saved")
    saved.rename(hidden)
    try:
        run_worker()
    finally:
        hidden.rename(saved)
    failed = api.get(path).json()
    assert (failed["status"], failed["pages_done"]) == ("review", 1)
    assert "Предыдущий результат сохранён" in failed["failure"]
    assert api.get(f"sheets/{sheet_id}/items").json()["tables"][0]["rows"] == [table["rows"][0]]
    assert any(i["code"] == "E114" for i in api.get("issues", params={"revision_id": rid}).json())
    assert api.post(f"{path}/reparse").status_code == 202
    run_worker()
    assert api.get(path).json()["status"] == "review"
    new_sheet = api.get(f"{path}/sheets").json()[0]["id"]
    rows = api.get(f"sheets/{new_sheet}/items").json()["tables"][0]["rows"]
    assert len(rows) == 15 and sum(float(r["volume_m3"]) for r in rows) == pytest.approx(152.98)
    assert api.post(f"sheets/{sheet_id}/accept").status_code == 404
    assert api.patch(f"items/{old_item}", json={"note": "Старая вкладка"}).status_code == 404
    assert api.post(f"issues/{old_issue}/resolve", json={"note": "Старая вкладка"}).status_code == 404
    assert not any(i["code"] == "E114" for i in api.get("issues", params={"revision_id": rid}).json())
    assert api.post("documents", files={"file": (part.name, part.read_bytes())}).json()["revision_id"] == rid
    assert api.patch(f"items/{rows[0]['id']}", json={"note": "Ручная правка"}).status_code == 200
    assert api.post(f"{path}/reparse").status_code == 409
    assert api.get(f"sheets/{new_sheet}/items").json()["tables"][0]["rows"][0]["note"] == "Ручная правка"
    assert api.post(f"sheets/{new_sheet}/accept").status_code == 200
    assert api.post("documents", params={"compare": True},
                    files={"file": (part.name, part.read_bytes())}).json()["revision_id"] == rid
    assert api.get(path).json()["comparison"]["status"] == "queued"
    run_worker()
    result = api.get(path).json()
    assert result["status"] == "review" and result["sheets_unaccepted"] == 0
    comparison = result["comparison"]
    assert comparison["status"] == "ready"
    change, = comparison["report"]["changes"]
    assert change["before"][0]["note"] == "Ручная правка"
    assert change["after"][0]["note"] != "Ручная правка"
    assert "errors" in comparison["report"]
    assert api.post(f"{path}/commit").status_code == 200
    content = part.read_bytes()
    upload = api.post("uploads", json={"filename": part.name, "size": len(content)}).json()
    chunk = api.put(f"uploads/{upload['upload_id']}", params={"offset": 0, "compare": True},
                    files={"file": (part.name, content)})
    assert chunk.json()["revision_id"] == rid and api.get(path).json()["comparison"]["status"] == "queued"
    run_worker()
    assert api.get(path).json()["status"] == "committed"
    assert api.get(path).json()["comparison"]["status"] == "ready"
    assert api.post(f"{path}/archive").status_code == 200
    assert api.post(f"{path}/compare").status_code == 409
    assert api.post(f"{path}/unarchive").status_code == 200
    assert api.post(f"{path}/compare").status_code == 202
    assert api.get(path).json()["comparison"]["status"] == "queued"
    run_worker()
    result = api.get(path).json()
    assert result["status"] == "committed" and result["sheets_unaccepted"] == 0
    assert result["comparison"]["status"] == "ready"
    assert result["comparison"]["report"]["changes"][0]["before"][0]["note"] == "Ручная правка"
    assert api.get(f"sheets/{new_sheet}/items").json()["tables"][0]["rows"][0]["note"] == "Ручная правка"
    with connection() as db:
        assert db.execute("SELECT count(*) FROM rd_revision").fetchone()[0] == 1
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_interrupted_reparse_preserves_review(client):
    api, _ = client
    with VERTICAL_SAMPLE.open("rb") as pdf:
        rid = api.post("documents", files={"file": (VERTICAL_SAMPLE.name, pdf)}).json()["revision_id"]
    with connection(write=True) as db:
        db.execute("UPDATE rd_revision SET status='review' WHERE id=?", (rid,))
    assert api.post(f"revisions/{rid}/reparse").status_code == 202
    with connection(write=True) as db:
        db.execute("UPDATE rd_revision SET status='parsing' WHERE id=?", (rid,))
    run_worker()
    result = api.get(f"revisions/{rid}").json()
    assert result["status"] == "review" and "Предыдущий результат сохранён" in result["failure"]
    with connection(write=True) as db:
        assert db.execute("SELECT count(*) FROM rd_reparse_job").fetchone()[0] == 0
        db.execute("UPDATE rd_revision SET status='committed' WHERE id=?", (rid,))
    assert api.post(f"revisions/{rid}/reparse").status_code == 409


@pytest.fixture
def sample_with_concrete_count(tmp_path):
    path = tmp_path / SAMPLE.name
    with pymupdf.open(SAMPLE) as pdf:
        # Sheet 2, Бм1.1: fill the empty quantity cell, leaving 8.68 m³ in the note.
        pdf[2].insert_text((3402, 124), "2", fontsize=9)
        pdf.save(path)
    return path


def test_review_publication_and_exports(client, sample_with_concrete_count):
    api, app = client
    # Authentication override represents an authenticated user; role gate still runs.
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(id=44, effective_role="foreman")
    assert api.get("documents").status_code == 403
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(id=42, effective_role="engineer")
    with sample_with_concrete_count.open("rb") as file:
        response = api.post("documents", files={"file": (SAMPLE.name, file)})
    assert response.status_code == 202
    rid = response.json()["revision_id"]
    path = f"revisions/{rid}"
    assert api.get(path).json()["status"] == "queued"
    with sample_with_concrete_count.open("rb") as file:
        assert api.post("documents", files={"file": (SAMPLE.name, file)}).json()["revision_id"] == rid
    assert not api.get(f"{path}/sheets").json()
    run_worker()
    assert api.get(path).json()["status"] == "review"
    assert api.post(f"{path}/commit").status_code == 409
    sheets = api.get(f"{path}/sheets").json()
    concrete = next(s for s in sheets if s["sheet_no"] == 2)["id"]
    image = api.get(f"sheets/{concrete}/render")
    assert image.headers["content-type"] == "image/webp" and image.content[:4] == b"RIFF"
    rows = api.get(f"sheets/{concrete}/items").json()["tables"][0]["rows"]
    assert len(rows) == 23 and rows[0]["prov"]["bbox"]
    assert (rows[0]["pos"], rows[0]["qty"], rows[0]["unit"], rows[0]["volume_m3"]) == ("Бм1.1", "2", "шт", "8.68")
    assert rows[1]["qty"] is None and rows[1]["unit"] is None
    # Simulate rows saved by the old parser, with and without a printed count.
    with connection(write=True) as db:
        db.execute("UPDATE rd_item SET payload_json=json_set(payload_json, '$.unit', 'м³') WHERE id IN (?, ?)",
                   (rows[0]["id"], rows[1]["id"]))
    assert api.get(f"sheets/{concrete}/items").json()["tables"][0]["rows"] == rows
    edited = api.patch(f"items/{rows[0]['id']}", json={"note": "=literal", "uncertain": True}).json()
    assert edited["prov"]["source"] == "manual" and edited["unit"] == "шт"
    sheet3 = next(s for s in sheets if s["sheet_no"] == 3)["id"]
    tables = api.get(f"sheets/{sheet3}/items").json()["tables"]
    vrs = next(t for t in tables if t["kind"] == "vrs")
    entry = next(r for r in vrs["vrs"] if r["diameter_mm"] == 16 and r["element_mark"] == "Пп1")
    row_url = f"tables/{vrs['id']}/vrs/{entry['id']}"
    payload = {"element_mark": "Пп1", "steel_class": "A500CE", "diameter_mm": 16, "mass_kg": "14.01"}
    assert api.patch(row_url, json=payload).json()["prov"]["source"] == "manual"
    assert any(i["code"] == "E104" for i in api.get("issues", params={"revision_id": rid}).json())
    assert api.patch(row_url, json=dict(payload, mass_kg=entry["mass_kg"])).status_code == 200
    assert not any(i["code"] == "E104" for i in api.get("issues", params={"revision_id": rid}).json())
    details = next(t for t in tables if t["kind"] == "details")
    sketch = next(r for r in details["details"] if r["pos"] == "Д5")
    assert sketch["has_image"] and sketch["sketch_bbox"][0] > sketch["prov"]["bbox"][0]
    sketch_url = f"details/{sketch['id']}/image"
    picture = api.get(sketch_url)
    assert picture.headers["content-type"] == "image/webp"
    with Image.open(BytesIO(picture.content)) as img:
        assert img.width > 100 and img.height > 40 and img.convert("L").getextrema()[0] < 150
    assert len(next(t for t in tables if t["kind"] == "spec_assembly")["rows"]) == 3
    assert api.post(f"tables/{details['id']}/details", json={
        "pos": "Д123", "variant_idx": 0, "params": {"A": "100"}
    }).json()["prov"]["source"] == "manual"
    assert api.get(f"{path}/export.xlsx", params={"order_only": "true"}).status_code == 409
    for issue in api.get("issues", params={"revision_id": rid, "severity": "error"}).json():
        assert api.post(f"issues/{issue['id']}/resolve", json={"note": "Сверено с чертежом"}).status_code == 200
    assert api.post(f"{path}/commit").status_code == 409
    for s in sheets:
        assert api.post(f"sheets/{s['id']}/accept").status_code == 200
    assert api.post(f"{path}/commit").json()["status"] == "committed"
    with connection(write=True) as db:
        db.execute("DELETE FROM rd_detail_image WHERE detail_id=?", (sketch["id"],))
    assert api.get(sketch_url).status_code == 404
    command = [sys.executable, "-m", "app.rd.worker", "--backfill-sketches", str(rid)]
    subprocess.run(command, check=True, timeout=60)
    assert api.get(sketch_url).content == picture.content
    assert "Linked 0 sketch rows" in subprocess.run(command, check=True, timeout=60, capture_output=True,
                                                   text=True).stderr
    assert api.patch(f"items/{rows[0]['id']}", json={"qty": "1"}).status_code == 409
    export = api.get(f"{path}/export.xlsx")
    book = load_workbook(BytesIO(export.content))
    assert book.sheetnames == ["Паспорт", "Бетон", "Арматура", "Муфты", "Закладные", "ВРС", "Детали", "Проблемы"]
    vrs_export = [r for r in list(book["ВРС"].values)[1:] if r[0] == 3 and r[2] == "Пп1"]
    assert {r[6] for r in vrs_export} == {None, "Итого", "Всего"}
    assert all(sum(value is not None for value in (r[5], r[7], r[8])) == 1 for r in vrs_export)
    assert [r[7] for r in vrs_export if r[7] is not None] == [
        float(r["mass_kg"]) for r in vrs["vrs"] if r["element_mark"] == "Пп1" and r["subtotal_label"] == "Всего"
    ]
    assert book["Бетон"]["V2"].value == "=literal" and book["Бетон"]["V2"].data_type == "s"
    assert tuple(book["Бетон"][c].value for c in ("M2", "R2", "S2")) == (8.68, 2, "шт")
    order = load_workbook(BytesIO(api.get(f"{path}/export.xlsx", params={"order_only": "true"}).content))
    assert order["Бетон"].max_row == book["Бетон"].max_row - 1
    assert not any(row[5] == "АБ-1" for row in order["Закладные"].values)
    with connection() as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("SELECT actor_id FROM rd_published_revision").fetchone()[0] == 42
        change = db.execute("SELECT * FROM rd_audit WHERE action='edit_item'").fetchone()
        assert change["actor_id"] == 42 and "literal" in change["after_json"] and "literal" not in change["before_json"]


def test_chunk_upload_and_revision_diff(client, tmp_path):
    api, _ = client
    # Keep real geometry; replace one stamp revision on a one-sheet sample subset.
    part = tmp_path / "part.pdf"
    revised = tmp_path / "revised.pdf"
    with pymupdf.open(SAMPLE) as original, pymupdf.open() as pdf:
        pdf.insert_pdf(original, from_page=2, to_page=2)
        pdf.save(part)
        page = pdf[0]
        old = page.search_for("РЕВИЗИЯ 00")[0]
        page.add_redact_annot(old, fill=(1, 1, 1))
        page.apply_redactions(images=0, graphics=0)
        font = Path(__file__).resolve().parents[2] / "static/fonts/DejaVuSans.ttf"
        page.insert_text((old.x0, old.y1 - 2), "РЕВИЗИЯ 01", fontname="cyr", fontfile=str(font), fontsize=9)
        pdf.save(revised)
    first = api.post("documents", files={"file": ("part.pdf", part.read_bytes())}).json()
    buf = revised.read_bytes()
    token = api.post("uploads", json={"filename": "revised.pdf", "size": len(buf)}).json()["upload_id"]
    def send(offset, contents):
        return api.put(f"uploads/{token}", params={"offset": offset}, files={"file": ("chunk.pdf", contents)})
    mid = len(buf) // 2
    assert send(mid, buf[mid:]).status_code == 409
    assert send(0, buf[:mid]).json() == {"received": mid}
    assert send(0, buf[:mid]).json() == {"received": mid}
    second = send(mid, buf[mid:]).json()
    assert second["revision_id"] != first["revision_id"]
    assert send(mid, buf[mid:]).json()["revision_id"] == second["revision_id"]
    run_worker()
    run_worker()
    base = first["revision_id"]
    rev = second["revision_id"]
    assert api.get(f"revisions/{rev}").json()["revision"] == "01"
    diff = f"revisions/{rev}/diff"
    assert api.get(diff, params={"base_id": base}).json() == []
    page_id = api.get(f"revisions/{rev}/sheets").json()[0]["id"]
    item = api.get(f"sheets/{page_id}/items").json()["tables"][0]["rows"][0]
    assert api.patch(f"items/{item['id']}", json={"volume_m3": "9.05"}).status_code == 200
    result = api.get(diff, params={"base_id": base}).json()
    assert len(result) == 1 and result[0]["after"][0]["volume_m3"] == "9.05"


def test_restore_empty_rebar_preserves_review_and_requires_new_acceptance(client, tmp_path):
    api, app = client
    original = Path(__file__).resolve().parents[4] / "АГА02-03226-001-КЖ-41-РД.pdf"
    part = tmp_path / original.name
    with pymupdf.open(original) as pdf, pymupdf.open() as single:
        single.insert_pdf(pdf, from_page=5, to_page=5)
        single.save(part)
    content = part.read_bytes()
    rid = api.post("documents", files={"file": (part.name, content)}).json()["revision_id"]
    run_worker()
    sheet_id = api.get(f"revisions/{rid}/sheets").json()[0]["id"]
    tables = api.get(f"sheets/{sheet_id}/items").json()["tables"]
    rebar = next(t for t in tables if t["kind"] == "spec_rebar")
    coupler = next(t for t in tables if t["kind"] == "spec_coupler")
    with connection(write=True) as db:
        db.execute("DELETE FROM rd_item WHERE table_id=?", (rebar["id"],))
    manual_id = coupler["rows"][0]["id"]
    assert api.patch(f"items/{manual_id}", json={"note": "Сохранить правку"}).status_code == 200
    assert api.post(f"sheets/{sheet_id}/accept").status_code == 200
    with connection(write=True) as db:
        old_issue = db.execute("""INSERT INTO rd_issue
            (revision_id,sheet_no,code,severity,message,payload_json,resolved,generated,resolution_note)
            VALUES(?,3,'E102','error','Ранее проверено','{}',1,1,'Согласовано')""", (rid,)).lastrowid
    assert api.post(f"revisions/{rid}/reparse").status_code == 409
    assert api.post("documents", params={"compare": True}, files={"file": (part.name, content)}).status_code == 202
    run_worker()
    info = api.get(f"revisions/{rid}").json()
    candidates = info["comparison"]["report"]["restore_candidates"]
    assert [(c["table_id"], len(c["rows"])) for c in candidates] == [(rebar["id"], 15)]
    endpoint = f"tables/{rebar['id']}/restore-rebar"
    # Reject a stale comparison if someone has since entered a position.
    with connection(write=True) as db:
        from app.rd.schemas import SpecRow
        from app.rd.repository import save_item
        item = SpecRow.model_validate(candidates[0]["rows"][0])
        stale_id = save_item(db, rebar["id"], 1, item)
    assert api.post(endpoint).status_code == 409
    with connection(write=True) as db:
        db.execute("DELETE FROM rd_item WHERE id=?", (stale_id,))
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(id=44, effective_role="foreman")
    assert api.post(endpoint).status_code == 403
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(id=42, effective_role="engineer")
    assert api.post(endpoint).json()["count"] == 15
    assert api.post(endpoint).status_code == 409
    result = api.get(f"sheets/{sheet_id}/items").json()["tables"]
    recovered = next(t for t in result if t["id"] == rebar["id"])
    assert len(recovered["rows"]) == 15
    assert not any(row["verified"] for row in recovered["rows"])
    assert next(r for r in recovered["rows"] if r["pos"] == "П1")["qty"] == "33626.42"
    other = next(t for t in result if t["id"] == coupler["id"])["rows"][0]
    assert other["id"] == manual_id and other["note"] == "Сохранить правку" and other["verified"]
    assert not api.get(f"revisions/{rid}/sheets").json()[0]["accepted"]
    with connection() as db:
        assert db.execute("SELECT count(*) FROM rd_audit WHERE action='restore_rebar'").fetchone()[0] == 1
        assert db.execute("SELECT resolution_note FROM rd_issue WHERE id=?", (old_issue,)).fetchone()[0] == "Согласовано"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []

    # A stale or newly generated comparison must not restore deliberately deleted rows.
    parent = next(r for r in recovered["rows"] if r["pos"] == "Кр1")
    assert api.delete(f"items/{parent['id']}").status_code == 409
    for table in result:
        for row in table["rows"]:
            if row["parent_pos"] == parent["pos"]:
                assert api.delete(f"items/{row['id']}").status_code == 204
    for row in recovered["rows"]:
        assert api.delete(f"items/{row['id']}").status_code == 204
    with connection(write=True) as db:
        db.execute("UPDATE rd_comparison SET report_json=? WHERE revision_id=?",
                   (json.dumps(info["comparison"]["report"]), rid))
    assert api.get(f"revisions/{rid}").json()["comparison"]["report"]["restore_candidates"] == []
    assert api.post(endpoint).status_code == 409
    assert api.post("documents", params={"compare": True}, files={"file": (part.name, content)}).status_code == 202
    run_worker()
    assert api.get(f"revisions/{rid}").json()["comparison"]["report"]["restore_candidates"] == []


def test_delete_review_revision_allows_reupload_and_preserves_audit(client, tmp_path):
    api, app = client
    original = Path(__file__).resolve().parents[4] / "АГА02-03226-001-КЖ-41-РД.pdf"
    part = tmp_path / "sheet.pdf"
    with pymupdf.open(original) as pdf, pymupdf.open() as single:
        single.insert_pdf(pdf, from_page=5, to_page=5)
        single.save(part)
    content = part.read_bytes()
    rid = api.post("documents", files={"file": (part.name, content)}).json()["revision_id"]
    endpoint = f"revisions/{rid}"
    assert api.delete(endpoint).status_code == 409  # queued
    run_worker()
    sheet = api.get(f"{endpoint}/sheets").json()[0]["id"]
    table = next(t for t in api.get(f"sheets/{sheet}/items").json()["tables"] if t["kind"] == "spec_rebar")
    item = table["rows"][0]["id"]
    assert api.patch(f"items/{item}", json={"note": "Правка до удаления"}).status_code == 200
    assert api.post(f"sheets/{sheet}/accept").status_code == 200
    digest = api.get(endpoint).json()["file_sha256"]
    pdf = pdf_path(digest)
    preview = pdf.with_suffix(".42.webp")
    preview.write_bytes(b"cached preview")
    with connection(write=True) as db:
        db.execute("INSERT INTO rd_upload(token,actor_id,filename,size,received,revision_id) VALUES('completed',42,?,?,?,?)",
                   (part.name, len(content), len(content), rid))
        db.execute("INSERT INTO rd_comparison(revision_id,status) VALUES(?,'queued')", (rid,))
    assert api.delete(endpoint).status_code == 409
    with connection(write=True) as db:
        db.execute("UPDATE rd_comparison SET status='ready',report_json='{}' WHERE revision_id=?", (rid,))
        db.execute("UPDATE rd_revision SET status='committed' WHERE id=?", (rid,))
    assert api.delete(endpoint).status_code == 409
    with connection(write=True) as db:
        db.execute("UPDATE rd_revision SET status='review' WHERE id=?", (rid,))
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(id=44, effective_role="foreman")
    assert api.delete(endpoint).status_code == 403
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(id=42, effective_role="engineer")
    assert api.delete(endpoint).json() == {"deleted": True, "files_removed": True}
    assert api.get(endpoint).status_code == 404
    assert not pdf.exists() and not preview.exists()
    with connection() as db:
        import json
        archived = db.execute("SELECT * FROM rd_deleted_revision WHERE revision_id=?", (rid,)).fetchone()
        assert archived["deleted_by"] == 42 and archived["file_sha256"] == digest
        assert {event["action"] for event in json.loads(archived["audit_json"])} >= {"edit_item", "accept_sheet"}
        assert db.execute("SELECT count(*) FROM rd_upload WHERE token='completed'").fetchone()[0] == 0
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        db.execute("INSERT INTO rd_fts(rd_fts) VALUES('integrity-check')")
    new_id = api.post("documents", files={"file": (part.name, content)}).json()["revision_id"]
    assert new_id > rid and pdf.exists()
    run_worker()
    assert api.get(f"sheets/{sheet}/items").status_code == 404
    assert api.patch(f"items/{item}", json={"note": "Старый запрос"}).status_code == 404
    assert api.get(f"revisions/{new_id}").json()["status"] == "review"


def test_delete_reports_file_cleanup_failure(client, tmp_path, monkeypatch):
    api, _ = client
    payload = b"%PDF-1.4\n"
    rid = api.post("documents", files={"file": ("incomplete.pdf", payload)}).json()["revision_id"]
    with connection(write=True) as db:
        db.execute("UPDATE rd_revision SET status='failed' WHERE id=?", (rid,))
    unlink = Path.unlink

    def reject_pdf(self, *args, **kwargs):
        if self.suffix == ".pdf":
            raise PermissionError("injected")
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", reject_pdf)
    assert api.delete(f"revisions/{rid}").json() == {"deleted": True, "files_removed": False}
    assert api.get(f"revisions/{rid}").status_code == 404


def test_delete_does_not_remove_pdf_if_reuploaded_during_cleanup(client, monkeypatch):
    from contextlib import contextmanager
    from app.rd import repository as rd

    api, _ = client
    content = b"%PDF-1.4\n"
    rid = api.post("documents", files={"file": ("test.pdf", content)}).json()["revision_id"]
    digest = api.get(f"revisions/{rid}").json()["file_sha256"]
    with connection(write=True) as db:
        db.execute("UPDATE rd_revision SET status='failed' WHERE id=?", (rid,))
    original = rd.connection
    calls = 0
    new_ids = []

    @contextmanager
    def interleave(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            new_ids.append(api.post("documents", files={"file": ("test.pdf", content)}).json()["revision_id"])
        with original(*args, **kwargs) as db:
            yield db

    monkeypatch.setattr(rd, "connection", interleave)
    assert api.delete(f"revisions/{rid}").json()["deleted"]
    assert new_ids[0] > rid
    assert pdf_path(digest).read_bytes() == content


def test_reparse_draft_can_be_edited_and_published_without_replacing_source(client, tmp_path):
    api, _ = client
    source = next(Path(__file__).resolve().parents[4].glob("*45-РД*.pdf"))
    with pymupdf.open(source) as original, pymupdf.open() as sample:
        sample.insert_pdf(original, from_page=2, to_page=2)
        content = sample.tobytes()
    files = {"file": ("sample.pdf", content)}
    original_id = api.post("documents", files=files).json()["revision_id"]
    run_worker()

    def sheet_and_item(revision_id):
        sheet, = api.get(f"revisions/{revision_id}/sheets").json()
        row = api.get(f"sheets/{sheet['id']}/items").json()["tables"][0]["rows"][0]
        return sheet, row

    original_sheet, original_row = sheet_and_item(original_id)
    assert api.patch(f"items/{original_row['id']}", json={"note": "Исходная правка"}).status_code == 200
    assert api.post(f"sheets/{original_sheet['id']}/accept").status_code == 200
    assert api.post(f"revisions/{original_id}/commit").status_code == 200
    path = f"revisions/{original_id}/reparse-draft"
    draft_id = api.post(path).json()["revision_id"]
    assert draft_id != original_id
    assert api.post(path).json()["revision_id"] == draft_id
    assert api.post("documents", files=files).json()["revision_id"] == original_id
    run_worker()

    draft, row = sheet_and_item(draft_id)
    assert not draft["accepted"]
    assert api.post(f"revisions/{draft_id}/commit").status_code == 409
    assert api.patch(f"items/{row['id']}", json={"note": "Новая правка"}).status_code == 200
    table_id = api.get(f"sheets/{draft['id']}/items").json()["tables"][0]["id"]
    added = api.post(f"tables/{table_id}/items", json={"pos": "К99", "name": "Дополнение", "volume_m3": "1"})
    assert added.status_code == 201, added.text
    assert api.post(f"sheets/{draft['id']}/accept").status_code == 200
    assert api.post(f"revisions/{draft_id}/commit").status_code == 200
    assert sheet_and_item(original_id)[1]["note"] == "Исходная правка"
    assert sheet_and_item(draft_id)[1]["note"] == "Новая правка"
    with connection() as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_delete_review_rows_keeps_audit_and_reopens_sheet(client):
    api, app = client
    with SAMPLE.open("rb") as file:
        rid = api.post("documents", files={"file": (SAMPLE.name, file)}).json()["revision_id"]
    run_worker()
    sid = next(s["id"] for s in api.get(f"revisions/{rid}/sheets").json() if s["sheet_no"] == 3)
    url = f"sheets/{sid}/items"
    tables = api.get(url).json()["tables"]
    spec = next(t for t in tables if t["kind"] == "spec_rebar")
    vrs = next(t for t in tables if t["kind"] == "vrs")
    details = next(t for t in tables if t["kind"] == "details")
    added = api.post(f"tables/{spec['id']}/items", json={"pos": "Тест", "name": "Удаляемая позиция",
                                                        "qty": "2", "mass_unit_kg": "3", "mass_total_kg": "5"})
    assert added.status_code == 201
    item = added.json()["id"]
    assert any(i["code"] == "E102" and i["pos"] == "Тест"
               for i in api.get("issues", params={"revision_id": rid}).json())
    child = api.post(f"tables/{spec['id']}/items", json={"pos": "Деталь", "name": "Деталь",
                                                       "parent_pos": "Тест"})
    assert child.status_code == 201
    assert api.delete(f"items/{item}").status_code == 409
    assert api.delete(f"items/{child.json()['id']}").status_code == 204
    assert api.post(f"sheets/{sid}/accept").status_code == 200
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(id=43, effective_role="foreman")
    assert api.delete(f"items/{item}").status_code == 403
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(id=42, effective_role="engineer")
    assert api.delete(f"items/{item}").status_code == 204
    assert api.delete(f"items/{item}").status_code == 404
    assert not next(s["accepted"] for s in api.get(f"revisions/{rid}/sheets").json() if s["id"] == sid)
    assert not any(i["pos"] == "Тест" for i in api.get("issues", params={"revision_id": rid}).json())

    total = next(r for r in vrs["vrs"] if r["subtotal_label"] == "Всего")
    assert api.delete(f"tables/{details['id']}/vrs/{total['id']}").status_code == 422
    assert api.delete(f"tables/{vrs['id']}/vrs/{total['id']}").status_code == 204
    detail = details["details"][0]
    assert api.delete(f"tables/{details['id']}/details/{detail['id']}").status_code == 204
    with connection(write=True) as db:
        history = {r["action"]: json.loads(r["before_json"]) for r in db.execute(
            "SELECT action,before_json FROM rd_audit WHERE revision_id=? AND action LIKE 'delete_%' ORDER BY id", (rid,))}
        assert history["delete_item"]["name"] == "Удаляемая позиция"
        assert history["delete_vrs"]["subtotal_label"] == "Всего"
        assert history["delete_detail"]["pos"] == detail["pos"]
        assert not db.execute("SELECT 1 FROM rd_detail_image WHERE detail_id=?", (detail["id"],)).fetchone()
        db.execute("UPDATE rd_revision SET status='committed' WHERE id=?", (rid,))
    updated = {t["id"]: t for t in api.get(url).json()["tables"]}
    assert len(updated[spec["id"]]["rows"]) == len(spec["rows"])
    assert len(updated[details["id"]]["details"]) == len(details["details"]) - 1
    remaining = updated[vrs["id"]]["vrs"]
    assert any(r["element_mark"] == total["element_mark"] for r in remaining)
    assert all(r["declared_total"] is None for r in remaining if r["element_mark"] == total["element_mark"])
    assert api.delete(f"items/{spec['rows'][0]['id']}").status_code == 409
