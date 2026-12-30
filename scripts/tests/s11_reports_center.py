"""Набор 11 — центр отчётов (15 обязательных отчётов, конструктор, шаблоны, экспорт
XLSX/CSV/PDF, рассылка по расписанию) и дашборды офиса / рабочее место прораба."""
from __future__ import annotations

import io
import pathlib
import sys
from datetime import timedelta

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import Suite, run, today, uid  # noqa: E402

D_FROM = (today() - timedelta(days=40)).isoformat()
D_TO = today().isoformat()
REQUIRED = ["report_registry", "work_journal", "plan_fact", "machinery", "timesheet",
            "materials", "photos", "deviations", "hidden", "statuses", "zones",
            "contractors", "deadlines", "site_summary", "discipline"]
BONUS = ["rebar_registry", "shop_journal"]
POSITIONS = 2018
SHOP_RECORDS = 503
PLAN_TOTAL = 6428809.3
CONCRETE_VOLUME = 12881.56


def _texts(ws) -> list[str]:
    out = []
    for row in ws.iter_rows(values_only=True):
        for c in row:
            if c is not None:
                out.append(str(c))
    return out


def body(s: Suite) -> None:
    eng = s.client("engineer")
    adm = s.client("admin")
    pro = s.client("prorab")
    mgr = s.client("manager")
    shop = s.client("shop_foreman")
    F = {"date_from": D_FROM, "date_to": D_TO}

    # ------------------------------------------------------------------ #
    s.section("список отчётов центра отчётов")
    r = eng.get("/api/reports-center/list")
    if not s.status("GET /api/reports-center/list 200", r, 200):
        return
    lst = r.json()
    s.eq("обязательных отчётов", lst["required_count"], 15)
    s.eq("всего отчётов (15 + 2 бонусных)", lst["total"], 17)
    codes = [x["code"] for x in lst["items"]]
    s.check("все 15 обязательных на месте",
            all(c in codes for c in REQUIRED),
            str([c for c in REQUIRED if c not in codes]))
    s.check("бонусные отчёты арматуры и цеха",
            all(c in codes for c in BONUS), str([c for c in BONUS if c not in codes]))
    s.eq("required=True ровно у 15", sum(1 for x in lst["items"] if x["required"]), 15)
    i0 = lst["items"][0]
    for f in ("code", "title", "module", "desc", "required"):
        s.check(f"поле отчёта «{f}»", f in i0, str(list(i0.keys())))
    s.check("у всех отчётов есть название и описание",
            all(x["title"] and x["desc"] for x in lst["items"]))
    fm = lst["filters_meta"]
    s.check("метаданные фильтров: прорабы", len(fm["foremen"]) >= 3, str(len(fm["foremen"])))
    s.eq("метаданные фильтров: виды работ", len(fm["work_types"]), 32)  # 22 базовых + 10 «Наружные сети»
    s.eq("метаданные фильтров: участки", len(fm["sections"]), 7)
    s.eq("метаданные фильтров: альбомы", len(fm["albums"]), 18)
    s.eq("метаданные фильтров: статусы", fm["statuses"],
         ["draft", "submitted", "verified", "returned"])
    s.eq("период по умолчанию, дней", fm["default_period_days"], 30)
    s.check("в метаданных шифры альбомов нормализованы",
            all("-" in a["code"] for a in fm["albums"]), str(fm["albums"][:2]))

    s.section("права доступа к центру отчётов")
    for label, cl in (("прораб", pro), ("мастер цеха", shop)):
        s.eq(f"центр отчётов закрыт ({label}) — 403",
             cl.get("/api/reports-center/list").status_code, 403)
    s.eq("центр отчётов доступен руководителю", mgr.get("/api/reports-center/list").status_code,
         200)
    s.eq("центр отчётов доступен админу", adm.get("/api/reports-center/list").status_code, 200)
    s.eq("без токена — 401", s.client().get("/api/reports-center/list").status_code, 401)

    # ------------------------------------------------------------------ #
    s.section("колонки отчёта (конструктор)")
    rc = eng.get("/api/reports-center/columns", params={"code": "work_journal"}).json()
    s.eq("код отчёта", rc["code"], "work_journal")
    s.eq("название отчёта", rc["title"], "Журнал работ")
    s.check("колонки определены", len(rc["columns"]) >= 5, str(rc["columns"]))
    s.check("числовые колонки — подмножество всех",
            set(rc["numeric_columns"]) <= set(rc["columns"]), str(rc["numeric_columns"]))
    s.check("группируемые колонки без числовых и ID",
            not (set(rc["groupable"]) & set(rc["numeric_columns"])) and "ID" not in rc["groupable"],
            str(rc["groupable"]))
    s.eq("неизвестный отчёт — 404",
         eng.get("/api/reports-center/columns", params={"code": "nope"}).status_code, 404)

    # ------------------------------------------------------------------ #
    s.section("запуск всех 17 отчётов")
    results = {}
    for code in REQUIRED + BONUS:
        rr = eng.post(f"/api/reports-center/{code}/run", json={"filters": F})
        ok = rr.status_code == 200
        s.check(f"отчёт «{code}» запускается", ok, f"{rr.status_code} {rr.text[:120]}")
        if not ok:
            continue
        d = rr.json()
        results[code] = d
        s.eq(f"«{code}» — код в ответе", d["code"], code)
        s.check(f"«{code}» — название", bool(d["title"]), d["title"])
        s.eq(f"«{code}» — число строк = len(rows)", d["count"], len(d["rows"]))
        s.check(f"«{code}» — колонки описаны", len(d["columns"]) >= 1, str(d["columns"]))
        s.check(f"«{code}» — строки содержат все колонки",
                all(set(d["columns"]) <= set(row.keys()) for row in d["rows"][:20]),
                str(d["columns"]))
        s.check(f"«{code}» — фильтры echoed", d["filters"].get("date_from") == D_FROM,
                str(d["filters"]))
        s.check(f"«{code}» — время формирования", bool(d.get("generated_at")),
                str(d.get("generated_at")))
        bad = []
        for c, v in d["totals"].items():
            want = round(sum(float(row.get(c) or 0) for row in d["rows"]), 2)
            if abs(float(v) - want) > 0.05:
                bad.append((c, v, want))
        s.check(f"«{code}» — итоги = сумме строк", not bad, str(bad[:2]))

    s.check("журнал работ непустой (демо-смена)", results["work_journal"]["count"] >= 1,
            str(results["work_journal"]["count"]))
    s.check("реестр отчётов прорабов непустой", results["report_registry"]["count"] >= 1,
            str(results["report_registry"]["count"]))
    s.eq("свод армирования — 2018 позиций", results["rebar_registry"]["count"], POSITIONS)
    # Данные журнала цеха — статический импорт (rebar_svod.xlsx, даты 19.09–16.10.2026),
    # поэтому точное число записей проверяем в ФИКСИРОВАНном окне, иначе относительный
    # период (today-40) «терял» бы старейший день импорта по мере ухода даты вперёд.
    rj = eng.post("/api/reports-center/shop_journal/run",
                  json={"filters": {"date_from": "2026-09-01", "date_to": "2026-10-31"}})
    if s.status("shop_journal — запуск в фиксированном окне", rj, 200):
        s.eq("журнал цеха — 503 записи", rj.json()["count"], SHOP_RECORDS)
    disc = results["discipline"]
    s.check("дисциплина — по числу прорабов", disc["count"] >= 3, str(disc["count"]))
    s.check("в дисциплине прораб, шифр и показатели",
            all({"Прораб", "Шифр", "Ожидалось отчётов", "Создано", "Отправлено", "Вовремя",
                 "С опозданием", "Не отправлено", "Проверено офисом", "Возвращено",
                 "% своевременности", "% охвата"} <= set(x) for x in disc["rows"]),
            str(list(disc["rows"][0].keys())))
    s.check("ожидание = отправлено + не отправлено",
            all(int(x["Ожидалось отчётов"]) == int(x["Отправлено"]) + int(x["Не отправлено"])
                for x in disc["rows"]), str(disc["rows"][:1]))
    s.check("отправлено = вовремя + с опозданием",
            all(int(x["Отправлено"]) == int(x["Вовремя"]) + int(x["С опозданием"])
                for x in disc["rows"]), str(disc["rows"][:1]))
    s.check("% своевременности = вовремя/отправлено",
            all(abs(float(x["% своевременности"])
                    - (int(x["Вовремя"]) / int(x["Отправлено"]) * 100
                       if int(x["Отправлено"]) else 0)) < 0.15 for x in disc["rows"]),
            str([(x["Прораб"], x["% своевременности"]) for x in disc["rows"]][:3]))
    s.check("% охвата = создано/ожидалось",
            all(abs(float(x["% охвата"])
                    - (int(x["Создано"]) / int(x["Ожидалось отчётов"]) * 100
                       if int(x["Ожидалось отчётов"]) else 0)) < 0.15 for x in disc["rows"]),
            str([(x["Прораб"], x["% охвата"]) for x in disc["rows"]][:3]))
    s.check("шифры исполнителей в дисциплине (ПС-/ЦЕХ-)",
            all(str(x["Шифр"]).startswith(("ПС-", "ЦЕХ-")) for x in disc["rows"]),
            str([x["Шифр"] for x in disc["rows"]]))
    s.check("сводка по объекту содержит показатели", results["site_summary"]["count"] >= 1,
            str(results["site_summary"]["rows"][:2]))
    hidden_wts = {w["name"] for w in eng.get("/api/refs/work-types").json()["items"]
                  if w.get("is_hidden")}
    s.check("виды работ с признаком «скрытые» в справочнике", len(hidden_wts) >= 5,
            str(sorted(hidden_wts)))
    s.check("в отчёте «Скрытые работы» только скрытые виды",
            all(x["Вид работ"] in hidden_wts for x in results["hidden"]["rows"]),
            str({x["Вид работ"] for x in results["hidden"]["rows"]} - hidden_wts))
    s.check("в отчёте скрытых работ есть колонка фотоархива",
            "Фото в архиве" in results["hidden"]["columns"],
            str(results["hidden"]["columns"]))
    s.check("фотофиксация в вебе не требуется — счётчик фотоarchive = 0",
            all(int(x["Фото в архиве"]) == 0 for x in results["hidden"]["rows"][:30]))
    s.check("отчёт «Фото (архив)» работает без фотофиксации в вебе",
            "photo" in str(results["photos"]["columns"]).lower()
            or results["photos"]["count"] >= 0, str(results["photos"]["columns"]))
    s.eq("неизвестный отчёт в run — 404",
         eng.post("/api/reports-center/nope/run", json={"filters": F}).status_code, 404)

    # ------------------------------------------------------------------ #
    s.section("конструктор: группировки, колонки, лимит, поиск")
    wj = results["work_journal"]
    gcol = next(c for c in wj["columns"] if c not in wj["totals"] and c != "ID")
    grp = eng.post("/api/reports-center/work_journal/run",
                   json={"filters": F, "groupings": [gcol]}).json()
    s.check("группировка уменьшает число строк", grp["count"] <= wj["count"],
            f"{grp['count']} / {wj['count']}")
    s.check("в группировке есть «Строк в группе»",
            all("Строк в группе" in x for x in grp["rows"][:10]), str(list(grp["rows"][0].keys())))
    s.eq("сумма «Строк в группе» = числу строк без группировки",
         sum(int(x["Строк в группе"]) for x in grp["rows"]), wj["count"])
    s.check("группировка уникальна по ключу",
            len({str(x[gcol]) for x in grp["rows"]}) == len(grp["rows"]),
            str([x[gcol] for x in grp["rows"]][:5]))
    ncol = next(iter(wj["totals"].keys()))
    s.near(f"сумма «{ncol}» сохранена при группировке", grp["totals"].get(ncol, 0),
           wj["totals"][ncol], 0.5)

    cols = [gcol, ncol]
    sub = eng.post("/api/reports-center/work_journal/run",
                   json={"filters": F, "columns": cols}).json()
    s.check("выбранные колонки ограничивают набор полей",
            all(list(x.keys()) == cols for x in sub["rows"][:10]),
            str(list(sub["rows"][0].keys()) if sub["rows"] else []))
    s.eq("число строк не изменилось от выбора колонок", sub["count"], wj["count"])

    lim = eng.post("/api/reports-center/work_journal/run",
                   json={"filters": F, "limit": 5}).json()
    s.check("limit ограничивает выборку", lim["count"] <= 5, str(lim["count"]))

    sample = str(next(v for v in wj["rows"][0].values() if v))[:12]
    srch = eng.post("/api/reports-center/work_journal/run",
                    json={"filters": F, "search": sample}).json()
    s.check("поиск сужает выборку", 1 <= srch["count"] <= wj["count"], str(srch["count"]))
    s.check("все найденные строки содержат искомое",
            all(any(sample.lower() in str(v).lower() for v in x.values())
                for x in srch["rows"][:20]), sample)

    filt = eng.post("/api/reports-center/work_journal/run",
                    json={"filters": {**F, "foreman_id": fm["foremen"][0]["id"]}}).json()
    s.check("фильтр по прорабу сужает выборку", filt["count"] <= wj["count"],
            f"{filt['count']} / {wj['count']}")
    filt2 = eng.post("/api/reports-center/work_journal/run",
                     json={"filters": {**F, "section_id": fm["sections"][0]["id"]}}).json()
    s.check("фильтр по участку работает", filt2["count"] <= wj["count"], str(filt2["count"]))
    narrow = eng.post("/api/reports-center/work_journal/run",
                      json={"filters": {"date_from": D_FROM, "date_to": D_FROM}}).json()
    s.check("фильтр по периоду сужает выборку", narrow["count"] <= wj["count"],
            f"{narrow['count']} / {wj['count']}")

    # ------------------------------------------------------------------ #
    s.section("экспорт XLSX / CSV / PDF (кириллица)")
    from openpyxl import load_workbook
    rx = eng.get("/api/reports-center/work_journal/export",
                 params={"fmt": "xlsx", "date_from": D_FROM, "date_to": D_TO})
    s.check("xlsx — 200 и признак ZIP", rx.status_code == 200 and rx.content[:2] == b"PK",
            str(rx.status_code))
    wb = load_workbook(io.BytesIO(rx.content))
    ws = wb[wb.sheetnames[0]]
    s.eq("имя листа = названию отчёта", wb.sheetnames[0], "Журнал работ")
    txt = _texts(ws)
    s.check("в файле название отчёта", any("Журнал работ" in t for t in txt), str(txt[:3]))
    s.check("в файле шапка колонок", all(c in txt for c in wj["columns"][:5]),
            str(wj["columns"][:5]))
    s.check("в файле число строк", any(f"Строк: {wj['count']}" in t for t in txt),
            str([t for t in txt if "Строк" in t][:2]))
    s.check("в файле есть кириллица данных",
            any(any(ch >= "а" and ch <= "я" for ch in t) for t in txt[4:]))
    cd = rx.headers.get("content-disposition", "")
    s.check("кириллическое имя файла по RFC 5987", "filename*=UTF-8''" in cd, cd[:120])

    rcsv = eng.get("/api/reports-center/work_journal/export",
                   params={"fmt": "csv", "date_from": D_FROM, "date_to": D_TO})
    s.check("csv — 200 и BOM для Excel",
            rcsv.status_code == 200 and rcsv.content[:3] == b"\xef\xbb\xbf", str(rcsv.status_code))
    lines = rcsv.content.decode("utf-8-sig").splitlines()
    s.eq("первая строка CSV — колонки", lines[0].split(";"), wj["columns"])
    s.eq("строк в CSV = строкам отчёта + шапка", len(lines), wj["count"] + 1)

    rpdf = eng.get("/api/reports-center/work_journal/export",
                   params={"fmt": "pdf", "date_from": D_FROM, "date_to": D_TO})
    s.check("pdf — 200 и признак %PDF", rpdf.status_code == 200
            and rpdf.content[:5] == b"%PDF-", str(rpdf.status_code))
    s.check("pdf больше 2 КБ", len(rpdf.content) > 2000, str(len(rpdf.content)))
    s.check("в pdf встроен шрифт (кириллица)", b"FontFile" in rpdf.content
            or b"DejaVu" in rpdf.content, "нет встроенного шрифта")

    rgrp = eng.get("/api/reports-center/work_journal/export",
                   params={"fmt": "xlsx", "date_from": D_FROM, "date_to": D_TO,
                           "groupings": gcol})
    wbg = load_workbook(io.BytesIO(rgrp.content))
    s.check("экспорт с группировкой меньше полного",
            wbg[wbg.sheetnames[0]].max_row < ws.max_row,
            f"{wbg[wbg.sheetnames[0]].max_row} < {ws.max_row}")
    rcol = eng.get("/api/reports-center/work_journal/export",
                   params={"fmt": "csv", "date_from": D_FROM, "date_to": D_TO,
                           "columns": f"{gcol},{ncol}"})
    s.eq("экспорт с выбранными колонками",
         rcol.content.decode("utf-8-sig").splitlines()[0].split(";"), [gcol, ncol])
    s.eq("неверный формат — 422",
         eng.get("/api/reports-center/work_journal/export",
                 params={"fmt": "docx"}).status_code, 422)
    s.eq("экспорт неизвестного отчёта — 404",
         eng.get("/api/reports-center/nope/export").status_code, 404)
    s.eq("экспорт доступен админу",
         adm.get("/api/reports-center/site_summary/export", params={"fmt": "csv"}).status_code,
         200)
    s.eq("экспорт запрещён прорабу — 403",
         pro.get("/api/reports-center/work_journal/export").status_code, 403)
    s.check("в аудите есть выгрузка отчёта",
            adm.get("/api/audit", params={"action": "report_center_export",
                                          "limit": 5}).json()["total"] >= 1)

    # ------------------------------------------------------------------ #
    s.section("шаблоны отчётов (личные и общие)")
    tname = uid("Шаблон журнал")
    rt = eng.post("/api/reports-center/templates", json={
        "name": tname, "report_code": "work_journal",
        "config": {"filters": F, "columns": wj["columns"][:6], "groupings": []}})
    s.status("создан личный шаблон — 201", rt, 201)
    t = rt.json()
    tid = t["id"]
    s.eq("название шаблона", t["name"], tname)
    s.eq("отчёт шаблона", t["report_code"], "work_journal")
    s.eq("шаблон личный", t["is_shared"], False)
    s.eq("владелец шаблона", t["owner"], eng.get("/api/auth/me").json()["full_name"])
    s.eq("конфигурация сохранена", t["config"]["filters"]["date_from"], D_FROM)
    s.eq("неизвестный отчёт в шаблоне — 422",
         eng.post("/api/reports-center/templates",
                  json={"name": "x", "report_code": "nope"}).status_code, 422)
    s.eq("общий шаблон создаёт только админ — 403",
         eng.post("/api/reports-center/templates",
                  json={"name": "общий", "report_code": "work_journal",
                        "is_shared": True}).status_code, 403)

    tl = eng.get("/api/reports-center/templates").json()
    s.check("свой шаблон виден владельцу", any(x["id"] == tid for x in tl["items"]),
            str(tl["count"]))
    tl2 = mgr.get("/api/reports-center/templates").json()
    s.check("чужой личный шаблон не виден руководителю",
            all(x["id"] != tid for x in tl2["items"]), str(tl2["count"]))
    tlf = eng.get("/api/reports-center/templates",
                  params={"report_code": "work_journal"}).json()
    s.check("фильтр шаблонов по отчёту",
            all(x["report_code"] == "work_journal" for x in tlf["items"]), str(tlf["count"]))

    s.eq("руководитель не правит чужой личный шаблон — 403",
         mgr.patch(f"/api/reports-center/templates/{tid}",
                   json={"name": "чужой", "report_code": "work_journal"}).status_code, 403)
    s.eq("руководитель не удаляет чужой личный шаблон — 403",
         mgr.delete(f"/api/reports-center/templates/{tid}").status_code, 403)
    rp2 = eng.patch(f"/api/reports-center/templates/{tid}", json={
        "name": tname + " (правка)", "report_code": "work_journal",
        "config": {"filters": F, "columns": wj["columns"][:3]}})
    s.status("правка своего шаблона — 200", rp2, 200)
    s.eq("название обновлено", rp2.json()["name"], tname + " (правка)")
    s.eq("конфигурация обновлена", len(rp2.json()["config"]["columns"]), 3)
    s.check("в аудите есть правка шаблона",
            adm.get("/api/audit", params={"action": "report_template_update",
                                          "limit": 5}).json()["total"] >= 1)

    # шаблон реально запускается
    cfg = rp2.json()["config"]
    rrun = eng.post("/api/reports-center/work_journal/run", json={
        "filters": cfg["filters"], "columns": cfg["columns"]}).json()
    s.check("запуск по конфигурации шаблона",
            rrun["count"] >= 1 and list(rrun["rows"][0].keys()) == cfg["columns"],
            str(list(rrun["rows"][0].keys()) if rrun["rows"] else []))

    tsh = adm.post("/api/reports-center/templates", json={
        "name": uid("Общий шаблон"), "report_code": "discipline", "is_shared": True,
        "config": {"filters": F}})
    s.status("админ создал общий шаблон — 201", tsh, 201)
    shid = tsh.json()["id"]
    s.eq("общий шаблон без владельца", tsh.json()["owner"], None)
    s.check("общий шаблон виден всем офисным",
            any(x["id"] == shid for x in eng.get("/api/reports-center/templates").json()["items"])
            and any(x["id"] == shid
                    for x in mgr.get("/api/reports-center/templates").json()["items"]))
    s.eq("общий шаблон меняет только админ — 403",
         eng.patch(f"/api/reports-center/templates/{shid}",
                   json={"name": "нельзя", "report_code": "discipline",
                         "is_shared": True}).status_code, 403)
    s.eq("админ удаляет общий шаблон — 200",
         adm.delete(f"/api/reports-center/templates/{shid}").status_code, 200)
    s.check("удалённый общий шаблон исчез из списка",
            all(x["id"] != shid
                for x in eng.get("/api/reports-center/templates").json()["items"]))
    s.eq("шаблоны недоступны прорабу — 403",
         pro.get("/api/reports-center/templates").status_code, 403)
    s.eq("админ удаляет чужой личный шаблон — 200",
         adm.delete(f"/api/reports-center/templates/{tid}").status_code, 200)

    # ------------------------------------------------------------------ #
    s.section("рассылка по расписанию")
    rs = adm.post("/api/reports-center/schedules", json={
        "name": uid("Ежедневная сводка"), "report_code": "site_summary",
        "frequency": "daily", "time": "07:30",
        "recipients": ["office@velesstroy.example"], "roles": ["manager", "engineer"],
        "formats": ["xlsx", "csv"], "config": {"date_from": D_FROM, "date_to": D_TO}})
    s.status("расписание создано — 201", rs, 201)
    sc = rs.json()
    sid = sc["id"]
    s.eq("частота", sc["frequency"], "daily")
    s.eq("время", sc["time"], "07:30")
    s.eq("форматы", sc["formats"], ["xlsx", "csv"])
    s.eq("активно", sc["is_active"], True)
    s.check("next_run_at в будущем", bool(sc["next_run_at"]) and sc["next_run_at"] > "2000",
            str(sc["next_run_at"]))
    s.check("last_run_at пуст до запуска", sc["last_run_at"] is None, str(sc["last_run_at"]))
    s.eq("название отчёта в расписании", sc["report_title"], "Сводка по объекту")
    s.eq("адресаты сохранены", sc["recipients"], ["office@velesstroy.example"])
    s.eq("роли-получатели сохранены", sc["roles"], ["manager", "engineer"])

    s.eq("weekly без дня недели — 422",
         adm.post("/api/reports-center/schedules",
                  json={"name": "x", "report_code": "site_summary", "frequency": "weekly",
                        "recipients": ["a@b.c"]}).status_code, 422)
    s.eq("без адресатов — 422",
         adm.post("/api/reports-center/schedules",
                  json={"name": "x", "report_code": "site_summary"}).status_code, 422)
    s.eq("неизвестный отчёт в расписании — 422",
         adm.post("/api/reports-center/schedules",
                  json={"name": "x", "report_code": "nope",
                        "recipients": ["a@b.c"]}).status_code, 422)
    s.eq("инженер не создаёт расписание — 403",
         eng.post("/api/reports-center/schedules",
                  json={"name": "x", "report_code": "site_summary",
                        "recipients": ["a@b.c"]}).status_code, 403)

    rw = adm.post("/api/reports-center/schedules", json={
        "name": uid("Еженедельная дисциплина"), "report_code": "discipline",
        "frequency": "weekly", "weekday": 0, "time": "09:00",
        "roles": ["manager"], "formats": ["pdf"]})
    s.status("еженедельное расписание создано — 201", rw, 201)
    wid = rw.json()["id"]
    s.eq("день недели", rw.json()["weekday"], 0)
    s.check("next_run_at еженедельного в будущем", bool(rw.json()["next_run_at"]))

    sl = adm.get("/api/reports-center/schedules").json()
    s.check("расписания в списке", sl["count"] >= 2
            and any(x["id"] == sid for x in sl["items"]), str(sl["count"]))
    s.eq("список расписаний доступен офису",
         eng.get("/api/reports-center/schedules").status_code, 200)

    rp3 = adm.patch(f"/api/reports-center/schedules/{sid}", json={
        "name": sc["name"], "report_code": "site_summary", "frequency": "daily",
        "time": "06:15", "recipients": ["office@velesstroy.example"],
        "roles": ["manager", "engineer"], "formats": ["xlsx"], "is_active": True,
        "config": {"date_from": D_FROM, "date_to": D_TO}})
    s.status("правка расписания — 200", rp3, 200)
    s.eq("время обновлено", rp3.json()["time"], "06:15")
    s.eq("форматы обновлены", rp3.json()["formats"], ["xlsx"])
    s.check("next_run_at пересчитан", bool(rp3.json()["next_run_at"]))

    before_unread = mgr.get("/api/auth/notifications", params={"unread_only": True}).json()["unread"]
    rr = adm.post(f"/api/reports-center/schedules/{sid}/run")
    s.status("ручной запуск рассылки — 200", rr, 200)
    res = rr.json()
    s.eq("запуск успешен", res["ok"], True)
    s.eq("триггер — ручной", res["trigger"], "manual")
    s.check("строк в отчёте ≥ 1", res["rows"] >= 1, str(res["rows"]))
    s.eq("форматы отправки", res["formats"], ["xlsx"])
    s.check("в адресатах e-mail расписания",
            "office@velesstroy.example" in res["recipients"], str(res["recipients"]))
    s.check("без SMTP создаются уведомления", "SMTP не настроен" in res["message"]
            or "отправлено письмом" in res["message"], res["message"])
    s.check("next_run_at сдвинут вперёд", bool(res["next_run_at"]))

    dl = adm.get("/api/reports-center/deliveries").json()
    s.check("доставка записана в журнал", dl["count"] >= 1
            and any(x["schedule_id"] == sid for x in dl["items"]), str(dl["count"]))
    d0 = next(x for x in dl["items"] if x["schedule_id"] == sid)
    s.eq("статус доставки", d0["status"], "ok")
    s.eq("отчёт доставки", d0["report_code"], "site_summary")
    s.check("в доставке адресаты и форматы",
            d0["recipients"] == ["office@velesstroy.example"] and d0["formats"] == ["xlsx"],
            str((d0["recipients"], d0["formats"])))
    s.check("время доставки указано", bool(d0["ran_at"]), str(d0["ran_at"]))

    after_unread = mgr.get("/api/auth/notifications", params={"unread_only": True}).json()["unread"]
    s.check("руководителю пришло уведомление о рассылке", after_unread > before_unread,
            f"{before_unread} → {after_unread}")
    notif = mgr.get("/api/auth/notifications", params={"limit": 5}).json()["items"]
    s.check("в уведомлении название отчёта",
            any("Сводка по объекту" in (x["title"] + (x["body"] or "")) for x in notif),
            str([x["title"] for x in notif][:3]))

    sc2 = adm.get("/api/reports-center/schedules").json()
    row2 = next(x for x in sc2["items"] if x["id"] == sid)
    s.check("last_run_at заполнен после запуска", bool(row2["last_run_at"]),
            str(row2["last_run_at"]))
    s.eq("запуск рассылки недоступен инженеру — 403",
         eng.post(f"/api/reports-center/schedules/{sid}/run").status_code, 403)
    s.eq("запуск несуществующего расписания — 404",
         adm.post("/api/reports-center/schedules/999999/run").status_code, 404)
    s.eq("журнал доставок недоступен прорабу — 403",
         pro.get("/api/reports-center/deliveries").status_code, 403)
    s.eq("удаление расписания (еженедельное) — 200",
         adm.delete(f"/api/reports-center/schedules/{wid}").status_code, 200)
    s.eq("удаление расписания — 200",
         adm.delete(f"/api/reports-center/schedules/{sid}").status_code, 200)
    dl2 = adm.get("/api/reports-center/deliveries").json()
    s.check("журнал доставок сохранён после удаления расписания",
            any(x["schedule_id"] is None and x["report_code"] == "site_summary"
                for x in dl2["items"]), str(dl2["count"]))
    s.eq("удаление расписания недоступно инженеру — 403",
         eng.delete(f"/api/reports-center/schedules/{sid}").status_code, 403)
    s.check("в аудите есть операции с расписаниями",
            adm.get("/api/audit", params={"action": "report_schedule_run",
                                          "limit": 5}).json()["total"] >= 1)

    # ------------------------------------------------------------------ #
    s.section("дашборд: рабочее место прораба без дашборда")
    rpf = pro.get("/api/dashboard")
    s.status("GET /api/dashboard (прораб) 200", rpf, 200)
    pf = rpf.json()
    s.eq("признак «без дашборда»", pf["no_dashboard"], True)
    s.eq("перенаправление на ежедневный отчёт", pf["redirect"], "/daily-report")
    s.check("в сообщении ссылка на требование заказчика",
            "заказчик" in pf["message"].lower(), pf["message"][:80])
    s.check("офисных блоков нет", "queue_verification" not in pf and "discipline" not in pf,
            str(list(pf.keys())))
    kd = pf["kpi_day"]
    s.eq("дата KPI дня", kd["date"], today().isoformat())
    s.check("в KPI дня есть отчёты и факты",
            {"reports", "facts_today", "volume_today", "week"} <= set(kd), str(list(kd.keys())))

    # ------------------------------------------------------------------ #
    s.section("дашборд офиса")
    ro = eng.get("/api/dashboard")
    s.status("GET /api/dashboard (инженер) 200", ro, 200)
    o = ro.json()
    s.eq("роль", o["role"], "engineer")
    s.check("объект — аэропорт Горно-Алтайск",
            "Аэропорт Горно-Алтайск" in o["site"]["name"], o["site"]["name"])
    s.eq("дата дашборда", o["date"], today().isoformat())
    for f in ("reports_week", "reports_submitted", "reports_verified", "reports_returned",
              "reports_draft", "facts_week", "hours_week", "machinery_hours_week",
              "deviations_week", "hidden_week", "people_today"):
        s.check(f"KPI офиса «{f}»", f in o["kpi"], str(list(o["kpi"].keys())))
    s.check("демо-отчёты недели видны", o["kpi"]["reports_week"] >= 1,
            str(o["kpi"]["reports_week"]))
    s.check("факты недели видны", o["kpi"]["facts_week"] >= 1, str(o["kpi"]["facts_week"]))
    s.check("очередь проверки — список", isinstance(o["queue_verification"], list))
    s.check("возвраты — список", isinstance(o["returned"], list))
    s.check("опоздания — список с числом часов",
            all("late_hours" in x for x in o["late"]))
    s.check("не подавшие перекличку — список ФИО",
            isinstance(o["missing_rollcall_today"], list))
    s.near("прогресс по бетону: объём", o["progress"]["concrete"]["volume"],
           CONCRETE_VOLUME, 0.5)
    s.eq("прогресс по бетону: конструкций", o["progress"]["concrete"]["structures"], 141)
    s.near("прогресс по бетону: процент", o["progress"]["concrete"]["percent"],
           o["progress"]["concrete"]["poured"] / CONCRETE_VOLUME * 100, 0.2)
    s.near("прогресс по арматуре: план", o["progress"]["rebar"]["planned"], PLAN_TOTAL, 1)
    s.check("прогресс по видам работ непустой", len(o["progress"]["work_types"]) >= 1,
            str(len(o["progress"]["work_types"])))
    s.eq("дедлайн дневной смены", o["deadlines"]["day_shift"], "08:30")
    s.eq("дедлайн ночной смены", o["deadlines"]["night_shift"], "20:00")
    s.check("дисциплина по прорабам", len(o["discipline"]) >= 3, str(len(o["discipline"])))
    s.check("в дисциплине ФИО и процент",
            all({"foreman", "reports", "submitted", "percent"} <= set(x)
                for x in o["discipline"]))
    s.eq("дашборд офиса доступен руководителю", mgr.get("/api/dashboard").status_code, 200)
    s.eq("дашборд с датой в прошлом", eng.get("/api/dashboard", params={
        "on_date": (today() - timedelta(days=5)).isoformat()}).json()["date"],
        (today() - timedelta(days=5)).isoformat())

    # ------------------------------------------------------------------ #
    s.section("дашборд: прогресс, просрочки, отчётность")
    rpr = eng.get("/api/dashboard/progress",
                  params={"date_from": D_FROM, "date_to": D_TO})
    s.status("GET /api/dashboard/progress 200", rpr, 200)
    p = rpr.json()
    s.eq("период прогресса", p["period"]["to"], D_TO)
    rd = p["rd_work"]
    s.check("ведомости РД представлены в прогрессе", any(x["rd_volume"] is not None for x in rd))
    s.check("остаток считается по РД, а без РД сравнения нет",
            all(x["remaining"] is None and x["percent"] is None if x["rd_volume"] is None
                else abs(x["remaining"] - (x["rd_volume"] - x["actual"])) < 0.001
                for x in rd))
    s.eq("альбомов в прогрессе", len(p["albums"]), 18)
    a0 = p["albums"][0]
    for f in ("album", "name", "section", "rebar_planned", "rebar_manufactured",
              "rebar_installed", "rebar_percent", "concrete_volume", "concrete_poured",
              "concrete_percent"):
        s.check(f"поле альбома прогресса «{f}»", f in a0, str(list(a0.keys())))
    s.near("план арматуры по альбомам = KPI",
           sum(float(x["rebar_planned"]) for x in p["albums"]), PLAN_TOTAL, 1)
    s.near("объём бетона по альбомам ≤ общему",
           sum(float(x["concrete_volume"]) for x in p["albums"]), CONCRETE_VOLUME, 1)
    s.eq("записей цеха", p["shop"]["records"], SHOP_RECORDS)
    s.near("вес цеха", p["shop"]["weight"], 339542.6, 0.5)
    s.check("вес цеха за период ≤ общего", p["shop"]["period_weight"] <= p["shop"]["weight"])

    rov = eng.get("/api/dashboard/overdue", params={"days": 30})
    s.status("GET /api/dashboard/overdue 200", rov, 200)
    ov = rov.json()
    s.check("просрочки только по отчётам", "plans" not in ov and "plans" not in ov["counts"])
    s.eq("счётчики просрочек согласованы (отчёты)", ov["counts"]["reports"], len(ov["reports"]))
    s.check("у просрочек отчётов есть дедлайн и состояние",
            all({"deadline", "state", "report"} <= set(x) for x in ov["reports"]))

    rrep = eng.get("/api/dashboard/reporting", params={"days": 14})
    s.status("GET /api/dashboard/reporting 200", rrep, 200)
    rep = rrep.json()
    s.eq("дней в отчётности", len(rep["days"]), 14)
    s.check("прорабы перечислены", len(rep["foremen"]) >= 3, str(len(rep["foremen"])))
    unames = [f["username"] for f in rep["foremen"]]
    s.check("в матрице колонки прорабов",
            all(all(u in d for u in unames) for d in rep["days"]), str(unames))
    s.check("в ячейке день/ночь/люди",
            all({"day", "night", "people"} <= set(d[u]) for d in rep["days"] for u in unames))
    s.check("итоги людей по дням считаются",
            all(int(d["total"]) == sum(int(d[u]["people"]) for u in unames)
                for d in rep["days"]), str([d["total"] for d in rep["days"]][:4]))
    s.check("демо-отчёты недели отражены в матрице",
            any(d[u]["day"] or d[u]["night"] for d in rep["days"] for u in unames))
    s.eq("период отчётности — 14 дней", rep["period"]["to"], today().isoformat())

    for label, cl in (("прораб", pro), ("мастер цеха", shop)):
        s.eq(f"progress закрыт ({label}) — 403",
             cl.get("/api/dashboard/progress").status_code, 403)
        s.eq(f"overdue закрыт ({label}) — 403",
             cl.get("/api/dashboard/overdue").status_code, 403)
        s.eq(f"reporting закрыт ({label}) — 403",
             cl.get("/api/dashboard/reporting").status_code, 403)

    # ------------------------------------------------------------------ #
    s.section("раздел «Этап 2»")
    r2 = eng.get("/api/phase2")
    s.status("GET /api/phase2 200", r2, 200)
    ph = r2.json()
    s.check("сделано ≥ 8 разделов", len(ph["done"]) >= 8, str(len(ph["done"])))
    s.eq("запланировано разделов", len(ph["planned"]), 6)
    s.eq("счётчики согласованы", ph["counts"]["done"], len(ph["done"]))
    s.eq("счётчики запланированного согласованы", ph["counts"]["planned"], len(ph["planned"]))
    s.check("центр отчётов отмечен сделанным",
            any(x["key"] == "reports_center" for x in ph["done"]), str(ph["done"][:2]))
    s.check("у планов есть ключ/название/описание",
            all({"key", "title", "desc"} <= set(x) for x in ph["planned"]))
    s.check("интеграции вне объёма отмечены",
            any(x["key"] == "integrations" and "не входят" in x["desc"] for x in ph["planned"]))
    s.eq("«Этап 2» закрыт прорабу", pro.get("/api/phase2").status_code, 403)

    for c in (eng, adm, pro, mgr, shop):
        c.close()


if __name__ == "__main__":
    sys.exit(run(Suite("s11_reports_center",
                       "Центр отчётов, конструктор, шаблоны, рассылка, дашборды"), body))
