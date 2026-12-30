"""Набор 24 — этап 3 концепта: проактивные напоминания помощника.

Сбор поводов (детерминированный), прогон админом через API, дедупликация
«один повод — один канал», суточный лимит, opt-out из профиля, ack,
метрики и аудит. Telegram-канал без токена уходит в skipped (не ломает web).
"""
from __future__ import annotations

import os
import pathlib
import sys
from datetime import datetime

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import Suite, run  # noqa: E402

BACKEND = pathlib.Path(__file__).resolve().parents[2] / "backend"
os.environ["DATABASE_URL"] = f"sqlite:///{BACKEND / 'data' / 'test_veles.db'}"
sys.path.insert(0, str(BACKEND))


def body(s: Suite) -> None:
    adm = s.client("admin")
    eng = s.client("engineer")
    pro = s.client("prorab")

    # ------------------------------------------------------------------ #
    s.section("сбор поводов (unit, детерминированный)")
    from sqlalchemy import func as fnc
    from sqlalchemy import select
    from app import assistant_reminders as AR
    from app.database import SessionLocal
    from app.models import AssistantReminder, User, utcnow
    with SessionLocal() as db:
        occ = AR.collect(db, utcnow())
        s.check("поводы собраны", bool(occ), str(len(occ)))
        kinds = {o.kind for o in occ}
        s.check("вид «returned» присутствует (демо-возвраты)", "returned" in kinds,
                str(sorted(kinds)))
        ids = {o.user_id for o in occ}
        act = set(db.scalars(select(User.id).where(User.is_active.is_(True))).all())
        s.check("поводы только активных пользователей", ids <= act)
        ret_keys = {o.key for o in occ if o.kind == "returned"}
        s.check("ключ повода возврата уникален на отчёт",
                len(ret_keys) == sum(1 for o in occ if o.kind == "returned"))

    # ------------------------------------------------------------------ #
    s.section("прогон через API (админ) и дедупликация")
    r1 = adm.post("/api/assistant/reminders/run")
    if s.status("ручной прогон → 200", r1, 200):
        j1 = r1.json()
        s.check("отправки есть (web-канал)", j1["sent"] > 0, str(j1))
        s.check("by_kind непустой", bool(j1["by_kind"]))
    r2 = adm.post("/api/assistant/reminders/run")
    if s.status("повторный прогон → 200", r2, 200):
        j2 = r2.json()
        s.check("повтор не шлёт то же самое", j2["sent"] == 0, str(j2))
        s.check("поводы учтены как дубликаты", j2["duplicates"] > 0)
    s.status("прогон не-админом → 403", eng.post("/api/assistant/reminders/run"), 403)
    s.status("метрики не-админу → 403", eng.get("/api/assistant/reminders/stats"), 403)

    # ------------------------------------------------------------------ #
    s.section("журнал, ack, opt-out")
    rl = pro.get("/api/assistant/reminders?limit=50")
    if s.status("журнал напоминаний прораба", rl, 200):
        items = rl.json()["items"]
        s.check("прорабу пришли напоминания", len(items) > 0, str(len(items)))
        if items:
            a = pro.post(f"/api/assistant/reminders/{items[0]['id']}/ack")
            if s.status("ack своего напоминания", a, 200):
                s.check("ack установлен", a.json()["ack"] is True)
            s.status("ack чужого напоминания → 404", pro.post(
                f"/api/assistant/reminders/{items[0]['id'] + 1000}/ack"), 404)
    pf = pro.get("/api/assistant/prefs")
    if s.status("prefs прораба", pf, 200):
        s.check("по умолчанию включено", pf.json()["assistant_reminders"] is True)
    s.status("opt-out выключается", pro.post(
        "/api/assistant/prefs", json={"enabled": False}), 200)
    with SessionLocal() as db:
        pro_id = db.scalar(select(User.id).where(User.username == "prorab"))
        n_before = db.scalar(select(fnc.count(AssistantReminder.id)).where(
            AssistantReminder.user_id == pro_id)) or 0
        res = AR.dispatch(db, utcnow())
        n_after = db.scalar(select(fnc.count(AssistantReminder.id)).where(
            AssistantReminder.user_id == pro_id)) or 0
        s.check("opt-out: новых строк прорабу нет", n_after == n_before)
        s.check("opt-out учтён в счётчике", res.get("optout", 0) >= 1, str(res.get("optout")))
    s.status("opt-out включается обратно", pro.post(
        "/api/assistant/prefs", json={"enabled": True}), 200)
    s.status("opt-out: симметричный вход assistant_reminders", pro.post(
        "/api/assistant/prefs", json={"assistant_reminders": False}), 200)
    s.status("opt-out: пустой вход → 422", pro.post(
        "/api/assistant/prefs", json={}), 422)
    s.status("opt-out: assistant_reminders обратно в True", pro.post(
        "/api/assistant/prefs", json={"assistant_reminders": True}), 200)

    # ------------------------------------------------------------------ #
    s.section("суточный лимит на пользователя")
    from app.config import settings as st
    old_cap = st.assistant_reminder_daily_cap
    st.assistant_reminder_daily_cap = 1
    try:
        with SessionLocal() as db:
            db.query(AssistantReminder).filter(
                AssistantReminder.user_id == pro_id).delete()
            db.commit()
            res2 = AR.dispatch(db, utcnow())
            n = db.scalar(select(fnc.count(AssistantReminder.id)).where(
                AssistantReminder.user_id == pro_id)) or 0
            s.check("лимит 1: не больше одной строки", n <= 1, str(n))
            s.check("лимит учтён в счётчике capped", res2.get("capped", 0) >= 1,
                    str(res2.get("capped")))
    finally:
        st.assistant_reminder_daily_cap = old_cap

    # ------------------------------------------------------------------ #
    s.section("метрики и аудит")
    stt = adm.get("/api/assistant/reminders/stats?days=7")
    if s.status("метрики админа → 200", stt, 200):
        j = stt.json()
        s.check("sent_total считается", j["sent_total"] > 0, str(j["sent_total"]))
        s.check("разрез по видам/каналам", bool(j["by"]))
        s.check("метрика просрочки присутствует", "drafts_open_now" in j)
    with SessionLocal() as db:
        from app.models import AuditLog
        n_run = db.scalar(select(fnc.count(AuditLog.id)).where(
            AuditLog.action == "assistant_reminders_run")) or 0
        s.check("аудит прогонов пишется", n_run >= 2, str(n_run))
        n_pf = db.scalar(select(fnc.count(AuditLog.id)).where(
            AuditLog.action == "assistant_prefs")) or 0
        s.check("аудит opt-out пишется", n_pf >= 2, str(n_pf))


if __name__ == "__main__":
    sys.exit(run(Suite("s24_assistant_reminders",
                       "Помощник: проактивные напоминания (этап 3)"), body))
