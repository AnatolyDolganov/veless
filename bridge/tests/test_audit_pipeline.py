"""Тесты режима комплексного анализа моста (audit=1) для страницы «Проверка РД»."""
from hashlib import sha256
from pathlib import Path
import shutil
import tempfile

from fastapi.testclient import TestClient

from app.rd.ai_parser import AgentResult
from bridge_service.config import BridgeConfig
from bridge_service.main import create_app
from bridge_service.parse_pipeline import _build_prompt, audit_pdf_bytes
from bridge.tests.test_parse_pipeline import FakeRunner, make_pdf


class AuditFakeRunner(FakeRunner):
    def __init__(self):
        super().__init__("patch")
        self.prompts = []

    def run_agent(self, job_dir, prompt, *, timeout=None, session_key=""):
        self.prompts.append(prompt)
        base = super().run_agent(job_dir, prompt, timeout=timeout, session_key=session_key)
        base["analysis"] = {
            "summary_text": "Комплект КЖ-00, проверены штампы и объёмы бетона.",
            "remarks": [{
                "severity": "warning", "category": "gost", "sheet_no": 1, "page_index": 0,
                "basis": "to_verify", "text": "Сверить защитный слой арматуры.",
            }],
            "recommendations": ["Проверить общие данные перед согласованием"],
        }
        return base


def test_audit_pdf_bytes_returns_doc_and_analysis_and_prompt_rules(cfg):
    content = make_pdf(2)
    digest = sha256(content).hexdigest()
    runner = AuditFakeRunner()

    doc, analysis = audit_pdf_bytes(content, "test.pdf", digest, "job_audit", config=cfg, runner=runner)
    assert isinstance(doc, AgentResult) and len(doc.sheets) > 0
    assert analysis["summary_text"].startswith("Комплект")
    assert analysis["remarks"][0]["basis"] == "to_verify"
    prompt = runner.prompts[0]
    assert "КОМПЛЕКСНЫЙ АНАЛИЗ АЛЬБОМА" in prompt
    assert "СТРОГО ОДИН РАЗ" in prompt
    assert "СТРОГО запрещено выдумывать номера пунктов" in prompt


def test_plain_parse_prompt_has_no_audit_block(tmp_path):
    prompt_file = tmp_path / "in.json"
    prompt_file.write_text("{}", encoding="utf-8")
    result_file = tmp_path / "result.json"
    pdf = tmp_path / "in.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    plain = _build_prompt(prompt_file, result_file, pdf, object(), "C", "00", [], audit=False)
    audit = _build_prompt(prompt_file, result_file, pdf, object(), "C", "00", [], audit=True)
    assert "КОМПЛЕКСНЫЙ АНАЛИЗ АЛЬБОМА" not in plain
    assert "КОМПЛЕКСНЫЙ АНАЛИЗ АЛЬБОМА" in audit
    # Бюджет времени и количество вызовов согласованы с per_model_timeout (240 с) — без уводящих в долгую работу указаний.
    assert "4–8 минут" in plain and "render --pdf" in plain
    assert "4–8 минут" not in audit and "--dpi 150" not in audit
    assert "НЕ БОЛЬШЕ 4 вызовов" in audit and "2,5–3 минут" in audit


def test_audit_parse_makes_only_one_outer_attempt_on_runner_failure(cfg):
    class EmptyRunner:
        def __init__(self):
            self.calls = 0
        def run_agent(self, *a, **kw):
            self.calls += 1
            return {}

    content = make_pdf(2)
    runner = EmptyRunner()
    from bridge_service.parse_pipeline import _parse_impl
    doc, analysis = _parse_impl(content, "empty.pdf", sha256(content).hexdigest(), "job_one_attempt",
                                config=cfg, runner=runner, audit=True)
    assert runner.calls == 1
    assert isinstance(doc, AgentResult) and analysis == {}


def test_parse_endpoint_audit_flag_wraps_response():
    class EndpointRunner:
        def run_agent(self, job_dir, prompt, **kwargs):
            return {"stamp_updates": [], "row_updates": [], "new_rows": [],
                    "analysis": {"summary_text": "OK", "remarks": [], "recommendations": []}}
        def try_acquire_slot(self):
            return True
        def release_slot(self):
            pass
        def get_active_jobs_count(self):
            return 0
        def openclaw_available(self):
            return True
        def cleanup_old_jobs(self):
            return 0

    workdir = Path(tempfile.mkdtemp(prefix="bridge-audit-test-"))
    app = create_app(BridgeConfig(token="test-token", workdir=workdir,
                                  node_bin=shutil.which("node") or "node"), runner=EndpointRunner())
    http = TestClient(app)
    content = make_pdf(2)
    digest = sha256(content).hexdigest()
    response = http.post("/v1/parse", files={"file": ("a.pdf", content, "application/pdf")},
                         data={"filename": "a.pdf", "file_sha256": digest, "audit": "1"},
                         headers={"X-Bridge-Token": "test-token"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert set(data) == {"result", "analysis"} and data["analysis"]["summary_text"] == "OK"
    assert "sheets" in data["result"]

    normal = http.post("/v1/parse", files={"file": ("a.pdf", content, "application/pdf")},
                       data={"filename": "a.pdf", "file_sha256": digest},
                       headers={"X-Bridge-Token": "test-token"})
    assert normal.status_code == 200 and "sheets" in normal.json() and "result" not in normal.json()
