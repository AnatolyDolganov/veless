"""Набор 25 — системный автозапуск Ollama при старте веб-приложения.

Модуль app/ollama_autostart.py: probe/поиск бинаря, подъём `ollama serve`
дочерним процессом (OLLAMA_HOST из ASSISTANT_LLM_URL, профиль под 8 ГБ RAM),
внешняя Ollama не трогается (already), мягкая деградация (no_binary/failed),
autopull модели, остановка дочернего процесса при shutdown, флаг состояния
в /healthz. Реальная Ollama не требуется: бинарь имитируется исполняемым
python-скриптом (serve — HTTP /api/version + /api/tags).
"""
from __future__ import annotations

import json
import os
import pathlib
import socket
import stat
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import Suite, run  # noqa: E402

BACKEND = pathlib.Path(__file__).resolve().parents[2] / "backend"
os.environ["DATABASE_URL"] = f"sqlite:///{BACKEND / 'data' / 'test_veles.db'}"
os.environ.setdefault("RUN_SCHEDULER", "0")
os.environ.setdefault("USE_ALEMBIC", "0")
os.environ.setdefault("DEMO_DATA", "0")
os.environ.setdefault("CELERY_TASK_ALWAYS_EAGER", "1")
sys.path.insert(0, str(BACKEND))

import tempfile

TMP = pathlib.Path(tempfile.mkdtemp(prefix="veles-s25-"))

FAKE_OLLAMA = r'''#!/usr/bin/env python3
"""Фейковый бинарь ollama: serve — HTTP-заглушка, pull — запись в лог."""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

log = os.environ.get("FAKE_OLLAMA_LOG")
if log:
    with open(log, "a") as f:
        f.write(" ".join(sys.argv[1:]) + "\n")

cmd = sys.argv[1] if len(sys.argv) > 1 else ""
if cmd == "pull":
    sys.exit(0)
if cmd == "serve":
    host = os.environ.get("OLLAMA_HOST", "127.0.0.1:11434")
    port = int(host.rsplit(":", 1)[1])

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path == "/api/version":
                body = {"version": "0.0.0-fake"}
            elif self.path == "/api/tags":
                body = {"models": []}
            else:
                body = {}
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    HTTPServer(("127.0.0.1", port), H).serve_forever()
sys.exit(0)
'''

FAILING_OLLAMA = "#!/usr/bin/env python3\nimport sys\nsys.exit(3)\n"


