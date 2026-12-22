"""Configurable roles, publication history and aggregate-only page access."""
from contextlib import ExitStack, closing

from _harness import Suite, run, uid


def body(s):
    with ExitStack() as stack:
        admin = stack.enter_context(closing(s.client("admin")))
        foreman = stack.enter_context(closing(s.client("prorab")))
        engineer = stack.enter_context(closing(s.client("engineer")))
        anon = stack.enter_context(closing(s.client()))
        code = uid("obs")
        slug = uid("summary")
        roles = "/api/admin/access/roles"
        pages = "/api/admin/pages"
        view = f"/api/pages/{slug}"
        publication = f"{pages}/{slug}/publication"
        params = {"on_date": "2025-06-15"}
        draft = {"title": "Оперативная сводка",
                 "blocks": [{"type": "staffing-table", "title": "По сменам"}]}

        s.status("У прораба нет управления ролями", foreman.get(roles), 403)
        s.status("У инженера нет конструктора", engineer.get(pages), 403)
        s.status("У гостя нет доступа к странице", anon.get(view), 401)
        s.status("Нельзя отключить последнего администратора через PATCH", admin.patch(
            f"/api/users/{admin.get('/api/auth/me').json()['id']}", json={"is_active": False}), 409)
        s.status("Нельзя понизить последнего администратора", admin.patch(
            f"/api/users/{admin.get('/api/auth/me').json()['id']}", json={"role": "manager"}), 409)

        s.status("Произвольные URL отклоняются", admin.post(pages, json={
            "slug": slug, "title": "Ссылка", "blocks": [
                {"type": "link", "title": "Ссылка", "target": "https://example.test/"}]}), 422)
        page = admin.post(pages, json={"slug": slug, **draft}).raise_for_status().json()
        s.status("Черновик недоступен", admin.get(view), 404)
        key = f"custom:{slug}"
        role_payload = {"code": code, "title": "Наблюдатель", "page_modes": {key: "menu"},
                        "permissions": ["staffing.summary"]}
        s.status("Несуществующая страница отклоняется", admin.post(roles, json={
            **role_payload, "page_modes": {"custom:missing": "menu"}}), 422)
        s.status("Произвольное право отклоняется", admin.post(roles, json={
            **role_payload, "permissions": ["reports.update"]}), 422)
        role = admin.post(roles, json={**role_payload, "code": code.capitalize()}).raise_for_status().json()
        s.eq("Код роли сохраняется строчными буквами", role["code"], code)
        s.status("Кириллица в коде роли по-прежнему отклоняется", admin.post(
            roles, json={**role_payload, "code": "Мобилизация"}), 422)
        s.status("Заглавные буквы не обходят защиту встроенной роли", admin.post(
            roles, json={**role_payload, "code": "ADMIN"}), 409)
        s.status("Дубликат с другим регистром отклоняется", admin.post(roles, json=role_payload), 409)
        username = uid("viewer")
        credentials = {"username": username, "password": "Viewer12345", "full_name": "Тест наблюдателя"}
        s.status("Несуществующая роль не назначается", admin.post("/api/users", json={**s.user_fields(admin),
            **credentials, "role": "missing"}), 422)
        created = admin.post("/api/users", json={**s.user_fields(admin),
            **credentials, "role": code}).raise_for_status().json()
        viewer = stack.enter_context(closing(s.client(username, credentials["password"])))
        s.eq("Название роли видно пользователю", viewer.get("/api/auth/me").json()["role_title"], "Наблюдатель")
        s.eq("Черновик не отображается в меню", viewer.get("/api/access/context").json()["pages"], [])
        for endpoint in ("/api/reports", "/api/v1/facts", "/api/headcount/daily-dashboard",
                         "/api/users", "/api/admin/pages", "/api/admin/access/roles"):
            s.status(f"Старый API за пределами прав: {endpoint}", viewer.get(endpoint), 403)

        worker = foreman.get("/api/workers/search", params={"q": "ов", "limit": 1}).raise_for_status().json()["items"][0]
        for day, shift in (("2025-06-15", "day"), ("2025-06-14", "night")):
            foreman.post("/api/reports/rollcall", json={"day": day, "shift": shift,
                "brigade": [{"worker_id": worker["id"], "present": True}]}).raise_for_status()
        page = admin.post(publication, json={"revision": page["revision"]}).raise_for_status().json()
        original_version = page["published"]
        result = viewer.get(view, params=params).raise_for_status()
        shifts = result.json()["staffing"]
        baseline = engineer.get("/api/headcount/daily-dashboard", params=params).raise_for_status().json()["shifts"]
        s.eq("Агрегаты совпадают со штатной сводкой", shifts, baseline)
        s.eq("В сводке есть явки обеих смен", [shifts[shift]["people"] for shift in ("day", "night")], [1, 1])
        s.eq("Формат агрегатов не включает персональных полей", set(shifts["day"]), {"date", "people", "submitted"})
        s.eq("Публикация не кэшируется", result.headers.get("Cache-Control"), "private, no-store")
        s.eq("Опубликована в меню", viewer.get("/api/access/context").json()["pages"], [{"slug": slug, "title": draft["title"]}])
        s.status("У прораба нет доступа по чужой ссылке", foreman.get(view), 404)
        s.status("Крайняя дата не вызывает ошибку сервера", viewer.get(view, params={"on_date": "0001-01-01"}), 422)

        def update_role(permissions, mode):
            return admin.put(f"{roles}/{code}", json={"title": role["title"], "revision": role["revision"],
                             "permissions": permissions, "page_modes": {key: mode}}).raise_for_status().json()

        role = update_role(["staffing.summary"], "link")
        s.eq("Устаревший режим ссылки открывает страницу в меню",
             viewer.get("/api/access/context").json()["pages"], [{"slug": slug, "title": draft["title"]}])
        s.eq("Устаревший режим сохраняется как открытая страница", role["page_modes"][key], "menu")
        s.status("Открывается по прямой ссылке", viewer.get(view), 200)
        role = update_role([], "menu")
        s.status("Отзыв права действует на открытый сеанс", viewer.get(view.replace("/api/", "/api/v1/")), 404)
        s.eq("После отзыва нет пункта меню", viewer.get("/api/access/context").json()["pages"], [])
        role = update_role(["staffing.summary"], "menu")

        changed = {**draft, "title": "Новый черновик"}
        old_revision = page["revision"]
        page = admin.put(f"{pages}/{slug}", json={**changed, "revision": old_revision}).raise_for_status().json()
        s.eq("Редактирование черновика не меняет публикацию", viewer.get(view).json()["content"], draft)
        s.status("Конфликт версий защищает черновик", admin.put(f"{pages}/{slug}", json={
            **draft, "revision": old_revision}), 409)
        page = admin.post(publication, json={"revision": page["revision"]}).raise_for_status().json()
        s.eq("Повторная публикация показывает новый черновик", viewer.get(view).json()["content"], changed)
        page = admin.post(publication, json={"revision": page["revision"],
                                           "version": original_version}).raise_for_status().json()
        s.eq("Восстановлена прежняя версия", viewer.get(view).json()["content"], draft)
        s.eq("Откат сохранил отдельный черновик", page["draft"], changed)
        s.status("Публикация снята", admin.delete(publication, params={"revision": page["revision"]}), 200)
        s.status("Снятая страница не открывается", viewer.get(view), 404)
        audit = admin.get("/api/audit", params={"entity": "custom_page"}).raise_for_status().json()["items"]
        s.check("История действий связана с администратором", {"page_publish", "page_restore", "page_unpublish"}
                <= {row["action"] for row in audit if row["entity_id"] == slug and row["user"] == "admin"})
        builtin_slug = "@daily-headcount"
        builtin_path = "/daily-headcount"
        builtin_view = "/api/pages/builtin/daily-headcount"
        builtin_draft = next(p for p in admin.get(pages).raise_for_status().json()["builtins"]
                             if p["slug"] == builtin_slug)
        s.eq("У штатной страницы сохранён исходный адрес", builtin_draft["path"], builtin_path)
        s.eq("До публикации у инженера штатный экран",
             engineer.get(builtin_view).json(), {"content": None, "native": True})
        s.eq("Открытая по умолчанию штатная страница отображается в меню",
             engineer.get("/api/access/context").raise_for_status().json()["labels"][builtin_path],
             "Численность за сутки")
        s.status("У новой роли нет доступа по умолчанию", viewer.get(builtin_view), 403)
        blocks = [
            {"type": "text", "title": "Пояснение", "text": "Сводная численность без имён"},
            {"type": "staffing-metric", "title": "Всего вышло", "metric": "total_people"},
            {"type": "native-screen", "title": "Штатный экран"},
        ]
        payload = {"title": "Численность за сутки", "blocks": blocks, "revision": builtin_draft["revision"]}
        s.status("Штатный экран нельзя вставить в новую страницу",
                 admin.post(pages, json={"slug": uid("external"), "title": "Другая страница", "blocks": blocks}), 422)
        s.status("Штатный экран нельзя продублировать",
                 admin.put(f"{pages}/{builtin_slug}", json={**payload, "blocks": [*blocks, blocks[-1]]}), 422)
        model = admin.put(f"{pages}/{builtin_slug}", json=payload).raise_for_status().json()
        s.status("Черновик нельзя перезаписать устаревшей версией",
                 admin.put(f"{pages}/{builtin_slug}", json=payload), 409)
        s.eq("Черновик штатной страницы не виден пользователю", engineer.get(builtin_view).json()["content"], None)
        role = admin.put(f"{roles}/{code}", json={"title": role["title"], "revision": role["revision"],
                         "permissions": ["staffing.summary"], "page_modes": {builtin_path: "menu"}}).raise_for_status().json()
        s.eq("Новой роли открыт адрес штатной страницы",
             viewer.get("/api/access/context").raise_for_status().json()["labels"][builtin_path], "Численность за сутки")
        builtin_publish = f"{pages}/{builtin_slug}/publication"
        model = admin.post(builtin_publish, json={"revision": model["revision"]}).raise_for_status().json()
        s.eq("Инженер видит настроенные блоки вместе со штатным экраном",
             engineer.get(builtin_view, params=params).raise_for_status().json()["content"]["blocks"], blocks)
        public = viewer.get(builtin_view, params=params).raise_for_status().json()
        s.eq("Новая роль видит блоки, KPI и штатный экран", public["content"]["blocks"], blocks)
        s.eq("У KPI только допустимые агрегаты", public["staffing"], baseline)
        s.status("Открытый штатный экран загружает данные модуля",
                 viewer.get("/api/headcount/daily-dashboard", params=params), 200)
        s.status("У роли без назначения нет доступа к оформленной странице", foreman.get(builtin_view), 403)
        role = admin.put(f"{roles}/{code}", json={"title": role["title"], "revision": role["revision"],
                         "permissions": [], "page_modes": {builtin_path: "link"}}).raise_for_status().json()
        public = viewer.get(builtin_view, params=params).raise_for_status().json()
        s.eq("При отзыве права на блоки остаются текст и штатный экран", public["content"]["blocks"], [blocks[0], blocks[-1]])
        s.check("Данные KPI не передаются без права", "staffing" not in public)
        s.eq("Устаревший режим ссылки открывает штатную страницу в меню",
             viewer.get("/api/access/context").raise_for_status().json()["labels"][builtin_path],
             "Численность за сутки")
        s.eq("Штатная страница сохраняется как открытая", role["page_modes"][builtin_path], "menu")
        role = admin.put(f"{roles}/{code}", json={"title": role["title"], "revision": role["revision"],
                         "page_modes": {builtin_path: "closed"}}).raise_for_status().json()
        s.status("Закрытие штатной страницы проверяется сервером в действующем сеансе",
                 viewer.get(builtin_view.replace("/api/", "/api/v1/")), 403)
        s.status("После закрытия данные штатного экрана тоже недоступны",
                 viewer.get("/api/headcount/daily-dashboard", params=params), 403)
        engineer_role = next(r for r in admin.get(roles).raise_for_status().json()["roles"]
                             if r["code"] == "engineer")
        previous = {k: engineer_role[k] for k in ("title", "revision", "permissions", "page_modes")}
        engineer_role = admin.put(f"{roles}/engineer", json={**previous,
                               "page_modes": {**previous["page_modes"], builtin_path: "closed"}}).raise_for_status().json()
        s.status("Администратор может закрыть страницу и для встроенной роли", engineer.get(builtin_view), 403)
        admin.put(f"{roles}/engineer", json={**previous, "revision": engineer_role["revision"]}).raise_for_status()
        s.status("Штатный вид можно восстановить",
                 admin.delete(builtin_publish, params={"revision": model["revision"]}), 200)
        s.eq("После сброса возвращается экран без оформления",
             engineer.get(builtin_view).json(), {"content": None, "native": True})

        admin.patch(f"/api/users/{created['id']}", json={"role": "foreman"}).raise_for_status()
        s.status("Переназначение отзывает токен", viewer.get("/api/auth/me"), 401)


if __name__ == "__main__":
    raise SystemExit(run(Suite("s39", "Роли и конструктор страниц"), body))
