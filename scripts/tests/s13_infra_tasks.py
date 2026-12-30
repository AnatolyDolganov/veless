"""Набор 13 — инфраструктура этапа 3: фоновые задачи Celery (экспорты, рассылки).

Задача 2: POST /api/tasks/export → статус → скачивание; состояния
queued/running/success/failure; чужие задачи недоступны; рассылка центра отчётов
выполняется как Celery-задача (eager-режим в тестах).
"""
from __future__ import annotations

import io
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import Suite, run, uid  # noqa: E402

BACKEND = pathlib.Path(__file__).resolve().parents[2] / "backend"


def body(s: Suite) -> None:
    eng = s.client("engineer")
    adm = s.client("admin")
    pro = s.client("prorab")

    # ------------------------------------------------------------------ #
    s.section("фоновый экспорт: склад арматуры")
    r = eng.post("/api/tasks/export", json={"kind": "stock", "params": {"cut": "section"}})
    if not s.status("POST /api/tasks/export (stock) 200", r, 200):
        return
    t = r.json()
    s.eq("состояние сразу success (eager)", t["state"], "success")
    s.check("результат с файлом", bool((t["result"] or {}).get("filename")), str(t["result"]))
    s.eq("kind помечен", t["kind"], "export:stock")
    rd = eng.get(f"/api/tasks/{t['task_id']}/download")
    if s.status("download 200", rd, 200):
        s.check("это xlsx (PK…)", rd.content[:2] == b"PK", str(rd.content[:4]))
        s.check("размер > 5 КБ", len(rd.content) > 5120, str(len(rd.content)))

    # ------------------------------------------------------------------ #
    s.section("фоновый экспорт: центр отчётов")
    r2 = eng.post("/api/tasks/export", json={"kind": "report_center", "params": {
        "report_code": "plan_fact", "format": "xlsx",
        "filters": {"date_from": "2026-01-01", "date_to": "2026-12-31"}}})
    if s.status("POST export (report_center) 200", r2, 200):
        t2 = r2.json()
        s.eq("success", t2["state"], "success")
        s.check("строк посчитано", (t2["result"] or {}).get("rows") is not None, str(t2["result"]))

    # ------------------------------------------------------------------ #
    s.section("ошибочные сценарии")
    r3 = eng.post("/api/tasks/export", json={"kind": "кофе-машина", "params": {}})
    s.status("неизвестный kind → 422", r3, 422)
    r4 = eng.post("/api/tasks/export", json={"kind": "report_center",
                                              "params": {"report_code": "нет-такого"}})
    if s.status("задача с битым кодом принята", r4, 200):
        t4 = r4.json()
        s.eq("состояние failure", t4["state"], "failure")
        s.check("текст ошибки сохранён", bool(t4["error"]), str(t4["error"]))
        s.status("download не готов → 409", eng.get(f"/api/tasks/{t4['task_id']}/download"), 409)
    s.status("несуществующая задача → 404", eng.get(f"/api/tasks/{uid('nope')}"), 404)
    s.status("чужая задача → 403", pro.get(f"/api/tasks/{t['task_id']}"), 403)
    rp = pro.post("/api/tasks/export", json={"kind": "stock", "params": {}})
    s.status("прорабу экспорт доступен как и синхронный эндпоинт", rp, 200)

    # ------------------------------------------------------------------ #
    s.section("список задач и рассылка через Celery")
    rl = eng.get("/api/tasks", params={"limit": 10})
    if s.status("GET /api/tasks 200", rl, 200):
        ids = [i["task_id"] for i in rl.json()["items"]]
        s.check("созданные задачи в списке", t["task_id"] in ids, str(ids[:4]))
    ra = adm.get("/api/tasks", params={"limit": 50})
    if s.status("админ видит все задачи", ra, 200):
        s.check("задача инженера видна админу",
                any(i["task_id"] == t["task_id"] for i in ra.json()["items"]))

    # рассылка: создаём расписание и выполняем его Celery-задачей (eager)
    rs = adm.post("/api/reports-center/schedules", json={
        "name": uid("sched"), "report_code": "site_summary", "frequency": "daily",
        "time": "07:00", "roles": ["manager"], "formats": ["xlsx"], "config": {}})
    if s.status("расписание создано", rs, (200, 201)):
        sid = rs.json()["id"]
        sys.path.insert(0, str(BACKEND))
        os.environ.setdefault("CELERY_TASK_ALWAYS_EAGER", "1")
        os.environ.setdefault("DATABASE_URL",
                              f"sqlite:///{BACKEND / 'data' / 'test_veles.db'}")
        try:
            from app.tasks.mailing import run_schedule_task  # noqa: E402

            res = run_schedule_task.delay(sid, "suite").get()
            s.check("Celery-задача рассылки выполнена", res.get("ok") is True, str(res)[:200])
            s.check("уведомления/доставка сохранены",
                    "уведомл" in (res.get("message") or "") or "письмом" in (res.get("message") or ""),
                    str(res.get("message")))
        except Exception as exc:  # noqa: BLE001
            s.check("Celery-задача рассылки выполнена", False, f"{type(exc).__name__}: {exc}")
        rd2 = adm.get("/api/reports-center/deliveries", params={"limit": 5})
        if s.status("журнал доставок пополнен", rd2, 200):
            s.check("последняя доставка — наше расписание",
                    rd2.json()["items"][0]["schedule_id"] == sid,
                    str(rd2.json()["items"][0]))
        adm.delete(f"/api/reports-center/schedules/{sid}")

    for c in (eng, adm, pro):
        c.close()


if __name__ == "__main__":
    sys.exit(run(Suite("s13_infra_tasks",
                       "Фоновые задачи Celery: экспорты, статусы, рассылка"), body))
