"""Configurable foreman role uses the owned shift workflow, with scoped page access."""
from contextlib import ExitStack, closing

from _harness import Suite, today, uid


def main():
    s = Suite("s42", "Рабочий режим роли")
    roles = "/api/admin/access/roles"
    reports = "/api/reports"
    daily = "/api/daily-report"
    context = "/api/access/context"
    with ExitStack() as stack:
        admin = stack.enter_context(closing(s.client("admin")))
        foreman = stack.enter_context(closing(s.client("prorab")))
        viewer = stack.enter_context(closing(s.client()))
        credentials = {"username": uid("master"), "password": "test-work-mode-123"}
        modes = {"/daily-report": "menu", "/reports": "menu", "/shop/my-day": "menu"}
        params = {"title": "Прораб цеха", "page_modes": modes, "start_page": daily.removeprefix("/api")}
        role = admin.post(roles, json={"code": uid("role"), **params, "work_mode": "foreman"}).raise_for_status().json()
        s.eq("Режим сохраняется при создании", role["work_mode"], "foreman")
        builtin = next(item for item in admin.get(roles).json()["roles"] if item["code"] == "admin")
        s.status("Встроенный режим защищён", admin.put(f"{roles}/admin", json={
            "title": builtin["title"], "revision": builtin["revision"], "work_mode": "foreman",
        }), 422)
        user = admin.post("/api/users", json={**s.user_fields(admin),
            **credentials, "full_name": "Мастер цеха", "role": role["code"],
        }).raise_for_status().json()
        login = s.login(viewer, **credentials)
        s.eq("Режим возвращается при входе", login["user"]["work_mode"], "foreman")
        s.eq("Выбранная стартовая страница сохранена", login["landing"], "/daily-report")
        s.eq("Режим возвращается в контексте", viewer.get(context).json()["work_mode"], "foreman")
        s.eq("Профиль видит режим", viewer.get("/api/auth/me").json()["work_mode"], "foreman")
        s.eq("Изменение профиля сохраняет простой интерфейс", viewer.patch("/api/auth/me", json={
            "ui_mode": "detailed",
        }).json()["ui_mode"], "simple")
        query = {"on_date": today().isoformat(), "shift": "day"}
        own = viewer.get(daily, params=query).raise_for_status().json()
        other = foreman.get(daily, params=query).raise_for_status().json()
        s.eq("Отчёт открывается в режиме прораба", own["office_view"], False)
        s.eq("Штатный экран открывает свой отчёт", own["foreman"]["id"], user["id"])
        own_url, other_url = f"{reports}/{own['id']}", f"{reports}/{other['id']}"
        s.status("Чужой отчёт закрыт", viewer.get(other_url), 403)
        s.status("Чужой отчёт нельзя менять", viewer.patch(other_url, json={"note": "нет"}), 403)
        s.status("Свой отчёт редактируется", viewer.patch(own_url, json={"note": "Цех"}), 200)
        s.status("Офисная проверка недоступна", viewer.post(f"{own_url}/verify", json={}), 403)
        s.status("Справочник рабочих доступен для переклички", viewer.get("/api/refs/workers"), 200)
        for endpoint in ("/workers/search", "/sections", "/sites", "/projects", "/contracts", "/zones",
                         "/work-places/albums", "/refs/machinery", "/refs/work-types", "/refs/material-types",
                         "/refs/organizations", "/refs/positions", "/refs/specialities", "/refs/units",
                         "/refs/materials", "/object-tree?with_stats=false"):
            s.status(f"Форма загружает {endpoint}", viewer.get(f"/api{endpoint}"), 200)
        worker = viewer.get("/api/refs/workers", params={"limit": 1}).json()["items"][0]
        s.status("Прораб добавляет работника в свой отчёт",
                 viewer.post(f"{own_url}/rollcall", json={"worker_id": worker["id"]}), 200)
        s.status("Остальные справочники закрыты", viewer.get("/api/refs/itr"), 403)
        s.status("Закрытая страница не добавляется режимом", viewer.get("/api/dashboard"), 403)
        s.status("Управление ролями закрыто", viewer.get(roles), 403)
        s.eq("Цех показывает собственный день", viewer.get("/api/rebar/shop/my-day").json()["foreman_id"], user["id"])
        s.status("Для открытого цеха доступен каталог позиций", viewer.get("/api/rebar/shop/position-catalog"), 200)

        def edit(**changes):
            return admin.put(f"{roles}/{role['code']}", json={
                **params, "revision": role["revision"], **changes,
            }).raise_for_status().json()

        role = edit()
        s.eq("Клиент без нового поля сохраняет режим", role["work_mode"], "foreman")
        role = edit(page_modes={**modes, "/daily-report": "closed"}, start_page=None)
        s.status("Закрытый отчёт недоступен в той же сессии", viewer.get(daily, params=query), 403)
        s.status("Закрытие отчёта отзывает право правки", viewer.patch(own_url, json={"note": "нет"}), 403)
        role = edit(page_modes={**modes, "/shop/my-day": "closed"})
        s.status("Без доступа к цеху каталог подбора закрыт", viewer.get("/api/rebar/shop/position-catalog"), 403)
        role = edit(work_mode="office")
        s.eq("Режим можно изменить на офис", viewer.get(context).json()["work_mode"], "office")
        s.eq("Офис видит реестр вместо формы", viewer.get(daily, params=query).json()["office_view"], True)
        s.status("Офис не правит отчёт", viewer.patch(own_url, json={"note": "нет"}), 403)
    return s.finish()


if __name__ == "__main__":
    raise SystemExit(main())
