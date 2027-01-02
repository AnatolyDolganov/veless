from hashlib import sha256

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pymupdf
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import AccessRole, AiBridgeProposal, DrawingAlbum, Site, User, WorkLocation
from app.rd import ai_parser, bridge_client, repository as rd_repo
from app.rd.normalize import canon_cipher
from app.rd.schemas import Provenance, Sheet, Source, SpecRow, Stamp, Table, TableKind
from app.rd.router import router as rd_router
from app.routers.work_places import router as wp_router, sanitize_bridge_options
from app.security import create_token


def make_pdf(tmp_path, pages=2):
    path = tmp_path / "sample.pdf"
    pdf = pymupdf.open()
    for i in range(pages):
        page = pdf.new_page(width=595, height=842)
        page.insert_text((50, 60), f"Тестовый лист {i + 1}")
    pdf.save(path)
    pdf.close()
    content = path.read_bytes()
    return path, content, sha256(content).hexdigest()


def valid_agent_payload(digest, pages=2):
    sheets = []
    for i in range(pages):
        prov = Provenance(page=i, bbox=[20, 700, 300, 790], source=Source.llm, confidence=0.8, raw="stamp")
        row_prov = Provenance(page=i, bbox=[30, 100, 400, 120], source=Source.llm, confidence=0.85, raw="row")
        table = Table(kind=TableKind.spec_rebar, title_raw="Спецификация", prov=row_prov, rows=[
            SpecRow(pos="1", name="Арматура A500C", diameter_mm=12, length_mm=6000, qty=4, prov=row_prov)
        ])
        sheets.append(Sheet(
            sheet_no=i + 1, page_index=i, width_pt=595, height_pt=842,
            stamp=Stamp(cipher="АГА-ТЕСТ-КЖ", cipher_norm=canon_cipher("АГА-ТЕСТ-КЖ"),
                        sheet_no=i + 1, title="Тестовый альбом", revision="00", prov=prov),
            tables=[table],
        ))
    return {"file_sha256": digest, "cipher_norm": canon_cipher("АГА-ТЕСТ-КЖ"), "revision": "00",
            "sheets": [s.model_dump(mode="json") for s in sheets]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("RD_DATA_DIR", str(tmp_path))
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Site(id=1, name="Тестовая площадка"))
        db.add(DrawingAlbum(id=1, site_id=1, code="КЖ-1", name="Тестовый альбом"))
        db.add(WorkLocation(id=7, site_id=1, name="Ось 1-4", code="L7", is_active=True))
        db.add(WorkLocation(id=8, site_id=1, name="Неактивная", code="L8", is_active=False))
        for i, role in enumerate(("engineer", "admin", "observer"), 1):
            db.add(AccessRole(code=role, title=role, permissions=[], page_modes={}, base_role=None))
            db.add(User(id=i, username=role, full_name=role, password_hash="unused", role=role))
        db.commit()

    app = FastAPI()
    app.include_router(rd_router, prefix="/api")
    app.include_router(wp_router, prefix="/api")

    def local_db():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = local_db
    with TestClient(app) as client:
        yield client, engine, tmp_path
    engine.dispose()


def headers(role="admin"):
    uid = {"engineer": 1, "admin": 2, "observer": 3}[role]
    return {"Authorization": f"Bearer {create_token(uid, role, role, 0)}"}


def enable_bridge_in_db(tmp_path, token="secret-token-1"):
    path = tmp_path
    rd_repo.initialize(path)
    with rd_repo.connection(path, write=True) as db:
        rd_repo.save_bridge_settings(db, {
            "enabled": True, "url": "https://bridge.example.test", "token": token,
            "timeout_seconds": 1200, "proposal_timeout_seconds": 600,
        })


def test_bridge_settings_url_validator():
    assert bridge_client.BridgeSettings(url="https://bridge.example.test:8443/").url == "https://bridge.example.test:8443"
    assert bridge_client.BridgeSettings(url="http://127.0.0.1:9999").url == "http://127.0.0.1:9999"
    assert bridge_client.BridgeSettings().url == ""
    for bad in ("https://u:p@bridge.example.test", "http://bridge.test?x=1", "http://bridge.test/#a",
                "ftp://bridge.test", "http://bridge.test/api", "not-a-url"):
        with pytest.raises(ValueError):
            bridge_client.BridgeSettings(url=bad)
    assert bridge_client.BridgeSettings(url="https://bridge.test", token="t").complete
    assert not bridge_client.BridgeSettings(url="https://bridge.test").complete


