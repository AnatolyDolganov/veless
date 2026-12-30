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
        # Категории с requires_construction требуют реальную конструкцию: дополняем
        # тестовый отправленный отчёт, не меняя проверяемую роль/права.
        rep = admin.get(f"/api/reports/{report_id}").raise_for_status().json()
        wt_requires = {w["id"]: bool(w.get("requires_construction")) for w in
                       admin.get("/api/refs/work-types", params={"limit": 1000}).json()["items"]}
        for item in rep.get("work_items", []):
            if item.get("is_auto") or not wt_requires.get(item.get("work_type_id")):
                continue
            if item.get("construction_id"):
                continue
            album_id = item.get("album_id") or rep.get("album_id")
            choices = admin.get("/api/work-places/constructions", params={"album_id": album_id}).raise_for_status().json()["items"]
            if choices:
                cid = choices[0]["id"]
            else:
                cid = admin.post(f"/api/work-places/albums/{album_id}/constructions", json={
                    "name": "Тестовая конструкция", "designation": uid("Км")}).raise_for_status().json()["id"]
            admin.patch(f"/api/reports/{report_id}/work-items/{item['id']}", json={
                "work_type_id": item["work_type_id"], "construction_id": cid}).raise_for_status()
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
