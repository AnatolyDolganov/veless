"""An assigned role keeps its page list while inheriting the selected action profile."""
from contextlib import ExitStack, closing

from _harness import Suite, uid


def main():
    s = Suite("s43", "Базовая роль")
    roles = "/api/admin/access/roles"
    with ExitStack() as stack:
        admin = stack.enter_context(closing(s.client("admin")))
        viewer = stack.enter_context(closing(s.client()))
        settings = {"title": "Диспетчер", "page_modes": {"/reports": "menu"}, "start_page": "/reports"}
        role = admin.post(roles, json={**settings, "code": uid("role"), "base_role": "engineer"}).raise_for_status().json()
        credentials = {"username": uid("tester"), "password": "local-base-test"}
        admin.post("/api/users", json={**s.user_fields(admin), **credentials, "role": role["code"], "full_name": "Диспетчер"}).raise_for_status()
        s.eq("Вход на штатный экран", s.login(viewer, **credentials)["landing"], "/reports")
        s.eq("Код назначения сохранён", viewer.get("/api/auth/me").json()["role"], role["code"])
        s.eq("Меню содержит только выбранную страницу", list(viewer.get("/api/access/context").json()["labels"]), ["/reports"])
        s.eq("Помощник инженера", viewer.get("/api/assistant/briefing").json()["scenario"], "engineer")
        s.status("Уведомления доступны", viewer.get("/api/auth/notifications"), 200)
        s.status("Управление ролями запрещено", viewer.get(roles), 403)
        report_id = viewer.get("/api/reports", params={"status": "submitted"}).raise_for_status().json()["items"][0]["id"]
        verify = f"/api/reports/{report_id}/verify"
        s.status("Инженер проверяет отправленный отчёт", viewer.post(verify), 200)
        admin.put(f"{roles}/{role['code']}", json={**settings, "revision": role["revision"],
                  "base_role": "foreman"}).raise_for_status()
        s.eq("Смена сценария в текущей сессии", viewer.get("/api/assistant/briefing").json()["scenario"], "foreman")
        s.status("Право проверки отозвано в той же сессии", viewer.post(verify), 403)
        s.eq("Рабочий режим согласован", viewer.get("/api/access/context").json()["work_mode"], "foreman")
    return s.finish()


if __name__ == "__main__":
    raise SystemExit(main())
