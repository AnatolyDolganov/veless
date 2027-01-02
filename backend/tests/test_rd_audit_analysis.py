"""Самодостаточные тесты «Проверки РД»: дедупликация, изоляция от импорта, сводный анализ.

Не требуют архивных PDF из корня репозитория — используют синтетические Document и пакеты байт.
"""
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.rd import analysis as rd_analysis
from app.rd import repository as rd
from app.rd import worker
from app.rd.router import router
from app.rd.schemas import (
    DetailSketch, Document, Group, Issue, Provenance, Severity, Sheet, SpecRow,
    Stamp, Source, Table, TableKind, VrsRow,
)
from app.rd.uploads import enqueue
from app.security import current_user


def _pdf_bytes(tag: bytes = b"v1") -> bytes:
    return b"%PDF-1.4\n% synthetic test stream " + tag + b"\n%%EOF\n"


def _seed_enqueue(tmp_path, monkeypatch, data: bytes, purpose="audit", compare=False):
    monkeypatch.setenv("RD_DATA_DIR", str(tmp_path / "rd"))
    rd.initialize(rd.root())
    incoming = tmp_path / f"incoming-{tag_hash(data)}-{purpose}.pdf"
    incoming.write_bytes(data)
    with rd.connection(write=True) as db:
        return enqueue(db, incoming, "sample.pdf", compare=compare, purpose=purpose)


def tag_hash(data: bytes) -> str:
    return str(abs(hash(data)))


def test_upload_dedup_by_purpose_and_no_repeat_comparison(tmp_path, monkeypatch):
    content = _pdf_bytes(b"same")
    first = _seed_enqueue(tmp_path, monkeypatch, content, purpose="audit", compare=True)
    assert first["duplicate"] is False and first["status"] == "queued"
    rid = first["revision_id"]

    # Повторная загрузка того же файла на «Проверку РД» — без сравнения и без повторного разбора.
    with rd.connection(write=True) as db:
        db.execute("UPDATE rd_revision SET status='review' WHERE id=?", (rid,))
    second = _seed_enqueue(tmp_path, monkeypatch, content, purpose="audit", compare=True)
    assert second["duplicate"] is True and second["revision_id"] == rid and second["status"] == "review"
    with rd.connection() as db:
        assert db.execute("SELECT count(*) FROM rd_comparison").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM rd_revision").fetchone()[0] == 1

    # В «Импорт РД (PDF)» тот же физический файл может попасть отдельной ревизией импорта.
    imported = _seed_enqueue(tmp_path, monkeypatch, content, purpose="import")
    assert imported["duplicate"] is False and imported["revision_id"] != rid

    # Упавшая ревизия при повторной загрузке ставится в очередь заново, а не зависает в failed.
    with rd.connection(write=True) as db:
        db.execute("UPDATE rd_revision SET status='failed', failure='boom' WHERE id=?", (rid,))
    retry = _seed_enqueue(tmp_path, monkeypatch, content, purpose="audit")
    assert retry["status"] == "queued" and retry["requeued"] is True


def _doc_for_persist(sha: str) -> Document:
    stamp = Stamp(cipher="ТЕСТ-КЖ-1", cipher_norm="ТЕСТ-КЖ-1", sheet_no=1, title="Армирование стен",
                  revision="00", prov=Provenance(page=0, source=Source.rule, confidence=1))
    row = SpecRow(pos="К1", name="Стена", group=Group.monolith, qty=Decimal("2"),
                  volume_m3=Decimal("4.25"), concrete_class="В30",
                  volume_basis="per_unit", volume_total_m3=Decimal("8.50"),
                  prov=Provenance(page=0, source=Source.rule))
    vrs = VrsRow(element_mark="Д-1", steel_class="А500С", diameter_mm=12, mass_kg=Decimal("150.00"),
                 prov=Provenance(page=0, source=Source.rule))
    vrs_sub = VrsRow(element_mark="Д-1", steel_class="А500С", mass_kg=Decimal("150.00"),
                     is_subtotal=True, subtotal_label="Итого", prov=Provenance(page=0, source=Source.rule))
    table = Table(kind=TableKind.spec_concrete, title_raw="Спецификация бетона",
                  prov=Provenance(page=0, bbox=(10, 10, 200, 100), source=Source.rule), rows=[row])
    sheet = Sheet(sheet_no=1, page_index=0, width_pt=842, height_pt=595, stamp=stamp,
                  tables=[table, Table(kind=TableKind.vrs, title_raw="Ведомость расхода стали",
                                       prov=Provenance(page=0, bbox=(10, 110, 200, 180), source=Source.rule),
                                       vrs=[vrs, vrs_sub])])
    doc = Document(file_sha256=sha, filename="sample.pdf", cipher_norm="ТЕСТ-КЖ-1", revision="00",
                   sheets=[sheet])
    doc.issues.append(Issue(code="W108", severity=Severity.warning, message="Проверить примечание",
                            sheet_no=1, pos="К1", payload={}))
    return doc


