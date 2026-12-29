"""Набор 06 — формы и выгрузки: «Отчёт за смену» (XLSX), полный отчёт, техника,
табель, печать A4, утренняя численность.

Файлы разбираются openpyxl'ом: проверяется структура эталонной формы, а не
только факт отдачи байтов.
"""
from __future__ import annotations

import io
import pathlib
import sys
from datetime import timedelta

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import Suite, run, today, uid  # noqa: E402

from openpyxl import load_workbook  # noqa: E402

D = today() - timedelta(days=40)
N_WORKS = 12          # больше 10 — матрица занятости обязана продолжиться на том же листе


def cells_text(ws) -> list[str]:
    out = []
    for row in ws.iter_rows():
        for c in row:
            if c.value is not None:
                out.append(str(c.value))
    return out


def wb_of(resp) -> object | None:
    if resp.status_code != 200 or resp.content[:2] != b"PK":
        return None
    return load_workbook(io.BytesIO(resp.content), data_only=True)


def body(s: Suite) -> None:
    pro = s.client("prorab2")
    eng = s.client("engineer")
    admin = s.client("admin")

    wts = [w for w in eng.get("/api/refs/work-types").json()["items"] if not w.get("is_shop")]
    rebar_wt = next((w for w in wts if w.get("is_rebar")), wts[0])
    mach_list = eng.get("/api/refs/machinery").json()["items"]
    mtypes = eng.get("/api/refs/material-types").json()["items"]
    workers = [w["id"] for w in pro.get("/api/workers/search",
                                        params={"q": "а", "limit": 8}).json()["items"]]
    positions = pro.get("/api/rebar/positions", params={"limit": 3}).json()["items"]
    section1_album = next((a for a in eng.get("/api/work-places", params={"with_stats": False})
                           .json()["albums"] if a.get("section_id") == 1), None)
    if not s.check("в секции 1 есть альбом для тестовой конструкции", section1_album is not None):
        return
    r = eng.post(f"/api/work-places/albums/{section1_album['id']}/constructions", json={
        "name": "Колонна", "designation": f"Км-{uid('s06')}"})
    if not s.status("тестовая конструкция для работ с requires_construction", r, 201):
        return
    construction_id = r.json()["id"]

    # ------------------------------------------------------------------ #
    s.section("сборка насыщенного отчёта за смену")
    r = pro.get("/api/daily-report", params={"on_date": D.isoformat()})
    if not s.status("отчёт за дату создан", r, 200):
        return
    rid = r.json()["id"]
    r = pro.post("/api/reports/rollcall", json={
        "day": D.isoformat(), "shift": "day", "weather": "ясно",
        "temperature_min": -12, "temperature_max": -3, "wind": 3, "section_id": 1,
        "brigade": [{"worker_id": w, "present": True, "hours": 8} for w in workers[:6]]})
    s.status("перекличка на 6 человек", r, 201)

    for i in range(N_WORKS):
        wt = wts[i % len(wts)]
        payload = {"work_type_id": wt["id"], "volume": 10 + i, "planned_volume": 10 + i,
                   "hours": 8, "section_id": 1, "status": "done",
                   "workers": [{"worker_id": workers[i % 6], "hours": 8},
                               {"worker_id": workers[(i + 1) % 6], "hours": 4}]}
        if wt["id"] == rebar_wt["id"]:
            payload["volume"] = 0
            payload["planned_volume"] = None      # объём досчитает сервер из деталей (кг)
            payload["rebar_items"] = [{"position_id": positions[0]["id"], "count": 20},
                                      {"position_id": positions[1]["id"], "count": 5}]
        # Категории бетонных и арматурных работ требуют маркированную конструкцию
        if wt.get("requires_construction"):
            payload["construction_id"] = construction_id
        r = pro.post(f"/api/reports/{rid}/work-items", json=payload)
        if not s.status(f"позиция работ №{i + 1}", r, 201):
            break
    rep = pro.get(f"/api/reports/{rid}").json()
    s.eq("в отчёте 12 позиций работ", len(rep["work_items"]), N_WORKS)
    s.check("нумерация позиций сквозная", [x["no"] for x in rep["work_items"]]
            == list(range(1, N_WORKS + 1)), str([x["no"] for x in rep["work_items"]]))
    rebar_item = next((x for x in rep["work_items"] if x["rebar_items"]), None)
    s.check("в отчёте есть позиция с арматурными деталями", rebar_item is not None)

    for m in mach_list[:2]:
        r = pro.post(f"/api/reports/{rid}/machinery", json={
            "machinery_id": m["id"], "hours_work": 6, "hours_idle": 2,
            "idle_reason": "ожидание материала", "driver_id": workers[0]})
        s.status(f"техника {m['plate_number']}", r, 201)
    for mt in mtypes[:2]:
        r = pro.post(f"/api/reports/{rid}/materials", json={
            "material_type_id": mt["id"], "quantity": 5, "note": "расход за смену"})
        s.status(f"материал «{mt['name']}»", r, 201)
    r = pro.patch(f"/api/reports/{rid}/timesheet", json={"entries": [
        {"worker_id": w, "hours": 8} for w in workers[:6]]})
    s.status("табель заполнен", r, 200)
    r = pro.post(f"/api/reports/{rid}/sign", json={"note": "Проверено на месте"})
    s.status("отчёт подписан", r, 200)
    r = pro.post(f"/api/reports/{rid}/submit")
    s.status("отчёт отправлен", r, 200)

    # ------------------------------------------------------------------ #
    s.section("эталонная форма «Отчёт за смену» (XLSX)")
    r = pro.get(f"/api/reports/{rid}/shift.xlsx")
    wb = wb_of(r)
    if not s.check("файл «Отчёт за смену» отдаётся (XLSX)", wb is not None,
                   f"{r.status_code} {len(r.content)} байт"):
        return
    s.eq("форма — один лист", wb.sheetnames, ["Отчёт за смену"])
    ws = wb[wb.sheetnames[0]]
    text = cells_text(ws)
    joined = "\n".join(text)
    s.check("заголовок отчёта о выполненных работах за смену",
            "ОТЧЁТ О ВЫПОЛНЕННЫХ РАБОТАХ ЗА СМЕНУ" in text, joined[:200])
    s.check("в шапке есть дата смены (русский формат)",
            f"«{D.day:02d}»" in joined and str(D.year) in joined, joined[:300])
    s.check("в шапке есть дата и отмечена дневная смена",
            "Дата смены" in joined and "☑ ДЕНЬ" in joined and "☐ НОЧЬ" in joined)
    s.check("в шапке есть шифр прораба", "Шифр прораба" in joined)
    s.check("в шапке есть подрядчик", "Подрядчик" in joined)
    s.check("в шапке есть статус отчёта", "отправлен" in joined)
    s.check("в шапке есть прораб", "Прораб" in joined)
    s.check("при отсутствии снимка MET показано отсутствие данных",
            "Погода · MET Norway" in joined and "Нет данных для этой смены" in joined,
            joined[:400])
    for section in ("1. Выполнение работ за смену", "2. Работа строительной техники"):
        s.check(f"раздел «{section}»", any(section in t for t in text), "")
    # блок «Итоги под каждый вид работ» удалён из формы по требованию заказчика
    s.check("блок «Итоги под каждый вид работ» исключён из формы",
            "Итоги под каждый вид работ" not in joined)
    # сквозная нумерация работ в первом столбце
    nums = [c.value for c in ws["A"] if isinstance(c.value, (int, float))]
    s.check("нумерация работ 1…12 в первом столбце",
            list(range(1, N_WORKS + 1)) == [int(x) for x in nums[:N_WORKS]], str(nums[:16]))
    # подпозиции: штуки → кг
    if rebar_item:
        s.eq("единица объёма арматуры в XLSX", next(row[3].value for row in ws.iter_rows()
             if row[0].value == rebar_item["no"]), "кг")
        label = rebar_item["rebar_items"][0]["label"]
        s.check("подпозиция-деталь попала в форму", any(label in t for t in text), label)
        s.check("в детали есть килограммы и штуки", "кг" in label and "шт" in label, label)
        s.check("вес детали пересчитан сервером",
                float(rebar_item["rebar_items"][0]["weight"]) > 0,
                str(rebar_item["rebar_items"][0]))
    # матрица занятости
    s.check("матрица занятости: строка итогов", "Итого часов по работам" in joined)
    s.check("матрица: больше 10 работ остались на том же листе",
            ws.max_column >= N_WORKS + 7, f"колонок {ws.max_column}")
    names = {w["full_name"] for w in pro.get("/api/workers/search",
                                             params={"q": "а", "limit": 8}).json()["items"]}
    found = sum(1 for n in list(names)[:6] if n in joined)
    s.check("в матрице занятости есть фамилии бригады", found >= 4, f"{found} из 6")
    s.check("форма занимает больше 20 строк", ws.max_row > 20, f"строк {ws.max_row}")
    # техника
    for m in mach_list[:2]:
        s.check(f"в форме есть машина {m['plate_number']}", m["plate_number"] in joined)
    s.check("машино-часы и простой видны в форме", "6" in joined and "ожидание материала" in joined)
    # итоги и подписи
    s.check("строка «Сумма часов за смену»", "Сумма часов за смену" in text)
    s.check("блок подписей: прораб", "Подпись прораба" in text)
    s.check("блок подписей: начальник участка", "Начальник участка" in joined)
    s.check("в подписи есть отметка времени", "подписано" in joined)
    s.check("место для ручной подписи", any("________________" in t for t in text))
    s.check("в форме нет фотофиксации (исключена заказчиком)", "фото" not in joined.lower(),
            "")

    s.section("полный отчёт, техника и табель (XLSX)")
    r = pro.get(f"/api/reports/{rid}/full.xlsx")
    wb2 = wb_of(r)
    if s.check("полный отчёт отдаётся", wb2 is not None, str(r.status_code)):
        s.eq("полный отчёт — 3 листа", wb2.sheetnames, ["Отчёт за смену", "Материалы", "Табель"])
        mat_text = "\n".join(cells_text(wb2["Материалы"]))
        s.check("лист «Материалы» со сводом по типам", "СВОД ПО ТИПАМ" in mat_text, mat_text[:200])
        ts_text = "\n".join(cells_text(wb2["Табель"]))
        s.check("лист «Табель» с часами", "Часы" in ts_text or "часов" in ts_text.lower(),
                ts_text[:200])
    r = pro.get(f"/api/reports/{rid}/machinery.xlsx")
    wb3 = wb_of(r)
    if s.check("выгрузка техники отдаётся", wb3 is not None, str(r.status_code)):
        s.eq("лист «Техника»", wb3.sheetnames, ["Техника"])
        mt_text = "\n".join(cells_text(wb3["Техника"]))
        s.check("в выгрузке техники есть машино-часы", "Машино-часы" in mt_text
                or "часы" in mt_text.lower(), mt_text[:200])
        s.check("в выгрузке есть госномера", mach_list[0]["plate_number"] in mt_text)
    r = pro.get(f"/api/reports/{rid}/timesheet.xlsx")
    wb4 = wb_of(r)
    if s.check("выгрузка табеля отдаётся", wb4 is not None, str(r.status_code)):
        s.eq("лист «Табель»", wb4.sheetnames, ["Табель"])
        t_text = "\n".join(cells_text(wb4["Табель"]))
        s.check("в табеле 48 часов (6 × 8)", "48" in t_text, t_text[:300])

    s.section("логотип заказчика в форме — сверху слева (как в образце)")
    wb_logo = wb_of(pro.get(f"/api/reports/{rid}/shift.xlsx"))
    if s.check("форма сохранилась для проверки логотипа", wb_logo is not None):
        ws_logo = wb_logo[wb_logo.sheetnames[0]]
        imgs = list(ws_logo._images)
        s.check("в XLSX-форме есть логотип", len(imgs) >= 1, str(len(imgs)))
        if imgs:
            a = imgs[0].anchor
            frm = getattr(a, "_from", None) or getattr(a, "col", None)
            col = getattr(frm, "col", 0)
            row = getattr(frm, "row", 0)
            s.check("логотип расположен сверху слева (область A1)",
                    col == 0 and row == 0, f"col={col} row={row}")
    html_logo = pro.get(f"/api/reports/{rid}/print").text
    s.check("в HTML-печати есть логотип", 'class="logo"' in html_logo
            and "data:image/png;base64," in html_logo)
    s.check("шапка печати: логотип слева, заголовок справа",
            'class="headband"' in html_logo)

    s.section("печать A4 (HTML)")
    r = pro.get(f"/api/reports/{rid}/print")
    s.status("HTML-печать отчёта", r, 200)
    html = r.text
    s.check("заголовок печати совпадает с Excel", "ОТЧЁТ О ВЫПОЛНЕННЫХ РАБОТАХ ЗА СМЕНУ" in html)
    s.check("формат A4 задан", "@page" in html and "A4" in html, html[:200])
    s.check("в печати есть матрица занятости", "Итого часов по работам" in html)
    s.check("в печати 12 работ", html.count("<tr") >= N_WORKS, str(html.count("<tr")))
    s.check("в печати есть подписи", "Прораб" in html and "Начальник участка" in html)
    s.check("печать не содержит фото", "фото" not in html.lower())
    r = eng.get(f"/api/reports/{rid}/print")
    s.status("офис тоже может печатать отчёт", r, 200)

    s.section("замечания офиса попадают в форму после возврата")
    r = eng.post(f"/api/reports/{rid}/return",
                 json={"reason": "Уточнить машино-часы крана"})
    s.status("возврат отчёта", r, 200)
    wb5 = wb_of(pro.get(f"/api/reports/{rid}/shift.xlsx"))
    if s.check("форма после возврата отдаётся", wb5 is not None):
        t5 = "\n".join(cells_text(wb5[wb5.sheetnames[0]]))
        s.check("в форме видна причина возврата", "Уточнить машино-часы крана" in t5, t5[-400:])
        s.check("в форме виден номер возврата", "возврат №1" in t5.lower(), t5[-400:])

    s.section("утренняя численность: Excel и печать")
    r = eng.get("/api/headcount/export", params={"on_date": D.isoformat()})
    wb6 = wb_of(r)
    if s.check("экспорт численности отдаётся", wb6 is not None, str(r.status_code)):
        s.eq("три листа численности", wb6.sheetnames,
             ["Численность", "Списки людей", "Разрез по прорабам"])
        hc_text = "\n".join(cells_text(wb6["Численность"]))
        s.check("в экспорте есть заголовок и дата",
                "ЧИСЛЕННОСТЬ" in hc_text.upper() and D.strftime("%d.%m.%Y") in hc_text,
                hc_text[:200])
        s.check("в экспорте есть brigada/прорабы", "Прораб" in hc_text or "прораб" in hc_text,
                hc_text[:300])
        people = "\n".join(cells_text(wb6["Списки людей"]))
        s.check("лист «Списки людей» не пустой", len(people) > 50, str(len(people)))
    r = eng.get("/api/headcount/print", params={"on_date": D.isoformat()})
    s.status("печать численности", r, 200)
    s.check("заголовок «УТРЕННЯЯ ЧИСЛЕННОСТЬ»", "УТРЕННЯЯ ЧИСЛЕННОСТЬ" in r.text)
    s.check("печать численности — A4", "@page" in r.text and "A4" in r.text)
    r = eng.get("/api/headcount", params={"on_date": D.isoformat()})
    if s.status("данные численности", r, 200):
        hc = r.json()
        s.check("численность: список мест выполнения работ", isinstance(hc["places"], list))
        s.check("численность: разрез по прорабам", len(hc["by_foreman"]) >= 1,
                str(len(hc["by_foreman"])))
        s.check("численность: итоги по людям и часам",
                "total_people" in hc and "total_hours" in hc, str(list(hc.keys())))
        s.eq("численность: записи сходятся с суммой по местам",
             hc["entries"], sum(p["count"] for p in hc["places"]))
        s.check("численность: список неотчитавшихся прорабов",
                isinstance(hc["missing_rollcall"], list))
        s.check("в числе мест есть «Секция 1»",
                any("Секция 1" in (p.get("place") or "") for p in hc["places"]),
                str([p.get("place") for p in hc["places"]])[:200])

    r = pro.get("/api/headcount/export")
    s.status("экспорт численности закрыт прорабу", r, 403)

    s.section("уборка")
    r = admin.delete(f"/api/reports/{rid}")
    s.status("тестовый отчёт удалён", r, 200)

    for c in (pro, eng, admin):
        c.close()


if __name__ == "__main__":
    sys.exit(run(Suite("s06_forms_exports", "Формы отчёта: XLSX, печать, численность"), body))
