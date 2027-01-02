import json
import os
from pathlib import Path
import subprocess
import sys
from hashlib import sha256

import pymupdf
import pytest

from app.rd.ai_parser import AgentResult, review_document
from app.rd.pipeline import parse_document
from app.rd.schemas import Source
from bridge_service.openclaw_runner import BridgeTimeoutError
from bridge_service.parse_pipeline import VERIFY_TOOL_PATH, parse_pdf_bytes


def fixture_pdf_path() -> Path:
    env_path = os.environ.get("BRIDGE_TEST_PDF")
    if env_path and Path(env_path).is_file():
        return Path(env_path)
    for base in (Path(__file__).resolve().parents[2], Path(__file__).resolve().parents[1]):
        candidates = sorted(base.glob("*КЖ-45*.pdf")) or sorted(base.glob("*.pdf"))
        if candidates:
            return candidates[0]
    bundled = Path(__file__).resolve().parent / "fixtures" / "sample_concrete_spec.pdf"
    if bundled.is_file():
        return bundled
    raise RuntimeError("Не найден PDF для теста: задайте переменную окружения BRIDGE_TEST_PDF")


def _baseline_for(content: bytes, digest: str, tmp_dir: Path):
    p = tmp_dir / "baseline_input.pdf"
    p.write_bytes(content)
    return parse_document(p, filename="test.pdf", file_sha256=digest,
                          progress=lambda *a: None, render=lambda *a: None,
                          ocr_stamps=False, ocr_tables=False)


_SHEET_CACHE = None


def make_pdf(pages=2) -> bytes:
    """Возвращает PDF из страниц, которые гарантированно дают таблицы в штатном parse_document."""
    global _SHEET_CACHE
    import tempfile
    if _SHEET_CACHE is not None:
        return _SHEET_CACHE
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
    def __init__(self, mode="patch"):
        self.mode = mode
        self.saw_prompt = None

    def run_agent(self, job_dir, prompt, *, timeout=None, session_key=""):
        self.saw_prompt = prompt
        if self.mode == "timeout":
            raise BridgeTimeoutError("timeout")
        if self.mode == "broken":
            raise ValueError("нет result.json")
        info = json.loads((job_dir / "input.json").read_text(encoding="utf-8"))
        if self.mode == "empty":
            return {"stamp_updates": [], "row_updates": [], "new_rows": []}
        if self.mode == "old_full_format":
            return {"cipher_norm": "ЧУЖОЙ", "revision": "99", "sheets": [{"page_index": 0}]}
        # Находим таблицу бетона с volume_m3 (если есть) для подтверждения базы
        row_updates = []
        stamp_updates = []
        for s in info["baseline_sheets"]:
            if not s["stamp"]["title"] and s["stamp"]["bbox"]:
                stamp_updates.append({"page_index": s["page_index"], "set": {"title": f"Лист {s['sheet_no']}"}})
            for t in s["tables"]:
                for r in t["rows"]:
                    if r.get("volume_m3") and r.get("qty") and r["qty"] > 1:
                        row_updates.append({
                            "page_index": s["page_index"],
                            "table_index": t["table_index"],
                            "row_index": r["row_index"],
                            "set": {"volume_basis": "per_unit", "volume_basis_reason": "Проверено по PDF: объём на 1 шт."},
                        })
                        break
        return {"stamp_updates": stamp_updates, "row_updates": row_updates, "new_rows": []}


def test_parse_pipeline_preserves_baseline_and_applies_patches(cfg, tmp_path):
    content = make_pdf(2)
    digest = sha256(content).hexdigest()
    base = _baseline_for(content, digest, tmp_path)

    runner = FakeRunner("patch")
    res = parse_pdf_bytes(content, "test.pdf", digest, "t_patch", config=cfg, runner=runner)
    assert isinstance(res, AgentResult) and len(res.sheets) == len(base.sheets)
    assert set(res.model_dump().keys()) == {"file_sha256", "cipher_norm", "revision", "sheets"}
    # Самопроверка по PDF явно указана в промпте: оригинальный input.pdf и путь к инструменту
    assert "input.pdf" in runner.saw_prompt and VERIFY_TOOL_PATH in runner.saw_prompt

    # Ни одна таблица, ВРС, деталь и bbox не потеряны
    for bs, rs in zip(base.sheets, res.sheets):
        assert len(rs.tables) == len(bs.tables)
        for bt, rt in zip(bs.tables, rs.tables):
            assert len(rt.rows) == len(bt.rows)
            assert len(rt.vrs) == len(bt.vrs)
            assert len(rt.details) == len(bt.details)
            for br, rr in zip(bt.rows, rt.rows):
                assert tuple(round(v, 1) for v in rr.prov.bbox) == tuple(round(v, 1) for v in br.prov.bbox)
    with pymupdf.open(stream=content, filetype="pdf") as pdf:
        review_document(res, pdf, "test.pdf", digest)