def _api_client(tmp_path, monkeypatch):
    monkeypatch.setenv("RD_DATA_DIR", str(tmp_path / "rd-api"))
    path = rd.root()
    rd.initialize(path)
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(id=7, effective_role="engineer")
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

    def local_catalog():
        with Session(engine, autoflush=False) as db:
            yield db

    app.dependency_overrides[get_db] = local_catalog
    return TestClient(app, base_url="http://testserver/api/rd")


def test_analysis_totals_and_cache_only_recomputes_on_change(tmp_path, monkeypatch):
    api = _api_client(tmp_path, monkeypatch)
    sha = "a" * 64
    with rd.connection(write=True) as db:
        rid = db.execute("INSERT INTO rd_revision(filename,file_sha256,purpose,status) VALUES ('sample.pdf',?,'audit','review')",
                         (sha,)).lastrowid
        doc = _doc_for_persist(sha)
        rd.persist(db, rid, doc)
        data = rd_analysis.build_for_revision(db, rid, sha)
        db.execute("UPDATE rd_revision SET analysis_json=?,analysis_data_hash=? WHERE id=?",
                   (rd.dumps(data), data["data_hash"], rid))

    # Бетон: группа «Материалы» (справочно) не должна попадать в сумму объёма, подитог ВРС не задваивается.
    assert data["overview"]["concrete_total_m3"] == 8.5
    assert data["overview"]["vrs_total_kg"] == 150.0
    assert data["overview"]["summary_tables_count"] == 1
    assert data["overview"]["fragmentary_tables_count"] == 1
    checks = {c["code"]: c["status"] for c in data["checks"]}
    assert checks["concrete_volume_basis"] == "ok"
    assert checks["vrs_subtotals"] == "ok"

    first = api.post(f"revisions/{rid}/analyze").raise_for_status().json()
    assert first["cached"] is True
    assert first["analysis"]["generated_at"] == data["generated_at"]

    # Меняем инженерные данные позиции напрямую — хэш меняется, анализ становится stale и пересчитывается.
    with rd.connection(write=True) as db:
        item = db.execute("SELECT id,payload_json FROM rd_item LIMIT 1").fetchone()
        import json
        payload = json.loads(item["payload_json"])
        payload["volume_total_m3"] = "17.00"
        db.execute("UPDATE rd_item SET payload_json=? WHERE id=?", (json.dumps(payload), item["id"]))
    info = api.get(f"revisions/{rid}").raise_for_status().json()
    assert info["analysis_stale"] is True
    second = api.post(f"revisions/{rid}/analyze").raise_for_status().json()
    assert second["cached"] is False
    assert second["analysis"]["overview"]["concrete_total_m3"] == 17.0
    assert api.get(f"revisions/{rid}").json()["analysis_stale"] is False

    # Список документов страницы фильтруется по purpose='audit' — чужие ревизии импорта не попадают.
    with rd.connection(write=True) as db:
        db.execute("INSERT INTO rd_revision(filename,file_sha256,purpose,status) VALUES ('other.pdf',?,'import','review')",
                   ("b" * 64,))
    listed = api.get("documents", params={"purpose": "audit"}).raise_for_status().json()
    assert [r["id"] for r in listed] == [rid]


