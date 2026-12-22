"""Набор 21 — виртуальный помощник (этап 1 концепта docs/AI_ASSISTANT.md):
детерминированные ролевые сценарии (брифинг), сверки отчёта, цеховые
несоответствия, приоритизация очереди, дайджесты, обратная связь и аудит."""
from __future__ import annotations

import pathlib
import os
import sys
from uuid import uuid4

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import Suite, run, today  # noqa: E402

ITEM_KEYS = {"key", "kind", "severity", "title", "detail", "action"}


def _brief(cl):
    return cl.get("/api/assistant/briefing")


def body(s: Suite) -> None:
    adm = s.client("admin")
    pro = s.client("prorab")
    shop = s.client("shop_foreman")
    eng = s.client("engineer")
    man = s.client("manager")

    # Датированная фикстура не зависит от возраста демо-журнала.
    backend = pathlib.Path(__file__).resolve().parents[2] / "backend"
    os.environ["DATABASE_URL"] = f"sqlite:///{backend / 'data' / 'test_veles.db'}"
    sys.path.insert(0, str(backend))
    from app.database import SessionLocal
    from app.models import ShopRecord
    with SessionLocal() as db:
        record = ShopRecord(record_date=today(), position_no="TEST", weight=1, source="manual", linked=False)
        db.add(record)
        db.commit()
        record_id = record.id

    # ------------------------------------------------------------------ #
    s.section("брифинг: сценарии по ролям и структура пунктов")
    want_sc = {"prorab": "foreman", "shop_foreman": "shop", "engineer": "engineer",
               "manager": "manager", "admin": "admin"}
    clients = {"prorab": pro, "shop_foreman": shop, "engineer": eng, "manager": man,
               "admin": s.client("admin")}
    briefs = {}
    for uname, cl in clients.items():
        r = _brief(cl)
        if not s.status(f"брифинг {uname}", r, 200):
            continue
        j = r.json()
        briefs[uname] = j
        s.eq(f"сценарий {uname}", j["scenario"], want_sc[uname])
        s.check(f"пункты {uname} — список", isinstance(j["items"], list))
        for it in j["items"][:3]:
            s.check(f"структура пункта {it['key']}", ITEM_KEYS <= set(it))

    with SessionLocal() as db:
        db.delete(db.get(ShopRecord, record_id))
        db.commit()

    # ------------------------------------------------------------------ #
    s.section("предпроверка отчёта: перекличка есть, табель пуст")
    suffix = uuid4().hex[:8]
    uname = f"assist{suffix}"
    created = adm.post("/api/users", json={**s.user_fields(adm),
        "username": uname, "password": "Assist21-flow",
        "full_name": "Тест помощника", "role": "foreman"})
    if s.status("создан тестовый прораб", created, 201):
        tcl = s.client(uname, "Assist21-flow")
        b0 = _brief(tcl)
        s.check("брифинг пустого черновика без падений", b0.status_code == 200)
        from sqlalchemy import select
        from app.models import Worker
        with SessionLocal() as db:
            wid, extra_worker = db.scalars(select(Worker.id).where(Worker.is_active.is_(True)).limit(2)).all()
        rr = tcl.post("/api/reports/rollcall", json={
            "day": today().isoformat(), "shift": "day",
            "brigade": [{"worker_id": wid, "present": True, "hours": 0}]})
        if s.status("перекличка с нулевыми часами", rr, 201):
            rid = rr.json()["id"]
            keys = [x["key"] for x in _brief(tcl).json()["items"]]
            s.check("check.timesheet присутствует", "check.timesheet" in keys, str(keys))
            hint = next((x for x in _brief(tcl).json()["items"]
                         if x["key"] == "check.timesheet"), None)
            if hint:
                s.status("оценка версии подсказки", tcl.post("/api/assistant/feedback", json={
                    "item_key": hint["key"], "version": hint["version"], "accepted": False}), 200)
                s.check("оценённая версия скрыта в новом брифинге", not any(
                    x["key"] == hint["key"] for x in _brief(tcl).json()["items"]))
                s.status("явка изменилась", tcl.post("/api/reports/rollcall", json={
                    "day": today().isoformat(), "shift": "day",
                    "brigade": [{"worker_id": worker, "present": True, "hours": 0}
                                for worker in (wid, extra_worker)]}), 201)
                s.check("при изменении явки подсказка появилась снова", any(
                    x["key"] == hint["key"] and x["version"] != hint["version"]
                    for x in _brief(tcl).json()["items"]))
            rc = tcl.get(f"/api/reports/{rid}").json()["rollcall"][0]
            s.status("часы проставлены", tcl.patch(
                f"/api/reports/{rid}/rollcall/{rc['id']}", json={"hours": 8}), 200)
            keys2 = [x["key"] for x in _brief(tcl).json()["items"]]
            s.check("check.timesheet исчез после часов", "check.timesheet" not in keys2)
        s.status("test-прораб отключён", adm.post(f"/api/users/{created.json()['id']}/deactivate"), 200)

    # ------------------------------------------------------------------ #
    s.section("напоминания прораба: возвраты офиса с причиной")
    pj = briefs.get("prorab", {"items": []})
    rets = [x for x in pj["items"] if x["key"].startswith("ret.")]
    s.check("у прораба есть пункты возвратов (демо-данные)", len(rets) >= 1)
    if rets:
        s.check("причина возврата в деталях", bool(rets[0]["detail"].strip()))
        s.check("действие — переход к отчёту", rets[0]["action"]["type"] == "goto")

    # ------------------------------------------------------------------ #
    s.section("цеховой сценарий: несоответствия позиций")
    sj = briefs.get("shop_foreman", {"items": []})
    shop_items = [x for x in sj["items"] if x["key"].startswith("shop.")]
    s.check("у цеха есть пункты несоответствий", len(shop_items) >= 1, str([x['key'] for x in sj['items']]))
    unlinked = [x for x in shop_items if x["key"].startswith("shop.unlinked.")]
    if unlinked:
        s.check("note_record действие с record_id",
                unlinked[0]["action"]["type"] == "note_record"
                and unlinked[0]["action"]["record_id"] > 0)

    # ------------------------------------------------------------------ #
    s.section("очередь инженера и дайджесты")
    ej = briefs.get("engineer", {"items": []})
    q = [x for x in ej["items"] if x["key"].startswith("queue.")]
    s.check("очередь проверки непустая", len(q) >= 1)
    if q:
        s.check("действие — карточка отчёта", q[0]["action"]["to"].startswith("/reports/"))
    mj = briefs.get("manager", {"items": []})
    s.check("дайджест недели у руководителя",
            any(x["key"] == "digest.week" for x in mj["items"]))
    aj = briefs.get("admin", {"items": []})
    s.eq("сценарий админа — системный", aj.get("scenario"), "admin")

    # ------------------------------------------------------------------ #
    s.section("изоляция сценариев")
    pkeys = {x["key"] for x in pj["items"]}
    ekeys = {x["key"] for x in ej["items"]}
    skeys = {x["key"] for x in sj["items"]}
    s.check("прорабу не видны очередь и дайджесты",
            not any(k.startswith(("queue.", "digest.")) for k in pkeys))
    s.check("инженеру не видны цех и напоминания прораба",
            not any(k.startswith(("shop.", "rem.")) for k in ekeys))
    s.check("цеху не видна очередь инженера",
            not any(k.startswith("queue.") for k in skeys))

    # ------------------------------------------------------------------ #
    s.section("обратная связь и аудит")
    fb = pro.post("/api/assistant/feedback",
                  json={"item_key": "check.timesheet", "accepted": True})
    if s.status("feedback принят", fb, 200):
        ev_id = fb.json()["id"]
        from sqlalchemy import select
        from app.database import SessionLocal
        from app.models import AssistantEvent, AuditLog
        with SessionLocal() as db:
            ev = db.get(AssistantEvent, ev_id)
            s.check("событие записано", ev is not None and ev.accepted is True
                    and ev.scenario == "foreman")
            aud = db.scalar(select(AuditLog.id).where(
                AuditLog.action == "assistant_feedback",
                AuditLog.entity_id == str(ev_id)))
            s.check("feedback в журнале аудита", aud is not None)
    s.status("feedback без item_key → 422", pro.post(
        "/api/assistant/feedback", json={"accepted": False}), 422)
    anon = s.client()
    s.status("брифинг без токена → 401", anon.get("/api/assistant/briefing"), 401)


if __name__ == "__main__":
    sys.exit(run(Suite("s21_assistant", "Виртуальный помощник: ролевые брифинги и обратная связь"), body))