def test_bridge_settings_admin_endpoints_and_token_masking(env):
    client, engine, tmp_path = env
    url = "/api/rd/ai-bridge/settings"
    assert client.get(url).status_code in (401, 403)
    assert client.get(url, headers=headers("engineer")).status_code in (401, 403)

    r = client.get(url, headers=headers("admin"))
    assert r.status_code == 200
    assert r.json()["enabled"] is False and r.json()["has_token"] is False and "token" not in r.json()

    r = client.put(url, headers=headers("admin"), json={"enabled": True, "url": "", "token": "x"})
    assert r.status_code == 422
    r = client.put(url, headers=headers("admin"), json={"url": "https://user:pw@bridge.test", "token": "x"})
    assert r.status_code == 422

    r = client.put(url, headers=headers("admin"), json={
        "enabled": True, "url": "https://bridge.example.test:8443/", "token": "secret-token-1",
        "timeout_seconds": 1400, "proposal_timeout_seconds": 800,
    })
    assert r.status_code == 200
    body = r.json()
    assert body["url"] == "https://bridge.example.test:8443" and body["has_token"] is True
    assert "secret-token-1" not in r.text and "token" not in body

    # token=None сохраняет ранее заданный токен
    r = client.put(url, headers=headers("admin"), json={
        "enabled": True, "url": "https://bridge.example.test:8443", "token": None, "timeout_seconds": 1300,
    })
    assert r.status_code == 200 and r.json()["timeout_seconds"] == 1300
    rd_repo.initialize(tmp_path)
    with rd_repo.connection(tmp_path) as db:
        saved = rd_repo.bridge_settings(db)
    assert saved["token"] == "secret-token-1" and saved["timeout_seconds"] == 1300

    # проверка соединения без утечки токена в ошибках
    monkey_target = bridge_client.check_health
    original = monkey_target
    try:
        bridge_client.check_health = lambda settings, timeout=5.0: (_ for _ in ()).throw(bridge_client.BridgeClientError("Мост недоступен по сети"))
        r = client.post(url + "/check", headers=headers("admin"))
        assert r.status_code == 200 and r.json()["ready"] is False and "secret-token-1" not in r.text
        bridge_client.check_health = lambda settings, timeout=5.0: {"status": "ready"}
        r = client.post(url + "/check", headers=headers("admin"))
        assert r.status_code == 200 and r.json()["ready"] is True
    finally:
        bridge_client.check_health = original


def test_bridge_client_parse_pdf_contract():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["token"] = request.headers.get("x-bridge-token")
        captured["ctype"] = request.headers.get("content-type")
        return httpx.Response(200, json={"file_sha256": "a" * 64, "cipher_norm": "X", "revision": "00", "sheets": []})

    settings = bridge_client.BridgeSettings(enabled=True, url="https://bridge.test", token="secret-token-1", timeout_seconds=60)
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        out = bridge_client.parse_pdf(settings, source_path=__file__, filename="a.pdf", digest="a" * 64, client=http)
    assert '"sheets":[]' in out.replace(" ", "")
    assert captured["url"] == "https://bridge.test/v1/parse"
    assert captured["token"] == "secret-token-1"
    assert captured["ctype"].startswith("multipart/form-data")

    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(502, json={"detail": "bad"}))) as http:
        with pytest.raises(bridge_client.BridgeClientError):
            bridge_client.parse_pdf(settings, source_path=__file__, filename="a.pdf", digest="a" * 64, client=http)


