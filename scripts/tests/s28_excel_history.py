"""Construction history: re-import, source separation and tree inheritance."""
from io import BytesIO
from datetime import date
from pathlib import Path
import sys

from openpyxl import Workbook, load_workbook
from _harness import Suite, run


def concrete(code, amount):
    wb = Workbook()
    wb.active.title = "Прогресс"
    plan = wb.create_sheet("Свод")
    plan.append(["Раздел", "Конструктив", "Позиция", "Работа", "Ось", "Отметка", "Класс",
                 "Проект_м3", "Выполнение_м3"])
    plan.append([code, "Стена", "Ст1", "Бетонирование", "1–2", "+0.00", "B30", 100, amount])
    fact = wb.create_sheet("Факт")
    fact.append(["Раздел", "Конструктив", "Позиция", "Работа", "Ось", "Отметка", "Класс", "Дата",
                 "День/ночь", "м3 по РД", "м3 по накладным", "Прораб", "Примечание"])
    fact.append([code, "Стена (название в журнале)", "Ст1", "Бетонирование", "1–3", "+0.00", "B30",
                 date(2025, 1, 3), None, amount, amount + 1])
    fact.append(["НЕИЗВЕСТНЫЙ", "Стена", "Ст1", "Бетонирование", None, None, "B30",
                 date(2025, 1, 4), None, 17])
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def rebar(code):
    wb = Workbook()
    wb.active.title = "Остатки склад"
    plan = wb.create_sheet("Свод")
    plan.append([None, None, None, 100])
    plan.append(["РД", "Конструктив", "Элемент", "Позиция", "Ø, мм", "Марка стали", "Длина поз., м",
                 "ВЕС ИТОГО ПО РД, кг", "ВЕС ВСЕГО, кг", "Смонтировано, кг", "Изготовлено, кг"])
    plan.append([code, "Стена", "Стена Ст1", "Д1", 12, "А500С", 2, 100, 98, 20, 30])
    plan.append([code, "Стена", "Стена Ст1", "Д1", 12, "А500С", 3, 200, 197, 0, 0])
    install = wb.create_sheet("Ежедневный отчет")
    install.sheet_state = "hidden"
    install.append(["Дата", "День/Ночь", "Подпункт КЖ", "Конструктив", "Элемент конструктива",
                    "Позиция Арматуры", "Ø, мм", "Марка стали", "Длина поз, м", "Кол-во по позициям",
                    "Итоговая Масса, кг", "Прораб", "Примечание"])
    install.append([date(2025, 1, 1), None, code, "Стена", "Стена Ст1", "Д1", 12, "A500С", 2, 10.1, 20])
    install.append([date(2025, 1, 2), None, code, "Стена", "Стена Ст1", "Д1", 12, "A500С", None, 10, 50])
    shop = wb.create_sheet("Цех")
    shop.append(["Дата", "Раздел КЖ", "Конструктив", "Элемент конструктива", "Позиция Арматуры",
                 "Ø, мм", "Марка стали", "Длина детали, м", "Кол-во, шт", "Итоговая Масса, кг"])
    shop.append([date(2025, 1, 1), code, "Стена", "Стена Ст1", "Д1", 12, "А500С", 2, 15, 30])
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def walk(nodes):
    for node in nodes:
        yield node
        yield from walk(node.get("children", []))


