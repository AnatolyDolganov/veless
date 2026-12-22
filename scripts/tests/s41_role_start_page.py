"""Start page choices follow the role's current page and content permissions."""
from contextlib import ExitStack, closing

from _harness import Suite, uid


def main():
    s = Suite("s41", "Стартовая страница роли")
    roles = "/api/admin/access/roles"
    context = "/api/access/context"
    path = "/facts"
    builtin_page = "/api/pages/builtin/facts"
    builtin_admin = "/api/admin/pages/@facts"
    slug = uid("start")
    custom_key = f"custom:{slug}"
    custom_admin = f"/api/admin/pages/{slug}"

    with ExitStack() as stack:
        admin = stack.enter_context(closing(s.client("admin")))
        viewer = stack.enter_context(closing(s.client()))
        foreman = stack.enter_context(closing(s.client("prorab")))
        credentials = {"username": uid("viewer"), "password": "test-start-123"}
        s.eq("Прораб сохраняет штатную стартовую страницу", foreman.get(context).json()["landing"], "/daily-report")
        s.eq("Администратор сохраняет штатную стартовую страницу", admin.get(context).json()["landing"], "/dashboard")
        args = {"code": uid("role"), "title": "Стартовая роль", "page_modes": {path: "menu"}}
        for invalid in ("/dashboard", "/admin/access", "//other.example"):
            s.status(f"Нельзя назначить {invalid} без доступного содержимого",
                     admin.post(roles, json={**args, "start_page": invalid}), 422)
        role = admin.post(roles, json=args).raise_for_status().json()
        role_url = f"{roles}/{role['code']}"
        admin.post("/api/users", json={**s.user_fields(admin), **credentials, "full_name": "Тест старта", "role": role["code"]}).raise_for_status()

        def edit(**changes):
            return admin.put(role_url, json={
                "title": role["title"], "revision": role["revision"], "page_modes": role["page_modes"],
                "permissions": role["permissions"], **changes,
            })

        s.eq("Без публикации вход ведёт на открытую штатную страницу",
             s.login(viewer, **credentials)["landing"], path)
        s.eq("Открытая страница включает штатный экран для новой роли",
             viewer.get(builtin_page).json(), {"content": None, "native": True})
        s.eq("Штатный экран доступен прорабу",
             foreman.get(builtin_page).json(), {"content": None, "native": True})

        facts = admin.put(builtin_admin, json={
            "revision": 0, "title": "Факты", "blocks": [
                {"type": "native-screen", "title": "Штатный экран"},
                {"type": "text", "title": "Объявление", "text": "Текст для всех открытых ролей"},
            ],
        }).raise_for_status().json()
        facts = admin.post(f"{builtin_admin}/publication", json={"revision": facts["revision"]}).raise_for_status().json()
        s.eq("Стартовую страницу можно указать при создании роли",
             admin.post(roles, json={**args, "code": uid("role"), "start_page": path})
             .raise_for_status().json()["start_page"], path)
        s.eq("Без настройки вход ведёт на доступную штатную страницу",
             viewer.get(context).json()["landing"], path)
        role = edit(start_page=path).raise_for_status().json()
        s.eq("Стартовая страница сохраняется при редактировании", role["start_page"], path)
        s.eq("Вход возвращает выбранную штатную страницу", s.login(viewer, **credentials)["landing"], path)
        s.eq("Профиль возвращает тот же адрес", viewer.get("/api/auth/me").json()["landing"], path)
        s.eq("Новая роль видит текст и штатный экран",
             [block["type"] for block in viewer.get(builtin_page).json()["content"]["blocks"]], ["native-screen", "text"])
        s.status("Открытие страницы даёт доступ к чтению журнала", viewer.get("/api/facts"), 200)
        s.status("Договор действует и в версионном API", viewer.get("/api/v1/facts"), 200)
        s.status("Доступ к журналу не даёт права удалять факты", viewer.delete("/api/facts/1"), 403)
        s.status("Соседний раздел не открывается", viewer.get("/api/facts/today"), 403)
        s.status("Другой штатный экран закрыт", viewer.get("/api/dashboard"), 403)
        s.status("Управление ролями остаётся закрытым", viewer.get(roles), 403)

        custom = admin.post("/api/admin/pages", json={
            "slug": slug, "title": "Сводка",
            "blocks": [{"type": "staffing-kpi", "title": "Явка"}],
        }).raise_for_status().json()
        modes = {**role["page_modes"], custom_key: "menu"}
        s.status("Черновик нельзя назначить стартовой страницей",
                 edit(page_modes=modes, permissions=["staffing.summary"], start_page=custom_key), 422)
        custom = admin.post(f"{custom_admin}/publication", json={"revision": custom["revision"]}).raise_for_status().json()
        s.status("Страница с данными недоступна без отдельного права",
                 edit(page_modes=modes, start_page=custom_key), 422)
        role = edit(page_modes=modes, permissions=["staffing.summary"], start_page=custom_key).raise_for_status().json()
        s.eq("После изменения стартовой страницы контекст возвращает новый адрес",
             viewer.get(context).json()["landing"], f"/pages/{slug}")
        s.eq("Вход открывает выбранную страницу, а не список страниц",
             s.login(viewer, **credentials)["landing"], f"/pages/{slug}")
        role = edit(permissions=["staffing.summary"]).raise_for_status().json()
        s.eq("Старый клиент не сбрасывает стартовую страницу", role["start_page"], custom_key)
        admin.delete(f"{custom_admin}/publication", params={"revision": custom["revision"]}).raise_for_status()
        s.eq("После снятия публикации вход открывает запасную страницу",
             viewer.get(context).json()["landing"], path)
        s.status("Закрытая страница не может остаться явно выбранной",
                 edit(page_modes={**modes, custom_key: "closed"}, start_page=custom_key), 422)
        role = edit(page_modes={**modes, custom_key: "closed"}).raise_for_status().json()
        s.eq("Закрытие через старый клиент очищает выбор", role["start_page"], None)
        role = edit(start_page="/profile").raise_for_status().json()
        s.eq("Профиль можно выбрать явно", viewer.get(context).json()["landing"], "/profile")
        role = edit(start_page=None).raise_for_status().json()
        s.eq("Явный сброс возвращает автоматический выбор", viewer.get(context).json()["landing"], path)
        admin.delete(f"{builtin_admin}/publication", params={"revision": facts["revision"]}).raise_for_status()
        samples = {
            "/dashboard": "/dashboard", "/progress": "/dashboard/progress",
            "/daily-report": "/daily-report", "/reports": "/reports",
            "/headcount": "/headcount", "/daily-headcount": "/headcount/daily-dashboard",
            "/timesheet": "/headcount/timesheet", "/structure": "/object-tree",
            "/concrete": "/concrete", "/rebar": "/rebar/kpi",
            "/shop/my-day": "/rebar/shop/my-day", "/reports-center": "/reports-center/list",
            "/refs": "/refs/catalog", "/import": "/imports/resources", "/users": "/users",
            "/audit": "/audit", "/phase2": "/phase2",
        }
        role = edit(page_modes={page: "menu" for page in samples}).raise_for_status().json()
        for page, endpoint in samples.items():
            s.status(f"Штатный экран {page} получает данные", viewer.get(f"/api{endpoint}"), 200)
        s.check("Ежедневный отчёт доступен для просмотра", viewer.get("/api/daily-report").json()["office_view"])
        s.status("Просмотр учётных записей не даёт права сброса пароля",
                 viewer.post("/api/users/1/reset-password", json={"new_password": "test-not-applied"}), 403)
        s.status("Просмотр отчётов не даёт права создавать расписания",
                 viewer.post("/api/reports-center/schedules", json={}), 403)

    return s.finish()


if __name__ == "__main__":
    raise SystemExit(main())