def test_try_parse_bridge_success_and_fallback(tmp_path, monkeypatch):
    path, content, digest = make_pdf(tmp_path, pages=2)
    payload = valid_agent_payload(digest, pages=2)
    bs = bridge_client.BridgeSettings(enabled=True, url="https://bridge.test", token="secret-token-1")
    rendered = []

    monkeypatch.setattr(bridge_client, "parse_pdf", lambda *a, **k: __import__("json").dumps(payload))
    doc = ai_parser.try_parse(path, filename="sample.pdf", digest=digest,
                              settings={"enabled": False}, progress=lambda d, t: None,
                              render=lambda page, idx, sh: rendered.append(idx), bridge_settings=bs)
    assert doc is not None and len(doc.sheets) == 2 and rendered == [0, 1]

    # При ошибке сети/моста -> None (фолбэк штатного парсера в worker)
    def fail(*a, **k):
        raise bridge_client.BridgeClientError("HTTP 502")
    monkeypatch.setattr(bridge_client, "parse_pdf", fail)
    assert ai_parser.try_parse(path, filename="sample.pdf", digest=digest,
                               settings={"enabled": False}, progress=lambda d, t: None,
                               render=lambda *a: None, bridge_settings=bs) is None

    # Битый JSON / нарушение review_document -> None
    monkeypatch.setattr(bridge_client, "parse_pdf", lambda *a, **k: '{"broken": true}')
    assert ai_parser.try_parse(path, filename="sample.pdf", digest=digest,
                               settings={"enabled": False}, progress=lambda d, t: None,
                               render=lambda *a: None, bridge_settings=bs) is None


def test_sanitize_bridge_options_pure():
    work_opts = {
        "works": [{"id": 11}, {"id": 12}],
        "sources": [{"id": 101, "work_ids": [11, 12]}, {"id": 102, "work_ids": [12]}],
    }
    suggested = {
        "concrete_work_id": 999, "rebar_work_id": 11, "default_location_id": 555,
        "work_bindings": {"101": [11, 999, 11], "999": [11], "102": "bad"},
        "replace_existing": True,
    }
    out = sanitize_bridge_options(suggested, work_opts, {7})
    assert out["concrete_work_id"] is None and out["rebar_work_id"] == 11
    assert out["default_location_id"] is None
    assert out["work_bindings"] == {"101": [11]}
    assert "replace_existing" not in out


def test_ai_proposal_endpoints_async_and_sanitization(env, monkeypatch):
    client, engine, tmp_path = env
    from app.routers import work_places as wp_mod
    monkeypatch.setattr(wp_mod, "SessionLocal", lambda: Session(engine))

    url = "/api/work-places/albums/1/rd-import/123/ai-proposal"
    assert client.post(url, headers=headers("engineer")).status_code == 503

    enable_bridge_in_db(tmp_path)
    work_opts = {
        "sources": [{"id": 101, "work_ids": [11, 12]}],
        "works": [{"id": 11, "name": "Бетон", "unit": "м3"}, {"id": 12, "name": "Арматура", "unit": "т"}],
        "options": {}, "same_file": False,
    }
    monkeypatch.setattr("app.routers.work_places.rd_album_import.source_snapshot",
                        lambda rev: ({"id": rev, "cipher_norm": "КЖ-1", "revision": "00", "tables": []}, []))
    monkeypatch.setattr("app.routers.work_places.rd_album_import.work_options",
                        lambda db, album, record, source: work_opts)

    seen_payload = {}

    def fake_propose(settings, payload):
        seen_payload.update(payload)
        return {
            "summary": "Предложены привязки",
            "suggested_options": {
                "concrete_work_id": 999, "rebar_work_id": 12, "default_location_id": 7,
                "work_bindings": {"101": [11, 888], "404": [12]},
            },
            "notes": ["Проверьте привязку", 123],
        }

    monkeypatch.setattr(bridge_client, "propose_tree_import", fake_propose)
    r = client.post(url, headers=headers("engineer"))
    assert r.status_code == 202, r.text
    data = r.json()
    assert data["status"] == "pending"
    # TestClient дожидается фоновой задачи: черновик уже сохранён и санитизирован
    list_url = "/api/work-places/albums/1/rd-import/ai-proposals"
    items = client.get(list_url, headers=headers("engineer")).json()
    assert len(items) == 1 and items[0]["id"] == data["id"]
    draft = items[0]
    assert draft["status"] == "draft"
    assert draft["suggested_options"]["concrete_work_id"] is None
    assert draft["suggested_options"]["rebar_work_id"] == 12
    assert draft["suggested_options"]["default_location_id"] == 7
    assert draft["suggested_options"]["work_bindings"] == {"101": [11]}
    assert draft["notes"] == ["Проверьте привязку"]
    assert [loc["id"] for loc in seen_payload["locations"]] == [7]

    r = client.post(f"/api/work-places/ai-proposals/{data['id']}/dismiss", headers=headers("engineer"))
    assert r.status_code == 200 and r.json()["status"] == "dismissed"
    with Session(engine) as db:
        assert db.scalar(select(AiBridgeProposal).where(AiBridgeProposal.id == data["id"])).status == "dismissed"

    # Ошибка моста в фоне переводит запись в failed, не роняя HTTP-запрос (без 502/504 для UI)
    def fail_propose(settings, payload):
        raise bridge_client.BridgeClientError("HTTP 504")
    monkeypatch.setattr(bridge_client, "propose_tree_import", fail_propose)
    r = client.post(url, headers=headers("engineer"))
    assert r.status_code == 202
    items = client.get(list_url, headers=headers("engineer")).json()
    assert len(items) == 2
    failed = [it for it in items if it["status"] == "failed"]
    assert len(failed) == 1 and "не смог подготовить предложение" in failed[0]["summary"]


