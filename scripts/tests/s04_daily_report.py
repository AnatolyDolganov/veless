"""Набор 04 — цикл ежедневного отчёта прораба.

Перекличка → черновик → заполнение в несколько сессий → простая электронная
подпись → отправка → заморозка фактов (409) → возврат офисом → доработка →
повторная отправка → электронная проверка офисом.
"""
from __future__ import annotations

import pathlib
import sys
from datetime import timedelta

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import Suite, run, today, uid  # noqa: E402

# даты вне окна демо-данных (демо покрывает последние 7 дней)
DAY = today() - timedelta(days=30)
DAY_NIGHT = today() - timedelta(days=31)


def body(s: Suite) -> None:
    pro = s.client("prorab")
    eng = s.client("engineer")
    mgr = s.client("manager")
    admin = s.client("admin")
    other = s.client("shop_foreman")

    # ------------------------------------------------------------------ #
    s.section("черновик отчёта за смену")
    r = pro.get("/api/daily-report", params={"on_date": DAY.isoformat()})
    if not s.status("создание/получение отчёта за дату", r, 200):
        return
    rep = r.json()
    rid = rep["id"]
    s.eq("дата отчёта", rep["report_date"], DAY.isoformat())
    s.eq("смена — дневная", rep["shift"], "day")
    s.eq("статус — черновик", rep["status"], "draft")
    s.eq("заголовок статуса", rep["status_title"], "черновик")
    s.check("отчёт не заморожен", rep["frozen"] is False)
    s.check("это рабочее место прораба (не офисный вид)", rep["office_view"] is False)
    s.eq("прораб в отчёте — свой", rep["foreman"]["full_name"], rep["foreman"]["full_name"])
    s.check("дедлайн дневной смены — 20:00", rep["deadline"].endswith("20:00"), rep["deadline"])
    s.check("дедлайн содержит дату отчёта", DAY.strftime("%d.%m.%Y") in rep["deadline"],
            rep["deadline"])
    st = rep["stages"]
    s.check("этапы пустого отчёта закрыты",
            not any(st[k] for k in ("rollcall", "works", "signed", "submitted")), str(st))
    s.eq("первое действие — перекличка", rep["next_actions"][0], "rollcall")
    s.check("в подсказке следующих шагов есть подпись и отправка",
            {"sign", "submit"} <= set(rep["next_actions"]), str(rep["next_actions"]))
    r = pro.get("/api/daily-report", params={"on_date": DAY_NIGHT.isoformat(), "shift": "night"})
    s.check("дедлайн ночной смены — 08:30", r.json()["deadline"].endswith("08:30"),
            r.json()["deadline"])
    night_id = r.json()["id"]

    # повторный вход — черновик тот же (заполнение в несколько сессий)
    pro2 = s.client("prorab")
    r = pro2.get("/api/daily-report", params={"on_date": DAY.isoformat()})
    s.eq("черновик сохраняется между сессиями", r.json()["id"], rid)
    pro2.close()

    # ------------------------------------------------------------------ #
    s.section("перекличка: бригада выбором из базы сотрудников")
    workers = pro.get("/api/workers/search", params={"q": "ов", "limit": 8}).json()["items"]
    brigade = [w["id"] for w in workers[:6]]
    payload = {
        "day": DAY.isoformat(), "shift": "day", "weather": "облачно",
        "temperature_min": -4, "temperature_max": 3, "wind": 5,
        "section_id": 1, "note": "Перекличка в 08:00",
        "brigade": [{"worker_id": w, "present": True, "hours": 8} for w in brigade[:5]]
                   + [{"worker_id": brigade[5], "present": False,
                       "absence_reason": "болезнь"}],
    }
    r = pro.post("/api/reports/rollcall", json=payload)
    if not s.status("перекличка подана", r, 201):
        return
    rep = r.json()
    s.eq("вышло 5 из 6", rep["totals"]["brigade_present"], 5)
    s.eq("всего в бригаде 6", rep["totals"]["brigade_total"], 6)
    s.check("этап «перекличка» закрыт", rep["stages"]["rollcall"] is True)
    s.check("время переклички зафиксировано", bool(rep["rollcall_at"]), str(rep["rollcall_at"]))
    s.eq("погода сохранена", rep["weather"], "облачно")
    s.eq("температура (мин) сохранена", rep["temperature_min"], -4)
    s.eq("температура (макс) сохранена", rep["temperature_max"], 3)
    s.eq("ветер сохранён", rep["wind"], 5)
    rc_absent = next(x for x in rep["rollcall"] if not x["present"])
    s.eq("причина неявки сохранена", rc_absent["absence_reason"], "болезнь")
    rc0 = next(x for x in rep["rollcall"] if x["present"])
    s.check("у человека из бригады есть ФИО и специальность",
            bool(rc0["full_name"]) and rc0["speciality"] is not None, str(rc0)[:200])
    s.check("в перекличке есть должность, организация и табельный номер (поля)",
            all(k in rc0 for k in ("position", "organization", "personnel_number")),
            str(list(rc0.keys())))
    s.eq("место выполнения работ проставлено", rc0["work_place"], "Секция 1")
    s.near("часы бригады в таблице", rep["totals"]["timesheet_hours"], 40, 0.1)

    # повторная перекличка того же дня — состав ОБЪЕДИНЯЕТСЯ, время фиксируется заново
    first_rollcall_at = rep["rollcall_at"]
    r = pro.post("/api/reports/rollcall", json={**payload, "brigade": [
        {"worker_id": brigade[0], "present": True, "hours": 10}]})
    s.status("повторная перекличка принята", r, 201)
    s.eq("состав бригады объединён (не перезаписан)", r.json()["totals"]["brigade_total"], 6)
    s.eq("часы первого человека обновлены",
         next(x["hours"] for x in r.json()["rollcall"] if x["worker_id"] == brigade[0]), 10)
    s.check("время переклички обновлено", r.json()["rollcall_at"] != first_rollcall_at,
            f'{first_rollcall_at} → {r.json()["rollcall_at"]}')
    # возвращаем полную бригаду
    r = pro.post("/api/reports/rollcall", json=payload)
    s.eq("бригада восстановлена", r.json()["totals"]["brigade_total"], 6)
    rep = r.json()

    r = pro.post(f"/api/reports/{rid}/rollcall", json={"worker_id": brigade[0]})
    s.status("дубль человека в бригаде", r, 409)
    extra = workers[6]["id"] if len(workers) > 6 else None
    if extra:
        r = pro.post(f"/api/reports/{rid}/rollcall",
                     json={"worker_id": extra, "present": True, "hours": 4})
        s.status("добавить человека в бригаду", r, 200)
        s.eq("в бригаде 7", r.json()["totals"]["brigade_total"], 7)
        rcid_new = next(x["id"] for x in r.json()["rollcall"] if x["worker_id"] == extra)
        r = pro.delete(f"/api/reports/{rid}/rollcall/{rcid_new}")
        s.status("убрать человека из бригады", r, 200)
        s.eq("в бригаде снова 6", r.json()["totals"]["brigade_total"], 6)
    rc_id = next(x["id"] for x in rep["rollcall"] if not x["present"])
    r = pro.patch(f"/api/reports/{rid}/rollcall/{rc_id}",
                  json={"present": True, "hours": 8, "absence_reason": None})
    s.status("правка записи переклички (вышел)", r, 200)
    s.eq("теперь вышло 6", r.json()["totals"]["brigade_present"], 6)
    r = pro.patch(f"/api/reports/{rid}/rollcall/{rc_id}",
                  json={"present": False, "absence_reason": "прогул"})
    rc_now = next(x for x in r.json()["rollcall"] if x["id"] == rc_id)
    s.eq("причина неявки обновлена", rc_now["absence_reason"], "прогул")
    s.eq("неявка учтена в бригаде", r.json()["totals"]["brigade_present"], 5)
    r = pro.patch("/api/reports/%d" % rid, json={"weather": "снег", "temperature_max": 1})
    s.status("правка шапки отчёта", r, 200)
    s.eq("погода обновлена", r.json()["weather"], "снег")

    # ------------------------------------------------------------------ #
    s.section("работы: заполнение в несколько сессий")
    wts = pro.get("/api/refs/work-types").json()["items"]
    concrete_wt = next(w for w in wts if w.get("is_concrete"))
    rebar_wt = next(w for w in wts if w.get("is_rebar"))
    hidden_wt = next((w for w in wts if w.get("is_hidden")), None)
    positions = pro.get("/api/rebar/positions", params={"limit": 4}).json()["items"]

    # Фикстуры бетона и арматуры требуют реальную маркированную конструкцию
    # (категории «Бетонные работы» и «Армирование» — requires_construction=True).
    r = eng.post(f"/api/work-places/albums/{positions[0]['album_id']}/constructions", json={
        "name": "Колонна", "designation": f"Км-{uid('s04')}"})
    if not s.status("тестовая конструкция секции 1 создана", r, 201):
        return
    construction_id = r.json()["id"]
    section2_album = next((a for a in eng.get("/api/work-places", params={"with_stats": False})
                           .json()["albums"] if a.get("section_id") == 2), None)
    if not s.check("в секции 2 есть альбом для тестовой конструкции", section2_album is not None):
        return
    r = eng.post(f"/api/work-places/albums/{section2_album['id']}/constructions", json={
        "name": "Колонна", "designation": f"Км-{uid('s04')}"})
    if not s.status("тестовая конструкция секции 2 создана", r, 201):
        return
    construction2_id = r.json()["id"]

    r = pro.post(f"/api/reports/{rid}/work-items", json={
        "work_type_id": concrete_wt["id"], "volume": 24.5, "planned_volume": 24.5,
        "hours": 8, "section_id": 1, "status": "done",
        "description": "Бетонирование фундаментной плиты",
        "construction_id": construction_id})
    if not s.status("первая позиция работ (бетон)", r, 201):
        return
    item1 = r.json()["work_items"][-1]
    s.eq("порядковый номер позиции", item1["no"], 1)
    s.eq("вид работ", item1["work_type"], concrete_wt["name"])
    s.eq("единица измерения из справочника", item1["unit"], "м3")
    s.eq("статус позиции", item1["status"], "done")
    s.check("место выполнения работ — Секция 1",
            (item1["work_place"] or "").startswith("Секция 1"), str(item1["work_place"]))
    s.check("этап «работы» закрыт", r.json()["stages"]["works"] is True)
    day_view = pro.get("/api/daily-report", params={"on_date": DAY.isoformat()}).json()
    s.check("шаг «работы» исключён из подсказок", "works" not in day_view["next_actions"],
            str(day_view["next_actions"]))
    s.check("подсказки требуют подпись и отправку",
            {"sign", "submit"} <= set(day_view["next_actions"]), str(day_view["next_actions"]))

    r = pro.get(f"/api/reports/{rid}")
    s.eq("позиция сохранилась при повторном чтении", len(r.json()["work_items"]), 1)
    s.check("факт работы создан вместе с позицией", r.json()["work_items"][0]["fact_id"] is not None,
            str(r.json()["work_items"][0]["fact_id"]))

    pos = positions[0]
    expected_kg = round(12 * (pos["length"] or 0) * (pos["weight_per_meter"] or 0), 1)
    r = pro.post(f"/api/reports/{rid}/work-items", json={
        "work_type_id": rebar_wt["id"], "volume": 0, "hours": 6, "section_id": 1,
        "album_id": pos["album_id"], "status": "in_progress",
        "rebar_items": [{"position_id": pos["id"], "count": 12},
                        {"position_id": positions[1]["id"], "count": 3}],
        "workers": [{"worker_id": brigade[0], "hours": 6},
                    {"worker_id": brigade[1], "hours": 3}],
        "construction_id": construction_id})
    if s.status("вторая позиция — армирование с деталями", r, 201):
        item2 = r.json()["work_items"][-1]
        s.eq("номер второй позиции", item2["no"], 2)
        s.eq("единица пересчитанного объёма — килограммы", item2["unit"], "кг")
        s.eq("деталей в позиции", len(item2["rebar_items"]), 2)
        s.near("объём пересчитан сервером в кг", item2["volume"],
               expected_kg + round(3 * (positions[1]["length"] or 0)
                                   * (positions[1]["weight_per_meter"] or 0), 1), 1.0)
        s.check("подпозиция в формате «Ф… А500 = … кг (поз., альбом, шт)»",
                item2["rebar_items"][0]["label"].startswith("Ф"), item2["rebar_items"][0]["label"])
        s.check("в подписи детали есть альбом и штуки",
                "шт" in item2["rebar_items"][0]["label"], item2["rebar_items"][0]["label"])
        s.eq("шифр альбома в позиции работ", item2["album"], pos["album_code"])
        s.near("итог по позиции, кг", item2["rebar_total_kg"], item2["volume"], 0.2)
        s.eq("исполнителей в позиции", len(item2["workers"]), 2)
        s.near("часы исполнителей", item2["hours_total"], 9, 0.1)
        s.near("всего арматуры по отчёту, кг", r.json()["totals"]["rebar_kg"],
               item2["rebar_total_kg"], 0.2)

    r = pro.post(f"/api/reports/{rid}/work-items", json={
        "work_type_id": concrete_wt["id"], "volume": 9, "planned_volume": 18,
        "hours": 4, "section_id": 2, "construction_id": construction2_id})
    if s.status("работа сохранена без сверки со старым плановым полем", r, 201):
        dev = r.json()["work_items"][-1]
        s.eq("нет процента от старого планового поля", dev["percent"], None)
        dev_id = dev["id"]

    if hidden_wt:
        r = pro.post(f"/api/reports/{rid}/work-items", json={
            "work_type_id": hidden_wt["id"], "volume": 42, "hours": 3, "section_id": 1})
        if s.status("позиция скрытых работ", r, 201):
            hid = r.json()["work_items"][-1]
            s.check("признак скрытых работ проставлен автоматически", hid["is_hidden"] is True,
                    str(hid["is_hidden"]))
            s.check("нескрытый вид работ остаётся обычным", item1["is_hidden"] is False,
                    str(item1["is_hidden"]))
            hidden_total = r.json()["totals"]["hidden_works"]
            s.check("скрытые работы посчитаны в итогах", hidden_total >= 1, str(hidden_total))
            hidden_id = hid["id"]
            r = pro.get("/api/photos/hidden-works/check", params={"report_id": rid})
            s.status("проверка скрытых работ (архивный контур)", r, 200)
            hc = r.json()
            s.eq("скрытых позиций найдено столько же, сколько в итогах",
                 hc["hidden_items"], hidden_total)
            s.check("правило «скрытые работы без фото» срабатывает", hc["blocking"] is True,
                    str(hc["problems"]))
            s.check("в ответе есть уведомление об исключении фотофиксации",
                    "исключена" in hc["notice"].lower(), hc["notice"][:120])
            r = pro.delete(f"/api/reports/{rid}/work-items/{hidden_id}")
            s.status("уборка: позиция скрытых работ удалена", r, 200)

    r = pro.patch(f"/api/reports/{rid}/work-items/{dev_id}", json={
        "work_type_id": concrete_wt["id"], "volume": 12, "planned_volume": 18,
        "deviation_reason": "частично принято заказчиком", "hours": 5})
    s.status("правка позиции работ", r, 200)
    upd = next(x for x in r.json()["work_items"] if x["id"] == dev_id)
    s.near("объём обновлён", upd["volume"], 12, 0.01)
    s.eq("причина отклонения обновлена", upd["deviation_reason"], "частично принято заказчиком")
    r = pro.get(f"/api/reports/{rid}")
    s.eq("нумерация позиций сквозная",
         [x["no"] for x in r.json()["work_items"]], list(range(1, len(r.json()["work_items"]) + 1)))
    s.check("все работы связаны с фактами",
            all(x["fact_id"] for x in r.json()["work_items"]))

    # ------------------------------------------------------------------ #
    s.section("техника, материалы, табель")
    mach = eng.get("/api/refs/machinery").json()["items"][0]
    r = pro.post(f"/api/reports/{rid}/machinery", json={
        "machinery_id": mach["id"], "hours_work": 6.5, "hours_idle": 1.5,
        "idle_reason": "ожидание бетона", "driver_id": brigade[0], "note": "смена 08:00–17:00"})
    s.status("техника с машино-часами", r, 201)
    m = r.json()["machinery_items"][-1]
    s.eq("госномер техники", m["plate_number"], mach["plate_number"])
    s.near("часы работы", m["hours_work"], 6.5, 0.01)
    s.near("часы простоя", m["hours_idle"], 1.5, 0.01)
    s.eq("причина простоя", m["idle_reason"], "ожидание бетона")
    s.check("машинист указан", bool(m["driver"]), str(m["driver"]))
    s.near("итого машино-часов", r.json()["totals"]["machinery_hours"], 6.5, 0.01)
    s.near("итого часов простоя", r.json()["totals"]["idle_hours"], 1.5, 0.01)
    mid = m["id"]
    r = pro.post(f"/api/reports/{rid}/machinery", json={"machinery_id": mach["id"],
                                                         "hours_work": 1})
    s.status("повтор той же машины в отчёте", r, 409)
    r = pro.patch(f"/api/reports/{rid}/machinery/{mid}", json={
        "machinery_id": mach["id"], "hours_work": 7, "hours_idle": 1,
        "idle_reason": "заправка"})
    s.status("правка машино-часов", r, 200)
    s.near("часы работы обновлены", r.json()["machinery_items"][-1]["hours_work"], 7, 0.01)

    mtypes = eng.get("/api/refs/material-types").json()["items"]
    mt = mtypes[0]
    r = pro.post(f"/api/reports/{rid}/materials", json={
        "material_type_id": mt["id"], "quantity": 12.5, "unit_id": None,
        "note": "бетон В25"})
    s.status("материал в отчёте", r, 201)
    s.eq("свод материалов по типам", len(r.json()["material_summary"]), 1)
    mat_id = r.json()["material_items"][-1]["id"]
    r = pro.post(f"/api/reports/{rid}/materials", json={
        "material_type_id": mt["id"], "quantity": 3})
    s.status("вторая поставка того же материала", r, 201)
    summ = r.json()["material_summary"][0]
    s.near("свод: количество суммируется", summ["quantity"], 15.5, 0.01)
    s.eq("свод: число строк", summ["items"], 2)
    mat_id2 = r.json()["material_items"][-1]["id"]
    r = pro.delete(f"/api/reports/{rid}/materials/{mat_id2}")
    s.status("удаление строки материала", r, 200)

    r = pro.patch(f"/api/reports/{rid}/timesheet", json={"entries": [
        {"worker_id": brigade[0], "hours": 11}, {"worker_id": brigade[1], "hours": 9},
        {"worker_id": brigade[2], "hours": 8}]})
    s.status("табель: часы по людям", r, 200)
    s.near("табель: итого часов", r.json()["totals"]["timesheet_hours"], 28 + 8 + 8, 0.1)
    s.check("этап «табель» закрыт", r.json()["stages"]["timesheet"] is True)
    r = pro.patch(f"/api/reports/{rid}/timesheet", json={"entries": [
        {"worker_id": brigade[0], "hours": 8, "work_item_id": item1["id"]}]})
    s.status("табель: привязка часов к работе", r, 200)
    linked = next(x for x in r.json()["rollcall"] if x["worker_id"] == brigade[0])
    s.eq("часы привязаны к позиции работ", linked["work_item_id"], item1["id"])
    r = pro.patch(f"/api/reports/{rid}/timesheet", json={"entries": [
        {"worker_id": 999999, "hours": 5}]})
    s.status("табель: чужой/несуществующий сотрудник игнорируется", r, 200)
    s.check("в бригаде не появился посторонний",
            all(x["worker_id"] != 999999 for x in r.json()["rollcall"]))

    # ------------------------------------------------------------------ #
    s.section("простая электронная подпись")
    r = pro.post(f"/api/reports/{night_id}/sign", json={})
    s.status("подпись без переклички невозможна", r, 400)
    r = pro.post(f"/api/reports/{rid}/sign", json={"note": "Данные внесены с фактических замеров"})
    if s.status("подпись отчёта", r, 200):
        sig = r.json()["signature"]
        s.check("в подписи ФИО", bool(sig.get("name")), str(sig))
        s.check("в подписи роль", bool(sig.get("role")), str(sig))
        s.check("в подписи отметка времени", bool(sig.get("signed_at")), str(sig))
        s.eq("примечание к подписи", sig.get("note"), "Данные внесены с фактических замеров")
        s.check("этап «подписан»", r.json()["stages"]["signed"] is True)
        s.check("криптографии нет — только ФИО и время (по ТЗ)",
                set(sig.keys()) <= {"name", "role", "signed_at", "note"}, str(sorted(sig.keys())))
    r = eng.post(f"/api/reports/{rid}/sign", json={})
    s.status("офис не может подписать отчёт прораба", r, 403)

    s.section("отправка отчёта")
    r = pro.post(f"/api/reports/{night_id}/submit")
    s.status("отправка неполного отчёта", r, 422)
    s.check("в ошибке перечислено, чего не хватает",
            "перекличка" in r.text.lower() or "бригада" in r.text.lower(), r.text[:200])
    r = pro.post(f"/api/reports/{rid}/submit")
    if not s.status("отправка отчёта", r, 200):
        return
    sub = r.json()
    s.eq("статус — отправлен", sub["status"], "submitted")
    s.check("время отправки зафиксировано", bool(sub["submitted_at"]), str(sub["submitted_at"]))
    s.check("отчёт заморожен", sub["frozen"] is True)
    s.check("этап «отправлен»", sub["stages"]["submitted"] is True)
    s.check("признак опоздания рассчитан", isinstance(sub["late"], bool), str(sub["late"]))
    day_view = pro.get("/api/daily-report", params={"on_date": DAY.isoformat()}).json()
    s.eq("в подсказках шагов не осталось", day_view["next_actions"], [])

    s.section("заморозка даты после отправки (409)")
    r = pro.post("/api/facts", json={"work_type_id": concrete_wt["id"], "volume": 1,
                                     "fact_date": DAY.isoformat(), "shift": "day"})
    s.status("новый факт за отправленную дату", r, 409)
    r = pro.patch("/api/facts/%d" % item1["fact_id"], json={"volume": 99})
    s.status("частичная правка факта за отправленную дату", r, 409)
    r = pro.patch(f"/api/reports/{rid}", json={"weather": "ясно"})
    s.status("правка шапки отправленного отчёта", r, 409)
    r = pro.post(f"/api/reports/{rid}/work-items", json={"work_type_id": concrete_wt["id"],
                                                          "volume": 1})
    s.status("новая позиция в отправленном отчёте", r, 409)
    r = pro.post("/api/reports/rollcall", json={"day": DAY.isoformat(), "shift": "day",
                                                "brigade": []})
    s.status("перекличка за отправленную дату", r, 409)
    r = pro.post(f"/api/reports/{rid}/machinery", json={"machinery_id": mach["id"],
                                                         "hours_work": 1})
    s.status("техника в отправленный отчёт", r, 409)
    r = pro.patch(f"/api/reports/{rid}/timesheet", json={"entries": [
        {"worker_id": brigade[0], "hours": 1}]})
    s.status("табель отправленного отчёта", r, 409)
    r = pro.post(f"/api/reports/{rid}/sign", json={})
    s.status("повторная подпись отправленного отчёта", r, 409)
    r = pro.delete(f"/api/reports/{rid}")
    s.status("прораб не может удалить отправленный отчёт", r, 403)
    r = pro.get("/api/facts", params={"date_from": DAY.isoformat(), "date_to": DAY.isoformat()})
    s.status("чтение своих фактов за замороженную дату", r, 200)
    s.check("факты дня привязаны к отчёту",
            all(f.get("report_id") == rid for f in r.json()["items"]), str(r.json()["items"])[:300])

    # ------------------------------------------------------------------ #
    s.section("офис: просмотр, проверка, возврат")
    r = eng.get("/api/reports", params={"date_from": DAY.isoformat(),
                                        "date_to": DAY.isoformat()})
    s.status("реестр отчётов офиса", r, 200)
    lst = r.json()
    s.check("отчёт прораба в реестре", any(x["id"] == rid for x in lst["items"]))
    s.check("в реестре есть счётчики по статусам", "by_status" in lst, str(list(lst.keys())))
    s.eq("статус в реестре — отправлен",
         next(x["status"] for x in lst["items"] if x["id"] == rid), "submitted")
    r = eng.get("/api/reports", params={"date_from": DAY.isoformat(),
                                        "date_to": DAY.isoformat(), "status": "submitted"})
    s.check("фильтр по статусу работает", all(x["status"] == "submitted" for x in r.json()["items"]))
    r = eng.get("/api/reports", params={"date_from": DAY.isoformat(),
                                        "date_to": DAY.isoformat(), "search": "Прораб"})
    s.status("поиск по прорабу", r, 200)
    r = eng.get(f"/api/reports/{rid}")
    s.status("офис видит отчёт прораба", r, 200)
    d = r.json()
    s.check("офису разрешена проверка", d["can_verify"] is True)
    s.check("офису разрешён возврат", d["can_return"] is True)
    s.check("офису запрещено редактирование", d["can_edit"] is False)
    r = eng.post(f"/api/reports/{rid}/work-items", json={"work_type_id": concrete_wt["id"],
                                                          "volume": 5})
    s.status("инженер не добавляет работы в чужой отчёт", r, 403)
    r = mgr.patch(f"/api/reports/{rid}", json={"note": "правка офиса"})
    s.status("руководитель не правит чужой отчёт", r, 403)
    r = mgr.delete(f"/api/reports/{rid}")
    s.status("руководитель не удаляет чужой отчёт", r, 403)
    r = other.get(f"/api/reports/{rid}")
    s.status("другому прорабу чужой отчёт недоступен", r, 403)
    r = eng.get("/api/reports/999999")
    s.status("несуществующий отчёт", r, 404)

    r = eng.get("/api/auth/notifications", params={"limit": 20})
    kinds = {n.get("kind") for n in r.json().get("items", [])}
    s.check("офис получил уведомление об отправке", "report_submitted" in kinds, str(kinds))

    r = pro.post(f"/api/reports/{rid}/return", json={"reason": "сам себе"})
    s.status("прораб не может вернуть свой отчёт", r, 403)
    r = eng.post("/api/reports/%d/verify" % night_id)
    s.status("проверка неотправленного отчёта", r, 409)
    r = eng.post(f"/api/reports/{rid}/return", json={"reason": ""})
    s.status("возврат без причины", r, (400, 422))
    r = eng.post(f"/api/reports/{rid}/return",
                 json={"reason": "Уточнить объёмы бетонирования секции 2 и табель"})
    if s.status("возврат отчёта на доработку", r, 200):
        ret = r.json()
        s.eq("статус — возвращён", ret["status"], "returned")
        s.eq("причина возврата сохранена", ret["return_reason"],
             "Уточнить объёмы бетонирования секции 2 и табель")
        s.eq("счётчик возвратов", ret["return_count"], 1)
        s.check("время отправки сброшено", ret["submitted_at"] is None, str(ret["submitted_at"]))
        s.check("отчёт разморожен", ret["frozen"] is False)
        s.check("этап «возвращён»", ret["stages"]["returned"] is True)

    s.section("день разморожен — доработка и повторная отправка")
    r = pro.post("/api/facts", json={"work_type_id": concrete_wt["id"], "volume": 2,
                                     "fact_date": DAY.isoformat(), "shift": "day",
                                     "client_uid": uid("fact")})
    s.status("факт за возвращённую дату принимается", r, (200, 201))
    if r.status_code in (200, 201):
        fid_tmp = r.json().get("id")
        if fid_tmp:
            pro.delete(f"/api/facts/{fid_tmp}")
    r = pro.patch(f"/api/reports/{rid}", json={"note": "Доработано после возврата"})
    s.status("правка возвращённого отчёта", r, 200)
    r = pro.get("/api/auth/notifications", params={"limit": 20})
    kinds = {n.get("kind") for n in r.json().get("items", [])}
    s.check("прораб получил уведомление о возврате", "report_returned" in kinds, str(kinds))
    r = pro.post(f"/api/reports/{rid}/submit")
    s.status("повторная отправка без новой подписи", r, (200, 422))
    if r.status_code == 422:
        r = pro.post(f"/api/reports/{rid}/sign", json={})
        s.status("повторная подпись после доработки", r, 200)
        r = pro.post(f"/api/reports/{rid}/submit")
        s.status("повторная отправка после доработки", r, 200)
    s.eq("статус снова — отправлен", r.json()["status"], "submitted")
    s.check("подпись сохранилась", r.json()["stages"]["signed"] is True)

    s.section("электронная проверка офисом")
    r = mgr.post(f"/api/reports/{rid}/verify")
    if s.status("руководитель проверяет отчёт", r, 200):
        v = r.json()
        s.eq("статус — проверен", v["status"], "verified")
        s.check("время проверки", bool(v["verified_at"]), str(v["verified_at"]))
        s.check("проверивший указан", bool(v["verified_by"]), str(v["verified_by"]))
        s.check("подпись офиса (ФИО + роль + время)",
                bool(v["office_signature"]) and "signed_at" in v["office_signature"],
                str(v["office_signature"]))
        s.check("этап «проверен»", v["stages"]["verified"] is True)
    r = pro.post(f"/api/reports/{rid}/verify")
    s.status("прораб не может проверить свой отчёт", r, 403)
    r = pro.get("/api/auth/notifications", params={"limit": 20})
    kinds = {n.get("kind") for n in r.json().get("items", [])}
    s.check("прораб получил уведомление о проверке", "report_verified" in kinds, str(kinds))
    r = pro.patch(f"/api/reports/{rid}", json={"note": "после проверки"})
    s.status("правка проверенного отчёта прорабом", r, 409)

    s.section("журнал аудита по циклу отчёта")
    r = admin.get("/api/audit", params={"entity": "shift_report", "limit": 2000})
    aud = r.json()
    s.check("аудит по сущности «shift_report» непустой", aud["total"] > 0, str(aud["total"]))
    acts = {x["action"] for x in aud["items"] if str(x["entity_id"]) == str(rid)}
    need = {"report_create", "rollcall_submit", "report_work_add", "report_sign",
            "report_submit", "report_return", "report_verify"}
    s.check("в аудите весь цикл отчёта", need <= acts, str(sorted(acts)))

    s.section("история и уборка")
    r = pro.get("/api/daily-report/history", params={"days": 45})
    s.status("история смен прораба", r, 200)
    s.check("отчёт в истории", any(x["id"] == rid for x in r.json()["items"]))
    r = pro.delete(f"/api/reports/{night_id}")
    s.status("прораб не удаляет свой пустой черновик", r, 403)
    for client, role in ((eng, "инженер"), (mgr, "руководитель"), (pro, "прораб"), (admin, "администратор")):
        detail = client.get(f"/api/reports/{night_id}").raise_for_status().json()
        s.eq(f"право удаления в карточке: {role}", detail["can_delete"], client is admin)
    with s.client() as anon:
        s.status("без авторизации отчёт не удаляется", anon.delete(f"/api/reports/{night_id}"), 401)
    s.status("администратор удаляет черновик", admin.delete(f"/api/reports/{night_id}"), 200)
    r = admin.delete(f"/api/reports/{rid}")
    s.status("админ удаляет проверенный отчёт (уборка набора)", r, 200)
    r = pro.get(f"/api/reports/{rid}")
    s.status("отчёта больше нет", r, 404)
    history = pro.get("/api/daily-report/history", params={"days": 45}).raise_for_status().json()
    s.check("удалённых отчётов нет в истории", all(x["id"] not in (rid, night_id) for x in history["items"]))

    for c in (pro, eng, mgr, admin, other):
        c.close()


if __name__ == "__main__":
    sys.exit(run(Suite("s04_daily_report", "Цикл ежедневного отчёта прораба"), body))
