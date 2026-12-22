"""Imported workshop positions, grouped by album in each shift's report."""
from __future__ import annotations

from io import BytesIO
import re
from html import unescape

from openpyxl import Workbook, load_workbook

from _harness import Suite, run, uid


def import_positions(engineer, albums):
    book = Workbook()
    plan = book.active
    plan.title = "Свод"
    plan.append(["РД", "Конструктив", "Элемент", "Позиция", "Ø, мм", "Марка стали", "Длина поз., м",
                 "ВЕС ИТОГО ПО РД, кг", "ВЕС ВСЕГО, кг", "Смонтировано, кг", "Изготовлено, кг",
                 "Вес 1 м, кг", "Кол-во поз., шт", "Кол-во констр., шт"])
    for album, length, diameter, kg_m in zip(albums, (2.25, 3), (12, 16), (0.9, 1.58)):
        plan.append([album["code"], "Балки", "Б1", "Д1", diameter, "А500С", length,
                     500, 500, 0, 0, kg_m, 8, 3])
    book.create_sheet("Ежедневный отчет").append([
        "Дата", "День/Ночь", "Подпункт КЖ", "Конструктив", "Элемент конструктива",
        "Позиция Арматуры", "Ø, мм", "Марка стали", "Длина поз, м", "Кол-во по позициям",
        "Итоговая Масса, кг", "Прораб", "Примечание",
    ])
    book.create_sheet("Цех").append([
        "Дата", "Раздел КЖ", "Конструктив", "Элемент конструктива", "Позиция Арматуры",
        "Ø, мм", "Марка стали", "Длина детали, м", "Кол-во, шт", "Итоговая Масса, кг",
    ])
    out = BytesIO()
    book.save(out)
    files = {"file": ("shop-test.xlsx", out.getvalue())}
    base = "/api/imports/history"
    preview = engineer.post(f"{base}/preview", params={"kind": "rebar"}, files=files).raise_for_status().json()
    engineer.post(f"{base}/apply", params={
        "kind": "rebar", "token": preview["token"], "confirm_mapping": True,
    }, files=files).raise_for_status()