def test_review_document_preserves_rule_source_and_confirmed_basis(tmp_path):
    _path, content, digest = make_pdf(tmp_path, pages=2)
    payload = valid_agent_payload(digest, pages=2)
    row0 = payload["sheets"][0]["tables"][0]["rows"][0]
    row1 = payload["sheets"][1]["tables"][0]["rows"][0]
    payload["sheets"][0]["tables"][0]["kind"] = "spec_concrete"
    payload["sheets"][1]["tables"][0]["kind"] = "spec_concrete"
    row0["prov"]["source"] = "rule"
    row0["volume_m3"] = "4.23"
    row0["qty"] = "5"
    row0["volume_basis"] = "per_unit"
    row0["volume_basis_reason"] = "Проверено по PDF: объём на 1 шт."
    # У строки 1 база без причины — должна быть сброшена, а source=llm требует проверки
    row1["prov"]["source"] = "llm"
    row1["volume_m3"] = "2.67"
    row1["qty"] = "3"
    row1["volume_basis"] = "per_unit"

    with pymupdf.open(stream=content, filetype="pdf") as pdf:
        doc = ai_parser.review_document(ai_parser.AgentResult.model_validate(payload), pdf, "sample.pdf", digest)
    r0 = doc.sheets[0].tables[0].rows[0]
    r1 = doc.sheets[1].tables[0].rows[0]
    assert r0.prov.source == Source.rule
    assert r0.volume_basis == "per_unit" and r0.volume_needs_basis is False
    assert float(r0.volume_unit_m3) == pytest.approx(4.23)
    assert float(r0.volume_total_m3) == pytest.approx(21.15)
    assert r0.uncertain is False
    assert r1.prov.source == Source.llm and r1.verified is False
    assert r1.volume_basis is None and r1.volume_needs_basis is True


def test_verify_sheet_items_batch_endpoint(env):
    client, _engine, tmp_path = env
    path = rd_repo.root()
    rd_repo.initialize(path)
    prov = Provenance(page=0, bbox=[20, 100, 400, 120], source=Source.llm)
    with rd_repo.connection(path, write=True) as db:
        db.execute("INSERT INTO rd_revision (id, filename, file_sha256, status, pages, pages_done) VALUES (1, 'a.pdf', ?, 'review', 1, 1)",
                   (sha256(b"pdf").hexdigest(),))
        db.execute("INSERT INTO rd_sheet (id, revision_id, sheet_no, page_index, stamp_json, notes_json) VALUES (10, 1, 1, 0, '{}', '[]')")
        db.execute("INSERT INTO rd_table (id, sheet_id, kind, title_raw, ord) VALUES (100, 10, 'spec_rebar', 'Спецификация', 0)")
        for row_no in (0, 1):
            item = SpecRow(pos=str(row_no + 1), name="Арматура A500C", diameter_mm=12, qty=2,
                           prov=prov, verified=False)
            rd_repo.save_item(db, 100, row_no, item)

    r = client.post("/api/rd/sheets/10/verify-items", headers=headers("engineer"))
    assert r.status_code == 200, r.text
    assert r.json() == {"verified": 2}
    with rd_repo.connection(path) as db:
        rows = db.execute("SELECT verified, source, payload_json FROM rd_item WHERE table_id=100 ORDER BY row_no").fetchall()
        assert all(row["verified"] == 1 for row in rows)
        assert all(SpecRow.model_validate_json(row["payload_json"]).verified is True for row in rows)
        assert all(row["source"] == "llm" for row in rows)
    assert client.post("/api/rd/sheets/10/verify-items", headers=headers("engineer")).json() == {"verified": 0}