def test_parse_pipeline_unmodified_rows_keep_rule_source_and_volume_basis_survives(cfg, tmp_path):
    # Используем страницы 2 и 3 полного КЖ-45 (там спецификация бетона)
    src = pymupdf.open(fixture_pdf_path())
    sub = pymupdf.open()
    sub.insert_pdf(src, from_page=2, to_page=3)
    p = tmp_path / "concrete2.pdf"
    sub.save(p)
    sub.close()
    src.close()
    content = p.read_bytes()
    digest = sha256(content).hexdigest()
    base = _baseline_for(content, digest, tmp_path)

    runner = FakeRunner("patch")
    res = parse_pdf_bytes(content, "concrete2.pdf", digest, "t_vol", config=cfg, runner=runner)
    changed = [(t, r) for s in res.sheets for t in s.tables for r in t.rows if r.prov.source == Source.llm]
    unchanged = [r for s in res.sheets for t in s.tables for r in t.rows if r.prov.source == Source.rule]
    assert unchanged, "Неизменённые строки должны сохранять Source.rule"
    assert all(r.verified is False for _t, r in changed)
    for t, r in changed:
        if r.volume_m3 is not None:
            assert r.volume_basis == "per_unit" and r.volume_basis_reason
            assert r.volume_needs_basis is False
            assert float(r.volume_total_m3) == pytest.approx(float(r.volume_unit_m3) * float(r.qty or 1))


def test_parse_pipeline_fallbacks_keep_full_baseline(cfg, tmp_path):
    content = make_pdf(2)
    digest = sha256(content).hexdigest()
    base = _baseline_for(content, digest, tmp_path)
    expected_rows = sum(len(t.rows) for s in base.sheets for t in s.tables)
    for mode in ("timeout", "broken", "old_full_format", "empty"):
        res = parse_pdf_bytes(content, "test.pdf", digest, f"t_fb_{mode}", config=cfg, runner=FakeRunner(mode))
        assert isinstance(res, AgentResult) and len(res.sheets) == 2
        assert sum(len(t.rows) for s in res.sheets for t in s.tables) == expected_rows
        for s in res.sheets:
            for t in s.tables:
                for r in t.rows:
                    assert r.prov.source == Source.rule


def test_kzh45_regression_full_baseline_counts(cfg, tmp_path):
    full = fixture_pdf_path().read_bytes()
    src = pymupdf.open(stream=full, filetype="pdf")
    if src.page_count < 10:
        pytest.skip("Полный альбом КЖ-45 (10 страниц) не передан в тестовом окружении")
    src.close()
    digest = sha256(full).hexdigest()
    res = parse_pdf_bytes(full, "kzh45.pdf", digest, "t_kzh45", config=cfg, runner=FakeRunner("empty"))
    total_vrs = sum(len(t.vrs) for s in res.sheets for t in s.tables)
    total_details = sum(len(t.details) for s in res.sheets for t in s.tables)
    total_sketch_boxes = sum(1 for s in res.sheets for t in s.tables for d in t.details if d.sketch_bbox)
    assert total_vrs == 51, f"Ожидали 51 строку ВРС, получили {total_vrs}"
    assert total_details == 42, f"Ожидали 42 записи ведомости деталей, получили {total_details}"
    assert total_sketch_boxes > 0
    sheet8 = [s for s in res.sheets if s.page_index == 8][0]
    rebar8 = [t for t in sheet8.tables if t.kind.value == "spec_rebar"][0]
    assert len(rebar8.rows) == 25, f"На листе 8 ожидали 25 строк арматуры, получили {len(rebar8.rows)}"


def test_pdf_verify_tool_cli_standalone(tmp_path):
    content = make_pdf(2)
    pdf_file = tmp_path / "verify.pdf"
    pdf_file.write_bytes(content)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", "/tmp")}
    p = subprocess.run(
        [sys.executable, VERIFY_TOOL_PATH, "lines", "--pdf", str(pdf_file), "--page", "0,1"],
        capture_output=True, text=True, env=env, timeout=60,
    )
    assert p.returncode == 0, p.stderr
    data = json.loads(p.stdout)
    assert len(data["pages"]) == 2 and data["pages"][0]["page_index"] == 0

    out_png = tmp_path / "crop.png"
    p2 = subprocess.run(
        [sys.executable, VERIFY_TOOL_PATH, "render", "--pdf", str(pdf_file), "--page", "1",
         "--bbox", "0", "0", "400", "300", "--out", str(out_png)],
        capture_output=True, text=True, env=env, timeout=60,
    )
    assert p2.returncode == 0, p2.stderr
    info = json.loads(p2.stdout)
    assert out_png.is_file() and out_png.stat().st_size > 1000
    assert info["width"] > 100 and info["height"] > 100


