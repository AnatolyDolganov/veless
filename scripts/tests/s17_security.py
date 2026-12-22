"""Набор 17 — безопасность (этап A/B): bootstrap-админ, DEMO_USERS-гейт,
принудительная смена пароля, алерты о сбоях рассылок, артефакты деплоя."""
from __future__ import annotations

import os
import pathlib
import stat
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import Suite, run, uid  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
TEST_DB = BACKEND / "data" / "test_veles.db"


def body(s: Suite) -> None:
    sys.path.insert(0, str(BACKEND))
    os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB}"

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    from app.database import SessionLocal
    from app.models import Base, ReportDelivery, User
    from app.security import verify_password
    from app.config import settings
    import jwt

    # ------------------------------------------------------------------ #
    s.section("bootstrap_admin: случайный пароль + must_change_password")
    from app.seed import bootstrap_admin

    tmp = tempfile.mkdtemp(prefix="veles_s17_")
    eng = create_engine(f"sqlite:///{tmp}/probe.db")
    Base.metadata.create_all(eng)
    Probe = sessionmaker(bind=eng)
    with Probe() as db:
        r1 = bootstrap_admin(db, out_dir=tmp)
    s.eq("первый запуск создал админа", r1.get("users"), 1)
    pw_file = pathlib.Path(tmp) / "initial_admin_password.txt"
    if s.check("файл initial_admin_password.txt записан", pw_file.exists()):
        mode = stat.S_IMODE(pw_file.stat().st_mode)
        s.eq("права файла пароля 600", oct(mode), oct(0o600))
        raw = pw_file.read_text(encoding="utf-8").split()
        s.eq("логин в файле — admin", raw[0], "admin")
        s.check("пароль непустой и не demo123", len(raw) > 1 and raw[1] != "demo123")
    with Probe() as db:
        u = db.scalar(select(User).where(User.username == "admin"))
        s.check("admin создан", u is not None)
        if u:
            s.eq("роль admin", u.role, "admin")
            s.check("must_change_password=True", u.must_change_password is True)
            s.check("пароль из файла подходит к хэшу",
                    verify_password(raw[1], u.password_hash))
        uid1 = u.id if u else None
    with Probe() as db:
        r2 = bootstrap_admin(db, out_dir=tmp)
    s.eq("повторный запуск идемпотентен (users=0)", r2.get("users"), 0)
    with Probe() as db:
        u2 = db.scalar(select(User).where(User.username == "admin"))
        s.check("админ не продублирован", u2 is not None and u2.id == uid1)

    # ------------------------------------------------------------------ #
    s.section("DEMO_USERS-гейт сидов")
    from app.config import settings as st
    from app.seed import seed_users

    tmp2 = tempfile.mkdtemp(prefix="veles_s17b_")
    eng2 = create_engine(f"sqlite:///{tmp2}/probe.db")
    Base.metadata.create_all(eng2)
    Probe2 = sessionmaker(bind=eng2)
    old = st.demo_users
    try:
        st.demo_users = False
        with Probe2() as db:
            info = seed_users(db)
            n_demo = len(db.scalars(select(User).where(
                User.username.in_(("prorab", "manager", "engineer")))).all())
            n_admin = len(db.scalars(select(User).where(
                User.username == "admin")).all())
        s.eq("DEMO_USERS=0: демо-учёток нет", n_demo, 0)
        s.eq("DEMO_USERS=0: создан только bootstrap-админ", n_admin, 1)
        s.check("в сводке отмечено отключение демо",
                "отключено" in str(info.get("demo_users", "")), str(info))
        with Probe2() as db:
            db.query(User).delete()
            db.commit()
        st.demo_users = True
        with Probe2() as db:
            seed_users(db)
            has_prorab = db.scalar(select(User).where(
                User.username == "prorab")) is not None
        s.check("DEMO_USERS=1: демо-учётки создаются (обратная совместимость)",
                has_prorab)
    finally:
        st.demo_users = old

    # ------------------------------------------------------------------ #
    s.section("API: флаг в login/me + change-password сбрасывает флаг")
    pro = s.client("prorab")
    r = pro.post("/api/auth/login", json={"username": "prorab", "password": "demo123"})
    s.status("login prorab 200", r, 200)
    s.check("must_change_password есть в payload login (False у демо)",
            r.json()["user"].get("must_change_password") is False,
            str(r.json()["user"].get("must_change_password")))

    admin = s.client("admin")
    uname = uid("s17u")
    tmp_pass = "TempPass-123"
    cr = admin.post("/api/users", json={**s.user_fields(admin),
        "username": uname, "password": tmp_pass,
        "full_name": "Тест принудительной смены пароля",
        "role": "engineer"})
    if not s.status("admin создал временного пользователя", cr, 201):
        return
    new_uid = cr.json()["id"]
    # имитируем выдачу временного пароля: флаг принудительной смены
    with SessionLocal() as db:
        u = db.get(User, new_uid)
        u.must_change_password = True
        db.commit()
    tc = s.client()
    lr = tc.post("/api/auth/login", json={"username": uname, "password": tmp_pass})
    if s.status("login временного пользователя 200", lr, 200):
        s.check("login вернул must_change_password=True",
                lr.json()["user"].get("must_change_password") is True)
        tc.headers["Authorization"] = f"Bearer {lr.json()['access_token']}"
        me = tc.get("/api/auth/me")
        s.check("/me тоже несёт флаг", me.json().get("must_change_password") is True,
                me.text[:120])
        s.status("доступ к отчётам до смены пароля запрещён", tc.get("/api/reports"), 403)
        s.status("версионный API тоже закрыт", tc.get("/api/v1/reports"), 403)
        s.status("изменение профиля до смены пароля запрещено",
                 tc.patch("/api/auth/me", json={"full_name": "Test"}), 403)
        s.status("пустой текущий пароль запрещён",
                 tc.post("/api/auth/change-password", json={"new_password": "НовыйПароль1"}), 400)
        bad = tc.post("/api/auth/change-password",
                      json={"current_password": "неверный", "new_password": "НовыйПароль1"})
        s.status("неверный текущий пароль → 400", bad, 400)
        ok = tc.post("/api/auth/change-password",
                     json={"current_password": tmp_pass, "new_password": "НовыйПароль1"})
        s.status("change-password 200", ok, 200)
        s.status("старый токен отозван после смены", tc.get("/api/auth/me"), 401)
        lr2 = tc.post("/api/auth/login",
                      json={"username": uname, "password": "НовыйПароль1"})
        s.status("вход с новым паролем", lr2, 200)
        tc.headers["Authorization"] = f"Bearer {lr2.json()['access_token']}"
        me2 = tc.get("/api/auth/me")
        s.check("после смены флаг снят", me2.json().get("must_change_password") is False)
        second = s.client()
        another = second.post("/api/auth/login", json={"username": uname, "password": "НовыйПароль1"})
        second.headers["Authorization"] = f"Bearer {another.json()['access_token']}"
        s.status("выход", tc.post("/api/auth/logout"), 200)
        s.status("токен отозван после выхода", tc.get("/api/auth/me"), 401)
        s.status("другие сеансы отозваны после выхода", second.get("/api/auth/me"), 401)
        fresh = second.post("/api/auth/login", json={"username": uname, "password": "НовыйПароль1"})
        second.headers["Authorization"] = f"Bearer {fresh.json()['access_token']}"
        s.status("админ сбросил пароль", admin.post(f"/api/users/{new_uid}/reset-password",
                 json={"new_password": "ResetPassword1"}), 200)
        s.status("старый токен отозван при сбросе", second.get("/api/auth/me"), 401)
        reset = second.post("/api/auth/login", json={"username": uname, "password": "ResetPassword1"})
        second.headers["Authorization"] = f"Bearer {reset.json()['access_token']}"
        s.check("после сброса требуется смена", reset.json()["user"]["must_change_password"] is True)
        s.status("профиль доступен в версионном API", second.get("/api/v1/auth/me"), 200)
        s.status("после сброса отчёты закрыты", second.get("/api/reports"), 403)
        legacy = jwt.encode({"sub": str(new_uid)}, settings.secret_key, algorithm=settings.algorithm)
        s.status("токен до обновления недействителен",
                 second.get("/api/auth/me", headers={"Authorization": f"Bearer {legacy}"}), 401)
        s.status("учётная запись отключена", admin.post(f"/api/users/{new_uid}/deactivate"), 200)
        s.status("учётная запись включена снова", admin.post(f"/api/users/{new_uid}/activate"), 200)
        s.status("токен не действует после повторного включения", second.get("/api/auth/me"), 401)
        second.close()
    tc.close()
    de = admin.post(f"/api/users/{new_uid}/deactivate")
    s.status("временный пользователь отключён (чистота)", de, 200)

    # ------------------------------------------------------------------ #
    s.section("check_delivery_failures: базовый уровень и алерт")
    import app.notifications as notif
    from app.services import scheduler as sch

    sch._last_delivery_alert_id = None
    with SessionLocal() as db:
        n0 = sch.check_delivery_failures(db)
    s.eq("первый вызов фиксирует базовый уровень (0 алертов)", n0, 0)
    with SessionLocal() as db:
        d = ReportDelivery(report_code="S17-TEST", status="error",
                           message="тестовый сбой доставки")
        db.add(d)
        db.commit()
        did = d.id
    calls: list = []
    orig = notif.notify_roles
    notif.notify_roles = lambda db_, roles, **kw: calls.append((roles, kw)) or []
    try:
        with SessionLocal() as db:
            n1 = sch.check_delivery_failures(db)
        s.eq("новая ошибка доставки → 1 алерт", n1, 1)
        if s.check("notify_roles вызван", bool(calls)):
            s.eq("адресаты — admin+manager", calls[0][0], ("admin", "manager"))
            s.eq("kind=delivery_failed", calls[0][1].get("kind"), "delivery_failed")
            s.eq("link=/reports-center", calls[0][1].get("link"), "/reports-center")
            s.check("в заголовке число сбоев", "1" in (calls[0][1].get("title") or ""),
                    str(calls[0][1].get("title")))
        with SessionLocal() as db:
            n2 = sch.check_delivery_failures(db)
        s.eq("повторный вызов без новых ошибок → 0", n2, 0)
        s.eq("notify_roles больше не вызывался", len(calls), 1)
    finally:
        notif.notify_roles = orig
        with SessionLocal() as db:
            row = db.get(ReportDelivery, did)
            if row:
                db.delete(row)
                db.commit()
        sch._last_delivery_alert_id = None

    # ------------------------------------------------------------------ #
    s.section("планировщик как отдельный процесс + артефакты деплоя")
    s.check("scheduler.run_forever существует", callable(getattr(sch, "run_forever", None)))
    src = (BACKEND / "app" / "services" / "scheduler.py").read_text(encoding="utf-8")
    s.check("запуск модулем: python -m app.services.scheduler",
            '__name__ == "__main__"' in src)
    s.check("job delivery_alerts зарегистрирован (30 мин)",
            "delivery_alerts" in src and "minutes=30" in src)

    unit = ROOT / "deploy" / "veles-scheduler.service"
    if s.check("deploy/veles-scheduler.service существует", unit.exists()):
        ut = unit.read_text(encoding="utf-8")
        s.check("ExecStart: python -m app.services.scheduler",
                "ExecStart=/opt/veles/backend/.venv/bin/python -m app.services.scheduler" in ut)
        s.check("юнит сам включает RUN_SCHEDULER=1", "RUN_SCHEDULER=1" in ut)
        s.check("юнит читает /opt/veles/.env", "EnvironmentFile=-/opt/veles/.env" in ut)

    inst = (ROOT / "deploy" / "install-ubuntu.sh").read_text(encoding="utf-8")
    s.check("install-ubuntu.sh: DEMO_USERS=0 в .env", "DEMO_USERS=0" in inst)
    s.check("install-ubuntu.sh: RUN_SCHEDULER=0 в .env", "RUN_SCHEDULER=0" in inst)
    s.check("install-ubuntu.sh: ставит veles-scheduler.service",
            "veles-scheduler.service" in inst and "enable veles veles-scheduler" in inst)

    ex = ROOT / ".env.example"
    if s.check(".env.example (корень) существует", ex.exists()):
        ext = ex.read_text(encoding="utf-8")
        for k in ("DEMO_USERS", "RUN_SCHEDULER", "USE_ALEMBIC", "SIGNATURE_PROVIDER"):
            s.check(f".env.example документирует {k}", k in ext)

    dm = (ROOT / "docs" / "DEPLOY.md").read_text(encoding="utf-8")
    s.check("DEPLOY.md: процедура bootstrap-админа",
            "initial_admin_password.txt" in dm and "must_change_password" in dm)
    s.check("DEPLOY.md: /healthz упомянут", "/healthz" in dm)
    s.check("DEPLOY.md: юнит планировщика", "veles-scheduler" in dm)

    for c in (pro, admin):
        c.close()


if __name__ == "__main__":
    sys.exit(run(Suite("s17_security",
                       "Безопасность: bootstrap-админ, DEMO_USERS, смена пароля, алерты"), body))
