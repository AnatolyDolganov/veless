"""Набор 23 — этап 2 концепта: черновики текстов помощника.

return_reason (причина
возврата офиса по этапам/замечаниям), reply_return (ответ прораба на
возврат); ролевые и статусные гейты, путь «принять» (PATCH note),
аудит assistant_draft и события kind=draft."""
from __future__ import annotations

import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import Suite, run, today  # noqa: E402

BACKEND = pathlib.Path(__file__).resolve().parents[2] / "backend"
os.environ["DATABASE_URL"] = f"sqlite:///{BACKEND / 'data' / 'test_veles.db'}"
sys.path.insert(0, str(BACKEND))


def body(s: Suite) -> None:
    adm = s.client("admin")
    eng = s.client("engineer")

    suffix = "d23"
    uname = f"draft{suffix}"
    created = adm.post("/api/users", json={**s.user_fields(adm),
        "username": uname, "password": "flow123",
        "full_name": "Тест Черновиков", "role": "foreman"})
    if not s.status("создан тестовый прораб", created, 201):
        return
    uid = created.json()["id"]
    tcl = s.client(uname, "flow123")
    try:
        # -------------------------------------------------------------- #
        s.section("сменный отчёт без сравнения с планом")
        from sqlalchemy import select
        from app.database import SessionLocal
        from app.models import Worker
        with SessionLocal() as db:
            wids = db.scalars(select(Worker.id).where(
                Worker.is_active.is_(True)).limit(2)).all()
        rr = tcl.post("/api/reports/rollcall", json={
            "day": today().isoformat(), "shift": "day", "weather": "дождь",
            "brigade": [
                {"worker_id": wids[0], "present": True, "hours": 8},
                {"worker_id": wids[1], "present": False,
                 "absence_reason": "не вышел"},
            ]})
        if not s.status("перекличка с неявкой и дождём", rr, 201):
            return
        rid = rr.json()["id"]
        wt = tcl.get("/api/refs/work-types?limit=1", ).json()["items"][0]
        wi = tcl.post(f"/api/reports/{rid}/work-items", json={
            "work_type_id": wt["id"], "volume": 3, "planned_volume": 10,
            "hours": 4, "status": "done", "section_id": 1})
        if not s.status("работа без обязательной причины создана", wi, 201):
            return
        s.status("черновик сравнения с планом удалён", tcl.post(
            "/api/assistant/draft", json={"kind": "deviation", "report_id": rid}), 422)
        s.status("черновик возврата прорабу → 403", tcl.post(
            "/api/assistant/draft", json={"kind": "return_reason", "report_id": rid}), 403)
        s.status("неизвестный вид черновика → 422", tcl.post(
            "/api/assistant/draft", json={"kind": "poem", "report_id": rid}), 422)

        # -------------------------------------------------------------- #
        s.section("черновик причины возврата (офис)")
        s.status("подпись", tcl.post(f"/api/reports/{rid}/sign", json={}), 200)
        if not s.status("отправка", tcl.post(f"/api/reports/{rid}/submit"), 200):
            return
        d2 = eng.post("/api/assistant/draft", json={
            "kind": "return_reason", "report_id": rid})
        if s.status("черновик возврата → 200", d2, 200):
            t2 = d2.json()["draft"]
            s.check("формула возврата в тексте", "возвращён на доработку" in t2, t2[:90])
        s.status("черновик возврата: отчёт не найден → 404",
                 eng.post("/api/assistant/draft", json={
                     "kind": "return_reason", "report_id": rid + 1000}), 404)

        # -------------------------------------------------------------- #
        s.section("ответ прораба на возврат и путь «принять»")
        ret = eng.post(f"/api/reports/{rid}/return",
                       json={"reason": "Тест возврата: расхождение часов."})
        if not s.status("офис вернул отчёт", ret, 200):
            return
        s.status("черновик возврата на returned → 409", eng.post(
            "/api/assistant/draft", json={"kind": "return_reason", "report_id": rid}), 409)
        d3 = tcl.post("/api/assistant/draft", json={
            "kind": "reply_return", "report_id": rid})
        draft_text = None
        if s.status("черновик ответа → 200", d3, 200):
            draft_text = d3.json()["draft"]
            s.check("причина возврата процитирована",
                    "Тест возврата" in draft_text, draft_text[:90])
            s.check("факт open/resolved указан", bool(d3.json()["facts"]))
        if draft_text:
            p = tcl.patch(f"/api/reports/{rid}", json={"note": draft_text})
            if s.status("принять: PATCH note → 200", p, 200):
                s.check("примечание сохранено", p.json().get("note") == draft_text)
        # после правок статус уходит из returned — черновик ответа закрыт
        tcl.post("/api/reports/rollcall", json={
            "day": today().isoformat(), "shift": "day",
            "brigade": [{"worker_id": wids[0], "present": True, "hours": 8}]})
        s.status("черновик ответа вне returned → 409", tcl.post(
            "/api/assistant/draft", json={"kind": "reply_return", "report_id": rid}), 409)

        # -------------------------------------------------------------- #
        s.section("аудит и события черновиков")
        from sqlalchemy import func as fnc
        from sqlalchemy import select as sel
        from app.database import SessionLocal
        from app.models import AssistantEvent, AuditLog
        with SessionLocal() as db:
            n_aud = db.scalar(sel(fnc.count(AuditLog.id)).where(
                AuditLog.action == "assistant_draft")) or 0
            s.check("аудит assistant_draft пишется", n_aud >= 2, str(n_aud))
            n_ev = db.scalar(sel(fnc.count(AssistantEvent.id)).where(
                AssistantEvent.kind == "draft")) or 0
            s.check("события kind=draft пишутся", n_ev >= 2, str(n_ev))
            keys = db.scalars(sel(AssistantEvent.item_key).where(
                AssistantEvent.kind == "draft")).all()
            s.check("оба вида черновиков в событиях",
                    {"draft.return_reason",
                     "draft.reply_return"} <= set(keys), str(sorted(set(keys))))
    finally:
        s.status("тестовый прораб отключён",
                 adm.post(f"/api/users/{uid}/deactivate"), 200)


if __name__ == "__main__":
    sys.exit(run(Suite("s23_assistant_drafts", "Помощник: черновики текстов (этап 2)"), body))