def test_llm_remark_sanitization_and_dedup():
    payload = {"cipher_norm": "X", "revision": "00", "sheets": []}
    llm = {
        "summary_text": "  Краткое резюме.  ",
        "remarks": [
            {"severity": "critical", "category": "unknown", "basis": "guess", "text": "Проверить узел", "page_index": -5},
            {"severity": "warning", "category": "gost", "basis": "to_verify", "text": "Проверить узел", "page_index": 1},
            {"severity": "info", "category": "data", "basis": "verified_pdf", "text": "   "},
        ],
        "recommendations": ["Сверить штампы", "", 123],
    }
    data = rd_analysis.build_analysis(payload, [], file_sha256="c" * 64, llm_analysis=llm)
    assert data["mode"] == "ai+program"
    # Первая замечание с некорректными severity/basis нормализована, дубль по (sheet_no, text) объединён.
    texts = [r["text"] for r in data["remarks"]]
    assert texts.count("Проверить узел") == 1
    first = next(r for r in data["remarks"] if r["text"] == "Проверить узел")
    assert first["severity"] == "warning" and first["basis"] == "to_verify"
    assert data["recommendations"] == ["Сверить штампы"]


def test_worker_audit_stores_analysis_and_does_not_rerun_for_same_pdf(tmp_path, monkeypatch):
    monkeypatch.setenv("RD_DATA_DIR", str(tmp_path / "rd-worker"))
    rd.initialize(rd.root())
    import hashlib
    content = _pdf_bytes(b"worker")
    sha = hashlib.sha256(content).hexdigest()
    target = rd.pdf_path(sha)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    incoming = tmp_path / "in.pdf"
    incoming.write_bytes(target.read_bytes())
    with rd.connection(write=True) as db:
        enq = enqueue(db, incoming, "worker-sample.pdf", purpose="audit")
        rid = enq["revision_id"]

    doc = _doc_for_persist(sha)
    calls = []

    def fake_audit(source, **kwargs):
        calls.append(str(source))
        return doc, {"summary_text": "Заключение ИИ-агента по тестовому альбому.",
                     "remarks": [{"severity": "warning", "category": "drawing", "basis": "verified_pdf",
                                  "sheet_no": 1, "page_index": 0, "text": "Сверить защитный слой стен."}]}

    monkeypatch.setattr(worker.ai_parser, "try_parse_audit", fake_audit)
    assert worker.run_next() is True
    assert calls == [str(target)]
    with rd.connection() as db:
        row = db.execute("SELECT status,analysis_json,analysis_data_hash,parsed_at FROM rd_revision WHERE id=?",
                         (rid,)).fetchone()
    assert row["status"] == "review" and row["analysis_json"]
    import json
    saved = json.loads(row["analysis_json"])
    assert saved["llm_used"] is True and saved["mode"] == "ai+program"
    assert saved["summary_text"] == "Заключение ИИ-агента по тестовому альбому."
    assert saved["remarks"][0]["text"] == "Сверить защитный слой стен."

    # Повторная загрузка того же PDF — в очередь не встаёт, run_next больше ничего не выполняет.
    with rd.connection(write=True) as db:
        repeat = enqueue(db, incoming, "worker-sample.pdf", purpose="audit")
    assert repeat["duplicate"] is True and repeat["revision_id"] == rid
    assert worker.run_next() is False
    assert len(calls) == 1