def body(s):
    root = Path(__file__).resolve().parents[2]
    eng = s.client("engineer")
    foreman = s.client("prorab")
    site = eng.get("/api/sites").json()["items"][0]["id"]
    loc = eng.get("/api/work-places", params={"site_id": site}).json()
    old, new = loc["sections"][:2]
    album_payload = {"code": "КЖ-9901", "name": "Проверка истории Excel", "section_id": old["id"],
                     "former_codes": ["КЖ-9902"]}
    created = eng.post("/api/work-places/albums", json=album_payload)
    if not s.status("создание альбома с прежним шифром", created, 201):
        return
    aid = created.json()["id"]
    base = "/api/imports/history"
    destinations = eng.get(f"{base}/sites")
    if s.status("инженер получает объекты для импорта", destinations, 200):
        s.eq("для импорта доступны только идентификатор и название объекта",
             [(item["id"], set(item)) for item in destinations.json()["items"]], [(site, {"id", "name"})])
    s.status("прораб не получает настройки импорта", foreman.get(f"{base}/sites"), 403)

    def send(action, data, kind="concrete", client=eng, **extra):
        return client.post(f"{base}/{action}", params={"kind": kind, **extra},
                           files={"file": ("edition.xlsx", data)})

    def journal(kind="concrete"):
        return eng.get(base, params={"kind": kind}).json()

    def tree():
        d = eng.get("/api/object-tree").json()
        return {f"{n['type']}:{n['id']}": n for n in walk(d["tree"] + d["unattached"])}

    def concrete_summary():
        return next(row for row in eng.get("/api/concrete/summary").raise_for_status().json()["items"]
                    if row["id"] == aid)

    first = concrete("КЖ 9902", 24)
    s.status("прораб не может загрузить историю", send("preview", first, client=foreman), 403)
    s.status("явно указанный отсутствующий объект не подменяется стройплощадкой",
             send("preview", first, site_id=0), 404)
    before = send("preview", first)
    if not s.status("предпросмотр бетона", before, 200):
        return
    d = before.json()
    s.eq("старый запрос с идентификатором видит ту же площадку",
         send("preview", first, site_id=site).json().get("token"), d["token"])
    s.eq("лист «Свод» найден после «Прогресс»", d["streams"]["concrete_plan"]["accepted"], 1)
    s.eq("прежний шифр разрешён в ID альбома", {g["album_id"] for g in d["groups"]}, {aid})
    s.eq("неизвестный шифр показан с номером строки", d["issues"][0]["row_no"], 3)
    s.eq("предпросмотр не сохраняет ничего", journal()["count"], 0)
    s.eq("сопоставление явно помечено как прежний шифр", d["mapping"][0]["former"], True)
    s.status("привязка требует подтверждения", send("apply", first, token=d["token"], accept_issues=True), 422)
    s.status("исключения требуют подтверждения", send("apply", first, token=d["token"], confirm_mapping=True), 422)
    s.status("сервер перепроверяет ту же редакцию", send("apply", first, token="stale"), 409)
    r = send("apply", first, token=d["token"], accept_issues=True, confirm_mapping=True)
    if not s.status("подтверждение книги", r, 200):
        return
    s.eq("записаны только план и однозначный факт", journal()["count"], 2)
    s.eq("объём по накладным хранится отдельно", journal()["rows"][0]["details"]["delivery"], 25)
    s.eq("факт находится в правильной секции", tree()[f"section:{old['id']}"]["excel_history"]["concrete_fact"], 24)
    s.eq("остаток в секции следует за фактом", tree()[f"section:{old['id']}"]["excel_history"]["concrete_fact_balance"], 76)
    wt = next(row for row in eng.get("/api/refs/work-types", params={"limit": 100}).json()["items"]
              if row.get("is_concrete"))
    s.status("параллельная ведомость РД может существовать в альбоме",
             eng.post(f"/api/work-places/albums/{aid}/boq",
                      json={"work_type_id": wt["id"], "planned_volume": 150}), 201)
    concrete_row = eng.get("/api/concrete", params={"album_id": aid}).raise_for_status().json()["items"]
    s.eq("свод читает книгу без сложения с дублирующим планом РД",
         [(x["source"], x["volume"], x["poured_volume"], x["remaining"]) for x in concrete_row],
         [("Excel", 100, 24, 76)])
    summary = concrete_summary()
    s.eq("свод по альбому видит те же суммы", [summary[k] for k in ("volume", "poured", "remaining")],
         [100, 24, 76])
    section = eng.get("/api/concrete", params={"section_id": old["id"], "search": "КЖ-9902"}).json()
    s.eq("фильтр по секции и прежнему шифру находит импорт", section["totals"]["poured"], 24)
    exported = eng.get("/api/concrete/export", params={"album_id": aid}).raise_for_status()
    cells = list(load_workbook(BytesIO(exported.content), read_only=True).active.values)
    s.check("тот же проект, факт и остаток в XLSX", any(row[6:10] == (100, 24, 76, "Excel") for row in cells))
    progress = eng.get("/api/dashboard/progress").raise_for_status().json()["albums"]
    item = next(row for row in progress if row["album"] == "КЖ-9901")
    s.eq("прогресс дашборда читает свод", [item["concrete_volume"], item["concrete_poured"]], [100, 24])
    scopes = eng.get(f"/api/work-places/albums/{aid}").json()["excel_constructions"]
    s.eq("ключ бетона привязывает факт к конструктиву и осям из свода",
         [(row["name"], row["axis"], row["stats"]["concrete_fact_balance"]) for row in scopes],
         [("Стена", "1–2", 76)])
    again = send("preview", first).json()
    s.eq("та же книга распознана", again["unchanged"], True)
    s.eq("повтор не создаёт новую версию",
         send("apply", first, token=again["token"]).json(), {"revision": 1, "unchanged": True})

    second = concrete("КЖ-9901", 27)
    updated = send("preview", second).json()
    s.eq("изменённая редакция показывает удалённые или заменённые строки", updated["removed"], 2)
    s.status("альбом перенесён в другую секцию",
             eng.patch(f"/api/work-places/albums/{aid}", json=album_payload | {"section_id": new["id"]}), 200)
    s.status("путь поменялся после просмотра", send("apply", second, token=updated["token"], accept_issues=True), 409)
    updated = send("preview", second).json()
    r = send("apply", second, token=updated["token"], accept_issues=True, confirm_mapping=True)
    s.status("подтверждение обновлённой книги", r, 200)
    s.eq("публикуется только текущая редакция", journal()["count"], 2)
    t = tree()
    s.eq("старая секция не хранит историю альбома", t[f"section:{old['id']}"].get("excel_history"), None)
    s.eq("новая секция наследует план и факт", t[f"section:{new['id']}"]["excel_history"]["concrete_fact"], 27)
    s.eq("новая редакция заменяет старое выполнение в своде", concrete_summary()["poured"], 27)
    native = foreman.post("/api/facts", json={
        "site_id": site, "album_id": aid, "work_type_id": wt["id"], "volume": 31,
        "fact_date": "2025-01-03", "shift": "day",
    })
    if s.status("оперативный факт на ту же дату", native, 201):
        album = tree()[f"album:{aid}"]["excel_history"]
        s.eq("совпадающий факт не удваивается", album["concrete_fact_total"], 31)
        s.eq("пересечение сохранено как отдельная сумма", album["concrete_fact_overlap"], 27)
        s.eq("остаток альбома учитывает веб-факт один раз", album["concrete_fact_balance"], 69)
        summary = concrete_summary()
        s.eq("свод исключает то же пересечение Excel и веб-факта",
             [summary["poured"], summary["remaining"]], [31, 69])
        scope = eng.get(f"/api/work-places/albums/{aid}").json()["excel_constructions"][0]
        s.eq("веб-факт без распределения не приписан конструкции", scope["stats"].get("concrete_fact_balance"), None)
        s.eq("источник Excel доступен в журнале", journal()["rows"][0]["web_overlap"], True)

    rbook = rebar("КЖ 9902")
    r = send("preview", rbook, kind="rebar")
    if s.status("предпросмотр арматуры", r, 200):
        rpreview = r.json()
        s.eq("без длины совпадение двух позиций исключено", rpreview["issues"][0]["row_no"], 3)
        s.eq("монтаж и цех читаются отдельно", [rpreview["streams"][k]["amount"]
                                              for k in ("rebar_install", "rebar_shop")], [20, 30])
        s.status("подтверждение арматуры", send("apply", rbook, kind="rebar", token=rpreview["token"],
                                                accept_issues=True, confirm_mapping=True), 200)
        album = tree()[f"album:{aid}"]["excel_history"]
        s.eq("массы по РД и журналам раздельно",
             [album[k] for k in ("rebar_plan", "rebar_install_total", "rebar_shop_total")], [300, 20, 30])
        s.eq("изготовление не сокращает остаток монтажа", album["rebar_install_balance"], 280)
        params = {"album_id": aid, "date_from": "2025-01-01", "date_to": "2025-01-01"}
        def get(path, **params):
            return eng.get("/api/" + path, params=params).raise_for_status().json()
        positions = get("rebar/positions", album_id=aid)
        s.eq("свод арматуры: проект, выпуск, монтаж и остаток монтажа", positions["totals"],
             {"planned": 300, "manufactured": 30, "installed": 20, "remaining": 280, "pieces": 0})
        stock = get("rebar/stock/kpi", album_id=aid)
        s.eq("склад читает те же массы и дробные штуки", [stock[k] for k in
             ("planned_weight", "manufactured_weight", "installed_weight", "remaining_weight", "installed_count")],
             [300, 30, 20, 280, 10.1])
        shop = get("rebar/shop/records", **params)
        s.eq("журнал цеха фильтрует историю по дате и ветке", [r["weight"] for r in shop["items"]], [30])
        s.eq("график цеха совпадает с журналом", get("rebar/shop/dynamics", **params)["totals"]["weight"], 30)
        facts = get("facts", **params)
        s.eq("общий журнал: два разных процесса без выдуманного отчёта", sorted(
             (r["work_type"], r["volume"]) for r in facts["items"]), [
             ("Изготовление арматурных деталей", 30), ("Монтаж арматуры", 20)])
        s.eq("импорт не появляется в личном журнале прораба",
             foreman.get("/api/facts", params=params).json()["total"], 0)
        card = get(f"work-places/albums/{aid}")
        mat = next(r for r in card["materials"] if r["name"].startswith("Арматура"))
        s.eq("расход арматуры отделён от изготовления", [mat["planned_quantity"], mat["used_quantity"]], [300, 20])
        s.eq("названия «Стена Ст1» и «Ст1» привязаны к одной конструкции",
             [c["designation"] for c in card["constructions"]], ["Ст1"])
        report = foreman.get("/api/daily-report", params={"on_date": "2025-01-07"}).raise_for_status().json()
        choices = foreman.get(f"/api/reports/{report['id']}/constructions/{mat['construction_id']}/rebar").raise_for_status().json()
        s.eq("список конструкции содержит только две позиции проекта с разной длиной",
             sorted(p["length"] for p in choices["positions"]), [2, 3])
        s.eq("позиции без веса метра получают номинальную массу Ø12 по ГОСТ",
             [p["weight_per_meter"] for p in choices["positions"]], [0.888, 0.888])
        report_path = f"/api/reports/{report['id']}/work-items"
        work_type = next(w["id"] for w in get("refs/work-types", limit=100)["items"]
                         if w["name"] == "Монтаж арматуры")
        pos = next(p for p in choices["positions"] if p["length"] == 2)
        payload = {"work_type_id": work_type, "album_id": aid,
                   "construction_id": mat["construction_id"],
                   "rebar_items": [{"position_id": pos["id"], "count": 3}]}
        saved = foreman.post(report_path, json=payload).raise_for_status().json()["work_items"][-1]
        s.eq("сменная работа считает массу без веса метра в запросе",
             [saved["volume"], saved["rebar_items"][0]["weight_per_meter"]], [5.328, 0.888])
        payload["rebar_items"][0].update(count=4, length=1.15)
        updated = foreman.patch(f"{report_path}/{saved['id']}", json=payload).raise_for_status().json()["work_items"][-1]
        s.eq("сменная работа пересчитывает массу при правке длины и количества", updated["volume"], 4.085)
        foreman.delete(f"{report_path}/{saved['id']}").raise_for_status()
        s.status("чужая конструкция не найдена", foreman.get(f"/api/reports/{report['id']}/constructions/999999/rebar"), 404)
        pid = next(p["id"] for p in positions["items"] if p["installed_weight"])
        s.eq("позиция доступна для продолжения ручного ввода", isinstance(pid, int), True)
        s.eq("история в карточке позиции", get(f"rebar/positions/{pid}")["totals"]["install_weight"], 20)
        repeat = send("preview", rbook, kind="rebar").json()
        s.eq("повторный импорт не создаёт позиции и движения", send("apply", rbook, kind="rebar",
             token=repeat["token"]).json().get("unchanged"), True)
        s.eq("ID позиции и обороты после повторного импорта стабильны", get("rebar/positions", album_id=aid), positions)
        manual = foreman.post("/api/facts", json={"work_type_id": next(w["id"] for w in
            get("refs/work-types", limit=100)["items"] if w["is_rebar"]), "album_id": aid,
            "construction_id": mat["construction_id"], "fact_date": "2025-01-01", "shift": "day", "volume": 0,
            "rebar_items": [{"position_id": pid, "count": 2, "length": 2, "weight_per_meter": 3}]})
        if s.status("ручной монтаж использует идентификатор импортированной позиции", manual, 201):
            s.eq("веб-монтаж заменил пересечение, выпуск сохранился", get("rebar/positions", album_id=aid)["totals"],
                 {"planned": 300, "manufactured": 30, "installed": 12, "remaining": 288, "pieces": 0})
            s.eq("древо читает тот же монтаж", tree()[f"album:{aid}"]["excel_history"]["rebar_install_total"], 12)
        rebar_rows = journal("rebar")["rows"]
        install = next(r for r in rebar_rows if r["stream"] == "rebar_install")
        s.eq("журнал сохраняет точную позицию свода и дробное количество",
             [install["details"]["plan_row"], install["details"]["quantity"]], [3, 10.1])
        s.eq("загрузка арматуры не меняет редакцию бетона", journal()["batch"]["revision"], 2)

    third = concrete("КЖ-9901", 27)
    book = load_workbook(BytesIO(third))
    book["Свод"].append(["КЖ-9901", "Стена без проекта", "Ст2", "Бетонирование", None, None, "B30", None, 10])
    book["Факт"].append(["КЖ-9901", "Стена без проекта", "Ст2", "Бетонирование", None, None, "B30",
                         date(2025, 1, 5), None, 10])
    book["Факт"].append(["КЖ-9901", "Стена за рамками свода", "Ст3", "Бетонирование", None, None, "B30",
                         date(2025, 1, 6), None, 7])
    out = BytesIO()
    book.save(out)
    third = out.getvalue()
    prev = send("preview", third).json()
    s.eq("пробелы проекта показаны в предпросмотре",
         (prev["streams"]["concrete_plan"]["missing_plan"], prev["streams"]["concrete_fact"]["without_plan_row"]), (1, 1))
    s.status("загружены исходные факты без проектного объёма",
             send("apply", third, token=prev["token"], accept_issues=True, confirm_mapping=True), 200)
    album = eng.get(f"/api/work-places/albums/{aid}").json()
    stats = album["excel_history"]
    s.eq("работы без проекта входят в выполнение, но не уменьшают другой проект",
         [stats[k] for k in ("concrete_fact_total", "concrete_fact_without_plan", "concrete_fact_balance")], [48, 17, 69])
    summary = concrete_summary()
    s.eq("свод учитывает выполнение без проекта отдельно от остатка",
         [summary["poured"], summary["remaining"]], [48, 69])
    s.eq("по конструкции без проекта нет фиктивного остатка",
         [(c["stats"].get("concrete_fact_balance"), c["stats"]["concrete_fact_total"])
          for c in album["excel_constructions"] if c["mark"] in ("Ст2", "Ст3")], [(None, 10), (None, 7)])

    unallocated = foreman.post("/api/facts", json={
        "site_id": site, "section_id": new["id"], "work_type_id": wt["id"], "volume": 8,
        "fact_date": "2025-01-06", "shift": "day",
    })
    if s.status("веб-факт секции без альбома", unallocated, 201):
        stats = tree()[f"album:{aid}"]["excel_history"]
        s.eq("объём секции нельзя назначить одному альбому автоматически",
             [stats["concrete_fact_unallocated_overlap"], stats.get("concrete_fact_balance")], [7, None])

    for kind, filename, counts, raw_amounts in [
        ("concrete", "Бетон.xlsx", {"concrete_plan": 402, "concrete_fact": 532},
         {"concrete_plan": 21708.795, "concrete_fact": 18178.935}),
        ("rebar", "Арматура.xlsx", {"rebar_plan": 2933, "rebar_install": 2467, "rebar_shop": 1268},
         {"rebar_plan": 4637124.067, "rebar_install": 1966786.908, "rebar_shop": 1033499.092}),
    ]:
        # Реальные рабочие книги убраны из репозитория; блок сверяет их суммы, только если они лежат в корне локально.
        source_book = root / filename
        if not source_book.is_file():
            print(f"  ℹ пропуск сверки {filename}: исходная книга не размещена в корне репозитория")
            continue
        r = send("preview", source_book.read_bytes(), kind=kind)
        if s.status(f"исходная книга {kind} читается полностью", r, 200):
            s.eq(f"найдены листы и датированные строки {kind}",
                 {k: v["read"] for k, v in r.json()["streams"].items()}, counts)
            s.eq(f"проект и журналы {kind} сверены с исходными суммами",
                 {k: v["raw_amount"] for k, v in r.json()["streams"].items()}, raw_amounts)
            s.check("несопоставленный шифр выделен отдельно",
                    any(row["code"] == "КЖ-09" and row["reason"] == "missing" for row in r.json()["unmapped"]))

    admin = s.client("admin")
    if s.status("тестовый флаг активности площадки выключен",
                admin.patch(f"/api/sites/{site}", json={"is_active": False}), 200):
        try:
            s.eq("общий список не показывает неактивную площадку", eng.get("/api/sites").json()["items"], [])
            s.eq("старый клиент импорта по-прежнему видит площадку дерева",
                 [item["id"] for item in eng.get(f"{base}/sites").json()["items"]], [site])
            edition = concrete("КЖ-9901", 28)
            result = send("preview", edition)
            if s.status("предпросмотр без выбора площадки при выключенном флаге", result, 200):
                s.eq("альбом находится в дереве стройплощадки",
                     {g["album_id"] for g in result.json()["groups"]}, {aid})
                saved = send("apply", edition, token=result.json()["token"], accept_issues=True, confirm_mapping=True)
                if s.status("новая версия сохраняется при выключенном флаге", saved, 200):
                    rows = journal()
                    s.eq("журнал и дерево используют ту же площадку",
                         [rows["batch"]["revision"], tree()[f"album:{aid}"]["excel_history"]["concrete_fact"]],
                         [4, 28])
        finally:
            s.status("флаг активности тестовой площадки восстановлен",
                     admin.patch(f"/api/sites/{site}", json={"is_active": True}), 200)


if __name__ == "__main__":
    sys.exit(run(Suite("s28_excel_history", "История бетона и арматуры из Excel"), body))