def body(s: Suite) -> None:
    admin, engineer = s.client("admin"), s.client("engineer")

    roles = "/api/admin/access/roles"
    if not any(role["code"] == "reinforcement" for role in admin.get(roles).raise_for_status().json()["roles"]):
        admin.post(roles, json={"code": "reinforcement", "title": "Прораб арматурного цеха",
                                "work_mode": "foreman", "base_role": "foreman", "page_modes": {
                                    "/daily-report": "menu", "/shop/my-day": "menu",
                                }}).raise_for_status()

    def foreman(role="foreman"):
        name, password = uid("shop"), "test-shop-details-123"
        admin.post("/api/users", json={**s.user_fields(admin),
            "username": name, "password": password, "full_name": name, "role": role,
        }).raise_for_status()
        return s.client(name, password)

    owner, other = foreman("reinforcement"), foreman()
    section = engineer.get("/api/work-places").raise_for_status().json()["sections"][0]
    albums = [engineer.post("/api/work-places/albums", json={
        "code": f"КЖ-991{i}", "name": f"Арматура тест {i}", "section_id": section["id"],
    }).raise_for_status().json() for i in (1, 2)]
    import_positions(engineer, albums)
    positions = [
        owner.get("/api/rebar/shop/positions-search", params={
            "album_id": album["id"], "construct": "Балки", "q": "Д1",
        }).raise_for_status().json()["items"][0] for album in albums
    ]
    s.eq("Параметры и проектное количество из импорта по каждому альбому",
         [(p["album_id"], p["diameter"], p["grade"], p["length"], p["weight_per_meter"], p["total_count"])
          for p in positions],
         [(albums[0]["id"], 12, "А500С", 2.25, 0.9, 24), (albums[1]["id"], 16, "А500С", 3, 1.58, 24)])
    day = owner.get("/api/daily-report", params={"auto_weather": False}).raise_for_status().json()["report_date"]

    journal = "/api/rebar/shop/records"

    def make(client, p, count, shift):
        return client.post(journal, json={
            "record_date": day, "position_id": p["id"], "count": count, "shift": shift,
        }).raise_for_status().json()

    def daily(shift):
        return owner.get("/api/daily-report", params={
            "on_date": day, "shift": shift, "auto_weather": False,
        }).raise_for_status().json()["id"]

    def works(client, rid):
        report = client.get(f"/api/reports/{rid}").raise_for_status().json()
        return [row for row in report["work_items"] if row["is_auto"] and row["is_shop"]]

    first = make(owner, positions[0], 3, "day")
    second = make(owner, positions[1], 7, "day")
    night = make(owner, positions[0], 11, "night")
    extra = make(owner, positions[0], 5, "day")
    outsider = make(other, positions[0], 8, "day")
    day_id, night_id = daily("day"), daily("night")

    s.eq("Выпуск считается по импортированным нормам и фактическому количеству",
         [first["weight"], second["weight"], night["weight"]], [6.075, 33.18, 22.275])
    [work] = works(owner, day_id)
    s.eq("Дневные детали сгруппированы по ID альбома",
         [(a["album_id"], a["weight"], [r["id"] for r in a["records"]]) for a in work["shop_albums"]],
         [(albums[0]["id"], 16.2, [first["id"], extra["id"]]), (albums[1]["id"], 33.18, [second["id"]])])
    s.eq("Объём работы равен сумме альбомов", work["volume"], 49.38)
    s.eq("Карточка офиса показывает ту же разбивку", works(engineer, day_id)[0]["shop_albums"], work["shop_albums"])
    s.eq("Ночная смена получила только свой выпуск, внесённый до создания отчёта",
         [r["id"] for r in works(owner, night_id)[0]["shop_records"]], [night["id"]])
    for shift, expected in [("day", [first, second, extra]), ("night", [night])]:
        data = owner.get("/api/rebar/shop/my-day", params={"on_date": day, "shift": shift}).raise_for_status().json()
        s.eq(f"Журнал: только свои записи смены {shift}", [r["id"] for r in data["records"]],
             [r["id"] for r in expected])
        s.eq(f"Итог журнала {shift} совпадает с автофактом", data["totals"]["weight"], data["auto_fact"]["volume"])

    for rid, expected, missing in ((day_id, albums, None), (night_id, albums[:1], albums[1])):
        for kind in ("shift.xlsx", "full.xlsx", "print"):
            response = owner.get(f"/api/reports/{rid}/{kind}").raise_for_status()
            if kind == "print":
                cells = response.text
                rows = [unescape(re.sub(r"<[^>]+>", " ", row))
                        for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", cells, flags=re.S)]
            else:
                sheet = load_workbook(BytesIO(response.content), data_only=True).worksheets[0]
                sheet_rows = list(sheet.iter_rows(values_only=True))
                cells = [str(c) for row in sheet_rows for c in row if c is not None]
                rows = [" ".join(str(c) for c in row if c is not None) for row in sheet_rows]
            s.check(f"{kind}: общий вес совпадает с суммой групп с точностью до грамма",
                    ("22.275" if missing else "49.38") in cells)
            for album in expected:
                s.check(f"{kind}: отдельная группа альбома {album['code']}",
                        any(f"Альбом РД {album['code']}" in c for c in cells)
                        if isinstance(cells, list) else f"Альбом РД {album['code']}" in cells)
            s.check(f"{kind}: подпозиции под своими группами",
                    "1.1.1" in cells and (("1.2.1" in cells) == (missing is None)))
            for label, diameter, count in ([('1.1.1', 12, 11)] if missing else
                                           [('1.1.1', 12, 3), ('1.2.1', 16, 7)]):
                detail = next((row for row in rows if re.search(rf'(?<!\d){re.escape(label)}(?![\d.])', row)), '')
                s.check(f"{kind}: {label} содержит реквизиты детали без повторного альбома и конструкции",
                        all(value in detail for value in ('Б1', 'поз. Д1', f'Ø{diameter}', 'А500С', f'{count}.0 шт'))
                        and 'альбом рд' not in detail.lower() and 'Балки' not in detail, detail)
            if missing:
                s.check(f"{kind}: в ночной форме нет чужого альбома",
                        not any(missing["code"] in c for c in cells)
                        if isinstance(cells, list) else missing["code"] not in cells)

    worker = owner.get("/api/workers/search", params={"q": "ов", "limit": 1}).raise_for_status().json()["items"][0]
    owner.post("/api/reports/rollcall", json={
        "day": day, "shift": "day", "section_id": section["id"],
        "brigade": [{"worker_id": worker["id"], "present": True}],
    }).raise_for_status()
    report_path = f"/api/reports/{day_id}"
    worker_id = worker["id"]
    wt = next(w for w in owner.get("/api/refs/work-types").raise_for_status().json()["items"]
              if not w.get("is_shop") and not w.get("is_rebar"))
    work_path = f"{report_path}/work-items"

    def check_allocations(title, expected, total):
        report = owner.get(report_path).raise_for_status().json()
        allocations = {item["is_shop"]: item["workers"][0]["hours"] for item in report["work_items"]
                       if item["workers"]}
        s.eq(title, (allocations, report["totals"]["timesheet_hours"], report["totals"]["matrix_hours"]),
             (expected, total, total))

    def work_payload(hours):
        return {"work_type_id": wt["id"], "volume": 1,
                "workers": [{"worker_id": worker_id, "hours": hours}]}

    check_allocations("Только изготовление: 10 часов", {True: 10}, 10)
    added = owner.post(work_path, json=work_payload(3)).raise_for_status().json()
    work_id = next(item["id"] for item in added["work_items"] if not item["is_auto"])
    check_allocations("Отдельная работа занимает 3 часа, изготовление — 7", {False: 3, True: 7}, 10)
    s.status("Вторая работа не превышает остаток смены", owner.post(work_path, json=work_payload(8)), 422)
    s.status("Правка работы не превышает смену",
             owner.patch(f"{work_path}/{work_id}", json=work_payload(11)), 422)
    workbook = load_workbook(BytesIO(owner.get(report_path + "/timesheet.xlsx").raise_for_status().content))
    s.check("Табель Excel содержит номера обеих работ",
            any(row[1] == worker["full_name"] and row[6:8] == (10, "1, 2") for row in workbook.active.values
                if len(row) >= 8))
    workbook.close()
    owner.patch(report_path + "/timesheet", json={"entries": [
        {"worker_id": worker_id, "hours": 12},
    ]}).raise_for_status()
    owner.patch(f"{work_path}/{work_id}", json=work_payload(11)).raise_for_status()
    check_allocations("Ручная смена 12 часов: 11 на работу и 1 на изготовление", {False: 11, True: 1}, 12)
    owner.delete(f"{work_path}/{work_id}").raise_for_status()
    check_allocations("После удаления работы время снова на изготовлении", {True: 12}, 12)

    owner.post(f"/api/reports/{day_id}/sign", json={}).raise_for_status()
    owner.post(f"/api/reports/{day_id}/submit").raise_for_status()
    s.status("Закрытая смена запрещает добавление",
             owner.post(journal, json={"record_date": day, "position_id": positions[0]["id"], "count": 1}), 409)
    s.status("Запрещён перенос из закрытой смены", owner.patch(f"{journal}/{extra['id']}", json={"shift": "night"}), 409)
    s.status("Запрещён перенос в закрытую смену", owner.patch(f"{journal}/{night['id']}", json={"shift": "day"}), 409)
    make(owner, positions[0], 1, "night")
    s.eq("Добавление в ночь не меняет отправленный дневной итог", works(owner, day_id)[0]["volume"], 49.38)
    engineer.post(f"/api/reports/{day_id}/return", json={"reason": "Уточнить выпуск"}).raise_for_status()
    owner.patch(f"{journal}/{second['id']}", json={"shift": "night"}).raise_for_status()
    s.eq("Перенос пересчитывает источник и назначение",
         [works(owner, day_id)[0]["volume"], works(owner, night_id)[0]["volume"]], [16.2, 57.48])
    owner.delete(f"{journal}/{first['id']}").raise_for_status()
    owner.delete(f"{journal}/{extra['id']}").raise_for_status()
    s.eq("После удаления выпуска смены её авторабота исчезает", works(owner, day_id), [])
    s.eq("Офис видит перенесённую позицию в ночной форме",
         works(engineer, night_id)[0]["shop_albums"][1]["records"][0]["id"], second["id"])
    other.delete(f"{journal}/{outsider['id']}").raise_for_status()


if __name__ == "__main__":
    raise SystemExit(run(Suite("s44", "Позиции выпуска цеха по сменам и альбомам"), body))
