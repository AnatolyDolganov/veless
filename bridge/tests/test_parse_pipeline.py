from hashlib import sha256

import httpx
import pymupdf
import pytest

from app.rd.ai_parser import AgentResult, review_document
from bridge_service.openclaw_runner import BridgeTimeoutError
from bridge_service.parse_pipeline import parse_pdf_bytes


def fixture_pdf_path():
    import os
    from pathlib import Path
    env_path = os.environ.get("BRIDGE_TEST_PDF")
    if env_path and Path(env_path).is_file():
        return Path(env_path)
    for base in (Path(__file__).resolve().parents[2], Path(__file__).resolve().parents[1]):
        candidates = sorted(base.glob("*.pdf"))
        if candidates:
            return candidates[0]
    raise RuntimeError("Не найден PDF для теста: задайте переменную окружения BRIDGE_TEST_PDF")


_SHEET_CACHE = None


def make_pdf(pages=2) -> bytes:
    """Возвращает PDF из 2 листов, которые гарантированно проходят штатный parse_document."""
    global _SHEET_CACHE
    import tempfile
    from pathlib import Path
    if _SHEET_CACHE is not None:
        return _SHEET_CACHE
    from app.rd.pipeline import parse_document

    src = pymupdf.open(fixture_pdf_path())
    n = src.page_count
    candidates = [(0, i) for i in range(min(n - 1, 8), 0, -1)]
    data = None
    for a, b in candidates:
        sub = pymupdf.open()
        sub.insert_pdf(src, from_page=a, to_page=a)
        sub.insert_pdf(src, from_page=b, to_page=b)
        tmp = Path(tempfile.mktemp(suffix=".pdf"))
        sub.save(tmp)
        sub.close()
        try:
            doc = parse_document(tmp, filename="sample.pdf", progress=lambda *a: None, render=lambda *a: None)
            if len(doc.sheets) == 2 and any(s.tables for s in doc.sheets):
                data = tmp.read_bytes()
                tmp.unlink(missing_ok=True)
                break
        except Exception:
            pass
        finally:
            tmp.unlink(missing_ok=True)
    src.close()
    if data is None:
        raise RuntimeError("Не удалось подобрать 2 страницы с таблицами для теста")
    _SHEET_CACHE = data
    return data


class FakeRunner:
    def __init__(self, mode="ok"):
        self.mode = mode

    def run_agent(self, job_dir, prompt, *, timeout=None, session_key=""):
        if self.mode == "timeout":
            raise BridgeTimeoutError("timeout")
        if self.mode == "broken":
            raise ValueError("нет result.json")
        if self.mode == "garbage":
            return {"cipher_norm": "НЕВЕРНО", "revision": "99",
                    "sheets": [{"page_index": 0, "sheet_no": 5, "tables": []}]}
        import json
        info = json.loads((job_dir / "input.json").read_text(encoding="utf-8"))
        blocks_by_page = {}
        for b in info["text_blocks"]:
            blocks_by_page.setdefault(b["page_index"], b["block_id"])
        sheets = []
        for p in info["pages"]:
            idx = p["page_index"]
            bid = blocks_by_page.get(idx)
            sheets.append({
                "page_index": idx,
                "sheet_no": idx + 1,
                "stamp": {"cipher": info["cipher_norm"] or "АГА-ТЕСТ-01", "revision": "00",
                          "title": f"Лист {idx + 1}", "stage": "РД"},
                "tables": [{
                    "kind": "spec_rebar", "title_raw": "Спецификация арматуры",
                    "rows": [{"pos": str(idx + 1), "name": "Арматура A500C", "diameter_mm": 12,
                              "length_mm": 6000, "qty": idx + 5, "unit": "шт", "block_id": bid}],
                }],
            })
        return {"cipher_norm": info["cipher_norm"] or "АГА-ТЕСТ-01", "revision": "00", "sheets": sheets}


def test_parse_pipeline_llm_result_valid(cfg):
    content = make_pdf(2)
    digest = sha256(content).hexdigest()
    res = parse_pdf_bytes(content, "test.pdf", digest, "t1", config=cfg, runner=FakeRunner("ok"))
    assert isinstance(res, AgentResult) and len(res.sheets) == 2
    assert [s.page_index for s in res.sheets] == [0, 1]
    assert res.sheets[0].tables[0].rows[0].pos in ("1", "0")
    with pymupdf.open(stream=content, filetype="pdf") as pdf:
        review_document(res, pdf, "test.pdf", digest)


def test_parse_pipeline_bad_llm_falls_back_to_valid_baseline(cfg):
    content = make_pdf(2)
    digest = sha256(content).hexdigest()
    res = parse_pdf_bytes(content, "test.pdf", digest, "t2", config=cfg, runner=FakeRunner("garbage"))
    assert isinstance(res, AgentResult) and len(res.sheets) == 2


def test_parse_endpoint_contract_and_errors(cfg, client_factory, monkeypatch):
    import bridge_service.main as main_mod

    content = make_pdf(2)
    digest = sha256(content).hexdigest()

    class DummyRunner:
        def cleanup_old_jobs(self): return 0
        def try_acquire_slot(self): return True
        def release_slot(self): pass
        def get_active_jobs_count(self): return 0
        def openclaw_available(self): return True

    monkeypatch.setattr("bridge_service.parse_pipeline.parse_pdf_bytes",
                        lambda content, filename, digest, job_id, config, runner: parse_pdf_bytes(
                            content, filename, digest, job_id, config=config, runner=FakeRunner("ok")))
    monkeypatch.setattr("bridge_service.main.create_app", main_mod.create_app)

    from bridge_service.main import create_app
    from fastapi.testclient import TestClient
    cfg.token = "test-token"
    app = create_app(cfg, runner=DummyRunner())
    # Подменяем parse_pdf_bytes в модуле main, чтобы тестировалась связка эндпоинта с FakeRunner
    monkeypatch.setattr("bridge_service.main.parse_pdf_bytes",
                        lambda c, f, d, j, config, runner: parse_pdf_bytes(c, f, d, j, config=cfg, runner=FakeRunner("ok")))
    headers = {"X-Bridge-Token": "test-token"}
    with TestClient(app) as client:
        r = client.post("/v1/parse", headers=headers,
                        files={"file": ("test.pdf", content, "application/pdf")},
                        data={"filename": "test.pdf", "file_sha256": digest})
        assert r.status_code == 200, r.text
        body = r.json()
        assert set(body.keys()) == {"file_sha256", "cipher_norm", "revision", "sheets"}
        AgentResult.model_validate(body)

        assert client.post("/v1/parse", headers=headers,
                           files={"file": ("test.pdf", content)},
                           data={"filename": "test.pdf", "file_sha256": "0" * 64}).status_code == 422

    # Таймаут агента -> 504
    monkeypatch.setattr("bridge_service.main.parse_pdf_bytes",
                        lambda *a, **k: (_ for _ in ()).throw(BridgeTimeoutError("timeout")))
    with TestClient(app) as client:
        r = client.post("/v1/parse", headers=headers,
                        files={"file": ("test.pdf", content)},
                        data={"filename": "test.pdf", "file_sha256": digest})
        assert r.status_code == 504

    # Лимит размера -> 413
    monkeypatch.setattr(main_mod, "MAX_PDF_BYTES", 10)
    with TestClient(app) as client:
        r = client.post("/v1/parse", headers=headers,
                        files={"file": ("test.pdf", content)},
                        data={"filename": "test.pdf", "file_sha256": digest})
        assert r.status_code == 413
