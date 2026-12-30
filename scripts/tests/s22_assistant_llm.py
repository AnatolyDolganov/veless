"""Набор 22 — LLM-слой помощника (этап 1-LLM): «вопросы к данным».

Режимы: off (503/403/история пуста), on (контракт Ollama-совместимого API
через stub-сервер: обезличенный контекст, таймаут→503, история и аудит),
stub (шаблонный ответ без модели). Прямые проверки шлюза anonymize().

Серверы НЕ плодим: режимы on/stub прогоняются in-process через TestClient
с переключением settings (роутеры читают их на запрос), stub-Ollama —
поток HTTP-сервера в этом же процессе. Пик памяти = один pytest: на хостах
с ~1 ГБ RAM лишние uvicorn'ы под полным прогоном ловили OOM/MemoryError.
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import Suite, run  # noqa: E402

BACKEND = pathlib.Path(__file__).resolve().parents[2] / "backend"
os.environ.update({
    "DATABASE_URL": f"sqlite:///{BACKEND / 'data' / 'test_veles.db'}",
    "USE_ALEMBIC": "0", "DEMO_DATA": "0",
    "CELERY_TASK_ALWAYS_EAGER": "1", "RUN_SCHEDULER": "0",
})
sys.path.insert(0, str(BACKEND))

STUB_PORT = 8199
LAST: dict = {}


class StubOllama(BaseHTTPRequestHandler):
    def log_message(self, *a):  # тихо
        pass

    def _send(self, code: int, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/last":
            self._send(200, LAST)
        else:
            self._send(404, {"error": "nf"})

    def do_POST(self):
        n = int(self.headers.get("content-length") or 0)
        payload = json.loads(self.rfile.read(n) or b"{}")
        LAST.clear()
        LAST.update(payload)
        user = "".join(m.get("content", "") for m in payload.get("messages", [])
                       if m.get("role") == "user")
        if "медленно" in user:
            time.sleep(6)
        self._send(200, {"message": {"content": "MODEL-ANSWER: по очереди и неделе."}})


def body(s: Suite) -> None:
    # ------------------------------------------------------------------ #
    s.section("режим off (по умолчанию на тестовом сервере)")
    eng = s.client("engineer")
    man = s.client("manager")
    pro = s.client("prorab")
    br = eng.get("/api/assistant/briefing")
    if s.status("брифинг инженера", br, 200):
        s.check("ask_available=false при ASSISTANT_LLM=off",
                br.json().get("ask_available") is False)
    s.status("ask при off → 503", eng.post(
        "/api/assistant/ask", json={"question": "очередь?"}), 503)
    s.status("ask прорабу → 403", pro.post(
        "/api/assistant/ask", json={"question": "очередь?"}), 403)
    s.status("chat прорабу → 403", pro.get("/api/assistant/chat"), 403)
    ch = eng.get("/api/assistant/chat")
    if s.status("история вопросов инженера", ch, 200):
        s.check("история — список", isinstance(ch.json().get("items"), list))

    # ------------------------------------------------------------------ #
    s.section("шлюз обезличивания (unit)")
    from sqlalchemy import select
    from app.assistant_llm import anonymize, build_context
    from app.database import SessionLocal
    from app.models import User, Worker
    with SessionLocal() as db:
        wname = db.scalar(select(Worker.full_name).where(
            Worker.is_active.is_(True)))
        uname = db.scalar(select(User.full_name).where(User.id == 1))
        out = anonymize(db, f"Отчёт {wname}; ответственный {uname}.")
        s.check("ФИО сотрудника заменено", wname not in out and "сотрудник №" in out, out)
        s.check("ФИО пользователя заменено", uname not in out and "пользователь №" in out)
        eng_u = db.scalar(select(User).where(User.username == "engineer"))
        lines, keys, facts = build_context(db, eng_u)
        s.check("контекст непустой", bool(lines) and bool(keys), str(keys))
        blob = "\n".join(lines)
        s.check("в контексте нет ФИО сотрудников", wname not in blob)
        s.check("факты для stub собраны", "queue_n" in facts and "week_total" in facts)

    # ------------------------------------------------------------------ #
    s.section("режим on: контракт Ollama-совместимого API (stub-сервер)")
    srv = ThreadingHTTPServer(("127.0.0.1", STUB_PORT), StubOllama)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    from app.config import settings
    from app.main import app as fastapi_app
    from fastapi.testclient import TestClient
    saved = (settings.assistant_llm, settings.assistant_llm_url,
             settings.assistant_llm_timeout)
    settings.assistant_llm = "on"
    settings.assistant_llm_url = f"http://127.0.0.1:{STUB_PORT}"
    settings.assistant_llm_timeout = 2
    try:
        with TestClient(fastapi_app) as c:
            if not s.check("приложение в режиме on отвечает (in-process)",
                           c.get("/health").status_code == 200):
                return
            tok = c.post("/api/auth/login", json={
                "username": "engineer", "password": "demo123"}).json()["access_token"]
            H = {"Authorization": f"Bearer {tok}"}
            r = c.post("/api/assistant/ask", headers=H,
                       json={"question": "Сколько отчётов в очереди проверки?"})
            if s.status("ask через локальную модель → 200", r, 200):
                j = r.json()
                s.check("ответ модели отдан", j["answer"].startswith("MODEL-ANSWER"), j["answer"][:60])
                s.check("model = qwen3:4b по умолчанию", j["model"] == "qwen3:4b")
                s.check("ключи контекста в ответе", "queue" in j["context_keys"])
            last = httpx.get(f"http://127.0.0.1:{STUB_PORT}/last", timeout=5).json()
            msgs = last.get("messages") or []
            s.check("системный промпт в запросе", bool(msgs) and msgs[0]["role"] == "system"
                    and "ВелесстройМонтаж" in msgs[0]["content"])
            ucontent = msgs[1]["content"] if len(msgs) > 1 else ""
            s.check("контекст и вопрос в user-сообщении",
                    "Очередь проверки:" in ucontent and "Вопрос:" in ucontent)
            s.check("обезличено: нет ФИО в запросе к модели",
                    (wname or "___") not in ucontent)
            s.check("options: температура и контекст", (last.get("options") or {}).get("num_ctx") == 4096)
            r2 = c.post("/api/assistant/ask", headers=H,
                        json={"question": "ответь медленно пожалуйста"})
            s.status("таймаут модели → 503 llm_unavailable", r2, 503)
            hist = c.get("/api/assistant/chat?limit=5", headers=H).json()["items"]
            s.check("история: 2 записи", len(hist) == 2, str(len(hist)))
            if len(hist) == 2:
                s.check("свежая запись — неудачная", hist[0]["ok"] is False)
                s.check("первая удачная запись с ответом", hist[1]["ok"] is True
                        and hist[1]["answer"].startswith("MODEL-ANSWER"))
            with SessionLocal() as db:
                from sqlalchemy import func as fnc
                from app.models import AssistantChat, AssistantEvent, AuditLog
                n_bad = db.scalar(select(fnc.count(AssistantChat.id)).where(
                    AssistantChat.ok.is_(False))) or 0
                s.check("неудачная попытка в assistant_chats", n_bad >= 1)
                n_ev = db.scalar(select(fnc.count(AssistantEvent.id)).where(
                    AssistantEvent.kind == "ask", AssistantEvent.provider == "ollama")) or 0
                s.check("события ask провайдера ollama", n_ev >= 2)
                n_aud = db.scalar(select(fnc.count(AuditLog.id)).where(
                    AuditLog.action == "assistant_ask")) or 0
                s.check("аудит assistant_ask пишется", n_aud >= 2)

            # ---------------------------------------------------------- #
            s.section("режим stub: шаблонный ответ без модели")
            settings.assistant_llm = "stub"
            if s.check("приложение в режиме stub отвечает (in-process)",
                       c.get("/health").status_code == 200):
                tok2 = c.post("/api/auth/login", json={
                    "username": "manager", "password": "demo123"}).json()["access_token"]
                H2 = {"Authorization": f"Bearer {tok2}"}
                r3 = c.post("/api/assistant/ask", headers=H2,
                            json={"question": "Как неделя по отчётам?"})
                if s.status("ask в stub-режиме → 200", r3, 200):
                    j3 = r3.json()
                    s.check("шаблонный ответ с фактами", "По данным на сегодня" in j3["answer"])
                    s.check("model=stub", j3["model"] == "stub")
                    br2 = c.get("/api/assistant/briefing", headers=H2).json()
                    s.check("ask_available=true для руководителя в stub",
                            br2.get("ask_available") is True)
    finally:
        (settings.assistant_llm, settings.assistant_llm_url,
         settings.assistant_llm_timeout) = saved
        srv.shutdown()


if __name__ == "__main__":
    sys.exit(run(Suite("s22_assistant_llm", "LLM-слой помощника: вопросы к данным"), body))