def _mkbin(name: str, src: str) -> str:
    TMP.mkdir(parents=True, exist_ok=True)
    p = TMP / name
    p.write_text(src)
    p.chmod(p.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return str(p)


def free_port() -> int:
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        return sk.getsockname()[1]


def wait_probe(oa, url: str, want: bool, timeout: float = 6.0) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if oa.probe(url) == want:
            return True
        time.sleep(0.25)
    return oa.probe(url) == want


def body(s: Suite) -> None:
    from app import ollama_autostart as oa
    from app.config import Settings, get_settings

    fake = _mkbin("fake-ollama", FAKE_OLLAMA)
    failing = _mkbin("fail-ollama", FAILING_OLLAMA)
    settings = get_settings()
    saved = (settings.assistant_llm_url, settings.ollama_bin,
             settings.ollama_autostart_wait, settings.assistant_llm_autopull,
             settings.assistant_llm_autostart)

    # ------------------------------------------------------------------ #
    s.section("probe и поиск бинаря (unit)")
    port_ext = free_port()
    ext = subprocess.Popen([fake, "serve"], env=dict(os.environ,
                           OLLAMA_HOST=f"127.0.0.1:{port_ext}"),
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        s.check("probe отвечает на живом API",
                wait_probe(oa, f"http://127.0.0.1:{port_ext}", True), str(port_ext))
        s.check("probe=False на свободном порту",
                not oa.probe(f"http://127.0.0.1:{free_port()}"))
        settings.ollama_bin = fake
        s.eq("find_binary находит явный путь", oa.find_binary(), fake)
        settings.ollama_bin = "/nonexistent/ollama-xyz"
        s.check("find_binary=None для несуществующего", oa.find_binary() is None)
        settings.ollama_bin = fake
    finally:
        ext.terminate()
        ext.wait(timeout=5)

    # ------------------------------------------------------------------ #
    s.section("автозапуск: serve поднимается и гасится")
    port_a = free_port()
    settings.assistant_llm_url = f"http://127.0.0.1:{port_a}"
    settings.ollama_autostart_wait = 10
    oa.stop_ollama()
    res = oa.ensure_ollama()
    s.eq("ensure → started", res.get("status"), "started")
    s.check("API сайдкара отвечает", wait_probe(oa, settings.assistant_llm_url, True))
    s.check("pid дочернего процесса записан", int(res.get("pid") or 0) > 0, str(res))
    oa.stop_ollama()
    s.check("после stop_ollama порт закрыт",
            wait_probe(oa, settings.assistant_llm_url, False))

    # ------------------------------------------------------------------ #
    s.section("внешняя Ollama не перезапускается")
    port_b = free_port()
    settings.assistant_llm_url = f"http://127.0.0.1:{port_b}"
    ext2 = subprocess.Popen([fake, "serve"], env=dict(os.environ,
                            OLLAMA_HOST=f"127.0.0.1:{port_b}"),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_probe(oa, settings.assistant_llm_url, True)
        oa.stop_ollama()
        res = oa.ensure_ollama()
        s.eq("ensure → already (внешний сервис)", res.get("status"), "already")
        oa.stop_ollama()
        s.check("внешний процесс не тронут", oa.probe(settings.assistant_llm_url))
    finally:
        ext2.terminate()
        ext2.wait(timeout=5)

    # ------------------------------------------------------------------ #
    s.section("мягкая деградация (без исключений)")
    port_c = free_port()
    settings.assistant_llm_url = f"http://127.0.0.1:{port_c}"
    settings.ollama_bin = "/nonexistent/ollama-xyz"
    res = oa.ensure_ollama()
    s.eq("нет бинаря → no_binary", res.get("status"), "no_binary")
    s.check("приложение продолжает работать (возвращён dict)", isinstance(res, dict))
    settings.ollama_bin = failing
    res = oa.ensure_ollama()
    s.eq("бинарь падает → failed", res.get("status"), "failed")
    s.check("failed содержит detail", bool(res.get("detail")), str(res))
    settings.ollama_bin = fake

    # ------------------------------------------------------------------ #
    s.section("autopull модели")
    port_d = free_port()
    settings.assistant_llm_url = f"http://127.0.0.1:{port_d}"
    settings.assistant_llm_autopull = True
    logf = TMP / "fake-ollama.log"
    logf.unlink(missing_ok=True)
    os.environ["FAKE_OLLAMA_LOG"] = str(logf)
    oa.stop_ollama()
    res = oa.ensure_ollama()
    s.eq("ensure → started (autopull)", res.get("status"), "started")
    t0 = time.time()
    lines: list[str] = []
    while time.time() - t0 < 6:
        lines = logf.read_text().splitlines() if logf.exists() else []
        if any("pull" in ln for ln in lines):
            break
        time.sleep(0.25)
    s.check("serve зафиксирован в логе бинаря", any("serve" in ln for ln in lines),
            str(lines))
    s.check("pull модели запущен фоново", any("pull" in ln for ln in lines), str(lines))
    s.check("pull тянет модель из конфига",
            any(settings.assistant_llm_model in ln for ln in lines), str(lines))
    os.environ.pop("FAKE_OLLAMA_LOG", None)
    settings.assistant_llm_autopull = False
    oa.stop_ollama()
    wait_probe(oa, settings.assistant_llm_url, False)

    # ------------------------------------------------------------------ #
    s.section("конфиг и /healthz (in-process TestClient)")
    d = Settings()
    s.check("по умолчанию автозапуск выключен", d.assistant_llm_autostart is False)
    s.eq("бинарь по умолчанию — 'ollama'", d.ollama_bin, "ollama")

    from fastapi.testclient import TestClient
    settings.assistant_llm_autostart = False
    from app.main import app
    with TestClient(app) as tc:
        hz = tc.get("/health").json()
        s.check("флаг выключен → в /healthz нет поля ollama", "ollama" not in hz,
                json.dumps(hz)[:200])

    port_e = free_port()
    settings.assistant_llm_autostart = True
    settings.assistant_llm_url = f"http://127.0.0.1:{port_e}"
    settings.ollama_bin = fake
    oa.stop_ollama()
    with TestClient(app) as tc:
        st = None
        t0 = time.time()
        while time.time() - t0 < 12:
            st = (tc.get("/health").json().get("ollama") or {}).get("status")
            if st in ("started", "already", "failed", "no_binary"):
                break
            time.sleep(0.3)
        s.eq("lifespan поднял сайдкар (healthz.ollama)", st, "started")
    s.check("при shutdown дочерний процесс погашен",
            wait_probe(oa, f"http://127.0.0.1:{port_e}", False))

    # восстановить конфиг процесса
    (settings.assistant_llm_url, settings.ollama_bin, settings.ollama_autostart_wait,
     settings.assistant_llm_autopull, settings.assistant_llm_autostart) = saved
    oa.stop_ollama()


if __name__ == "__main__":
    import shutil

    try:
        sys.exit(run(Suite("s25_ollama_autostart",
                           "Системный автозапуск Ollama при старте приложения"), body))
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
