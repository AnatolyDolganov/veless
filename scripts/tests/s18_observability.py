"""Набор 18 — безопасность и наблюдаемость (этап B): rate-limit логина,
request_id и защитные заголовки, JSON-логи, телеметрия SPA, оптимистичная
блокировка справочников (version), push просроченных отчётов."""
from __future__ import annotations

import json
import logging
import os
import pathlib
import sys
from datetime import timedelta

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import Suite, run, today, uid  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
TEST_DB = BACKEND / "data" / "test_veles.db"


def body(s: Suite) -> None:
    sys.path.insert(0, str(BACKEND))
    os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB}"

    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import AuditLog, Notification, ShiftReport, Site, User

    # ------------------------------------------------------------------ #
    s.section("rate_limit: модуль (unit)")
    from app import rate_limit as rl

    rl.reset("s18-unit")
    for _ in range(3):
        rl.register("s18-unit")
    over, retry = rl.blocked("s18-unit", 3, 60)
    s.check("после 3 событий ключ заблокирован", over is True and retry > 0,
            f"{over}/{retry}")
    s.eq("не заблокирован при лимите выше счётчика", rl.blocked("s18-unit", 10, 60)[0], False)
    rl.reset("s18-unit")
    s.eq("reset очищает счётчик", rl.blocked("s18-unit", 3, 60)[0], False)
    over2, _ = rl.register_and_check("s18-unit2", 1, 60)
    s.check("register_and_check: первое событие при лимите 1 → блок", over2 is True)
    rl.reset("s18-unit2")

    # ------------------------------------------------------------------ #
    s.section("rate-limit логина через API (429 + Retry-After + аудит)")
    anon = s.client()
    ghost = uid("rl")
    codes = []
    for i in range(11):
        r = anon.post("/api/auth/login",
                      json={"username": ghost, "password": "wrong-pass"})
        codes.append(r.status_code)
    s.eq("первые 10 попыток — 401", codes[:10], [401] * 10)
    s.eq("11-я попытка — 429", codes[10], 429)
    r429 = anon.post("/api/auth/login", json={"username": ghost, "password": "x"})
    s.status("повтор под блокировкой — 429", r429, 429)
    s.check("заголовок Retry-After", int(r429.headers.get("retry-after", "0")) > 0,
            r429.headers.get("retry-after"))
    with SessionLocal() as db:
        rows = db.scalars(select(AuditLog).where(
            AuditLog.action == "login_rate_limited").order_by(AuditLog.id.desc())
            .limit(10)).all()
        s.check("аудит login_rate_limited записан",
                any((x.detail or {}).get("username") == ghost for x in rows),
                str([(x.detail or {}).get("username") for x in rows[:5]]))

    admin = s.client("admin")
    # заблокированный пользователь с ВЕРНЫМ паролем тоже получает 429
    uname = uid("rlu")
    tmp_pass = "InitPass-123"
    cr = admin.post("/api/users", json={**s.user_fields(admin),
        "username": uname, "password": tmp_pass,
        "full_name": "Тест Блоковки Входа", "role": "engineer"})
    if s.status("временный пользователь создан", cr, 201):
        new_uid = cr.json()["id"]
        for _ in range(10):
            anon.post("/api/auth/login", json={"username": uname, "password": "bad"})
        r_ok = anon.post("/api/auth/login", json={"username": uname, "password": tmp_pass})
        s.status("верный пароль под блокировкой → 429", r_ok, 429)
        admin.post(f"/api/users/{new_uid}/deactivate")

    # успешный вход сбрасывает счётчик учётки
    uname2 = uid("rls")
    cr2 = admin.post("/api/users", json={**s.user_fields(admin),
        "username": uname2, "password": tmp_pass,
        "full_name": "Тест Сброса Счётчика", "role": "engineer"})
    if s.status("второй временный пользователь создан", cr2, 201):
        uid2 = cr2.json()["id"]
        for _ in range(5):
            anon.post("/api/auth/login", json={"username": uname2, "password": "bad"})
        ok1 = anon.post("/api/auth/login", json={"username": uname2, "password": tmp_pass})
        s.status("успех после 5 неудач (лимит не исчерпан)", ok1, 200)
        for _ in range(5):
            anon.post("/api/auth/login", json={"username": uname2, "password": "bad"})
        ok2 = anon.post("/api/auth/login", json={"username": uname2, "password": tmp_pass})
        s.status("успешный вход сбросил счётчик (снова 5 неудач не блокируют)", ok2, 200)
        admin.post(f"/api/users/{uid2}/deactivate")

    # ------------------------------------------------------------------ #
    s.section("request_id и защитные заголовки")
    r = anon.get("/api/health")
    rid = r.headers.get("x-request-id")
    s.check("X-Request-ID генерируется", bool(rid) and len(rid) >= 8, str(rid))
    r2 = anon.get("/api/health", headers={"X-Request-ID": "s18-rid-777"})
    s.eq("клиентский X-Request-ID прокидывается в ответ", r2.headers.get("x-request-id"),
         "s18-rid-777")
    for h, want in (("x-content-type-options", "nosniff"),
                    ("x-frame-options", "DENY"),
                    ("referrer-policy", "no-referrer")):
        s.eq(f"заголовок {h}", r.headers.get(h), want)
    s.check("permissions-policy ограничивает геолокацию/камеру/микрофон",
            "geolocation=()" in (r.headers.get("permissions-policy") or ""),
            r.headers.get("permissions-policy"))
    spa = anon.get("/")
    s.eq("заголовки и на SPA-ответе", spa.headers.get("x-content-type-options"), "nosniff")

    # ------------------------------------------------------------------ #
    s.section("JSON-логи (logging_conf, unit)")
    from app.logging_conf import JsonFormatter, configure_logging, request_id_var

    token = request_id_var.set("rid-unit-1")
    rec = logging.LogRecord("t", logging.INFO, "path", 1, "сообщение %s", ("теста",), None)
    out = JsonFormatter().format(rec)
    request_id_var.reset(token)
    try:
        d = json.loads(out)
        s.eq("JSON-лог: message", d["message"], "сообщение теста")
        s.eq("JSON-лог: request_id из контекста", d["request_id"], "rid-unit-1")
        s.eq("JSON-лог: level", d["level"], "INFO")
        s.check("JSON-лог: ts присутствует", bool(d.get("ts")))
    except json.JSONDecodeError as e:
        s.check("JSON-лог валиден", False, f"{e}: {out[:120]}")
    configure_logging(True)
    configure_logging(False)
    s.check("configure_logging переключается без исключений", True)

    # ------------------------------------------------------------------ #
    s.section("телеметрия SPA: /api/telemetry/client-errors")
    r = anon.post("/api/telemetry/client-errors",
                  json={"message": "тестовая ошибка s18", "url": "/daily-report"})
    if s.status("анонимная телеметрия принята", r, 200):
        s.eq("ok в ответе", r.json().get("ok"), True)
    s.status("пустое сообщение → 422",
             anon.post("/api/telemetry/client-errors", json={"message": ""}), 422)
    hit_429 = False
    for i in range(15):
        rr = anon.post("/api/telemetry/client-errors",
                       json={"message": f"спам {i}", "url": "/x"})
        if rr.status_code == 429:
            hit_429 = True
            s.check("Retry-After у телеметрии",
                    int(rr.headers.get("retry-after", "0")) > 0)
            break
    s.check("троттлинг телеметрии по IP (429 в пределах 15 попыток)", hit_429)

    # ------------------------------------------------------------------ #
    s.section("оптимистичная блокировка справочников (version)")
    eng = s.client("engineer")
    name1, name2, name3 = uid("ед"), uid("ед"), uid("ед")
    cu = eng.post("/api/refs/units", json={"data": {"name": name1}})
    if not s.status("units: запись создана", cu, 201):
        return
    upk = cu.json()["id"]
    s.eq("новая запись: version 0", cu.json().get("version"), 0)
    p1 = eng.patch(f"/api/refs/units/{upk}",
                   json={"data": {"name": name2, "version": 0}})
    if s.status("PATCH с актуальной версией → 200", p1, 200):
        s.eq("version увеличен до 1", p1.json().get("version"), 1)
    p2 = eng.patch(f"/api/refs/units/{upk}",
                   json={"data": {"name": name3, "version": 0}})
    if s.status("PATCH с устаревшей версией → 409", p2, 409):
        s.check("409 объясняет конфликт",
                "другим пользователем" in p2.text, p2.text[:160])
    p3 = eng.patch(f"/api/refs/units/{upk}", json={"data": {"name": name3}})
    if s.status("PATCH без version — совместимость → 200", p3, 200):
        s.eq("version всё равно растёт (2)", p3.json().get("version"), 2)
    lst = eng.get("/api/refs/units", params={"limit": 5000}).json()
    row = next((x for x in lst["items"] if x["id"] == upk), None)
    s.check("version виден в списке", row is not None and row.get("version") == 2,
            str(row))
    s.status("unit удалён (чистота)", eng.delete(f"/api/refs/units/{upk}"), 200)

    # персонал: та же схема через /api/refs/workers
    wn = f"Тест Версионин {uid('')}"
    cw = eng.post("/api/refs/workers", json={"data": {"full_name": wn}})
    if s.status("worker создан", cw, 201):
        wpk = cw.json()["id"]
        s.eq("worker: version 0 в ответе", cw.json().get("version"), 0)
        w1 = eng.patch(f"/api/refs/workers/{wpk}",
                       json={"data": {"full_name": wn + " 2", "version": 0}})
        if s.status("worker PATCH с актуальной версией", w1, 200):
            s.eq("worker version → 1", w1.json().get("version"), 1)
        s.status("worker PATCH с устаревшей версией → 409",
                 eng.patch(f"/api/refs/workers/{wpk}",
                           json={"data": {"full_name": wn + " 3", "version": 0}}), 409)
        s.status("worker удалён (чистота)", eng.delete(f"/api/refs/workers/{wpk}"), 200)

    # ------------------------------------------------------------------ #
    s.section("push просроченных отчётов (scheduler, unit)")
    from app.services import scheduler as sch

    s.eq("дедлайн ночной смены (08:30)", sch._deadline_for("night"), (8, 30))
    s.eq("дедлайн дневной смены (20:00)", sch._deadline_for("day"), (20, 0))
    src = (BACKEND / "app" / "services" / "scheduler.py").read_text(encoding="utf-8")
    for jid in ("overdue_push_morning", "overdue_push_evening"):
        s.check(f"cron-задача {jid} зарегистрирована", jid in src and '"cron"' in src)

    with SessionLocal() as db:
        site_id = db.scalar(select(Site.id))
        pro_id = db.scalar(select(User.id).where(User.username == "prorab"))
        before = {n.id for n in db.scalars(select(Notification).where(
            Notification.kind == "report_overdue")).all()}
        # ищем дату без отчёта прораба (unique: foreman+date+shift)
        taken = {r.report_date for r in db.scalars(select(ShiftReport).where(
            ShiftReport.foreman_id == pro_id, ShiftReport.shift == "day")).all()}
        rep_day = next(today() - timedelta(days=d) for d in range(1, 60)
                       if (today() - timedelta(days=d)) not in taken)
        rep = ShiftReport(site_id=site_id, foreman_id=pro_id,
                          report_date=rep_day, shift="day", status="draft")
        db.add(rep)
        db.commit()
        rep_id = rep.id
    sch._overdue_notified.clear()
    with SessionLocal() as db:
        res1 = sch.push_overdue_reports(db)
    s.check("первый push отправил напоминания", res1["pushed"] >= 1, str(res1))
    s.check("мой отчёт помечен отправленным", rep_id in sch._overdue_notified)
    with SessionLocal() as db:
        created = [n for n in db.scalars(select(Notification).where(
            Notification.kind == "report_overdue")).all() if n.id not in before]
        mine = [n for n in created if n.user_id == pro_id and n.link and
                f"day={rep_day.isoformat()}" in n.link]
        s.check("прорабу пришло личное напоминание со ссылкой на день", bool(mine),
                str([(n.user_id, n.link) for n in created[:5]]))
        s.check("офису пришла сводка «Просроченные отчёты»",
                any((n.title or "").startswith("Просроченные отчёты") for n in created))
    with SessionLocal() as db:
        res2 = sch.push_overdue_reports(db)
    s.eq("повторный push не дублирует", res2["pushed"], 0)
    # чистота: убираем созданные уведомления и тестовый отчёт
    with SessionLocal() as db:
        for n in db.scalars(select(Notification).where(
                Notification.kind == "report_overdue",
                Notification.id.notin_(before or {-1}))).all():
            db.delete(n)
        row = db.get(ShiftReport, rep_id)
        if row:
            db.delete(row)
        db.commit()
    sch._overdue_notified.clear()

    for c in (anon, admin, eng):
        c.close()


if __name__ == "__main__":
    sys.exit(run(Suite("s18_observability",
                       "Безопасность/наблюдаемость: rate-limit, request_id, JSON-логи, "
                       "телеметрия, version, overdue-push"), body))
