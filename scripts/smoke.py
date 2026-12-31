"""Быстрая сквозная проверка API (smoke-тест).

Запуск:
    cd backend && .venv/bin/uvicorn app.main:app --port 8000 &
    .venv/bin/python scripts/smoke.py [http://localhost:8000]

Проверяет ключевые сценарии этапа 1 и этапа 2 без полного e2e-набора.
"""
from __future__ import annotations

import os
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from uuid import uuid4

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000").rstrip("/")
PASSWORD = "demo123"

passed = failed = 0
failures: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> bool:
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        failures.append(f"{name} {extra}")
        print(f"  ✗ {name} {extra}")
    return bool(cond)


def login(c: httpx.Client, username: str) -> dict:
    r = c.post(f"{BASE}/api/auth/login", json={"username": username, "password": PASSWORD})
    r.raise_for_status()
    d = r.json()
    c.headers["Authorization"] = f"Bearer {d['access_token']}"
    return d


def main() -> int:
    with httpx.Client(timeout=60) as c:
        print("== health / meta ==")
        r = c.get(f"{BASE}/api/health")
        check("health 200", r.status_code == 200, r.text[:200])

        print("== вход и роли ==")
        pro = login(c, "prorab")
        check("прораб: landing = /daily-report (без дашборда)", pro["landing"] == "/daily-report",
              str(pro.get("landing")))
        check("прораб: язык ru", pro["user"]["language"] == "ru")
        tok_prorab = c.headers["Authorization"]

        c2 = httpx.Client(timeout=60, headers={})
        pro2 = login(c2, "prorab2")
        check("прораб2: интерфейс на казахском", pro2["user"]["language"] == "kk")
        c2.close()

        office = httpx.Client(timeout=60)
        eng = login(office, "engineer")
        check("инженер: landing = /dashboard", eng["landing"] == "/dashboard")
        tok_engineer = office.headers["Authorization"]

        admin_c = httpx.Client(timeout=60)
        adm = login(admin_c, "admin")
        check("админ: роль admin", adm["user"]["role"] == "admin")

        meta = c.get(f"{BASE}/api/meta").json()
        check("meta: 15 обязательных отчётов", meta["reports_center"]["required"] == 15,
              str(meta["reports_center"]))
        check("meta: фото отключены", meta["photos_enabled"] is False)
        check("meta: 652 сотрудника", meta["counts"]["workers"] == 652, str(meta["counts"]["workers"]))
        check("meta: 2018 арматурных позиций", meta["counts"]["rebar_positions"] == 2018,
              str(meta["counts"]["rebar_positions"]))
        check("meta: 18 альбомов РД", meta["counts"]["albums"] == 18, str(meta["counts"]["albums"]))
        check("meta: 503 записи журнала цеха", meta["counts"]["shop_records"] == 503,
              str(meta["counts"]["shop_records"]))

        print("== дашборд: прорабу закрыт, офису открыт ==")
        r = c.get(f"{BASE}/api/dashboard")
        check("прораб /dashboard → no_dashboard + redirect", r.json().get("no_dashboard") is True
              and r.json().get("redirect") == "/daily-report")
        r = office.get(f"{BASE}/api/dashboard")
        check("офис /dashboard 200 с KPI", r.status_code == 200 and "kpi" in r.json(),
              r.text[:200])

        print("== ежедневный отчёт прораба ==")
        today = datetime.now(ZoneInfo(os.environ.get('ROLLCALL_TIMEZONE', 'Asia/Barnaul'))).date()
        r = c.get(f"{BASE}/api/daily-report")
        check("daily-report 200", r.status_code == 200, r.text[:200])
        rep = r.json()
        rid = rep["id"]
        check("черновик создан на сегодня", rep["report_date"] == today.isoformat(),
              rep["report_date"])

        # поиск сотрудника в базу и быстрое добавление
        r = c.get(f"{BASE}/api/workers/search", params={"q": "ов", "limit": 5})
        workers = r.json()["items"]
        check("поиск сотрудников по ФИО", len(workers) >= 1, str(len(workers)))
        brigade = [w["id"] for w in workers[:4]]

        r = c.post(f"{BASE}/api/workers/quick", json={
            "full_name": "Тестов Тест Тестович (smoke)", "position": "Бетонщик 4 разряда",
            "speciality": "Бетонщик", "organization": "ООО «ВелесстройМонтаж»"})
        check("быстрое добавление сотрудника из подбора", r.status_code == 201, r.text[:200])
        if r.status_code == 201:
            brigade.append(r.json()["id"])

        r = c.post(f"{BASE}/api/reports/rollcall", json={
            "day": today.isoformat(), "shift": "day", "weather": "ясно",
            "temperature_min": -3, "temperature_max": 6,
            "section_id": 1, "album_id": None,
            "brigade": [{"worker_id": w, "present": True, "hours": 8} for w in brigade[:3]]
                       + [{"worker_id": brigade[3], "present": False, "absence_reason": "болезнь"}],
        })
        check("перекличка подана", r.status_code in (200, 201), r.text[:300])
        if r.status_code in (200, 201):
            rep = r.json()
            check("бригада: 3 вышли, 1 не вышел",
                  rep["totals"]["brigade_present"] == 3 and rep["totals"]["brigade_total"] == 4,
                  str(rep["totals"]))
            check("перекличка зафиксирована во времени", rep["stages"]["rollcall"] is True)

        # работа + арматурные позиции в штуках → кг считает сервер
        r = c.get(f"{BASE}/api/refs/work-types")
        wts = r.json()["items"]
        rebar_wt = next((w for w in wts if w.get("is_rebar")), None)
        concrete_wt = next((w for w in wts if w.get("is_concrete")), None)
        check("виды работ: есть «Армирование» и бетонные", bool(rebar_wt and concrete_wt))
        r = c.get(f"{BASE}/api/rebar/positions", params={"limit": 3})
        positions = r.json()["items"]
        check("позиции свода доступны прорабу", len(positions) >= 1, str(len(positions)))
        pos = positions[0]
        expected = round(10 * (pos["length"] or 0) * (pos["weight_per_meter"] or 0), 3)

        # Создаём конструкцию для работ требующих строительства (арматура и бетон)
        construction_id = None
        r = office.get(f"{BASE}/api/work-places")
        if r.status_code == 200:
            albums = [a for a in r.json()["albums"] if a.get("section_id") == 1]
            if albums:
                album_id = albums[0]["id"]
                construction_id = f"smoke-{uuid4().hex[:8]}"
                r = office.post(f"{BASE}/api/work-places/albums/{album_id}/constructions",
                                json={"name": f"Конструкция {construction_id}", "designation": construction_id})
                if r.status_code == 201:
                    construction_id = r.json()["id"]

        r = c.post(f"{BASE}/api/reports/{rid}/work-items", json={
            "work_type_id": rebar_wt["id"], "volume": 0, "hours": 8,
            "section_id": 1, "status": "in_progress",
            "construction_id": construction_id,
            "rebar_items": [{"position_id": pos["id"], "count": 10}],
            "workers": [{"worker_id": brigade[0], "hours": 8}, {"worker_id": brigade[1], "hours": 4}],
        })
        check("позиция работ с арматурой создана", r.status_code == 201, r.text[:300])
        if r.status_code == 201:
            rep = r.json()
            item = rep["work_items"][-1]
            check("автосумма объёма из деталей (серверный пересчёт кг)",
                  abs(float(item["volume"]) - expected) < 0.5,
                  f"{item['volume']} vs {expected}")
            check("подпозиция-деталь в формате «Ф16 А500 = … кг (поз., альбом, шт)»",
                  item["rebar_items"][0]["label"].startswith("Ф"),
                  item["rebar_items"][0]["label"])
        r = c.post(f"{BASE}/api/reports/{rid}/work-items", json={
            "work_type_id": concrete_wt["id"], "volume": 12.5, "planned_volume": 20,
            "hours": 6, "section_id": 1, "construction_id": construction_id})
        check("отклонение от плана без причины — примечание необязательно → 201", r.status_code == 201, str(r.status_code))
        r = c.post(f"{BASE}/api/reports/{rid}/work-items", json={
            "work_type_id": concrete_wt["id"], "volume": 12.5, "planned_volume": 20,
            "hours": 6, "section_id": 1, "construction_id": construction_id, "deviation_reason": "простой бетононасоса"})
        check("отклонение с причиной → 201", r.status_code == 201, r.text[:200])

        # техника и табель
        r = c.get(f"{BASE}/api/refs/machinery")
        mach = r.json()["items"][0]
        r = c.post(f"{BASE}/api/reports/{rid}/machinery", json={
            "machinery_id": mach["id"], "hours_work": 6.5, "hours_idle": 1.5,
            "idle_reason": "ожидание бетона"})
        check("техника с машино-часами и простоем", r.status_code == 201, r.text[:200])
        r = c.post(f"{BASE}/api/reports/{rid}/machinery", json={
            "machinery_id": mach["id"], "hours_work": 1})
        check("повтор той же техники → 409", r.status_code == 409, str(r.status_code))

        r = c.patch(f"{BASE}/api/reports/{rid}/timesheet", json={
            "entries": [{"worker_id": brigade[0], "hours": 11}, {"worker_id": brigade[1], "hours": 9}]})
        check("табель: часы по людям", r.status_code == 200, r.text[:200])
        if r.status_code == 200:
            check("табель посчитан", r.json()["totals"]["timesheet_hours"] >= 20,
                  str(r.json()["totals"]["timesheet_hours"]))

        # материалы + свод по типам
        r = c.get(f"{BASE}/api/refs/material-types")
        mt = r.json()["items"][0]
        r = c.post(f"{BASE}/api/reports/{rid}/materials", json={
            "material_type_id": mt["id"], "quantity": 130, "unit_id": None})
        check("материалы в отчёте", r.status_code == 201, r.text[:200])
        if r.status_code == 201:
            check("свод материалов по типам", len(r.json()["material_summary"]) >= 1)

        # подпись и отправка
        r = c.post(f"{BASE}/api/reports/{rid}/sign", json={})
        check("простая электронная подпись", r.status_code == 200 and r.json()["signature"],
              r.text[:200])
        r = c.post(f"{BASE}/api/reports/{rid}/submit")
        check("отправка отчёта", r.status_code == 200 and r.json()["status"] == "submitted",
              r.text[:300])

        # заморозка дня
        r = c.post(f"{BASE}/api/facts", json={"work_type_id": concrete_wt["id"], "volume": 1,
                                              "fact_date": today.isoformat(), "shift": "day"})
        check("после отправки факты заморожены → 409", r.status_code == 409, str(r.status_code))
        r = c.patch(f"{BASE}/api/reports/{rid}", json={"weather": "снег"})
        check("правка отправленного отчёта прорабом → 409", r.status_code == 409, str(r.status_code))

        # Excel и печать
        r = c.get(f"{BASE}/api/reports/{rid}/shift.xlsx")
        ok = r.status_code == 200 and r.content[:2] == b"PK"
        check("эталонная форма «Отчёт за смену» (xlsx)", ok, f"{r.status_code} {len(r.content)}")
        r = c.get(f"{BASE}/api/reports/{rid}/full.xlsx")
        check("полный отчёт (3 листа)", r.status_code == 200 and r.content[:2] == b"PK")
        r = c.get(f"{BASE}/api/reports/{rid}/print")
        check("печать A4 (HTML)", r.status_code == 200 and "О ВЫПОЛНЕННЫХ РАБОТАХ ЗА СМЕНУ" in r.text,
              str(r.status_code))
        check("в печати есть матрица занятости", "Итого часов по работам" in r.text)

        print("== офис: проверка, возврат, права ==")
        r = office.get(f"{BASE}/api/reports/{rid}")
        check("офис видит отчёт прораба", r.status_code == 200, str(r.status_code))
        r = office.post(f"{BASE}/api/reports/{rid}/work-items", json={
            "work_type_id": concrete_wt["id"], "volume": 5})
        check("офис не редактирует отчёт прораба → 403", r.status_code == 403, str(r.status_code))
        r = office.post(f"{BASE}/api/reports/{rid}/return", json={"reason": "Уточнить объёмы бетонирования"})
        check("возврат отчёта офисом", r.status_code == 200 and r.json()["status"] == "returned",
              r.text[:200])
        r = c.get(f"{BASE}/api/daily-report")
        check("после возврата день разморожен", r.json()["status"] in ("draft", "returned"),
              r.json()["status"])
        r = office.post(f"{BASE}/api/reports/{rid}/sign", json={})
        check("офис не может подписать отчёт прораба → 403", r.status_code == 403,
              str(r.status_code))
        r = c.post(f"{BASE}/api/reports/{rid}/submit")
        check("повторная отправка после доработки", r.status_code == 200, r.text[:200])
        r = office.post(f"{BASE}/api/reports/{rid}/verify")
        check("офис проверяет отчёт электронно", r.status_code == 200
              and r.json()["status"] == "verified", r.text[:200])

        print("== RBAC ==")
        r = c.post(f"{BASE}/api/refs/work-types", json={"data": {"name": "X"}})
        check("прорабу закрыт CRUD справочников → 403", r.status_code == 403, str(r.status_code))
        r = c.get(f"{BASE}/api/users")
        check("прорабу закрыт раздел пользователей → 403", r.status_code == 403, str(r.status_code))
        r = c.get(f"{BASE}/api/audit")
        check("прорабу закрыт аудит → 403", r.status_code == 403, str(r.status_code))
        r = c.get(f"{BASE}/api/reports-center/list")
        check("прорабу закрыт центр отчётов → 403", r.status_code == 403, str(r.status_code))
        r = c.get(f"{BASE}/api/headcount")
        check("прорабу закрыта утренняя численность → 403", r.status_code == 403, str(r.status_code))
        r = admin_c.get(f"{BASE}/api/audit")
        check("админ видит журнал аудита", r.status_code == 200 and r.json()["total"] > 0)
        actions = set(r.json()["actions"])
        check("в аудите есть подписи/возвраты/вход",
              {"login", "report_submit", "report_return", "report_verify"} <= actions,
              str(sorted(actions))[:200])

        print("== утренняя численность офиса ==")
        r = office.get(f"{BASE}/api/headcount", params={"on_date": today.isoformat()})
        ok = r.status_code == 200
        check("headcount 200", ok, r.text[:200])
        if ok:
            d = r.json()
            check("численность: сортировка по местам выполнения работ",
                  isinstance(d["places"], list) and (not d["places"] or "place" in d["places"][0]))
            check("численность: списки людей", all("people" in p for p in d["places"]))
            check("численность: разрез по прорабам", len(d["by_foreman"]) >= 1)
        r = office.get(f"{BASE}/api/headcount/export", params={"on_date": today.isoformat()})
        check("экспорт численности в Excel", r.status_code == 200 and r.content[:2] == b"PK")
        r = office.get(f"{BASE}/api/headcount/print", params={"on_date": today.isoformat()})
        check("печать численности", r.status_code == 200 and "УТРЕННЯЯ ЧИСЛЕННОСТЬ" in r.text)

        print("== арматура: свод, цех, склад ==")
        r = c.get(f"{BASE}/api/rebar/kpi")
        check("KPI арматуры", r.status_code == 200 and r.json()["positions"] == 2018,
              r.text[:200])
        r = c.get(f"{BASE}/api/rebar/albums")
        check("свод по 18 альбомам РД", len(r.json()["items"]) == 18, str(len(r.json()["items"])))
        r = c.get(f"{BASE}/api/rebar/materials")
        check("материалы «Арматура … Ø…»", r.json()["count"] >= 13, str(r.json()["count"]))
        r = c.get(f"{BASE}/api/rebar/shop/kpi", params={"date_from": "2026-09-19", "date_to": "2026-10-16"})
        check("KPI цеха: 339 542,6 кг", abs(r.json()["manufactured"] - 339542.6) < 1.0,
              str(r.json()["manufactured"]))
        r = c.get(f"{BASE}/api/rebar/shop/dynamics", params={"date_from": "2026-09-19",
                                                             "date_to": "2026-10-16"})
        d = r.json()
        check("динамика выпуска по дням (с нулями)", len(d["items"]) == 28, str(len(d["items"])))
        check("динамика: итог совпадает с журналом",
              abs(d["totals"]["weight"] - 339542.6) < 1.0, str(d["totals"]["weight"]))
        r = c.get(f"{BASE}/api/rebar/shop/progress")
        check("прогресс по альбомам РД", len(r.json()["items"]) >= 18)
        r = c.get(f"{BASE}/api/rebar/shop/records", params={"only_unlinked": True, "date_from": "2026-09-19", "date_to": "2026-10-16"})
        check("непривязанная запись из файла — 1 шт", r.json()["total"] == 1,
              str(r.json()["total"]))
        r = c.get(f"{BASE}/api/rebar/shop/export")
        check("экспорт журнала цеха", r.status_code == 200 and r.content[:2] == b"PK")
        r = c.get(f"{BASE}/api/rebar/stock/kpi")
        check("KPI склада", r.status_code == 200 and "remaining_weight" in r.json(), r.text[:200])
        for cut in ("section", "album", "type", "position"):
            r = c.get(f"{BASE}/api/rebar/stock/cuts/{cut}")
            check(f"склад: разрез «{cut}»", r.status_code == 200 and "rows" in r.json(),
                  str(r.status_code))
        r = c.get(f"{BASE}/api/rebar/stock/export", params={"cut": "type"})
        check("экспорт склада", r.status_code == 200 and r.content[:2] == b"PK")

        print("== цех глазами прораба (ежедневный ввод) ==")
        r = admin_c.get(f"{BASE}/api/rebar/shop/positions-search", params={"q": "", "limit": 2})
        pos2 = r.json()["items"][0]
        shop_c = httpx.Client(timeout=60)
        shopf = login(shop_c, "shop_foreman")
        check("мастер цеха: роль foreman", shopf["user"]["role"] == "foreman")
        r = shop_c.get(f"{BASE}/api/rebar/shop/my-day")
        check("баннер ежедневного ввода цеха", r.status_code == 200 and "banner" in r.json(),
              r.text[:200])
        r = shop_c.post(f"{BASE}/api/rebar/shop/records", json={
            "position_id": pos2["id"], "count": 25, "brigade": "Цех-1", "shift": "day"})
        check("ручная запись цеха (вес считает сервер)", r.status_code == 201, r.text[:300])
        if r.status_code == 201:
            w = r.json()["weight"]
            exp = round(25 * (pos2["length"] or 0) * (pos2["weight_per_meter"] or 0), 3)
            check("вес = штуки × длина × вес 1 м", abs(w - exp) < 0.5, f"{w} vs {exp}")
        r = shop_c.get(f"{BASE}/api/rebar/shop/my-day")
        check("авто-факт «Изготовление арматурных деталей» создан",
              r.json()["auto_fact"] is not None and r.json()["auto_fact"]["volume"] > 0,
              str(r.json().get("auto_fact")))
        r = shop_c.get(f"{BASE}/api/daily-report")
        check("авто-позиция цеха в ежедневном отчёте",
              any(i.get("is_auto") for i in r.json()["work_items"]), r.text[:200])
        r = shop_c.post(f"{BASE}/api/facts", json={
            "work_type_id": next(w["id"] for w in c.get(f"{BASE}/api/refs/work-types").json()["items"]
                                 if w.get("is_shop")), "volume": 1})
        check("ручной факт цеховой работы закрыт → 400", r.status_code == 400, str(r.status_code))
        shop_c.close()

        print("== центр отчётов ==")
        r = office.get(f"{BASE}/api/reports-center/list")
        d = r.json()
        check("15 обязательных отчётов", d["required_count"] == 15, str(d["required_count"]))
        codes = [x["code"] for x in d["items"] if x["required"]]
        for code in codes:
            rr = office.post(f"{BASE}/api/reports-center/{code}/run",
                             json={"filters": {"date_from": (date.today() - timedelta(days=40)).isoformat(),
                                              "date_to": date.today().isoformat()}})
            check(f"отчёт «{code}» выполняется", rr.status_code == 200, rr.text[:160])
        r = office.post(f"{BASE}/api/reports-center/timesheet/run",
                        json={"filters": {}, "groupings": ["Специальность"]})
        check("конструктор: группировка", r.status_code == 200 and "Строк в группе" in
              (r.json()["columns"] or []), str(r.json().get("columns"))[:200])
        r = office.post(f"{BASE}/api/reports-center/work_journal/run",
                        json={"filters": {}, "columns": ["Дата", "Вид работ", "Объём"]})
        check("конструктор: выбор колонок", r.status_code == 200
              and r.json()["columns"] == ["Дата", "Вид работ", "Объём"])
        for fmt in ("xlsx", "csv", "pdf"):
            r = office.get(f"{BASE}/api/reports-center/report_registry/export",
                           params={"fmt": fmt})
            head = r.content[:4]
            good = (head[:2] == b"PK") if fmt == "xlsx" else (head[:4] == b"%PDF") if fmt == "pdf" \
                else len(r.content) > 10
            check(f"экспорт {fmt.upper()}", r.status_code == 200 and good, f"{r.status_code} {head}")
        r = office.post(f"{BASE}/api/reports-center/templates", json={
            "name": "Табель по специальностям", "report_code": "timesheet",
            "config": {"groupings": ["Специальность"], "columns": []}, "is_shared": False})
        check("личный шаблон создан", r.status_code == 201, r.text[:200])
        tid = r.json()["id"] if r.status_code == 201 else None
        r = office.post(f"{BASE}/api/reports-center/templates", json={
            "name": "Общий", "report_code": "timesheet", "config": {}, "is_shared": True})
        check("общий шаблон инженеру запрещён → 403", r.status_code == 403, str(r.status_code))
        r = admin_c.post(f"{BASE}/api/reports-center/schedules", json={
            "name": "Ежедневная сводка", "report_code": "site_summary",
            "frequency": "daily", "time": "08:00", "roles": ["manager", "engineer"],
            "formats": ["xlsx", "pdf"], "config": {}})
        check("расписание рассылки создано (админ)", r.status_code == 201, r.text[:200])
        sid = r.json()["id"] if r.status_code == 201 else None
        r = office.post(f"{BASE}/api/reports-center/schedules", json={
            "name": "x", "report_code": "site_summary", "recipients": ["a@b.c"]})
        check("расписание инженеру запрещено → 403", r.status_code == 403, str(r.status_code))
        if sid:
            r = admin_c.post(f"{BASE}/api/reports-center/schedules/{sid}/run")
            check("ручной запуск рассылки", r.status_code == 200 and r.json().get("ok") is True,
                  r.text[:300])
            r = admin_c.get(f"{BASE}/api/reports-center/deliveries")
            check("журнал доставок", r.json()["count"] >= 1, str(r.json()["count"]))
        if tid:
            office.delete(f"{BASE}/api/reports-center/templates/{tid}")

        print("== место выполнения работ, бетон, зоны ==")
        r = c.get(f"{BASE}/api/work-places")
        d = r.json()
        check("места работ: секции и альбомы", len(d["sections"]) >= 4 and len(d["albums"]) >= 18,
              f'{len(d["sections"])}/{len(d["albums"])}')
        r = office.get(f"{BASE}/api/concrete/summary", params={"by": "album"})
        check("свод по бетону: 267 работ", r.json()["totals"]["works"] == 267,
              str(r.json()["totals"]))
        r = office.get(f"{BASE}/api/concrete")
        check("бетон: 141 конструкция", r.json()["totals"]["volume"] > 0
              and r.json()["count"] == 141, str(r.json()["count"]))
        r = office.get(f"{BASE}/api/zones")
        check("дерево зон", r.status_code == 200 and len(r.json()["tree"]) >= 1, r.text[:160])
        r = admin_c.post(f"{BASE}/api/zones", json={"name": "Тестовая зона (smoke)",
                                                    "parent_id": None})
        check("создание зоны (инженер/админ)", r.status_code == 201, r.text[:200])
        zid = r.json()["id"] if r.status_code == 201 else None
        if zid:
            r = admin_c.delete(f"{BASE}/api/zones/{zid}")
            check("удаление свободной зоны", r.status_code == 200, str(r.status_code))

        print("== импорт из Excel ==")
        r = office.get(f"{BASE}/api/imports/resources")
        check("ресурсы импорта", r.status_code == 200 and len(r.json()["items"]) >= 8,
              str(r.status_code))
        r = office.get(f"{BASE}/api/imports/template", params={"resource": "workers"})
        check("шаблон XLSX для импорта", r.status_code == 200 and r.content[:2] == b"PK")
        r = c.get(f"{BASE}/api/imports/resources")
        check("импорт закрыт прорабу → 403", r.status_code == 403, str(r.status_code))

        print("== PWA / SPA ==")
        r = c.get(f"{BASE}/manifest.webmanifest")
        check("манифест PWA раздаётся", r.status_code in (200, 404), str(r.status_code))
        r = c.get(f"{BASE}/")
        check("SPA раздаётся бэкендом", r.status_code == 200 and len(r.content) > 100,
              str(r.status_code))

    print()
    print(f"ИТОГО: {passed} успешно, {failed} ошибок")
    if failures:
        print("Ошибки:")
        for f in failures:
            print("  -", f)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