def test_concrete_edit_without_reason_clears_uncertainty(env):
    from decimal import Decimal
    client, _engine, tmp_path = env
    path = rd_repo.root()
    rd_repo.initialize(path)
    prov = Provenance(page=2, bbox=[20, 100, 400, 120], source=Source.rule)
    with rd_repo.connection(path, write=True) as db:
        db.execute("INSERT INTO rd_document (id, cipher_norm, cipher_raw) VALUES (1, 'АБВ-1-КЖ-1', 'АБВ-1-КЖ-1')")
        db.execute("INSERT INTO rd_revision (id, document_id, filename, revision, file_sha256, status, pages, pages_done) VALUES (1, 1, 'b.pdf', '00', ?, 'review', 1, 1)",
                   (sha256(b"pdf2").hexdigest(),))
        import json as _json
        stamp = Stamp(sheet_no=2, cipher="АБВ-1-КЖ-1", cipher_norm="АБВ-1-КЖ-1", revision="00", title="Схема", prov=prov)
        db.execute("INSERT INTO rd_sheet (id, revision_id, sheet_no, page_index, width_pt, height_pt, stamp_json, notes_json) VALUES (10, 1, 2, 1, 1000, 1000, ?, '[]')",
                   (_json.dumps(stamp.model_dump(mode="json")),))
        db.execute("INSERT INTO rd_table (id, sheet_id, kind, title_raw, bbox, ord) VALUES (100, 10, 'spec_concrete', 'Бетон', '[20,50,600,400]', 0)")
        item = SpecRow(pos="К5", name="Колонна круглая Ø1100", unit="шт", qty=Decimal("5"),
                       volume_m3=Decimal("4.23"), volume_needs_basis=True, uncertain=True,
                       prov=prov, verified=True)
        rd_repo.save_item(db, 100, 0, item)
        row_id = db.execute("SELECT id FROM rd_item WHERE table_id=100").fetchone()["id"]

    # Правка только количества без ручного «источника подтверждения» и без чекбокса
    r = client.patch(f"/api/rd/items/{row_id}", json={"qty": "5"}, headers=headers("engineer"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["volume_basis"] == "per_unit"
    assert float(body["volume_total_m3"]) == pytest.approx(21.15)
    assert body["volume_needs_basis"] is False and body["uncertain"] is False



def test_ai_note_notifications_and_column_migration(tmp_path, monkeypatch):
    path, content, digest = make_pdf(tmp_path, pages=2)
    payload = valid_agent_payload(digest, pages=2)
    bs = bridge_client.BridgeSettings(enabled=True, url="https://bridge.test", token="secret-token-1")

    rd_repo.initialize(tmp_path)
    with rd_repo.connection(tmp_path, write=True) as db:
        cols = {r["name"] for r in db.execute("PRAGMA table_info(rd_revision)")}
        assert "ai_note" in cols

    # Симулируем старую БД без колонки — initialize должен досоздать её идемпотентно
    with rd_repo.connection(tmp_path, write=True) as db:
        db.execute("ALTER TABLE rd_revision DROP COLUMN ai_note")
    rd_repo.initialize.cache_clear()
    rd_repo.initialize(tmp_path)
    with rd_repo.connection(tmp_path) as db:
        cols = {r["name"] for r in db.execute("PRAGMA table_info(rd_revision)")}
    assert "ai_note" in cols

    notes = []
    monkeypatch.setattr(bridge_client, "parse_pdf", lambda *a, **k: __import__("json").dumps(payload))
    doc = ai_parser.try_parse(path, filename="sample.pdf", digest=digest,
                              settings={"enabled": False}, progress=lambda d, t: None,
                              render=lambda *a: None, bridge_settings=bs, notify=notes.append)
    assert doc is not None
    assert len(notes) == 2 and notes[0].startswith("ИИ-агент анализирует документ")
    assert "обработан ИИ-агентом" in notes[-1]

    notes.clear()

    def fail(*a, **k):
        raise bridge_client.BridgeClientError("HTTP 502")
    monkeypatch.setattr(bridge_client, "parse_pdf", fail)
    assert ai_parser.try_parse(path, filename="sample.pdf", digest=digest,
                               settings={"enabled": False}, progress=lambda d, t: None,
                               render=lambda *a: None, bridge_settings=bs, notify=notes.append) is None
    assert len(notes) == 2 and "штатный разбор PDF без ИИ" in notes[-1]


def test_review_document_allows_different_sheet_revisions_and_labels(tmp_path):
    path, content, digest = make_pdf(tmp_path, pages=3)
    payload = valid_agent_payload(digest, pages=3)
    payload["revision"] = "02"
    payload["sheets"][0]["stamp"]["revision"] = "04"
    payload["sheets"][1]["stamp"]["revision"] = "03"
    # Страница с дробным обозначением листа 3.6 в sheet_label и отрицательным служебным sheet_no
    payload["sheets"][2]["sheet_no"] = -3
    payload["sheets"][2]["stamp"]["sheet_no"] = -3
    payload["sheets"][2]["stamp"]["revision"] = "01"
    payload["sheets"][2]["stamp"]["sheet_label"] = "3.6"
    for sh in payload["sheets"]:
        sh["stamp"]["cipher"] = "АГА-ТЕСТ-КЖ"
        sh["stamp"]["cipher_norm"] = canon_cipher("АГА-ТЕСТ-КЖ")

    with pymupdf.open(path) as pdf:
        doc = ai_parser.review_document(ai_parser.AgentResult.model_validate(payload), pdf, "sample.pdf", digest)
    assert [i for i in doc.issues if i.code == "E114"] == []
    for sheet in doc.sheets:
        for table in sheet.tables:
            for row in table.rows:
                assert row.uncertain is False


def test_bridge_client_and_try_parse_expose_and_report_baseline_fallback(tmp_path, monkeypatch):
    import json as _json
    path, content, digest = make_pdf(tmp_path, pages=2)
    bs = bridge_client.BridgeSettings(enabled=True, url="https://bridge.test", token="secret-token-1")

    def handler(req):
        return httpx.Response(200, content=_json.dumps(valid_agent_payload(digest, pages=2)).encode(),
                              headers={"X-Bridge-LLM-Applied": "0"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        text, flag = bridge_client.parse_pdf(bs, source_path=path, filename="a.pdf", digest=digest,
                                             client=http, return_llm_flag=True)
        assert flag is False and isinstance(text, str)

    payload = valid_agent_payload(digest, pages=2)
    notes = []
    monkeypatch.setattr(bridge_client, "parse_pdf",
                        lambda *a, **k: (_json.dumps(payload), False))
    doc = ai_parser.try_parse(path, filename="sample.pdf", digest=digest,
                              settings={"enabled": False}, progress=lambda d, t: None,
                              render=lambda *a: None, bridge_settings=bs, notify=notes.append)
    assert doc is not None and "штатный разбор без правок ИИ-агента" in notes[-1]
    assert "Документ обработан ИИ-агентом" not in notes[-1]

    monkeypatch.setattr(bridge_client, "parse_pdf",
                        lambda *a, **k: (_json.dumps(payload), True))
    ai_parser.try_parse(path, filename="sample.pdf", digest=digest,
                        settings={"enabled": False}, progress=lambda d, t: None,
                        render=lambda *a: None, bridge_settings=bs, notify=notes.append)
    assert "обработан ИИ-агентом" in notes[-1]


def test_bridge_client_and_try_parse_handle_agent_confirmed_without_patches(tmp_path, monkeypatch):
    import json as _json
    path, content, digest = make_pdf(tmp_path, pages=2)
    bs = bridge_client.BridgeSettings(enabled=True, url="https://bridge.test", token="secret-token-1")
    payload = valid_agent_payload(digest, pages=2)

    def handler(req):
        return httpx.Response(200, content=_json.dumps(payload).encode(),
                              headers={"X-Bridge-LLM-Applied": "0", "X-Bridge-Agent-Responded": "1"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        text, flag = bridge_client.parse_pdf(bs, source_path=path, filename="a.pdf", digest=digest,
                                             client=http, return_llm_flag=True)
        assert flag == "confirmed" and isinstance(text, str)

    notes = []
    monkeypatch.setattr(bridge_client, "parse_pdf", lambda *a, **k: (_json.dumps(payload), "confirmed"))
    doc = ai_parser.try_parse(path, filename="sample.pdf", digest=digest,
                              settings={"enabled": False}, progress=lambda d, t: None,
                              render=lambda *a: None, bridge_settings=bs, notify=notes.append)
    assert doc is not None and "проверен ИИ-агентом" in notes[-1] and "штатный разбор без правок" not in notes[-1]
