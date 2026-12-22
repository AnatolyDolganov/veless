"""Role removal, references, stale edits and concurrent user assignment."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from threading import Barrier

from _harness import Suite, run, uid


def body(s):
    with ExitStack() as stack:
        admin = stack.enter_context(closing(s.client("admin")))
        engineer = stack.enter_context(closing(s.client("engineer")))
        roles = "/api/admin/access/roles"

        def create_role(prefix):
            code = uid(prefix)
            role = admin.post(roles, json={"code": code, "title": "Тест удаления",
                              "page_modes": {"/daily-headcount": "menu"}}).raise_for_status().json()
            return code, role

        def remove(code, revision):
            return admin.delete(f"{roles}/{code}", params={"revision": revision})

        code, role = create_role("del")
        user = admin.post("/api/users", json={**s.user_fields(admin), "username": uid("deluser"), "password": "Test12345",
                          "full_name": "Тест роли", "role": code}).raise_for_status().json()
        s.status("Чужая роль не удаляется инженером",
                 engineer.delete(f"{roles}/{code}", params={"revision": role["revision"]}), 403)
        s.status("Роль пользователя удалить нельзя", remove(code, role["revision"]), 409)
        admin.post(f"/api/users/{user['id']}/deactivate").raise_for_status()
        s.status("Отключённый пользователь тоже блокирует удаление", remove(code, role["revision"]), 409)
        admin.patch(f"/api/users/{user['id']}", json={"role": "foreman"}).raise_for_status()

        schedule_data = {"name": "Тест получателей", "report_code": "work_journal",
                         "recipients": ["synthetic@example.test"], "roles": [code]}
        schedule = admin.post("/api/reports-center/schedules", json=schedule_data).raise_for_status().json()
        s.status("Роль получателя расписания удалить нельзя", remove(code, role["revision"]), 409)
        schedule_data["roles"] = []
        admin.patch(f"/api/reports-center/schedules/{schedule['id']}", json=schedule_data).raise_for_status()

        edited = admin.put(f"{roles}/{code}", json={"title": role["title"], "permissions": [],
                           "page_modes": role["page_modes"], "revision": role["revision"]}).raise_for_status().json()
        s.status("Устаревшая версия не удаляется", remove(code, role["revision"]), 409)
        s.status("Свободная роль удаляется", remove(code, edited["revision"]), 200)
        s.check("Роль исчезла из списка", code not in {r["code"] for r in admin.get(roles).json()["roles"]})
        s.check("Роль исчезла из выбора пользователя", code not in {r["id"] for r in admin.get("/api/users").json()["roles"]})
        s.check("Роль исчезла из метаданных", code not in {r["id"] for r in admin.get("/api/meta").json()["roles"]})
        s.status("Нельзя назначить удалённую роль", admin.patch(f"/api/users/{user['id']}", json={"role": code}), 422)
        s.status("Удалённую роль нельзя изменить", admin.put(f"{roles}/{code}", json={
            "title": "Назад", "revision": edited["revision"], "page_modes": {}}), 404)
        s.status("Код удалённой роли остаётся зарезервированным",
                 admin.post(roles, json={"code": code.upper(), "title": "Дубликат"}), 409)
        s.status("Удалённая роль не может стать получателем расписания",
                 admin.patch(f"/api/reports-center/schedules/{schedule['id']}",
                             json={**schedule_data, "roles": [code]}), 422)
        audit = admin.get("/api/audit", params={"entity": "access_role", "action": "access_role_delete"}).json()["items"]
        s.check("В аудите сохранены автор и прежние права", any(
            row["entity_id"] == code and row["user"] == "admin"
            and row["detail"]["old"]["page_modes"].get("/daily-headcount") == "menu" for row in audit))
        s.status("Повторное удаление", remove(code, edited["revision"]), 404)
        admin_role = next(r for r in admin.get(roles).json()["roles"] if r["code"] == "admin")
        s.status("Роль администратора защищена", remove("admin", admin_role["revision"]), 409)

        race_code, race_role = create_role("race")
        barrier = Barrier(2)

        def race_remove():
            with closing(s.client("admin")) as c:
                barrier.wait()
                return c.delete(f"{roles}/{race_code}", params={"revision": race_role["revision"]}).status_code

        def race_assign():
            with closing(s.client("admin")) as c:
                barrier.wait()
                return c.post("/api/users", json={**s.user_fields(admin), "username": uid("raceuser"), "password": "Test12345",
                              "full_name": "Тест одновременных действий", "role": race_code}).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            removal = pool.submit(race_remove)
            assignment = pool.submit(race_assign)
            results = (removal.result(), assignment.result())
        s.check("Назначение и удаление не создают пользователя с удалённой ролью",
                results in ((200, 422), (409, 201)), str(results))

        sched_code, sched_role = create_role("sch")
        sched_barrier = Barrier(2)

        def race_schedule_remove():
            with closing(s.client("admin")) as c:
                sched_barrier.wait()
                return c.delete(f"{roles}/{sched_code}", params={"revision": sched_role["revision"]}).status_code

        def race_schedule_add():
            with closing(s.client("admin")) as c:
                sched_barrier.wait()
                return c.post("/api/reports-center/schedules", json={
                    **schedule_data, "roles": [sched_code],
                }).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            removal = pool.submit(race_schedule_remove)
            addition = pool.submit(race_schedule_add)
            schedule_results = (removal.result(), addition.result())
        s.check("Одновременное удаление и настройка рассылки не оставляют удалённого получателя",
                schedule_results in ((200, 422), (409, 201)), str(schedule_results))

        builtin = next(r for r in admin.get(roles).json()["roles"] if r["code"] == "manager")
        users = admin.get("/api/users", params={"role": "manager"}).json()["items"]
        for item in users:
            admin.patch(f"/api/users/{item['id']}", json={"role": "engineer"}).raise_for_status()
        s.status("Неиспользуемую встроенную роль можно удалить", remove("manager", builtin["revision"]), 200)
        s.status("Удалённую встроенную роль нельзя назначить", admin.patch(
            f"/api/users/{user['id']}", json={"role": "manager"}), 422)
        s.check("Удалённой встроенной роли нет в метаданных",
                "manager" not in {r["id"] for r in admin.get("/api/meta").json()["roles"]})


if __name__ == "__main__":
    raise SystemExit(run(Suite("s40", "Удаление ролей"), body))
