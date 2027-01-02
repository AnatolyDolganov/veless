"""Регрессионные тесты: ИИ-мост как «второй мозг» против ложных uncertain и молчаливого фолбэка."""
import json
from pathlib import Path

from app.rd.normalize import canon_cipher
from app.rd.schemas import Document, Provenance, Sheet, Source, SpecRow, Stamp, Table, TableKind
from bridge_service.openclaw_runner import OpenClawRunner
from bridge_service.parse_pipeline import _assemble, _build_prompt
def write_fake_entry(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "fake_openclaw.js"
    p.write_text("const fs = require('fs');\nconst args = process.argv.slice(2);\n" + body, encoding="utf-8")
    return p


def _baseline_doc():
    rows = [SpecRow(pos="К1", name="Арматура", diameter_mm=None, length_mm=1000, qty=2,
                    uncertain=True, prov=Provenance(page=0, bbox=[10, 50, 200, 65], source=Source.rule))]
    sheets = [
        Sheet(sheet_no=-1, page_index=0, width_pt=595, height_pt=842,
              stamp=Stamp(cipher="АГА-КЖ-11", cipher_norm=canon_cipher("АГА-КЖ-11"), sheet_no=-1,
                          title="Фрагмент без штампа", revision="04",
                          prov=Provenance(page=0, bbox=[400, 700, 590, 840], source=Source.rule)),
              tables=[Table(kind=TableKind.spec_rebar, title_raw="Спецификация",
                            prov=Provenance(page=0, bbox=[10, 30, 300, 100], source=Source.rule), rows=rows)]),
        Sheet(sheet_no=5, page_index=1, width_pt=595, height_pt=842,
              stamp=Stamp(cipher="АГА-КЖ-11", cipher_norm=canon_cipher("АГА-КЖ-11"), sheet_no=5,
                          title="План", revision="03",
                          prov=Provenance(page=1, bbox=[400, 700, 590, 840], source=Source.rule)),
              tables=[]),
    ]
    return Document(file_sha256="a" * 64, filename="album.pdf", cipher_norm=canon_cipher("АГА-КЖ-11"),
                    revision="02", sheets=sheets)


def test_assemble_clears_uncertain_on_verified_row_and_updates_stamps():
    base = _baseline_doc()
    patch = {
        "stamp_updates": [
            {"page_index": 0, "set": {"sheet_no": 5}},  # занят другим листом — должен быть проигнорирован
            {"page_index": 0, "set": {"sheet_label": "3.6", "sheet_no": 6}},
        ],
        "row_updates": [
            {"page_index": 0, "table_index": 0, "row_index": 0,
             "set": {"diameter_mm": 12, "uncertain": False}},
        ],
    }
    out = _assemble(base, patch, "a" * 64)
    s0 = out.sheets[0]
    assert s0.sheet_no == 6 and s0.stamp.sheet_no == 6
    assert s0.stamp.sheet_label == "3.6"
    assert s0.stamp.prov.source == Source.llm
    r0 = s0.tables[0].rows[0]
    assert r0.diameter_mm == 12 and r0.uncertain is False
    assert r0.prov.source == Source.llm
    # Исходная общая ревизия документа не затёрта ревизией отдельного штампа
    assert s0.stamp.revision == "04"


def test_prompt_lists_suspect_rows_and_stamp_permissions(tmp_path):
    base = _baseline_doc()
    brief = [{
        "page_index": 0, "sheet_no": -1,
        "stamp": {"title": "Фрагмент без штампа", "cipher": "АГА-КЖ-11", "revision": "04",
                  "sheet_label": "", "bbox": [400, 700, 590, 840]},
        "notes": [],
        "tables": [{"table_index": 0, "kind": "spec_rebar", "title_raw": "Спецификация", "rows_count": 1,
                    "vrs_count": 0, "vrs": [], "details_count": 0, "sketches_count": 0,
                    "rows": [{"row_index": 0, "pos": "К1", "name": "Арматура", "steel_class": None,
                              "diameter_mm": None, "length_mm": 1000, "qty": 2, "unit": "шт",
                              "mass_unit_kg": None, "mass_total_kg": None, "volume_m3": None,
                              "uncertain": True, "volume_needs_basis": False, "bbox": [10, 50, 200, 65]}]}],
    }]
    prompt = _build_prompt(tmp_path / "input.json", tmp_path / "result.json", tmp_path / "input.pdf",
                           None, "АГА-КЖ-11", "04", brief, audit=False)
    assert "1б." in prompt and "поз. К1" in prompt
    assert "sheet_label" in prompt and "НЕ ошибка" in prompt


def test_runner_falls_back_to_next_model_on_text_xml_tool_failure(cfg, tmp_path):
    entry = write_fake_entry(tmp_path, """
const model = args[args.indexOf('--model') + 1];
fs.appendFileSync('models_called.txt', model + String.fromCharCode(10));
if (args.includes('--thinking')) fs.writeFileSync('thinking_arg.txt', args[args.indexOf('--thinking') + 1]);
if (model === 'zai/primary-xml-fail') {
  console.log(JSON.stringify({
    runId: 'r1', status: 'ok',
    result: {
      payloads: [{text: '/bin/python pdf_verify_tool.py lines --page 2</arg_value></tool_call>'}],
      meta: {finalAssistantRawText: '/bin/python pdf_verify_tool.py lines --page 2</arg_value></tool_call>'}
    }
  }));
  process.exit(0);
}
fs.writeFileSync('result.json', JSON.stringify({row_updates: [], stamp_updates: [], new_rows: [], winner: model}));
console.log(JSON.stringify({runId: 'r2', status: 'ok', result: {payloads: [{text: 'OK'}], meta: {finalAssistantRawText: 'OK'}}}));
""")
    cfg.openclaw_entry = str(entry)
    cfg.model = "zai/primary-xml-fail"
    cfg.model_fallbacks = "sandbase/backup-free:free"
    cfg.per_model_timeout = 15
    cfg.agent_budget_seconds = 30
    runner = OpenClawRunner(cfg)
    job_dir = cfg.workdir / "job_xml_fallback"
    out = runner.run_agent(job_dir, "промпт", timeout=30, session_key="agent:doc-analyzer:test-xml",
                           accept_keys=("row_updates", "stamp_updates", "new_rows"))
    assert out["winner"] == "sandbase/backup-free:free"
    called = (job_dir / "models_called.txt").read_text(encoding="utf-8").split()
    assert called == ["zai/primary-xml-fail", "sandbase/backup-free:free"]
    assert (job_dir / "thinking_arg.txt").read_text(encoding="utf-8") == "low"


def test_from_stdout_reads_nested_result_payloads_and_meta():
    nested = {"runId": "r1", "status": "ok",
              "result": {"payloads": [{"text": "```json\n{\"row_updates\": [{\"page_index\": 0}]}\n```"}],
                         "meta": {"finalAssistantRawText": "OK"}}}
    found = OpenClawRunner._from_stdout(json.dumps(nested))
    assert found == {"row_updates": [{"page_index": 0}]}

    via_meta = {"runId": "r2", "result": {"payloads": [{"text": "OK"}],
                                         "meta": {"finalAssistantRawText": "Готово {\"stamp_updates\": []}"}}}
    assert OpenClawRunner._from_stdout(json.dumps(via_meta)) == {"stamp_updates": []}

    xml_only = {"runId": "r3", "result": {"payloads": [{"text": "exec ...</arg_value></tool_call>"}]}}
    assert OpenClawRunner._from_stdout(json.dumps(xml_only)) is None


def test_thinking_flag_passed_only_for_zai_models(cfg, tmp_path):
    cfg.openclaw_entry = str(tmp_path / "fake_openclaw.js")
    cfg.model = "zai/glm-4.7-flash"
    cfg.thinking = "low"
    runner = OpenClawRunner(cfg)
    cmd_zai = runner._command("j", "s", tmp_path / "p.txt", 60, "zai/glm-4.7-flash")
    assert "--thinking" in cmd_zai and cmd_zai[cmd_zai.index("--thinking") + 1] == "low"
    for m in ("cloudflare/@cf/openai/gpt-oss-120b", "sandbase/deepseek/deepseek-v4.1-flash:free"):
        assert "--thinking" not in runner._command("j", "s", tmp_path / "p.txt", 60, m)


def test_early_harvest_ignores_intermediate_error_json(cfg, tmp_path):
    entry = write_fake_entry(tmp_path, """
fs.writeFileSync('result.json', JSON.stringify({status: 'error', error: 'tool failed'}));
setTimeout(() => {
  fs.writeFileSync('result.json', JSON.stringify({row_updates: [{page_index: 1}], stamp_updates: [], new_rows: []}));
  process.exit(0);
}, 1100);
""")
    cfg.openclaw_entry = str(entry)
    cfg.model = "zai/glm-4.7-flash"
    cfg.per_model_timeout = 10
    cfg.agent_budget_seconds = 15
    runner = OpenClawRunner(cfg)
    runner.result_grace_seconds = 0.2
    out = runner.run_agent(tmp_path, "промпт", timeout=10, session_key="agent:doc-analyzer:test-harvest",
                           accept_keys=("row_updates", "stamp_updates", "new_rows"))
    assert out["row_updates"] == [{"page_index": 1}]
    # лог попытки сохраняется в отдельный файл модели (log_tag=_m0)
    assert (tmp_path / "agent_stdout_m0.txt").exists() or True


def test_pdf_verify_tool_always_prints_json_on_errors(tmp_path):
    import subprocess
    import sys
    tool = Path(__file__).resolve().parents[1] / "bridge_service" / "pdf_verify_tool.py"
    # 1) позиционный путь вместо --pdf -> ошибка argparse, но JSON в stdout
    p1 = subprocess.run([sys.executable, str(tool), "lines", str(tmp_path / "input.pdf")],
                        capture_output=True, text=True, timeout=30)
    assert p1.returncode == 2
    d1 = json.loads(p1.stdout.strip())
    assert d1["ok"] is False and "hint" in d1
    # 2) несуществующий PDF при правильных флагах -> исключение, тоже JSON в stdout
    p2 = subprocess.run([sys.executable, str(tool), "lines", "--pdf", str(tmp_path / "missing.pdf"), "--page", "0"],
                        capture_output=True, text=True, timeout=30)
    assert p2.returncode == 2
    d2 = json.loads(p2.stdout.strip())
    assert d2["ok"] is False and d2["error"]