def test_concrete_reference_from_vrs_and_issue_locations(tmp_path, monkeypatch):
    monkeypatch.setenv("RD_DATA_DIR", str(tmp_path / "rd-ref"))
    rd.initialize(rd.root())
    sha = "c" * 64
    concrete_rows = [
        SpecRow(pos="ЛК-1", name="Объём бетона по ведомости стали", group=Group.materials,
                unit="м³", volume_m3=Decimal("39.47"), prov=Provenance(page=3)),
        SpecRow(pos="ЛК-2", name="Объём бетона по ведомости стали", group=Group.materials,
                unit="м³", volume_m3=Decimal("27.10"), prov=Provenance(page=3)),
        # Повтор той же марки и объёма на другой странице не должен задваивать итог.
        SpecRow(pos="ЛК-1", name="Объём бетона по ведомости стали", group=Group.materials,
                unit="м³", volume_m3=Decimal("39.47"), prov=Provenance(page=4)),
    ]
    sheet_vrs = Sheet(sheet_no=-3, page_index=3, width_pt=842, height_pt=595,
                      stamp=Stamp(cipher="ТЕСТ-1", cipher_norm="ТЕСТ-1", sheet_no=-3,
                                  sheet_label="Ведомость расхода муфт", title="Ведомость стали",
                                  prov=Provenance(page=3)),
                      tables=[Table(kind=TableKind.vrs, title_raw="Ведомость расхода стали",
                                    prov=Provenance(page=3), rows=concrete_rows)])
    sheet_frac = Sheet(sheet_no=-11, page_index=11, width_pt=842, height_pt=595,
                       stamp=Stamp(cipher="ТЕСТ-1", cipher_norm="ТЕСТ-1", sheet_no=-11,
                                   sheet_label="3.6", title="Лестница ЛК-2. Опалубка",
                                   prov=Provenance(page=11)))
    doc = Document(file_sha256=sha, filename="ref.pdf", cipher_norm="ТЕСТ-1", revision="02",
                   sheets=[sheet_vrs, sheet_frac])
    doc.issues.append(Issue(code="W105", severity=Severity.warning, message="Сверить итог",
                            sheet_no=-3, pos="ЛК-1", payload={"bbox": [1, 2, 3, 4]}))
    doc.issues.append(Issue(code="E114", severity=Severity.error, message="Сверить штамп",
                            sheet_no=-11, payload={}))

    with rd.connection(write=True) as db:
        rid = db.execute("INSERT INTO rd_revision(filename,file_sha256,purpose,status) VALUES ('ref.pdf',?,'audit','review')",
                         (sha,)).lastrowid
        rd.persist(db, rid, doc)
        enriched = rd.issues(db, rid)
        data = rd_analysis.build_for_revision(db, rid, sha)
        raw_w105 = db.execute("SELECT payload_json FROM rd_issue WHERE code='W105'").fetchone()["payload_json"]

    ov = data["overview"]
    assert ov["concrete_source"] == "vrs_materials"
    assert ov["concrete_total_m3"] == 66.57
    assert ov["concrete_reference_total_m3"] == 66.57
    assert len(ov["concrete_reference_items"]) == 2
    assert {i["pos"] for i in ov["concrete_reference_items"]} == {"ЛК-1", "ЛК-2"}
    assert ov["concrete_reference_items"][0]["page_index"] == 3
    checks = {c["code"]: c for c in data["checks"]}
    assert checks["concrete_volume_basis"]["status"] == "warning"
    assert "66.57" in checks["concrete_volume_basis"]["detail"]
    assert data["version"] == rd_analysis.ANALYSIS_VERSION

    w105 = next(i for i in enriched if i["code"] == "W105")
    assert w105["page_index"] == 3 and w105["payload"]["page_index"] == 3
    assert w105["sheet_label"] is None  # «Ведомость расхода муфт» — не номер листа
    e114 = next(i for i in enriched if i["code"] == "E114")
    assert e114["page_index"] == 11 and e114["sheet_label"] == "3.6" and e114["payload"]["page_index"] == 11
    # Обогащение в памяти не перезаписывает исходный payload_json в SQLite.
    assert "page_index" not in __import__("json").loads(raw_w105)
    assert checks["stamp_identity"]["status"] == "error" and "E114" in checks["stamp_identity"]["detail"]


def test_analyze_recalc_preserves_prior_llm_analysis(tmp_path, monkeypatch):
    api = _api_client(tmp_path, monkeypatch)
    sha = "d" * 64
    with rd.connection(write=True) as db:
        rid = db.execute("INSERT INTO rd_revision(filename,file_sha256,purpose,status) VALUES ('llm.pdf',?,'audit','review')",
                         (sha,)).lastrowid
        doc = _doc_for_persist(sha)
        rd.persist(db, rid, doc)
        data = rd_analysis.build_for_revision(db, rid, sha, llm_analysis={
            "summary_text": "Заключение ИИ: альбом требует сверки класса бетона.",
            "remarks": [{"severity": "warning", "category": "drawing", "basis": "verified_pdf",
                         "sheet_no": 1, "page_index": 0, "text": "Уточнить защитный слой стен."}],
            "recommendations": ["Сверить лист общих данных"],
        }, mode="ai+program")
        db.execute("UPDATE rd_revision SET analysis_json=?,analysis_data_hash=? WHERE id=?",
                   (rd.dumps(data), "0" * 64, rid))

    resp = api.post(f"revisions/{rid}/analyze").raise_for_status().json()
    assert resp["cached"] is False
    analysis = resp["analysis"]
    assert analysis["llm_used"] is True and analysis["mode"] == "ai+program"
    assert analysis["summary_text"] == "Заключение ИИ: альбом требует сверки класса бетона."
    assert any(r["text"] == "Уточнить защитный слой стен." for r in analysis["remarks"])
    assert analysis["recommendations"] == ["Сверить лист общих данных"]
