import json
import os
from pathlib import Path
import time

import pytest

from bridge_service.openclaw_runner import BridgeAgentError, BridgeTimeoutError, OpenClawRunner


def write_fake_entry(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "fake_openclaw.js"
    p.write_text("const fs = require('fs');\nconst args = process.argv.slice(2);\n" + body, encoding="utf-8")
    return p


def test_runner_success_writes_result_and_checks_args(cfg, tmp_path):
    entry = write_fake_entry(tmp_path, """
fs.writeFileSync('captured_args.json', JSON.stringify(args));
const result = {summary: 'ok', suggested_options: {}, notes: []};
fs.writeFileSync('result.json', JSON.stringify(result));
console.log(JSON.stringify({payloads: [{text: 'OK'}]}));
""")
    cfg.openclaw_entry = str(entry)
    runner = OpenClawRunner(cfg)
    job_dir = cfg.workdir / "job_test1"
    out = runner.run_agent(job_dir, "Тестовый промпт", timeout=30, session_key="agent:doc-analyzer:veles-bridge-test1")
    assert out["summary"] == "ok"
    args = json.loads((job_dir / "captured_args.json").read_text())
    assert "agent" in args and "--message-file" in args and "--timeout" in args
    assert "--session-key" in args and "agent:doc-analyzer:veles-bridge-test1" in args
    assert "--deliver" not in args and "--local" not in args
    assert (job_dir / "prompt.txt").read_text(encoding="utf-8") == "Тестовый промпт"


def test_runner_falls_back_to_stdout_payloads(cfg, tmp_path):
    entry = write_fake_entry(tmp_path, """
const payload = {summary: 'из stdout', suggested_options: {concrete_work_id: 5}, notes: ['n1']};
console.log(JSON.stringify({payloads: [{text: JSON.stringify(payload)}]}));
""")
    cfg.openclaw_entry = str(entry)
    runner = OpenClawRunner(cfg)
    out = runner.run_agent(cfg.workdir / "job_test2", "промпт", timeout=30)
    assert out["summary"] == "из stdout" and out["suggested_options"]["concrete_work_id"] == 5


def test_runner_timeout_kills_process_group(cfg, tmp_path):
    entry = write_fake_entry(tmp_path, """
fs.writeFileSync('pid.txt', String(process.pid));
setTimeout(() => {}, 60000);
""")
    cfg.openclaw_entry = str(entry)
    runner = OpenClawRunner(cfg)
    job_dir = cfg.workdir / "job_timeout"
    t0 = time.time()
    with pytest.raises(BridgeTimeoutError):
        runner.run_agent(job_dir, "промпт", timeout=1)
    assert time.time() - t0 < 8
    pid = int((job_dir / "pid.txt").read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_runner_nonzero_exit_raises_agent_error(cfg, tmp_path):
    entry = write_fake_entry(tmp_path, """
process.stderr.write('boom error');
process.exit(3);
""")
    cfg.openclaw_entry = str(entry)
    runner = OpenClawRunner(cfg)
    with pytest.raises(BridgeAgentError):
        runner.run_agent(cfg.workdir / "job_fail", "промпт", timeout=10)


def test_cleanup_old_jobs_only_removes_old_job_dirs(cfg):
    old_job = cfg.workdir / "job_old"
    old_job.mkdir(parents=True)
    keep = cfg.workdir / "other_dir"
    keep.mkdir(parents=True)
    old_ts = time.time() - 3 * 3600
    os.utime(old_job, (old_ts, old_ts))
    cfg.job_retention_hours = 1
    runner = OpenClawRunner(cfg)
    assert runner.cleanup_old_jobs() == 1
    assert not old_job.exists() and keep.exists()


def test_runner_harvests_stale_hanging_agent_after_result_written(cfg, tmp_path):
    entry = write_fake_entry(tmp_path, """
setTimeout(() => {
  fs.writeFileSync('result.json', JSON.stringify({row_updates: [], stamp_updates: [], new_rows: []}));
}, 300);
setTimeout(() => {}, 60000);
""")
    cfg.openclaw_entry = str(entry)
    runner = OpenClawRunner(cfg)
    runner.result_grace_seconds = 1.5
    t0 = time.time()
    out = runner.run_agent(cfg.workdir / "job_harvest", "промпт", timeout=30)
    elapsed = time.time() - t0
    assert out == {"row_updates": [], "stamp_updates": [], "new_rows": []}
    assert elapsed < 15, f"Ожидали ранний выход по result.json (<15 с), получили {elapsed:.1f} с"


def test_runner_falls_back_to_next_model_on_timeout(cfg, tmp_path):
    entry = write_fake_entry(tmp_path, """
const model = args[args.indexOf('--model') + 1];
if (model === cfg_model) { setTimeout(() => {}, 60000); }
else {
  fs.writeFileSync('result.json', JSON.stringify({row_updates: [], model_used: model}));
  console.log(JSON.stringify({payloads: [{text: 'OK'}]}));
}
""".replace("cfg_model", '"primary/locked"'))
    cfg.openclaw_entry = str(entry)
    cfg.model = "primary/locked"
    cfg.model_fallbacks = "backup/good"
    cfg.per_model_timeout = 1
    cfg.agent_budget_seconds = 15
    runner = OpenClawRunner(cfg)
    out = runner.run_agent(cfg.workdir / "job_fb", "промпт", timeout=60, session_key="agent:doc-analyzer:veles-bridge-fb")
    assert out["model_used"] == "backup/good"


def test_runner_budget_limits_total_wait(cfg, tmp_path):
    entry = write_fake_entry(tmp_path, "setTimeout(() => {}, 60000);")
    cfg.openclaw_entry = str(entry)
    cfg.model = "m1"
    cfg.model_fallbacks = "m2,m3"
    cfg.per_model_timeout = 30
    cfg.agent_budget_seconds = 2
    runner = OpenClawRunner(cfg)
    t0 = time.time()
    with pytest.raises(BridgeTimeoutError):
        runner.run_agent(cfg.workdir / "job_budget", "промпт", timeout=60)
    assert time.time() - t0 < 10
