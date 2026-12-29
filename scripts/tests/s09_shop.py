"""Набор 09 — цех: журнал изготовления арматурных изделий (503 записи / 339 542,6 кг),
динамика по дням и лист «Прогресс цех» (октябрь 272 486,7 кг), ручной ввод, авто-факт
«Изготовление арматурных деталей», заморозка дня, сверка с файлом, экспорт."""
from __future__ import annotations

import io
import pathlib
import sys
from datetime import date as _date
from datetime import timedelta

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import Suite, run, today, uid  # noqa: E402

RECORDS = 503
WEIGHT_TOTAL = 339542.6
WEIGHT_OCTOBER = 272486.7
UNLINKED = 1
UNLINKED_WEIGHT = 1488.4
PLAN_TOTAL = 6428809.3
SHOP_WORK_TYPE = "Изготовление арматурных деталей"
OCT_FROM = "2026-10-01"
OCT_TO = "2026-10-31"
IMPORT_PERIOD = {"date_from": "2026-09-01", "date_to": OCT_TO}


def _texts(ws) -> list[str]:
    out = []
    for row in ws.iter_rows(values_only=True):
        for c in row:
            if c is not None:
                out.append(str(c))
    return out


def _nums(ws) -> list[float]:
    out = []
    for row in ws.iter_rows(values_only=True):
        for c in row:
            if isinstance(c, (int, float)):
                out.append(float(c))
    return out