def test_parse_endpoint_contract_and_errors(cfg, monkeypatch):
    from bridge_service.main import create_app
    from fastapi.testclient import TestClient

    content = make_pdf(2)
    digest = sha256(content).hexdigest()

    class DummyRunner:
        def cleanup_old_jobs(self): return 0
        def try_acquire_slot(self): return True
        def release_slot(self): pass
        def get_active_jobs_count(self): return 0
        def openclaw_available(self): return True

    cfg.token = "test-token"
    app = create_app(cfg, runner=DummyRunner())
    monkeypatch.setattr("bridge_service.main.parse_pdf_bytes",
                        lambda c, f, d, j, config, runner: parse_pdf_bytes(c, f, d, j, config=cfg, runner=FakeRunner("empty")))
    headers = {"X-Bridge-Token": "test-token"}
    with TestClient(app) as client:
        r = client.post("/v1/parse", headers=headers,
                        files={"file": ("test.pdf", content, "application/pdf")},
                        data={"filename": "test.pdf", "file_sha256": digest})
        assert r.status_code == 200, r.text
        AgentResult.model_validate(r.json())

        assert client.post("/v1/parse", headers=headers,
                           files={"file": ("test.pdf", content)},
                           data={"filename": "test.pdf", "file_sha256": "0" * 64}).status_code == 422

    # В мосте таймаут агента больше НЕ роняет разбор (fallback на полный бейзлайн) — проверяем на pipeline выше.
    # Ошибка валидного PDF (повреждённый файл) -> 422
    with TestClient(app) as client:
        bad = b"%PDF-1.4 broken"
        r = client.post("/v1/parse", headers=headers,
                        files={"file": ("bad.pdf", bad, "application/pdf")},
                        data={"filename": "bad.pdf", "file_sha256": sha256(bad).hexdigest()})
        assert r.status_code == 422

    import bridge_service.main as main_mod
    monkeypatch.setattr(main_mod, "MAX_PDF_BYTES", 10)
    with TestClient(app) as client:
        r = client.post("/v1/parse", headers=headers,
                        files={"file": ("test.pdf", content)},
                        data={"filename": "test.pdf", "file_sha256": digest})
        assert r.status_code == 413



def test_assemble_autoconfirms_concrete_basis_for_baseline_rows():
    from decimal import Decimal
    from app.rd.schemas import Provenance, Sheet, SpecRow, Stamp, Source, Table, TableKind
    from app.rd.ai_parser import AgentResult
    from bridge_service.parse_pipeline import _assemble

    prov = Provenance(page=0, bbox=[1, 2, 30, 10], source=Source.rule)
    row = SpecRow(pos="К5", name="Колонна круглая Ø1100", unit="шт", qty=Decimal("5"),
                  volume_m3=Decimal("4.23"), volume_needs_basis=True, uncertain=True, prov=prov, verified=False)
    table = Table(kind=TableKind.spec_concrete, title_raw="Спецификация к схеме", ord=0, rows=[row], prov=prov)
    stamp = Stamp(sheet_no=1, cipher="АБВ-1-КЖ-1", cipher_norm="АБВ-1-КЖ-1", revision="00", title="Схема", prov=prov)
    sheet = Sheet(sheet_no=1, page_index=0, width_pt=1000.0, height_pt=1000.0, stamp=stamp, tables=[table], prov=prov)
    base = AgentResult(file_sha256="a" * 64, cipher_norm="АБВ-1-КЖ-1", revision="00", sheets=[sheet])

    out = _assemble(base, {}, "a" * 64)
    r = out.sheets[0].tables[0].rows[0]
    assert r.volume_basis == "per_unit" and r.volume_basis_reason
    assert r.volume_needs_basis is False and r.verified is True
    assert float(r.volume_total_m3) == pytest.approx(21.15)
    # Исходный бейзлайн не мутировал
    assert base.sheets[0].tables[0].rows[0].volume_basis is None


def test_assemble_unstamped_negative_sheet_passes_review():
    from app.rd.schemas import Provenance, Sheet, SpecRow, Stamp, Source, Table, TableKind
    from bridge_service.parse_pipeline import _assemble

    prov = Provenance(page=0, bbox=[1, 2, 30, 10], source=Source.rule)
    row = SpecRow(pos="1", name="Стержень", diameter_mm=12, unit="шт", qty=2, prov=prov, verified=True)
    table = Table(kind=TableKind.spec_rebar, title_raw="Спецификация арматуры", ord=0, rows=[row], prov=prov)
    stamp = Stamp(sheet_no=-2, cipher="АБВ-1-КЖ-00-РД", cipher_norm="АБВ-1-КЖ-00-РД",
                  revision="00", title="Фрагмент без штампа", prov=prov)
    sheet = Sheet(sheet_no=-2, page_index=0, width_pt=1000.0, height_pt=1000.0,
                  stamp=stamp, tables=[table], prov=prov)
    base = AgentResult(file_sha256="a" * 64, cipher_norm="АБВ-1-КЖ-00-РД", revision="00", sheets=[sheet])

    out = _assemble(base, {}, "a" * 64)
    assert out.sheets[0].stamp.sheet_label

    pdf = pymupdf.open()
    pdf.new_page(width=1000, height=1000)
    reviewed = review_document(out, pdf, "test.pdf", "a" * 64)
    assert reviewed.sheets[0].stamp.sheet_label
