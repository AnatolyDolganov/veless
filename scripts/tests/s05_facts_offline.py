"""Набор 05 — факты выполнения работ: CRUD, фильтры, дедупликация, офлайн-синхронизация, планы."""
from __future__ import annotations

import pathlib
import sys
from datetime import timedelta

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import Suite, run, today, uid  # noqa: E402

D = today() - timedelta(days=32)        # вне окна демо-данных
D_FROZEN = today() - timedelta(days=33)


def body(s: Suite) -> None:
    pro = s.client("prorab")
    pro2 = s.client("prorab2")
    eng = s.client("engineer")
    admin = s.client("admin")
    shop = s.client("shop_foreman")

    wts = eng.get("/api/refs/work-types").json()["items"]
    concrete_wt = next(w for w in wts if w.get("is_concrete"))
    rebar_wt = next(w for w in wts if w.get("is_rebar"))
    shop_wt = next(w for w in wts if w.get("is_shop"))
    simple_wt = next(w for w in wts if not (w.get("is_hidden") or w.get("is_shop")
                                            or w.get("is_rebar") or w.get("is_concrete")))
    created_facts: list[int] = []
    created_plans: list[int] = []

    # ------------------------------------------------------------------ #
    s.section("создание факта")
    cu = uid("fact")
    r = pro.post("/api/facts", json={
        "work_type_id": simple_wt["id"], "fact_date": D.isoformat(), "shift": "day",
        "volume": 10, "planned_volume": 10, "section_id": 1, "status": "done",
        "description": "Кладка стен из блоков, ось 1–4", "client_uid": cu})
    if not s.status("факт создан", r, 201):
        return
    f = r.json()
    fid = f["id"]
    created_facts.append(fid)
    s.eq("дата факта", f["fact_date"], D.isoformat())
    s.eq("смена", f["shift"], "day")
    s.eq("вид работ", f["work_type"], simple_wt["name"])
    s.eq("единица измерения из справочника", f["unit"], simple_wt.get("unit") or "м3")
    s.near("объём", f["volume"], 10, 0.001)
    s.eq("статус", f["status"], "done")
    s.check("прораб — автор факта", bool(f.get("foreman")), str(f.get("foreman")))
    s.eq("client_uid сохранён", f.get("client_uid"), cu)
    s.eq("факт без процента от плана", f.get("percent"), None)
    s.check("факт не заморожен", f.get("frozen") is not True, str(f.get("frozen")))
    s.check("редактирование доступно автору", f.get("can_edit") is not False, str(f.get("can_edit")))

    s.section("дедупликация по client_uid (офлайн-очередь)")
    r = pro.post("/api/facts", json={"work_type_id": simple_wt["id"], "volume": 99,
                                     "fact_date": D.isoformat(), "client_uid": cu})
    s.status("повторная отправка того же client_uid принята", r, (200, 201))
    s.eq("дубль не создан — тот же id", r.json()["id"], fid)
    s.near("объём не перезаписан дублем", r.json()["volume"], 10, 0.001)
    r = pro.get("/api/facts", params={"date_from": D.isoformat(), "date_to": D.isoformat(),
                                      "search": "Кладка стен"})
    s.eq("в журнале один факт с этим client_uid",
         sum(1 for x in r.json()["items"] if x.get("client_uid") == cu), 1)

    s.section("старое поле объёма в запросе")
    r = pro.post("/api/facts", json={"work_type_id": concrete_wt["id"], "volume": 12,
                                     "planned_volume": 20, "fact_date": D.isoformat()})
    if s.status("старый клиент может сохранить факт без причины", r, 201):
        created_facts.append(r.json()["id"])
        s.eq("сравнение со старым полем не вычисляется", r.json()["percent"], None)
    r = pro.post("/api/facts", json={"work_type_id": concrete_wt["id"], "volume": 12,
                                     "planned_volume": 20, "fact_date": D.isoformat(),
                                     "section_id": 2, "deviation_reason": "не хватило бетона"})
    if s.status("отклонение с причиной принято", r, 201):
        dev = r.json()
        created_facts.append(dev["id"])
        s.eq("причина сохранена", dev["deviation_reason"], "не хватило бетона")
        s.eq("процент не рассчитывается", dev["percent"], None)
        dev_id = dev["id"]
    r = pro.post("/api/facts", json={"work_type_id": concrete_wt["id"], "volume": 25,
                                     "planned_volume": 20, "fact_date": D.isoformat()})
    s.status("перевыполнение плана не требует причины", r, 201)
    if r.status_code == 201:
        created_facts.append(r.json()["id"])
        s.eq("процент не рассчитывается", r.json()["percent"], None)

    s.section("признак скрытых работ берётся из вида работ")
    hidden_wt = next(w for w in wts if w.get("is_hidden"))
    r = pro.post("/api/facts", json={"work_type_id": hidden_wt["id"], "volume": 5,
                                     "fact_date": D.isoformat()})
    if s.status("факт скрытых работ", r, 201):
        created_facts.append(r.json()["id"])
        s.check("is_hidden проставлен автоматически", r.json()["is_hidden"] is True,
                str(r.json()["is_hidden"]))
        r = pro.get("/api/facts", params={"date_from": D.isoformat(), "date_to": D.isoformat(),
                                          "hidden": True})
        s.check("фильтр «только скрытые работы»",
                all(x["is_hidden"] for x in r.json()["items"]) and r.json()["items"],
                str(len(r.json().get("items", []))))

    s.section("арматурные позиции в штуках — вес считает сервер")
    pos = pro.get("/api/rebar/positions", params={"limit": 1}).json()["items"][0]
    before = pro.get(f"/api/rebar/positions/{pos['id']}").json()
    exp_kg = round(20 * (pos["length"] or 0) * (pos["weight_per_meter"] or 0), 1)
    r = pro.post("/api/facts", json={
        "work_type_id": rebar_wt["id"], "volume": 0, "fact_date": D.isoformat(),
        "album_id": pos["album_id"], "section_id": 1,
        "rebar_items": [{"position_id": pos["id"], "count": 20}]})
    if s.status("факт армирования с деталями", r, 201):
        rf = r.json()
        created_facts.append(rf["id"])
        s.eq("деталей в факте", len(rf["rebar_items"]), 1)
        s.near("вес детали, кг", rf["rebar_items"][0]["weight"], exp_kg, 0.5)
        s.near("объём факта пересчитан в кг", rf["volume"], exp_kg, 0.5)
        s.check("подпись детали «Ф… А500 = … кг»", rf["rebar_items"][0]["label"].startswith("Ф"),
                rf["rebar_items"][0]["label"])
        after = pro.get(f"/api/rebar/positions/{pos['id']}").json()
        s.near("установленный вес позиции вырос", after["installed_weight"],
               float(before["installed_weight"] or 0) + exp_kg, 1.0)
        r = pro.delete(f"/api/facts/{rf['id']}")
        s.status("удаление факта армирования", r, 200)
        created_facts.remove(rf["id"])
        after2 = pro.get(f"/api/rebar/positions/{pos['id']}").json()
        s.near("после удаления установленный вес вернулся", after2["installed_weight"],
               float(before["installed_weight"] or 0), 1.0)
    r = pro.post("/api/facts", json={"work_type_id": rebar_wt["id"], "volume": 0,
                                     "fact_date": D.isoformat(),
                                     "rebar_items": [{"count": 5}]})
    s.status("деталь без позиции и без веса", r, 422)

    s.section("техника, исполнители и материалы внутри факта")
    mach = eng.get("/api/refs/machinery").json()["items"][1]
    workers = pro.get("/api/workers/search", params={"q": "ов", "limit": 3}).json()["items"]
    mt = eng.get("/api/refs/material-types").json()["items"][0]
    r = pro.post("/api/facts", json={
        "work_type_id": concrete_wt["id"], "volume": 8, "fact_date": D.isoformat(),
        "section_id": 1, "status": "in_progress",
        "machinery": [{"machinery_id": mach["id"], "hours_work": 4, "hours_idle": 0.5,
                       "idle_reason": "ожидание бетона", "driver_id": workers[0]["id"]}],
        "workers": [{"worker_id": workers[0]["id"], "hours": 8},
                    {"worker_id": workers[1]["id"], "hours": 6}],
        "materials": [{"material_type_id": mt["id"], "quantity": 8, "unit_id": None}]})
    if s.status("факт с техникой, людьми и материалами", r, 201):
        full = pro.get(f"/api/facts/{r.json()['id']}").json()
        created_facts.append(full["id"])
        s.eq("техника в факте", len(full["machinery"]), 1)
        s.eq("госномер техники", full["machinery"][0]["plate_number"], mach["plate_number"])
        s.near("машино-часы", full["machinery"][0]["hours_work"], 4, 0.01)
        s.eq("машинист указан", full["machinery"][0]["driver"], workers[0]["full_name"])
        s.eq("исполнителей в факте", len(full["workers"]), 2)
        s.near("часы исполнителя", full["workers"][0]["hours"], 8, 0.01)
        s.check("у исполнителя есть специальность", bool(full["workers"][0]["speciality"]),
                str(full["workers"][0]))
        s.eq("материалов в факте", len(full["materials"]), 1)
        s.near("количество материала", full["materials"][0]["quantity"], 8, 0.01)
        s.check("фото в факте не появляются (фотофиксация исключена)",
                full.get("photos") in ([], None), str(full.get("photos"))[:120])
        # частичная правка: меняется только переданное поле
        r = pro.patch(f"/api/facts/{full['id']}", json={"volume": 9})
        s.status("частичная правка факта", r, 200)
        p = r.json()
        s.near("объём обновлён", p["volume"], 9, 0.01)
        s.eq("техника не потерялась при частичной правке", len(p["machinery"]), 1)
        s.eq("исполнители не потерялись", len(p["workers"]), 2)
        s.eq("материалы не потерялись", len(p["materials"]), 1)
        s.eq("дата не сбросилась", p["fact_date"], D.isoformat())
        r = pro.patch(f"/api/facts/{full['id']}", json={"status": "done", "volume": 20,
                                                        "planned_volume": 20})
        s.status("правка статуса и объёма", r, 200)
        s.eq("статус обновлён", r.json()["status"], "done")
        s.eq("процент не пересчитывается", r.json()["percent"], None)
        r = pro.patch(f"/api/facts/{full['id']}", json={"volume": 5, "planned_volume": 20})
        s.status("частичная правка без причины", r, 200)
        r = pro.patch(f"/api/facts/{full['id']}",
                      json={"volume": 5, "planned_volume": 20,
                            "deviation_reason": "перерасход учтён"})
        s.status("частичная правка с причиной отклонения", r, 200)
        r = pro.patch(f"/api/facts/{full['id']}", json={"work_type_id": shop_wt["id"]})
        s.status("перевод факта на цеховую работу", r, (400, 422))
        r = pro.patch(f"/api/facts/{full['id']}", json={"workers": [
            {"worker_id": workers[2]["id"], "hours": 3}]})
        s.status("замена списка исполнителей", r, 200)
        s.eq("исполнитель заменён", len(r.json()["workers"]), 1)
        s.eq("id исполнителя", r.json()["workers"][0]["worker_id"], workers[2]["id"])

    s.section("цеховая работа вручную не создаётся")
    r = pro.post("/api/facts", json={"work_type_id": shop_wt["id"], "volume": 100,
                                     "fact_date": D.isoformat()})
    s.status("прораб: ручной факт цеховой работы", r, 400)
    s.check("в ошибке объяснено, что объём берётся из журнала", "журнал" in r.text.lower(),
            r.text[:200])
    r = shop.post("/api/facts", json={"work_type_id": shop_wt["id"], "volume": 100,
                                      "fact_date": D.isoformat()})
    s.status("мастер цеха: ручной факт цеховой работы", r, 400)
    r = admin.post("/api/facts", json={"work_type_id": shop_wt["id"], "volume": 100,
                                       "fact_date": D.isoformat()})
    s.status("админ: ручной факт цеховой работы тоже закрыт", r, 400)

    s.section("права на факты")
    r = eng.post("/api/facts", json={"work_type_id": simple_wt["id"], "volume": 1,
                                     "fact_date": D.isoformat()})
    s.status("инженер не создаёт факты за прораба", r, 403)
    r = eng.patch(f"/api/facts/{fid}", json={"volume": 77})
    s.status("инженер не правит факт прораба", r, 403)
    r = eng.delete(f"/api/facts/{fid}")
    s.status("инженер не удаляет факт прораба", r, 403)
    r = eng.get(f"/api/facts/{fid}")
    s.status("инженер читает факт прораба", r, 200)
    s.check("офису редактирование запрещено", r.json()["can_edit"] is False,
            str(r.json()["can_edit"]))
    r = pro2.get(f"/api/facts/{fid}")
    s.status("другому прорабу чужой факт недоступен", r, 403)
    r = pro2.patch(f"/api/facts/{fid}", json={"volume": 1})
    s.status("другой прораб не правит чужой факт", r, 403)
    r = pro.get("/api/facts", params={"date_from": D.isoformat(), "date_to": D.isoformat()})
    s.check("прораб видит только свои факты", r.json()["can_edit"] is True,
            str(r.json()["can_edit"]))
    r = pro.get("/api/facts/999999")
    s.status("несуществующий факт", r, 404)

    s.section("журнал фактов: фильтры и итоги")
    r = pro.get("/api/facts", params={"date_from": D.isoformat(), "date_to": D.isoformat()})
    s.status("список фактов за дату", r, 200)
    lst = r.json()
    s.check("период отражён в ответе", lst["period"]["from"] == D.isoformat()
            and lst["period"]["to"] == D.isoformat(), str(lst["period"]))
    s.check("все факты за нужную дату", all(x["fact_date"] == D.isoformat() for x in lst["items"]))
    s.check("итого объёмы в разрезе единиц", isinstance(lst["totals"]["volume_by_unit"], (list, dict)),
            str(lst["totals"])[:200])
    s.check("счётчик отклонений", lst["totals"]["deviations"] >= 1, str(lst["totals"]))
    r = pro.get("/api/facts", params={"date_from": D.isoformat(), "date_to": D.isoformat(),
                                      "work_type_id": concrete_wt["id"]})
    s.check("фильтр по виду работ", all(x["work_type_id"] == concrete_wt["id"]
                                        for x in r.json()["items"]) and r.json()["items"])
    r = pro.get("/api/facts", params={"date_from": D.isoformat(), "date_to": D.isoformat(),
                                      "section_id": 2})
    s.check("фильтр по секции", r.status_code == 200)
    r = pro.get("/api/facts", params={"date_from": D.isoformat(), "date_to": D.isoformat(),
                                      "with_deviation": True})
    s.check("фильтр «с отклонениями»", all(x.get("deviation_reason") for x in r.json()["items"])
            and r.json()["items"], str(len(r.json().get("items", []))))
    r = pro.get("/api/facts", params={"date_from": D.isoformat(), "date_to": D.isoformat(),
                                      "status": "done"})
    s.check("фильтр по статусу", all(x["status"] == "done" for x in r.json()["items"]))
    r = pro.get("/api/facts", params={"date_from": D.isoformat(), "date_to": D.isoformat(),
                                      "search": "блок"})
    s.check("поиск по описанию (кириллица, регистронезависимо)",
            any(x["id"] == fid for x in r.json()["items"]), r.text[:200])
    r = pro.get("/api/facts", params={"date_from": D.isoformat(), "date_to": D.isoformat(),
                                      "limit": 1, "offset": 0})
    one = r.json()
    r2 = pro.get("/api/facts", params={"date_from": D.isoformat(), "date_to": D.isoformat(),
                                       "limit": 1, "offset": 1})
    s.check("пагинация журнала фактов", len(one["items"]) == 1
            and one["items"][0]["id"] != r2.json()["items"][0]["id"],
            f'{one["total"]} / {len(r2.json()["items"])}')
    r = eng.get("/api/facts", params={"date_from": D.isoformat(), "date_to": D.isoformat(),
                                      "foreman_id": f["foreman_id"]})
    s.check("офис фильтрует факты по прорабу", r.status_code == 200
            and all(x["foreman_id"] == f["foreman_id"] for x in r.json()["items"]))
    r = eng.get("/api/facts", params={"date_from": D.isoformat(), "date_to": D.isoformat(),
                                      "mine": True})
    s.eq("у офиса «своих» фактов нет", len(r.json()["items"]), 0)

    s.section("работы прораба на день")
    r = pro.get("/api/facts/today", params={"on_date": D.isoformat()})
    s.status("«мои работы за день»", r, 200)
    td = r.json()
    s.eq("дата", td["date"], D.isoformat())
    s.check("факты дня на месте", len(td["facts"]) >= 3, str(len(td["facts"])))
    s.check("итоги дня посчитаны", "totals" in td and td["totals"]["facts"] == len(td["facts"]),
            str(td.get("totals")))
    r = eng.get("/api/facts/today", params={"on_date": D.isoformat()})
    s.check("офис получает служебный вид (без рабочего места прораба)",
            r.json().get("is_office_view") is True, str(r.json())[:200])

    s.section("сменные задания (планы)")
    r = eng.get("/api/plans", params={"date_from": D.isoformat(), "date_to": D.isoformat()})
    s.status("список планов", r, 200)
    r = eng.post("/api/plans", json={"data": {
        "work_type_id": concrete_wt["id"], "plan_date": D.isoformat(), "planned_volume": 30,
        "foreman_id": f["foreman_id"], "section_id": 1, "status": "planned",
        "note": "Задание на смену"}})
    if s.status("план создан (инженер)", r, 201):
        pid = r.json()["id"]
        created_plans.append(pid)
        r = eng.get("/api/plans", params={"date_from": D.isoformat(), "date_to": D.isoformat()})
        plan = next((x for x in r.json()["items"] if x["id"] == pid), None)
        s.check("план в списке", plan is not None)
        if plan:
            s.near("плановый объём", plan["planned_volume"], 30, 0.01)
            s.check("факт не подтягивается к сменному заданию", "fact_volume" not in plan)
            s.eq("прораб в плане", plan["foreman_id"], f["foreman_id"])
        r = pro.get("/api/plans", params={"date_from": D.isoformat(),
                                          "date_to": D.isoformat()})
        s.check("прораб видит своё сменное задание",
                any(x["id"] == pid for x in r.json()["items"]), str(r.json()["items"])[:200])
        r = pro2.get("/api/plans", params={"date_from": D.isoformat(),
                                           "date_to": D.isoformat()})
        s.check("чужие планы другому прорабу не видны",
                all(x["id"] != pid for x in r.json()["items"]))
        r = pro.post("/api/plans", json={"data": {"work_type_id": concrete_wt["id"],
                                                  "plan_date": D.isoformat(),
                                                  "planned_volume": 1}})
        s.status("прораб не создаёт планы", r, 403)
        r = eng.patch(f"/api/plans/{pid}", json={"data": {"planned_volume": 45,
                                                          "status": "in_work"}})
        s.status("правка плана", r, 200)
        r = eng.get("/api/plans", params={"date_from": D.isoformat(), "date_to": D.isoformat()})
        plan = next(x for x in r.json()["items"] if x["id"] == pid)
        s.near("плановый объём обновлён", plan["planned_volume"], 45, 0.01)
        s.eq("статус плана обновлён", plan["status"], "in_work")
        r = pro.get("/api/facts/today", params={"on_date": D.isoformat()})
        s.check("сменное задание не показывается вместе с фактами", "plans" not in r.json())

    s.section("офлайн-синхронизация пакетом (PWA)")
    cu1, cu2, cu3 = uid("sync"), uid("sync"), uid("sync")
    r = pro.post("/api/facts/sync", json={"facts": [
        {"work_type_id": simple_wt["id"], "volume": 3, "fact_date": D.isoformat(),
         "client_uid": cu1},
        {"work_type_id": simple_wt["id"], "volume": 4, "fact_date": D.isoformat(),
         "client_uid": cu2},
        {"work_type_id": simple_wt["id"], "volume": 99, "fact_date": D.isoformat(),
         "client_uid": cu},          # уже есть в базе
    ]})
    if s.status("пакетная синхронизация", r, 200):
        d = r.json()
        s.eq("создано 2 факта", d["created"], 2)
        s.eq("один дубль отсеян", d["duplicates"], 1)
        s.eq("ошибок нет", d["errors"], 0)
        s.check("пакет признан успешным", d["ok"] is True)
        s.eq("в отчёте по каждой записи 3 строки", len(d["results"]), 3)
        s.eq("статусы записей", sorted(x["status"] for x in d["results"]),
             ["created", "created", "duplicate"])
        created_facts += [x["id"] for x in d["results"] if x["status"] == "created"]
    r = pro.post("/api/facts/sync", json={"facts": [
        {"work_type_id": shop_wt["id"], "volume": 5, "fact_date": D.isoformat(),
         "client_uid": uid("bad")},
        {"work_type_id": simple_wt["id"], "volume": 6, "fact_date": D.isoformat(),
         "client_uid": uid("sync")},
    ]})
    if s.status("пакет с заведомо ошибочной записью", r, 200):
        d = r.json()
        s.eq("ошибочная запись — 1", d["errors"], 1)
        s.eq("корректная запись создана", d["created"], 1)
        s.check("пакет помечен как неуспешный", d["ok"] is False)
        bad = next(x for x in d["results"] if x["status"] == "error")
        s.eq("код ошибки в ответе", bad["code"], 400)
        s.check("текст ошибки понятен", bool(bad["message"]), str(bad["message"])[:120])
        created_facts += [x["id"] for x in d["results"] if x["status"] == "created"]
    r = pro.post("/api/facts/sync", json={"facts": []})
    s.status("пустой пакет синхронизации", r, 200)
    s.eq("пустой пакет ничего не создал", r.json()["created"], 0)
    r = eng.post("/api/facts/sync", json={"facts": [
        {"work_type_id": simple_wt["id"], "volume": 1, "client_uid": uid("x")}]})
    s.status("офис не синхронизирует факты за прораба", r, 403)

    s.section("заморозка даты после отправки отчёта")
    # собираем минимальный отчёт второго прораба и отправляем его
    r = pro2.get("/api/daily-report", params={"on_date": D_FROZEN.isoformat()})
    rid2 = r.json()["id"]
    brigade = [w["id"] for w in pro2.get("/api/workers/search",
                                         params={"q": "а", "limit": 2}).json()["items"]]
    r = pro2.post("/api/reports/rollcall", json={"day": D_FROZEN.isoformat(), "shift": "day",
                                                 "brigade": [{"worker_id": brigade[0],
                                                              "present": True, "hours": 8}]})
    s.status("перекличка второго прораба", r, 201)
    r = pro2.post(f"/api/reports/{rid2}/work-items", json={
        "work_type_id": simple_wt["id"], "volume": 4, "hours": 8, "section_id": 1})
    s.status("работа второго прораба", r, 201)
    r = pro2.post(f"/api/reports/{rid2}/sign", json={})
    s.status("подпись второго прораба", r, 200)
    r = pro2.post(f"/api/reports/{rid2}/submit")
    s.status("отправка отчёта второго прораба", r, 200)
    r = pro2.post("/api/facts", json={"work_type_id": simple_wt["id"], "volume": 1,
                                      "fact_date": D_FROZEN.isoformat()})
    s.status("новый факт за замороженную дату", r, 409)
    s.check("в ошибке названа дата и причина", D_FROZEN.strftime("%d.%m.%Y") in r.text,
            r.text[:200])
    own = pro2.get("/api/facts", params={"date_from": D_FROZEN.isoformat(),
                                         "date_to": D_FROZEN.isoformat()}).json()["items"]
    if own:
        r = pro2.patch(f"/api/facts/{own[0]['id']}", json={"volume": 5})
        s.status("правка факта замороженной даты", r, 409)
        r = pro2.delete(f"/api/facts/{own[0]['id']}")
        s.status("удаление факта замороженной даты", r, 409)
        r = pro2.get(f"/api/facts/{own[0]['id']}")
        s.check("факт помечен замороженным", r.json()["frozen"] is True, str(r.json()["frozen"]))
        s.check("редактирование замороженного факта запрещено", r.json()["can_edit"] is False)
    r = pro2.post("/api/facts/sync", json={"facts": [
        {"work_type_id": simple_wt["id"], "volume": 1, "fact_date": D_FROZEN.isoformat(),
         "client_uid": uid("frozen")}]})
    s.check("офлайн-пакет за замороженную дату возвращает ошибку по записи",
            r.status_code == 200 and r.json()["errors"] == 1
            and r.json()["results"][0]["code"] == 409, r.text[:200])
    r = eng.post(f"/api/reports/{rid2}/return", json={"reason": "Проверка разморозки"})
    s.status("офис возвращает отчёт", r, 200)
    r = pro2.post("/api/facts", json={"work_type_id": simple_wt["id"], "volume": 2,
                                      "fact_date": D_FROZEN.isoformat(),
                                      "client_uid": uid("unfrozen")})
    s.status("после возврата факт снова принимается", r, 201)
    if r.status_code == 201:
        pro2.delete(f"/api/facts/{r.json()['id']}")
    r = admin.delete(f"/api/reports/{rid2}")
    s.status("уборка: отчёт второго прораба удалён админом", r, 200)

    s.section("удаление фактов и уборка")
    r = pro.delete(f"/api/facts/{created_facts[-1]}")
    s.status("прораб удаляет свой факт", r, 200)
    created_facts.pop()
    r = pro.get(f"/api/facts/{created_facts[-1]}")
    s.status("факт читается до удаления", r, 200)
    r = pro.delete("/api/facts/999999")
    s.status("удаление несуществующего факта", r, 404)
    r = pro.delete(f"/api/facts/{dev_id}")
    s.status("удаление факта с отклонением", r, 200)
    if dev_id in created_facts:
        created_facts.remove(dev_id)
    for fid_ in created_facts:
        pro.delete(f"/api/facts/{fid_}")
    for pid in created_plans:
        eng.delete(f"/api/plans/{pid}")
    r = pro.get("/api/facts", params={"date_from": D.isoformat(), "date_to": D.isoformat()})
    s.eq("уборка: фактов за тестовую дату не осталось", len(r.json()["items"]), 0)
    r = eng.get("/api/plans", params={"date_from": D.isoformat(), "date_to": D.isoformat()})
    s.check("уборка: тестовые планы удалены",
            all(x["id"] not in created_plans for x in r.json()["items"]))

    for c in (pro, pro2, eng, admin, shop):
        c.close()


if __name__ == "__main__":
    sys.exit(run(Suite("s05_facts_offline", "Факты, дедупликация, офлайн-синхронизация, планы"),
                 body))
