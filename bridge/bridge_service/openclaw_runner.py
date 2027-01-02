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
    supports_accept_keys = True
    # Пауза ожидания стабильного result.json, после которой зависший агентский CLI завершается принудительно
    result_grace_seconds: float = 15.0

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

    def _candidate_models(self) -> list[str]:
        raw = [getattr(self.config, "model", "") or ""]
        raw += str(getattr(self.config, "model_fallbacks", "") or "").split(",")
        out: list[str] = []
        for item in raw:
            model = item.strip()
            if model and model not in out:
                out.append(model)
        return out

    def _command(self, job_id: str, session_key: str, prompt_file: Path, timeout_s: int,
                 model_name: str = "") -> list[str]:
        if self.config.openclaw_entry:
            cmd = [self.config.node_bin, self.config.openclaw_entry]
        else:
            binary = shutil.which("openclaw")
            if not binary:
                raise BridgeAgentError("OpenClaw CLI не найден на сервере")
            cmd = [binary]
        cmd = cmd + [
            "agent",
            "--agent", self.config.agent_id,
            "--session-key", session_key or f"agent:{self.config.agent_id}:veles-bridge-{job_id}",
            "--model", model_name or self.config.model,
            "--message-file", str(prompt_file),
            "--json",
            "--timeout", str(int(timeout_s)),
        ]
        thinking = str(getattr(self.config, "thinking", "") or "").strip()
        # Уровень "low" поддерживают только модели Z.AI: cloudflare/gpt-oss принимает только off/ultra,
        # у sandbase/deepseek не передаём флаг, чтобы не сбивать рабочий режим модели.
        target_model = model_name or self.config.model
        if thinking and str(target_model).startswith("zai/"):
            cmd += ["--thinking", thinking]
        return cmd

    def run_agent(self, job_dir: Path, prompt: str, *, timeout: int | None = None,
                  session_key: str = "", accept_keys: tuple[str, ...] | None = None) -> dict:
        """Пробует primary и резервные модели по очереди в рамках общего бюджета времени.

        При 429/перегрузке провайдера CLI `openclaw agent --model ...` может долго
        ретраить одну модель. Ограничиваем попытку `per_model_timeout` и переходим к следующей.
        """
        job_dir = Path(job_dir).resolve()
        job_dir.mkdir(parents=True, exist_ok=True)
        prompt_file = job_dir / "prompt.txt"
        prompt_file.write_text(prompt, encoding="utf-8")
        timeout_s = timeout or self.config.default_timeout
        budget_s = min(timeout_s, max(1, int(getattr(self.config, "agent_budget_seconds", 360))))
        per_model_s = max(1, int(getattr(self.config, "per_model_timeout", 150)))
        overall_deadline = time.time() + budget_s

        last_error: Exception | None = None
        model_errors: list[str] = []
        for index, model_name in enumerate(self._candidate_models()):
            remaining_budget = overall_deadline - time.time()
            if remaining_budget <= 0.5:
                break
            attempt_timeout = min(per_model_s, remaining_budget)
            # Первый вызов сохраняет исходный session_key (совместимость и трассировка),
            # резервные модели получают отдельную чистую сессию.
            attempt_key = session_key if index == 0 else f"{session_key or f'agent:{self.config.agent_id}:veles-bridge-{job_dir.name}'}:m{index}"
            try:
                return self._run_single_model(
                    job_dir, prompt, prompt_file, model_name, attempt_timeout, attempt_key,
                    accept_keys=accept_keys, log_tag=f"_m{index}",
                )
            except (BridgeTimeoutError, BridgeAgentError) as exc:
                last_error = exc
                model_errors.append(f"{model_name}: {str(exc)[-220:]}")
                # Убираем недописанный/частичный файл, чтобы следующая модель не подобрала его.
                try:
                    (job_dir / "result.json").unlink(missing_ok=True)
                except OSError:
                    pass

        summary = "; ".join(model_errors)[:900]
        if isinstance(last_error, BridgeTimeoutError):
            raise BridgeTimeoutError(f"{last_error} | итог по моделям: {summary}")
        if isinstance(last_error, BridgeAgentError):
            raise BridgeAgentError(f"{last_error} | итог по моделям: {summary}")
        raise BridgeTimeoutError(f"Превышен общий бюджет ожидания агента ({int(budget_s)} с) | {summary}")

    def _run_single_model(self, job_dir: Path, prompt: str, prompt_file: Path, model_name: str,
                          timeout_s: float, session_key: str,
                          accept_keys: tuple[str, ...] | None = None, log_tag: str = "") -> dict:
        cmd = self._command(job_dir.name, session_key, prompt_file, int(timeout_s), model_name)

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
        result_file = job_dir / "result.json"
        start_ts = time.time()
        buf: dict = {}

        def _communicate():
            buf["out"], buf["err"] = proc.communicate()

        worker = threading.Thread(target=_communicate, daemon=True)
        worker.start()
        deadline = start_ts + timeout_s
        ready_since = None
        last_mtime = None
        harvested = False

        while worker.is_alive():
            remaining = deadline - time.time()
            if remaining <= 0:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    proc.kill()
                worker.join(timeout=10)
                self._write_logs(job_dir, buf.get("out", b""), buf.get("err", b""), log_tag=log_tag)
                raise BridgeTimeoutError(f"Превышено время ожидания агента ({timeout_s} с)")
            worker.join(timeout=min(2.0, max(0.1, remaining)))
            if not worker.is_alive():
                break
            # Ранний сбор: агент записал свежий И ПРИГОДНЫЙ result.json, но продолжает крутить ход.
            # Мусорный/промежуточный JSON (например {"status": "error"}) не должен убивать процесс.
            try:
                if result_file.is_file():
                    stat = result_file.stat()
                    if stat.st_size > 2 and stat.st_mtime >= start_ts - 2:
                        if last_mtime is None or stat.st_mtime != last_mtime:
                            last_mtime = stat.st_mtime
                            ready_since = time.time()
                        elif ready_since is not None and time.time() - ready_since >= self.result_grace_seconds:
                            candidate = json.loads(result_file.read_text(encoding="utf-8"))
                            if self._accept_result(candidate, accept_keys):
                                harvested = True
                                break
            except (OSError, ValueError):
                ready_since = None

        if harvested:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                try:
                    proc.kill()
                except OSError:
                    pass
            worker.join(timeout=10)

        stdout_b = buf.get("out", b"")
        stderr_b = buf.get("err", b"")
        self._write_logs(job_dir, stdout_b, stderr_b, log_tag=log_tag)
        if not harvested and proc.returncode not in (0, None):
            # Код возврата CLI может быть 1 (например 429 у провайдера), а текст ошибки — в stdout.
            tail = (stderr_b.decode("utf-8", errors="replace") + "\n" + stdout_b.decode("utf-8", errors="replace"))[-1500:]
            # Сохраняем и сам валидный result.json, если он появился незадолго до завершения, несмотря на rc!=0
            if result_file.is_file():
                try:
                    data = json.loads(result_file.read_text(encoding="utf-8"))
                    if self._accept_result(data, accept_keys):
                        return data
                except (ValueError, OSError):
                    pass
            raise BridgeAgentError(f"OpenClaw завершился с кодом {proc.returncode}: {tail[-400:]}")

        if result_file.is_file():
            try:
                if result_file.stat().st_mtime >= start_ts - 2:
                    data = json.loads(result_file.read_text(encoding="utf-8"))
                    if self._accept_result(data, accept_keys):
                        return data
            except (ValueError, OSError):
                pass

        extracted = self._from_stdout(stdout_b.decode("utf-8", errors="replace"))
        if self._accept_result(extracted, accept_keys):
            return extracted
        # Модель завершилась с кодом 0, но выдала текстовый план/XML-теги вместо JSON:
        # это BridgeAgentError, чтобы run_agent перешёл к следующей резервной модели.
        raise BridgeAgentError(f"Модель {model_name} не вернула пригодный результат (result.json или JSON в ответе)")

    @staticmethod
    def _write_logs(job_dir: Path, stdout_b: bytes, stderr_b: bytes, log_tag: str = "") -> None:
        try:
            safe_tag = "".join(ch for ch in str(log_tag) if ch.isalnum() or ch in "_-")
            (job_dir / f"agent_stdout{safe_tag}.txt").write_bytes(stdout_b[-2_000_000:])
            (job_dir / f"agent_stderr{safe_tag}.txt").write_bytes(stderr_b[-100_000:])
            if not safe_tag:
                (job_dir / "agent_stdout.txt").write_bytes(stdout_b[-2_000_000:])
                (job_dir / "agent_stderr.txt").write_bytes(stderr_b[-100_000:])
        except OSError:
            pass

    @staticmethod
    def _accept_result(data, accept_keys: tuple[str, ...] | None = None) -> bool:
        if not isinstance(data, dict) or not data:
            return False
        # Конверт CLI `openclaw agent --json` ({"runId":..., "result": {...}}) — не ответ-патч агента.
        if "runId" in data and isinstance(data.get("result"), dict) and not any(
            k in data for k in ("row_updates", "stamp_updates", "new_rows", "suggested_options")
        ):
            return False
        if accept_keys and not any(k in data for k in accept_keys):
            return False
        return True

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
        if not isinstance(outer, dict):
            return None

        # Реальный вывод `openclaw agent --json` кладёт payloads и meta внутрь outer["result"],
        # а старые тестовые моки кладут payloads на верхний уровень — поддерживаем оба формата.
        inner = outer.get("result") if isinstance(outer.get("result"), dict) else {}
        texts: list[str] = []
        for container in (outer, inner):
            if isinstance(container.get("payloads"), list):
                for item in container["payloads"]:
                    if isinstance(item, dict) and isinstance(item.get("text"), str):
                        texts.append(item["text"])
        for meta in (inner.get("meta"), outer.get("meta")):
            if isinstance(meta, dict):
                for key in ("finalAssistantRawText", "finalAssistantMessageRawText"):
                    val = meta.get(key)
                    if isinstance(val, str) and val.strip() and val.strip() != "OK":
                        texts.append(val)

        for text in texts:
            found = decode_candidate(text)
            if found is not None and not ("runId" in found and isinstance(found.get("result"), dict)):
                return found

        if texts or inner or "payloads" in outer:
            # Это конверт CLI, но ни в одном payload/meta не нашлось JSON-объекта —
            # не отдаём сам конверт как «успешный» результат модели.
            return None
        return outer