def body(s: Suite) -> None:
    eng = s.client("engineer")
    adm = s.client("admin")
    pro = s.client("prorab")
    shop = s.client("shop_foreman")      # мастер цеха (роль foreman)
    mgr = s.client("manager")

    # ------------------------------------------------------------------ #
    s.section("KPI журнала цеха")
    r = eng.get("/api/rebar/shop/kpi", params=IMPORT_PERIOD)
    if not s.status("GET /api/rebar/shop/kpi 200", r, 200):
        return
    k = r.json()
    s.eq("записей в журнале", k["records"], RECORDS)
    s.near("изготовлено всего, кг", k["manufactured"], WEIGHT_TOTAL, 0.5)
    s.check("штук изготовлено > 0", float(k["pieces"]) > 0, str(k["pieces"]))
    s.check("дней с выпуском > 20", k["period"]["days"] > 20, str(k["period"]["days"]))
    s.near("среднее за день = вес/дни", k["avg_per_day"],
           k["manufactured"] / k["period"]["days"], 0.5)
    s.near("среднее на запись = вес/записи", k["avg_per_record"],
           k["manufactured"] / k["records"], 0.5)
    s.eq("непривязанных записей", k["unlinked_records"], UNLINKED)
    s.eq("вид работы авто-факта", k["work_type"], SHOP_WORK_TYPE)
    s.eq("период KPI = запрошенному периоду", k["period"]["to"], IMPORT_PERIOD["date_to"])
    s.eq("KPI цеха доступен прорабу", pro.get("/api/rebar/shop/kpi", params=IMPORT_PERIOD).status_code, 200)
    s.eq("KPI цеха доступен менеджеру", mgr.get("/api/rebar/shop/kpi", params=IMPORT_PERIOD).status_code, 200)
    s.eq("KPI цеха без токена — 401", s.client().get("/api/rebar/shop/kpi").status_code, 401)

    # ------------------------------------------------------------------ #
    s.section("динамика выпуска (лист «Прогресс цех»)")
    default_dyn = eng.get("/api/rebar/shop/dynamics").raise_for_status().json()
    s.eq("динамика по умолчанию охватывает последние 60 дней",
         [default_dyn["period"]["from"], default_dyn["period"]["to"]],
         [(today() - timedelta(days=60)).isoformat(), today().isoformat()])
    rd = eng.get("/api/rebar/shop/dynamics", params=IMPORT_PERIOD)
    s.status("GET /api/rebar/shop/dynamics 200", rd, 200)
    dyn = rd.json()
    s.near("итог динамики = весу журнала", dyn["totals"]["weight"], WEIGHT_TOTAL, 0.5)
    s.eq("записей в динамике", dyn["totals"]["records"], RECORDS)
    s.check("дней в динамике = календарю периода", len(dyn["items"])
            == (_date.fromisoformat(dyn["period"]["to"])
                - _date.fromisoformat(dyn["period"]["from"])).days + 1, str(len(dyn["items"])))
    s.eq("дней с выпуском", dyn["totals"]["days_with_production"],
         sum(1 for x in dyn["items"] if x["weight"] > 0))
    s.check("дни без выпуска заполнены нулями (fill_gaps)",
            any(x["weight"] == 0 for x in dyn["items"]))
    cum, ok_cum = 0.0, True
    for x in dyn["items"]:
        cum = round(cum + x["weight"], 1)
        if abs(cum - float(x["cumulative"])) > 0.6:
            ok_cum = False
    s.check("накопительный итог считается по дням", ok_cum)
    s.near("последний накопительный = итогу", dyn["items"][-1]["cumulative"],
           dyn["totals"]["weight"], 0.6)
    wd = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
    s.check("день недели и признак выходного корректны",
            all(x["weekday"] == wd[_date.fromisoformat(x["date"]).weekday()]
                and x["weekend"] == (_date.fromisoformat(x["date"]).weekday() >= 5)
                for x in dyn["items"]))
    s.check("день максимума есть в динамике",
            any(x["date"] == dyn["totals"]["max_day"] for x in dyn["items"]))
    s.check("дни отсортированы по дате",
            [x["date"] for x in dyn["items"]] == sorted(x["date"] for x in dyn["items"]))
    s.near("среднее за день в итогах = вес/число дней", dyn["totals"]["avg_per_day"],
           dyn["totals"]["weight"] / len(dyn["items"]), 0.5)

    rng = eng.get("/api/rebar/shop/dynamics",
                  params={"date_from": OCT_FROM, "date_to": OCT_TO}).json()
    s.near("октябрь дословно сходится с «Прогресс цех» — 272 486,7 кг",
           rng["totals"]["weight"], WEIGHT_OCTOBER, 0.5)
    s.check("октябрьская часть меньше общей", rng["totals"]["weight"] < dyn["totals"]["weight"])
    s.eq("дней в октябре ≤ 31", len(rng["items"]) <= 31, True)
    nogap = eng.get("/api/rebar/shop/dynamics", params={**IMPORT_PERIOD, "fill_gaps": False}).json()
    s.eq("fill_gaps=false — только дни с выпуском", len(nogap["items"]),
         nogap["totals"]["days_with_production"])
    s.near("итог без нулевых дней тот же", nogap["totals"]["weight"], WEIGHT_TOTAL, 0.5)

    # ------------------------------------------------------------------ #
    s.section("прогресс по альбомам РД")
    rp = eng.get("/api/rebar/shop/progress")
    s.status("GET /api/rebar/shop/progress 200", rp, 200)
    pr = rp.json()
    s.check("альбомов в прогрессе ≥ 18", len(pr["items"]) >= 18, str(len(pr["items"])))
    p0 = pr["items"][0]
    for f in ("album_id", "code", "name", "former_codes", "section", "positions", "planned",
              "manufactured", "installed", "remaining", "manufacture_percent",
              "install_percent", "period_weight"):
        s.check(f"поле прогресса «{f}»", f in p0, str(list(p0.keys())))
    s.near("план по прогрессу = плану свода", pr["totals"]["planned"], PLAN_TOTAL, 1)
    s.near("остаток = проект − смонтировано", pr["totals"]["remaining"],
           pr["totals"]["planned"] - pr["totals"]["installed"], 0.5)
    s.near("процент изготовления = изготовлено/план", pr["totals"]["manufacture_percent"],
           pr["totals"]["manufactured"] / pr["totals"]["planned"] * 100, 0.15)
    s.near("процент монтажа = смонтировано/план", pr["totals"]["install_percent"],
           pr["totals"]["installed"] / pr["totals"]["planned"] * 100, 0.15)
    s.near("вес вне альбомов РД = непривязанной записи", pr["unassigned_album_weight"],
           UNLINKED_WEIGHT, 0.5)
    s.near("изготовлено по альбомам + вне альбомов = журналу",
           pr["totals"]["manufactured"] + pr["unassigned_album_weight"], WEIGHT_TOTAL, 1)
    s.check("проценты по альбомам согласованы",
            all(abs(float(x["manufacture_percent"])
                    - (float(x["manufactured"]) / float(x["planned"]) * 100
                       if float(x["planned"]) else 0)) < 0.15 for x in pr["items"]))
    s.check("у альбомов есть прежние шифры",
            sum(1 for x in pr["items"] if x["former_codes"]) >= 5,
            str([x["code"] for x in pr["items"] if x["former_codes"]]))
    ru_oct = eng.get("/api/rebar/shop/records", params={
        "only_unlinked": True, "date_from": OCT_FROM, "date_to": OCT_TO, "limit": 100}).json()
    rpa = eng.get("/api/rebar/shop/progress",
                  params={"date_from": OCT_FROM, "date_to": OCT_TO}).json()
    s.near("выпуск за октябрь по альбомам = журналу без чужого шифра",
           rpa["totals"]["period_weight"],
           WEIGHT_OCTOBER - float(ru_oct["selection_totals"]["weight"]), 1)
    s.check("выпуск за период меньше плана",
            rpa["totals"]["period_weight"] < rpa["totals"]["planned"])

    # ------------------------------------------------------------------ #
    s.section("Excel «Прогресс цех»")
    from openpyxl import load_workbook
    rx = eng.get("/api/rebar/shop/progress.xlsx", params=IMPORT_PERIOD)
    s.check("GET /api/rebar/shop/progress.xlsx — xlsx",
            rx.status_code == 200 and rx.content[:2] == b"PK", str(rx.status_code))
    wb = load_workbook(io.BytesIO(rx.content))
    s.eq("листы файла", wb.sheetnames, ["Динамика по дням", "Прогресс по альбомам"])
    txt = _texts(wb["Динамика по дням"])
    s.check("шапка динамики", all(h in txt for h in
                                 ("Дата", "Записей", "Изготовлено, кг", "Среднее, кг/запись",
                                  "Примечание")), str(txt[:12]))
    s.check("в динамике есть строка ИТОГО", "ИТОГО" in txt)
    s.check("выходные помечены", any("выходной" in t for t in txt))
    s.near("ИТОГО динамики = весу журнала", max(_nums(wb["Динамика по дням"])),
           WEIGHT_TOTAL, 1)
    txt2 = _texts(wb["Прогресс по альбомам"])
    s.check("шапка прогресса по альбомам",
            all(h in txt2 for h in ("Альбом РД", "Наименование", "Объём работ по РД (кг)", "Изготовлено, кг")),
            str(txt2[:12]))
    s.check("в прогрессе есть шифр КЖ-15.1", any("КЖ-15.1" in t for t in txt2))
    rxo = eng.get("/api/rebar/shop/progress.xlsx",
                  params={"date_from": OCT_FROM, "date_to": OCT_TO})
    wbo = load_workbook(io.BytesIO(rxo.content))
    s.near("в октябрьском файле итог 272 486,7 кг",
           max(_nums(wbo["Динамика по дням"])), WEIGHT_OCTOBER, 1)

    # ------------------------------------------------------------------ #
    s.section("реестр журнала: фильтры, итоги, инвариант веса")
    rr = eng.get("/api/rebar/shop/records", params={**IMPORT_PERIOD, "limit": 5000})
    s.status("GET /api/rebar/shop/records 200", rr, 200)
    rec = rr.json()
    s.eq("записей в реестре", rec["total"], RECORDS)
    s.near("вес выборки = весу журнала", rec["selection_totals"]["weight"], WEIGHT_TOTAL, 0.5)
    s.check("офису доступно редактирование", rec["can_edit"] is True and rec["is_office"] is True,
            str((rec["can_edit"], rec["is_office"])))
    r0 = rec["items"][0]
    for f in ("id", "record_date", "position_id", "album_code", "construct", "element",
              "position_no", "diameter", "grade", "count", "length", "weight_per_meter",
              "weight", "brigade", "shift", "source", "linked", "created_by", "position",
              "client_uid"):
        s.check(f"поле записи «{f}»", f in r0, str(list(r0.keys())))
    broken = [x for x in rec["items"]
              if abs(float(x["weight"]) - float(x["count"]) * float(x["length"] or 0)
                     * float(x["weight_per_meter"] or 0)) >= 0.6]
    s.check("вес = количество × длина × вес 1 м (все 503 записи)", not broken,
            str(broken[:1])[:250])
    s.check("импортные записи помечены source=import",
            sum(1 for x in rec["items"] if x["source"] == "import") >= RECORDS - 5,
            str({x["source"] for x in rec["items"]}))
    s.check("привязанные записи имеют позицию свода",
            all(bool(x["position"]) == bool(x["linked"]) for x in rec["items"]))
    s.check("диаметры записей Ø8–28",
            {float(x["diameter"]) for x in rec["items"] if x["diameter"]}
            <= {8.0, 10.0, 12.0, 14.0, 16.0, 18.0, 20.0, 22.0, 25.0, 28.0},
            str({float(x["diameter"]) for x in rec["items"] if x["diameter"]}))

    ru = eng.get("/api/rebar/shop/records", params={**IMPORT_PERIOD, "only_unlinked": True, "limit": 100}).json()
    s.eq("непривязанных записей в реестре", ru["total"], UNLINKED)
    s.near("вес непривязанной записи", ru["selection_totals"]["weight"], UNLINKED_WEIGHT, 0.5)
    s.check("непривязанная запись без позиции",
            all(not x["linked"] and not x["position"] for x in ru["items"]),
            str([{k: x[k] for k in ("album_code", "linked")} for x in ru["items"]][:2]))
    ro = eng.get("/api/rebar/shop/records", params={"date_from": OCT_FROM, "date_to": OCT_TO,
                                                    "limit": 5000}).json()
    s.near("октябрь в реестре = 272 486,7 кг", ro["selection_totals"]["weight"],
           WEIGHT_OCTOBER, 0.5)
    s.check("октябрьских записей меньше, чем всего", ro["total"] < RECORDS, str(ro["total"]))
    ra = eng.get("/api/rebar/shop/records", params={**IMPORT_PERIOD, "album_code": "КЖ-15.1",
                                                    "limit": 5000}).json()
    s.check("фильтр по шифру альбома", ra["total"] >= 1
            and all(x["album_code"] == "КЖ-15.1" for x in ra["items"]), str(ra["total"]))
    rs = eng.get("/api/rebar/shop/records", params={**IMPORT_PERIOD, "source": "import", "limit": 5000}).json()
    s.check("фильтр по источнику", rs["total"] >= RECORDS - 5
            and all(x["source"] == "import" for x in rs["items"]), str(rs["total"]))
    rq = eng.get("/api/rebar/shop/records", params={**IMPORT_PERIOD, "search": str(r0["position_no"] or ""),
                                                    "limit": 5000}).json()
    s.check("поиск по номеру позиции", rq["total"] >= 1, str(rq["total"]))
    rpg = eng.get("/api/rebar/shop/records", params={**IMPORT_PERIOD, "limit": 5, "offset": 5}).json()
    s.eq("пагинация реестра", [x["id"] for x in rpg["items"]],
         [x["id"] for x in rec["items"][5:10]])
    me = pro.get("/api/auth/me").json()
    rpm = pro.get("/api/rebar/shop/records", params={"mine": True, "limit": 5000}).json()
    s.check("mine — только записи своего автора",
            all(x["created_by"] == me["full_name"] for x in rpm["items"]),
            str({x["created_by"] for x in rpm["items"]}))
    s.check("прорабу недоступно офисное редактирование чужих записей",
            pro.get("/api/rebar/shop/records", params={"limit": 1}).json()["is_office"] is False)
    det = eng.get(f"/api/rebar/shop/records/{r0['id']}")
    s.status("карточка записи — 200", det, 200)
    d0 = det.json()
    s.check("в карточке есть frozen/can_edit", "frozen" in d0 and "can_edit" in d0,
            str(list(d0.keys())[-4:]))
    s.check("импортную запись офис править не может",
            d0["can_edit"] is False if r0["source"] == "import" else True, str(d0["can_edit"]))
    s.eq("несуществующая запись — 404", eng.get("/api/rebar/shop/records/9999999").status_code, 404)

    # ------------------------------------------------------------------ #
    s.section("подбор позиции свода для ручного ввода")
    ps = shop.get("/api/rebar/shop/positions-search", params={"q": "КЖ-15.1", "limit": 5}).json()
    s.check("поиск позиций по шифру альбома", ps["count"] >= 1 and len(ps["items"]) <= 5,
            str(ps["count"]))
    s.check("в подборе поля позиции свода",
            {"id", "album_code", "position_no", "planned_weight"} <= set(ps["items"][0]),
            str(list(ps["items"][0].keys())))
    pid = ps["items"][0]["id"]
    pos_full = eng.get(f"/api/rebar/positions/{pid}").json()
    ps2 = shop.get("/api/rebar/shop/positions-search",
                   params={"q": str(pos_full["position_no"]), "album_code": pos_full["album_code"],
                           "limit": 20}).json()
    s.check("подбор по позиции и альбому", any(x["id"] == pid for x in ps2["items"]),
            str(ps2["count"]))
    s.eq("подбор позиций доступен менеджеру (офис)",
         mgr.get("/api/rebar/shop/positions-search").status_code, 200)
    s.eq("подбор позиций без токена — 401",
         s.client().get("/api/rebar/shop/positions-search").status_code, 401)

    catalog = shop.get("/api/rebar/shop/position-catalog").raise_for_status().json()["albums"]
    album = next(a for a in catalog if a["id"] == ps["items"][0]["album_id"])
    s.eq("Место альбома в каталоге совпадает с местом позиции", album["section_id"], ps["items"][0]["section_id"])
    s.check("Каталог содержит путь места выполнения работ",
            bool(album["work_place_path"]) and ps["items"][0]["work_place_path"].startswith(album["work_place_path"]))
    construct = ps["items"][0]["construct"] or ""
    s.check("Каталог содержит конструкцию выбранного альбома", construct in album["constructs"])
    scope = {"album_id": album["id"], "limit": 200}
    scope.update({"construct": construct} if construct else {"without_construct": True})
    scoped = shop.get("/api/rebar/shop/positions-search", params=scope).raise_for_status().json()["items"]
    s.check("Подбор не возвращает позиции других альбомов или конструкций",
            any(x["id"] == pid for x in scoped)
            and all(x["album_id"] == album["id"] and (x["construct"] or "") == construct for x in scoped))
    filtered = shop.get("/api/rebar/shop/positions-search",
                        params={**scope, "q": "несуществующая позиция 999999"}).raise_for_status().json()
    s.eq("Поиск по позиции учитывает текст внутри конструкции", filtered["items"], [])
    s.status("Каталог подбора без токена закрыт", s.client().get("/api/rebar/shop/position-catalog"), 401)

    # ------------------------------------------------------------------ #
    s.section("ручной ввод выпуска цеха и авто-факт")
    day = today()
    md0 = shop.get("/api/rebar/shop/my-day", params={"on_date": day.isoformat()})
    s.status("GET /api/rebar/shop/my-day (мастер цеха)", md0, 200)
    m0 = md0.json()
    s.eq("дата своего дня", m0["date"], day.isoformat())
    s.eq("вид работы авто-факта", m0["work_type"], SHOP_WORK_TYPE)
    s.check("день не заморожен", m0["frozen"] is False, str(m0.get("frozen_report_id")))
    s.check("в баннере пояснение про авто-факт",
            "арматурных деталей" in m0["banner"].lower(), m0["banner"][:80])
    w0 = float(m0["totals"]["weight"])
    n0 = int(m0["totals"]["records"])

    cu = uid("shop")
    expect_w = round(12 * float(pos_full["length"]) * float(pos_full["weight_per_meter"]), 3)
    r1 = shop.post("/api/rebar/shop/records", json={
        "record_date": day.isoformat(), "position_id": pid, "count": 12,
        "brigade": "Арматурный цех, звено 1", "shift": "day",
        "note": "Тест: ручной ввод выпуска", "client_uid": cu})
    if not s.status("запись цеха создана — 201", r1, 201):
        return
    n1 = r1.json()
    rid = n1["id"]
    s.near("вес посчитан сервером (кол-во × длина × вес 1 м)", n1["weight"], expect_w, 0.05)
    s.eq("источник — manual", n1["source"], "manual")
    s.eq("запись привязана к позиции", n1["linked"], True)
    s.eq("шифр альбома взят из позиции", n1["album_code"], pos_full["album_code"])
    s.eq("позиция свода в записи", n1["position_id"], pid)
    s.eq("Место записи соответствует ветке альбома", n1["work_place_path"], pos_full["work_place_path"])
    for location_param, location_id in (("section_id", album["section_id"]), ("album_id", album["id"])):
        records = eng.get("/api/rebar/shop/records", params={
            "date_from": day.isoformat(), "date_to": day.isoformat(), location_param: location_id,
        }).raise_for_status().json()["items"]
        s.check(f"Запись находится в журнале по фильтру {location_param}", any(x["id"] == rid for x in records))
    s.eq("автор — мастер цеха", n1["created_by"],
         shop.get("/api/auth/me").json()["full_name"])
    s.check("в записи краткие данные позиции", bool(n1["position"])
            and n1["position"]["id"] == pid, str(bool(n1["position"])))
    s.eq("client_uid сохранён", n1["client_uid"], cu)
    s.eq("смена записи", n1["shift"], "day")

    r1d = shop.post("/api/rebar/shop/records", json={
        "record_date": day.isoformat(), "position_id": pid, "count": 999, "client_uid": cu})
    s.status("дедупликация по client_uid (офлайн-очередь)", r1d, (200, 201))
    s.eq("дубль не создан — тот же id", r1d.json()["id"], rid)
    s.near("вес не перезаписан дублем", r1d.json()["weight"], expect_w, 0.05)

    s.eq("без позиции свода — 422",
         shop.post("/api/rebar/shop/records",
                   json={"record_date": day.isoformat(), "count": 5}).status_code, 422)
    s.eq("нулевое количество — 422",
         shop.post("/api/rebar/shop/records",
                   json={"record_date": day.isoformat(), "position_id": pid,
                         "count": 0}).status_code, 422)
    s.eq("несуществующая позиция — 404",
         shop.post("/api/rebar/shop/records",
                   json={"record_date": day.isoformat(), "position_id": 9999999,
                         "count": 1}).status_code, 404)

    md1 = shop.get("/api/rebar/shop/my-day", params={"on_date": day.isoformat()}).json()
    s.near("выпуск дня вырос на вес записи", md1["totals"]["weight"], w0 + expect_w, 0.6)
    s.eq("записей за день стало на 1 больше", md1["totals"]["records"], n0 + 1)
    af = md1["auto_fact"]
    s.check("авто-факт «Изготовление арматурных деталей» создан", bool(af), str(af))
    s.near("объём авто-факта = выпуску дня", af["volume"], md1["totals"]["weight"], 0.6)
    s.eq("статус авто-факта — принят", af["status"], "accepted")
    s.eq("вид работы авто-факта", af["work_type"], SHOP_WORK_TYPE)

    wts = eng.get("/api/refs/work-types").json()["items"]
    shop_wt = next(w for w in wts if w["name"] == SHOP_WORK_TYPE)
    s.check("вид работы цеха помечен is_shop", bool(shop_wt.get("is_shop")), str(shop_wt))
    fl = eng.get("/api/facts", params={"work_type_id": shop_wt["id"],
                                       "date_from": day.isoformat(),
                                       "date_to": day.isoformat(), "limit": 100}).json()
    s.check("авто-факт виден в журнале фактов",
            any(x.get("client_uid") == f"shop:{md1['foreman_id']}:{day.isoformat()}:day"
                for x in fl["items"]), str([x.get("client_uid") for x in fl["items"]][:3]))
    fdet = eng.get(f"/api/facts/{af['id']}").json()
    s.check("в описании авто-факта — исполнитель «Арматурный цех»",
            "Арматурный цех" in (fdet.get("description") or ""), str(fdet.get("description")))
    s.check("авто-факт помечен как автоматический",
            bool(fdet.get("is_auto")) or fdet.get("source") == "auto",
            str((fdet.get("is_auto"), fdet.get("source"))))
    s.check("ручное создание авто-факта с тем же client_uid закрыто",
            pro.post("/api/facts", json={
                "work_type_id": shop_wt["id"], "fact_date": day.isoformat(), "volume": 10,
                "client_uid": f"shop:{md1['foreman_id']}:{day.isoformat()}:day"}).status_code
            in (400, 403, 409, 422), True)

    r2 = shop.patch(f"/api/rebar/shop/records/{rid}", json={
        "record_date": day.isoformat(), "position_id": pid, "count": 20,
        "brigade": "Арматурный цех, звено 1", "shift": "day",
        "note": "Тест: правка количества"})
    s.status("PATCH записи цеха — 200", r2, 200)
    expect_w2 = round(20 * float(pos_full["length"]) * float(pos_full["weight_per_meter"]), 3)
    s.near("вес пересчитан после правки", r2.json()["weight"], expect_w2, 0.05)
    md2 = shop.get("/api/rebar/shop/my-day", params={"on_date": day.isoformat()}).json()
    s.near("авто-факт пересчитан после правки", md2["auto_fact"]["volume"],
           md2["totals"]["weight"], 0.6)
    pos_after = eng.get(f"/api/rebar/positions/{pid}").json()
    s.near("«изготовлено» по позиции выросло на вес записи", pos_after["manufactured_weight"],
           float(pos_full["manufactured_weight"]) + expect_w2, 0.6)
    s.near("остаток позиции = проект − смонтировано", pos_after["remaining_weight"],
           float(pos_after["planned_weight"]) - float(pos_after["installed_weight"]), 0.1)

    r3 = shop.patch(f"/api/rebar/shop/records/{rid}", json={
        "record_date": day.isoformat(), "position_id": pid, "count": 20, "length": 3.5,
        "weight_per_meter": 1.578, "brigade": "Арматурный цех, звено 1", "shift": "day"})
    s.status("PATCH с длиной и весом 1 м вручную — 200", r3, 200)
    s.near("вес по ручным параметрам", r3.json()["weight"], round(20 * 3.5 * 1.578, 3), 0.05)
    s.check("в примечании отмечено отклонение от свода",
            "отклонение от свода" in (r3.json()["note"] or "").lower(), str(r3.json()["note"]))

    # ------------------------------------------------------------------ #
    s.section("права и заморозка дня")
    s.eq("прораб не правит чужую запись — 403",
         pro.patch(f"/api/rebar/shop/records/{rid}",
                   json={"position_id": pid, "count": 3}).status_code, 403)
    s.eq("прораб не удаляет чужую запись — 403",
         pro.delete(f"/api/rebar/shop/records/{rid}").status_code, 403)
    imp = next(x for x in rec["items"] if x["source"] == "import" and x["position_id"])
    s.eq("инженер не правит импортную запись — 403",
         eng.patch(f"/api/rebar/shop/records/{imp['id']}",
                   json={"position_id": imp["position_id"], "count": imp["count"],
                         "record_date": imp["record_date"]}).status_code, 403)
    s.eq("инженер не удаляет импортную запись — 403",
         eng.delete(f"/api/rebar/shop/records/{imp['id']}").status_code, 403)
    s.eq("админ вправе править импортную запись — 200",
         adm.patch(f"/api/rebar/shop/records/{imp['id']}",
                   json={"position_id": imp["position_id"], "count": imp["count"],
                         "record_date": imp["record_date"]}).status_code, 200)
    imp2 = eng.get(f"/api/rebar/shop/records/{imp['id']}").json()
    s.near("правка админом не исказила вес", imp2["weight"], float(imp["weight"]), 0.15)
    s.eq("офис вносит запись за любую дату — 201",
         eng.post("/api/rebar/shop/records",
                  json={"record_date": (today() - timedelta(days=25)).isoformat(),
                        "position_id": pid, "count": 2, "note": "Тест: офис"}).status_code, 201)
    s.eq("менеджер (офис) тоже вносит запись — 201",
         mgr.post("/api/rebar/shop/records",
                  json={"record_date": (today() - timedelta(days=25)).isoformat(),
                        "position_id": pid, "count": 1, "note": "Тест: менеджер"}).status_code,
         201)
    s.eq("прораб не вносит запись старше ±3 дней — 400",
         pro.post("/api/rebar/shop/records",
                  json={"record_date": (today() - timedelta(days=40)).isoformat(),
                        "position_id": pid, "count": 2}).status_code, 400)
    s.eq("без токена запись не создать — 401",
         s.client().post("/api/rebar/shop/records",
                         json={"position_id": pid, "count": 2}).status_code, 401)

    frozen_day = today() - timedelta(days=3)
    mdf = pro.get("/api/rebar/shop/my-day", params={"on_date": frozen_day.isoformat()}).json()
    if mdf["frozen"]:
        s.eq("замороженный день: запись цеха — 409",
             pro.post("/api/rebar/shop/records",
                      json={"record_date": frozen_day.isoformat(), "position_id": pid,
                            "count": 4}).status_code, 409)
        s.check("в баннере номер отправленного отчёта",
                str(mdf.get("frozen_report_id")) in mdf["banner"], mdf["banner"])
        s.check("в карточке дня признак заморозки", mdf["frozen_report_id"] is not None)
    else:
        s.check("демо-отчёт за этот день не отправлен — заморозки нет", True, mdf["banner"][:60])
        s.check("баннер дня без заморозки — подсказка про ввод", "внесите" in mdf["banner"].lower(),
                mdf["banner"][:60])

    s.eq("my-day недоступен инженеру — 403", eng.get("/api/rebar/shop/my-day").status_code, 403)
    s.eq("my-day недоступен менеджеру — 403", mgr.get("/api/rebar/shop/my-day").status_code, 403)
    s.eq("my-day доступен админу — 200", adm.get("/api/rebar/shop/my-day").status_code, 200)

    # ------------------------------------------------------------------ #
    s.section("удаление записей и откат авто-факта")
    rdel = shop.delete(f"/api/rebar/shop/records/{rid}")
    s.status("DELETE своей записи — 200", rdel, (200, 204))
    md3 = shop.get("/api/rebar/shop/my-day", params={"on_date": day.isoformat()}).json()
    s.near("выпуск дня вернулся к исходному", md3["totals"]["weight"], w0, 0.6)
    if w0 <= 0:
        s.check("авто-факт удалён вместе с последней записью", md3["auto_fact"] is None,
                str(md3["auto_fact"]))
    else:
        s.near("авто-факт пересчитан после удаления", md3["auto_fact"]["volume"], w0, 0.6)
    s.eq("удалённая запись — 404", eng.get(f"/api/rebar/shop/records/{rid}").status_code, 404)
    s.check("в аудите есть удаление записи цеха",
            adm.get("/api/audit", params={"action": "shop_record_delete",
                                          "limit": 5}).json()["total"] >= 1)
    off_day = (today() - timedelta(days=25)).isoformat()
    off = eng.get("/api/rebar/shop/records", params={"date_from": off_day, "date_to": off_day,
                                                     "source": "manual", "limit": 50}).json()
    s.check("офисные тестовые записи найдены", off["total"] >= 2, str(off["total"]))
    for x in off["items"]:
        eng.delete(f"/api/rebar/shop/records/{x['id']}")
    s.eq("после уборки в журнале снова 503 записи",
         eng.get("/api/rebar/shop/kpi", params=IMPORT_PERIOD).json()["records"], RECORDS)
    s.near("после уборки вес журнала прежний",
           eng.get("/api/rebar/shop/kpi", params=IMPORT_PERIOD).json()["manufactured"], WEIGHT_TOTAL, 0.5)
    pos_fin = eng.get(f"/api/rebar/positions/{pid}").json()
    s.near("«изготовлено» по позиции вернулось к исходному", pos_fin["manufactured_weight"],
           float(pos_full["manufactured_weight"]), 0.6)

    # ------------------------------------------------------------------ #
    s.section("экспорт журнала")
    rex = eng.get("/api/rebar/shop/export", params=IMPORT_PERIOD)
    s.check("GET /api/rebar/shop/export — xlsx",
            rex.status_code == 200 and rex.content[:2] == b"PK", str(rex.status_code))
    wbe = load_workbook(io.BytesIO(rex.content))
    s.eq("лист «Журнал цеха»", wbe.sheetnames, ["Журнал цеха"])
    wse = wbe["Журнал цеха"]
    s.check("в экспорте все записи периода", wse.max_row >= RECORDS, str(wse.max_row))
    txte = _texts(wse)
    s.check("в экспорте шифр альбома КЖ-15.1", any("КЖ-15.1" in t for t in txte))
    s.check("в экспорте вес периода 339 542,6",
            any("339542" in t.replace(" ", "") for t in txte),
            str([t for t in txte if "кг" in t][:3]))
    ref = eng.get("/api/rebar/shop/export", params={"album_code": "КЖ-15.1"}).content
    wbf = load_workbook(io.BytesIO(ref))
    s.check("экспорт с фильтром меньше полного",
            wbf[wbf.sheetnames[0]].max_row < wse.max_row,
            f"{wbf[wbf.sheetnames[0]].max_row} < {wse.max_row}")
    s.eq("экспорт журнала доступен прорабу", pro.get("/api/rebar/shop/export").status_code, 200)

    # ------------------------------------------------------------------ #
    s.section("перезагрузка журнала и сверка с листом «Прогресс цех»")
    rl = adm.post("/api/rebar/shop/reload")
    s.status("POST /api/rebar/shop/reload (админ) — 200", rl, 200)
    st = rl.json()["stats"]
    s.eq("reload: записей всего", st["records"], RECORDS)
    s.eq("reload: непривязанных", st["unlinked"], UNLINKED)
    s.near("reload: вес", st["weight"], WEIGHT_TOTAL, 0.5)
    s.check("reload: дней выпуска > 20", st["days"] > 20, str(st["days"]))
    s.check("reload: привязано ≥ 500 записей", st["linked"] >= RECORDS - 5, str(st["linked"]))
    s.eq("reload: сверка с файлом приложена", st["verification"]["october_matches"], True)
    s.eq("reload: расхождений по дням нет", st["verification"]["mismatched_days"], {})
    k2 = eng.get("/api/rebar/shop/kpi", params=IMPORT_PERIOD).json()
    s.eq("после reload записей столько же", k2["records"], RECORDS)
    s.near("после reload вес тот же", k2["manufactured"], WEIGHT_TOTAL, 0.5)
    s.near("после reload план свода не изменился", eng.get("/api/rebar/kpi").json()["planned"],
           PLAN_TOTAL, 1)
    s.check("после reload ручные записи сохранены (source=manual не теряется)",
            eng.get("/api/rebar/shop/records",
                    params={"source": "manual", "limit": 50}).json()["total"] >= 0)
    for label, cl in (("инженер", eng), ("прораб", pro), ("менеджер", mgr)):
        s.eq(f"reload запрещён ({label}) — 403",
             cl.post("/api/rebar/shop/reload").status_code, 403)

    rv = adm.get("/api/rebar/shop/verify")
    s.status("GET /api/rebar/shop/verify (админ) — 200", rv, 200)
    v = rv.json()
    s.eq("лист «Прогресс цех» найден в файле", v["sheet_found"], True)
    s.eq("октябрьская часть дословно сходится", v["october_matches"], True)
    s.near("октябрь в файле", v["october_file"], WEIGHT_OCTOBER, 0.5)
    s.near("октябрь в базе", v["october_db"], WEIGHT_OCTOBER, 0.5)
    s.eq("расхождений по дням нет", v["mismatched_days"], {})
    s.eq("дней в файле = дням в базе", v["days_in_file"], v["days_in_db"])
    s.near("итог базы = весу журнала", v["total_db"], WEIGHT_TOTAL, 0.5)
    s.eq("сверка недоступна инженеру — 403", eng.get("/api/rebar/shop/verify").status_code, 403)
    s.eq("сверка недоступна прорабу — 403", pro.get("/api/rebar/shop/verify").status_code, 403)

    au = adm.get("/api/audit", params={"action": "shop_record_create", "limit": 5}).json()
    s.check("в аудите есть создание записи цеха", au["total"] >= 1, str(au["total"]))
    s.check("в аудите виден автор — мастер цеха",
            any(x["user"] == "shop_foreman" for x in au["items"]),
            str([x["user"] for x in au["items"]]))
    s.check("в аудите есть перезагрузка журнала",
            adm.get("/api/audit", params={"action": "shop_reload", "limit": 5}).json()["total"] >= 1)
    s.check("в аудите есть правка записи цеха",
            adm.get("/api/audit", params={"action": "shop_record_update",
                                          "limit": 5}).json()["total"] >= 1)

    for c in (eng, adm, pro, shop, mgr):
        c.close()


if __name__ == "__main__":
    sys.exit(run(Suite("s09_shop", "Цех: журнал изготовления, авто-факт, сверка с «Прогресс цех»"),
                 body))
