"""Запуск OpenClaw CLI в изолированной сессии на задачу (без shell и внешней доставки)."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import threading
import time


class BridgeTimeoutError(Exception):
    """Истекло время ожидания ответа агента."""


class BridgeAgentError(Exception):
    """Агент завершился с ошибкой или не вернул пригодный результат."""


class OpenClawRunner:
    def __init__(self, config):
        self.config = config
        self._lock = threading.Lock()
        self._active = 0

    def try_acquire_slot(self) -> bool:
        with self._lock:
            if self._active >= self.config.max_concurrent_jobs:
                return False
            self._active += 1
            return True

    def release_slot(self) -> None:
        with self._lock:
            self._active = max(0, self._active - 1)

    def get_active_jobs_count(self) -> int:
        with self._lock:
            return self._active

    def openclaw_available(self) -> bool:
        if self.config.openclaw_entry:
            return Path(self.config.openclaw_entry).is_file()
        return bool(shutil.which("openclaw") or shutil.which(self.config.node_bin))

    def cleanup_old_jobs(self) -> int:
        removed = 0
        cutoff = time.time() - self.config.job_retention_hours * 3600
        if not self.config.workdir.is_dir():
            return 0
        for item in self.config.workdir.glob("job_*"):
            try:
                if item.is_dir() and item.stat().st_mtime < cutoff:
                    shutil.rmtree(item)
                    removed += 1
            except OSError:
                continue
        return removed

    def _command(self, job_id: str, session_key: str, prompt_file: Path, timeout_s: int) -> list[str]:
        if self.config.openclaw_entry:
            cmd = [self.config.node_bin, self.config.openclaw_entry]
        else:
            binary = shutil.which("openclaw")
            if not binary:
                raise BridgeAgentError("OpenClaw CLI не найден на сервере")
            cmd = [binary]
        return cmd + [
            "agent",
            "--agent", self.config.agent_id,
            "--session-key", session_key or f"agent:{self.config.agent_id}:veles-bridge-{job_id}",
            "--model", self.config.model,
            "--message-file", str(prompt_file),
            "--json",
            "--timeout", str(int(timeout_s)),
        ]

    def run_agent(self, job_dir: Path, prompt: str, *, timeout: int | None = None,
                  session_key: str = "") -> dict:
        job_dir = Path(job_dir).resolve()
        job_dir.mkdir(parents=True, exist_ok=True)
        prompt_file = job_dir / "prompt.txt"
        prompt_file.write_text(prompt, encoding="utf-8")
        timeout_s = timeout or self.config.default_timeout
        cmd = self._command(job_dir.name, session_key, prompt_file, timeout_s)

        env = {
            "HOME": os.environ.get("HOME") or str(Path.home()),
            "PATH": os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin",
            "NO_COLOR": "1",
        }
        proc = subprocess.Popen(
            cmd, cwd=str(job_dir), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout_b, stderr_b = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired as exc:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            stdout_b, stderr_b = proc.communicate()
            self._write_logs(job_dir, stdout_b, stderr_b)
            raise BridgeTimeoutError(f"Превышено время ожидания агента ({timeout_s} с)") from exc

        self._write_logs(job_dir, stdout_b, stderr_b)
        if proc.returncode != 0:
            tail = stderr_b.decode("utf-8", errors="replace")[-1500:]
            raise BridgeAgentError(f"OpenClaw завершился с кодом {proc.returncode}: {tail[-400:]}")

        result_file = job_dir / "result.json"
        if result_file.is_file():
            try:
                data = json.loads(result_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (ValueError, OSError):
                pass

        extracted = self._from_stdout(stdout_b.decode("utf-8", errors="replace"))
        if extracted is not None:
            return extracted
        raise BridgeAgentError("Агент не оставил валидного result.json и JSON в ответе")

    @staticmethod
    def _write_logs(job_dir: Path, stdout_b: bytes, stderr_b: bytes) -> None:
        try:
            (job_dir / "agent_stdout.txt").write_bytes(stdout_b[-2_000_000:])
            (job_dir / "agent_stderr.txt").write_bytes(stderr_b[-100_000:])
        except OSError:
            pass

    @staticmethod
    def _from_stdout(stdout: str) -> dict | None:
        def decode_candidate(text: str):
            text = text.strip()
            if text.startswith("```"):
                lines = text.splitlines()
                if len(lines) >= 2:
                    text = "\n".join(lines[1:-1]).strip()
            try:
                val = json.loads(text)
                return val if isinstance(val, dict) else None
            except ValueError:
                start, end = text.find("{"), text.rfind("}")
                if start != -1 and end > start:
                    try:
                        val = json.loads(text[start:end + 1])
                        return val if isinstance(val, dict) else None
                    except ValueError:
                        return None
            return None

        outer = decode_candidate(stdout)
        if outer and isinstance(outer.get("payloads"), list):
            for item in outer["payloads"]:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    found = decode_candidate(item["text"])
                    if found is not None:
                        return found
            return None
        return outer
