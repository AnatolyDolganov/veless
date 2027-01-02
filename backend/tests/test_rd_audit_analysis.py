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
