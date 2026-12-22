"""Набор 01 — вход, роли, RBAC-матрица, пользователи, аудит, уведомления."""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import BASE, PASSWORD, Suite, run, uid  # noqa: E402

DEMO = {
    "prorab": ("foreman", "ru", "/daily-report"),
    "prorab2": ("foreman", "kk", "/daily-report"),
    "shop_foreman": ("foreman", "ru", "/daily-report"),
    "engineer": ("engineer", "ru", "/dashboard"),
    "manager": ("manager", "ru", "/dashboard"),
    "admin": ("admin", "ru", "/dashboard"),
}


def body(s: Suite) -> None:
    s.section("health и meta")
    anon = s.client()
    r = anon.get("/api/health")
    s.status("GET /api/health", r, 200)
    s.check("health: приложение и версия", bool(r.json().get("app")), r.text[:200])
    r = anon.get("/api/meta")
    s.status("GET /api/meta без токена закрыт", r, (401, 403))

    s.section("вход демо-пользователей")
    clients = {}
    for username, (role, lang, landing) in DEMO.items():
        c = s.client()
        r = c.post("/api/auth/login", json={"username": username, "password": PASSWORD})
        if not s.status(f"вход «{username}»", r, 200):
            continue
        d = r.json()
        c.headers["Authorization"] = f"Bearer {d['access_token']}"
        s.eq(f"«{username}»: роль", d["user"]["role"], role)
        s.eq(f"«{username}»: язык интерфейса", d["user"]["language"], lang)
        s.eq(f"«{username}»: точка входа", d["landing"], landing)
        s.check(f"«{username}»: токен выдан", len(d.get("access_token", "")) > 20)
        s.check(f"«{username}»: блок настроек в ответе", "settings" in d, str(list(d.keys())))
        clients[username] = c
    prorab = clients.get("prorab") or s.client("prorab")
    admin = clients.get("admin") or s.client("admin")
    engineer = clients.get("engineer") or s.client("engineer")
    manager = clients.get("manager") or s.client("manager")

    s.section("meta: состав системы")
    r = admin.get("/api/meta")
    s.status("GET /api/meta", r, 200)
    meta = r.json() if r.status_code == 200 else {}
    s.eq("meta: 4 роли", len(meta.get("roles", [])), 4)
    s.eq("meta: 6 языков интерфейса", len(meta.get("languages", [])), 6)
    s.eq("meta: языки = ru, sr, kk, uz, tg, ky",
         sorted(x["code"] for x in meta.get("languages", [])),
         sorted(["ru", "sr", "kk", "uz", "tg", "ky"]))
    s.check("meta: фотофиксация отключена решением заказчика", meta.get("photos_enabled") is False,
            str(meta.get("photos_enabled")))
    s.eq("meta: 15 обязательных отчётов", meta.get("reports_center", {}).get("required"), 15)
    s.check("meta: объект — аэропорт Горно-Алтайск", "Горно-Алтайск" in meta.get("object", ""),
            meta.get("object", ""))
    s.check("meta: сроки сдачи смены заданы", bool(meta.get("deadlines", {}).get("day_shift")),
            str(meta.get("deadlines")))
    s.eq("meta: признак «прораб без дашборда»", meta.get("foreman_no_dashboard"), False)
    counts = meta.get("counts", {})
    s.eq("meta: 652 сотрудника", counts.get("workers"), 652)
    s.eq("meta: 2018 арматурных позиций", counts.get("rebar_positions"), 2018)
    s.eq("meta: 18 альбомов РД", counts.get("albums"), 18)
    s.eq("meta: 503 записи журнала цеха", counts.get("shop_records"), 503)
    s.eq("meta: 141 конструкция в своде бетона", counts.get("concrete_structures"), 141)
    r = prorab.get("/api/meta")
    s.check("meta прораба: признак «без дашборда»", r.json().get("foreman_no_dashboard") is True,
            str(r.json().get("foreman_no_dashboard")))

    s.section("ошибки входа")
    r = anon.post("/api/auth/login", json={"username": "prorab", "password": "неверный"})
    s.status("неверный пароль", r, (400, 401, 403))
    r = anon.post("/api/auth/login", json={"username": "нету_такого", "password": PASSWORD})
    s.status("несуществующий логин", r, (400, 401, 404))
    r = anon.post("/api/auth/login", json={"username": "", "password": ""})
    s.status("пустые логин/пароль", r, (400, 401, 422))
    r = anon.get("/api/auth/me")
    s.status("/api/auth/me без токена", r, (401, 403))
    r = anon.get("/api/reports", headers={"Authorization": "Bearer not.a.real.token"})
    s.status("защищённый ресурс с мусорным токеном", r, (401, 403))
    r = anon.get("/api/facts")
    s.status("/api/facts без токена", r, (401, 403))

    s.section("профиль")
    r = prorab.get("/api/auth/me")
    s.status("GET /api/auth/me", r, 200)
    me = r.json()
    s.eq("me: тот же пользователь", me["username"], "prorab")
    s.eq("me: роль", me["role"], "foreman")
    s.eq("me: заголовок роли", me["role_title"], "Прораб")
    s.eq("me: точка входа прораба", me["landing"], "/daily-report")
    r = prorab.patch("/api/auth/me", json={"language": "uz"})
    s.status("смена языка интерфейса (uz)", r, 200)
    s.eq("язык сохранился", r.json().get("language"), "uz")
    r = prorab.get("/api/auth/me")
    s.eq("язык виден при повторном входе", r.json()["language"], "uz")
    r = prorab.patch("/api/auth/me", json={"language": "ru", "ui_mode": "detailed"})
    s.status("возврат языка + режим интерфейса", r, 200)
    s.eq("язык снова ru", r.json().get("language"), "ru")
    s.eq("для прораба действует только простой режим", r.json().get("ui_mode"), "simple")
    r = prorab.patch("/api/auth/me", json={"ui_mode": "compact"})
    s.status("недопустимый режим интерфейса — 422", r, 422)
    r = prorab.patch("/api/auth/me", json={"ui_mode": "simple"})
    s.status("простой режим возвращён", r, 200)
    s.eq("простой режим сохранён", r.json().get("ui_mode"), "simple")

    s.section("смена пароля")
    tmp_pass = "Tmp-" + uid("p").replace("-", "")[:8]
    r = prorab.post("/api/auth/change-password",
                    json={"current_password": "неверный", "new_password": tmp_pass})
    s.status("смена пароля с неверным текущим", r, (400, 401, 403))
    r = prorab.post("/api/auth/change-password",
                    json={"current_password": PASSWORD, "new_password": "123"})
    s.status("слишком короткий пароль", r, (400, 422))
    r = prorab.post("/api/auth/change-password",
                    json={"current_password": PASSWORD, "new_password": tmp_pass})
    s.status("смена пароля", r, 200)
    c2 = s.client()
    r = c2.post("/api/auth/login", json={"username": "prorab", "password": tmp_pass})
    s.status("вход с новым паролем", r, 200)
    prorab.headers["Authorization"] = "Bearer " + r.json()["access_token"]
    c2.close()
    r = prorab.post("/api/auth/change-password",
                    json={"current_password": tmp_pass, "new_password": PASSWORD})
    s.status("пароль возвращён к демо-значению", r, 200)
    s.login(prorab, "prorab", PASSWORD)

    s.section("уведомления")
    r = admin.get("/api/auth/notifications", params={"limit": 5})
    s.status("список уведомлений", r, 200)
    n = r.json()
    s.check("уведомления: есть счётчик непрочитанных", "unread" in n, str(list(n.keys())))
    r = admin.get("/api/auth/notifications", params={"unread_only": True, "limit": 3})
    s.status("только непрочитанные", r, 200)
    nid = (r.json().get("items") or [{}])[0].get("id")
    if nid:
        r = admin.post(f"/api/auth/notifications/{nid}/read")
        s.status("прочитать уведомление", r, 200)
        r = admin.delete(f"/api/auth/notifications/{nid}")
        s.status("удалить уведомление", r, (200, 204))
    r = admin.post("/api/auth/notifications/read-all")
    s.status("прочитать все", r, 200)

    s.section("пользователи: создание, отключение, шифры (только админ)")
    r = admin.get("/api/users")
    s.status("список пользователей", r, 200)
    users = r.json()
    s.check("пользователей не меньше 6", users["count"] >= 6, str(users["count"]))
    s.eq("в списке 4 роли", len(users["roles"]), 4)
    uname = "t_" + uid("u").replace("-", "")[:10]
    r = admin.post("/api/users", json={**s.user_fields(admin), "username": uname, "password": "Test12345",
                                       "full_name": "Тестовый Прораб (набор 01)",
                                       "role": "foreman", "position": "Прораб", "code_series": 5,
                                       "language": "kk", "ui_mode": "simple"})
    if s.status("создание пользователя", r, 201):
        new_id = r.json()["id"]
        s.eq("роль нового пользователя", r.json()["role"], "foreman")
        s.eq("язык нового пользователя", r.json()["language"], "kk")
        s.check("в ответе есть заголовок роли", bool(r.json().get("role_title")),
                str(r.json().get("role_title")))
        r = admin.post("/api/users", json={**s.user_fields(admin), "username": uname, "password": "Test12345",
                                           "full_name": "Дубль", "role": "foreman"})
        s.status("дубль логина", r, 409)
        r = admin.post(f"/api/users/{new_id}/auto-code")
        s.status("авто-шифр прораба", r, 200)
        code = r.json().get("code") or ""
        org_id = s.user_fields(admin)['organization_id']
        org = next(o for o in admin.get('/api/refs/organizations').json()['items'] if o['id'] == org_id)
        prefix = org['code_prefix']
        s.check("шифр организации и серии прораба", code.startswith(f"{prefix}-")
                and len(code) == len(prefix) + 4 and code[-3:-1].isdigit() and code[-1] == '5', code)
        r = admin.patch(f"/api/users/{new_id}", json={"position": "Старший прораб",
                                                      "phone": "+7 000 000-00-00"})
        s.status("правка пользователя", r, 200)
        s.eq("должность изменилась", r.json()["position"], "Старший прораб")
        r = admin.post(f"/api/users/{new_id}/reset-password", json={"new_password": "Reset12345"})
        s.status("сброс пароля админом", r, 200)
        c3 = s.client()
        r = c3.post("/api/auth/login", json={"username": uname, "password": "Reset12345"})
        s.status("вход после сброса пароля", r, 200)
        c3.close()
        r = admin.post(f"/api/users/{new_id}/deactivate")
        s.status("отключение учётной записи (вместо удаления)", r, 200)
        s.eq("признак активности снят", r.json()["is_active"], False)
        c4 = s.client()
        r = c4.post("/api/auth/login", json={"username": uname, "password": "Reset12345"})
        s.status("отключённый пользователь не входит", r, (401, 403))
        c4.close()
        r = admin.post(f"/api/users/{new_id}/activate")
        s.status("обратное включение", r, 200)
        s.eq("признак активности восстановлен", r.json()["is_active"], True)
        r = admin.get("/api/users", params={"search": uname})
        s.eq("поиск пользователя по логину", r.json()["count"], 1)
        r = admin.get("/api/users", params={"role": "foreman", "active": True})
        s.check("фильтр по роли и активности", all(u["role"] == "foreman" for u in r.json()["items"]))
        own_id = admin.get("/api/auth/me").json()["id"]
        r = admin.post(f"/api/users/{own_id}/deactivate")
        s.status("админ не может отключить сам себя", r, 400)
        r = admin.post(f"/api/users/{new_id}/deactivate")
        s.status("повторное отключение тестового пользователя", r, 200)
        r = admin.delete(f"/api/users/{new_id}", params={"delete_reports": False})
        s.status("админ удаляет пользователя с сохранением отчётов", r, 200)
    r = admin.get("/api/users/999999")
    s.status("несуществующий пользователь", r, (404, 405))

    s.section("матрица прав: прорабу закрыто")
    blocked_foreman = [
        ("POST", "/api/refs/work-types", {"data": {"name": "X"}}),
        ("PATCH", "/api/refs/work-types/1", {"data": {"name": "X"}}),
        ("DELETE", "/api/refs/work-types/1", None),
        ("GET", "/api/users", None),
        ("POST", "/api/users", {"username": "x", "password": "x", "full_name": "x", "role": "foreman"}),
        ("GET", "/api/audit", None),
        ("GET", "/api/reports-center/list", None),
        ("GET", "/api/reports-center/schedules", None),
        ("GET", "/api/headcount", None),
        ("GET", "/api/imports/resources", None),
        ("POST", "/api/zones", {"name": "нельзя"}),
        ("POST", "/api/work-places/sections", {"name": "нельзя"}),
        ("POST", "/api/work-places/albums", {"code": "НЕТ-1", "name": "нельзя"}),
        ("POST", "/api/plans", {"data": {"work_type_id": 1, "plan_date": "2026-10-01", "volume": 1}}),
        ("POST", "/api/concrete/reload", None),
        ("POST", "/api/rebar/reload", None),
        ("POST", "/api/rebar/shop/reload", None),
    ]
    for method, path, payload in blocked_foreman:
        r = prorab.request(method, path, json=payload if payload is not None else None)
        s.status(f"прораб: {method} {path}", r, 403)

    s.section("матрица прав: офис не редактирует чужое")
    r = engineer.get("/api/reports")
    s.status("инженер видит реестр отчётов", r, 200)
    r = prorab.get("/api/dashboard")
    d = r.json()
    s.check("прораб: дашборд заменён редиректом на «Ежедневный отчёт»",
            d.get("no_dashboard") is True and d.get("redirect") == "/daily-report", str(d)[:200])
    r = engineer.get("/api/dashboard")
    s.status("инженер: дашборд доступен", r, 200)
    s.check("инженер: в дашборде есть KPI", "kpi" in r.json(), str(list(r.json().keys())))
    r = manager.get("/api/dashboard")
    s.status("руководитель: дашборд доступен", r, 200)

    s.section("матрица прав: инженер/руководитель")
    r = engineer.get("/api/users")
    s.status("инженер: пользователи закрыты", r, 403)
    r = manager.get("/api/users")
    s.status("руководитель: пользователи закрыты", r, 403)
    r = engineer.get("/api/audit")
    s.status("инженер: аудит закрыт", r, 403)
    r = manager.get("/api/audit")
    s.status("руководитель: аудит закрыт", r, 403)
    r = engineer.post("/api/reports-center/schedules",
                      json={"name": "x", "report_code": "site_summary"})
    s.status("инженер: рассылки только админ", r, 403)
    r = manager.post("/api/refs/work-types", json={"data": {"name": "X"}})
    s.status("руководитель: справочники закрыты", r, 403)
    r = engineer.get("/api/reports-center/list")
    s.status("инженер: центр отчётов открыт", r, 200)
    r = manager.get("/api/reports-center/list")
    s.status("руководитель: центр отчётов открыт", r, 200)
    r = engineer.get("/api/headcount")
    s.status("инженер: утренняя численность открыта", r, 200)
    r = engineer.get("/api/imports/resources")
    s.status("инженер: импорт открыт", r, 200)
    r = admin.get("/api/audit")
    s.status("админ: журнал аудита", r, 200)
    a = r.json()
    s.check("аудит: записей больше нуля", a["total"] > 0, str(a["total"]))
    acts = set(a["actions"])
    s.check("аудит: есть события входа и работы с пользователями",
            {"login", "user_create", "password_reset"} <= acts, str(sorted(acts))[:300])
    r = admin.get("/api/audit", params={"action": "login", "limit": 5})
    s.check("аудит: фильтр по действию",
            all(i["action"] == "login" for i in r.json()["items"]) and r.json()["items"],
            str(r.json()["items"])[:200])
    r = admin.get("/api/audit", params={"entity": "user", "limit": 5})
    s.check("аудит: фильтр по сущности", all(i["entity"] == "user" for i in r.json()["items"]))
    r = admin.get("/api/audit", params={"search": "prorab", "limit": 5})
    s.status("аудит: поиск", r, 200)
    r = admin.get("/api/audit", params={"user_id": 1, "limit": 5})
    s.check("аудит: фильтр по пользователю", all(i["user_id"] == 1 for i in r.json()["items"]))

    s.section("logout")
    c5 = s.client("manager")
    r = c5.post("/api/auth/logout")
    s.status("выход из системы", r, 200)
    c5.close()

    for c in list(clients.values()) + [anon]:
        c.close()


if __name__ == "__main__":
    sys.exit(run(Suite("s01_auth_rbac", "Вход, роли, RBAC, пользователи, аудит"), body))
