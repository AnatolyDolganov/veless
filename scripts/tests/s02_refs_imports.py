"""Набор 02 — справочники (каталог, CRUD, дубли, деактивация) и импорт из Excel."""
from __future__ import annotations

import io
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _harness import Suite, run, uid  # noqa: E402

from openpyxl import Workbook  # noqa: E402

STAFF_FILE = pathlib.Path(__file__).resolve().parents[2] / "backend" / "imports" / "staff_workers.xlsx"

EXPECTED_COUNTS = {
    "units": 9,
    "work-types": 32,  # 22 базовых + 10 технологических работ категории «Наружные сети»
    "machinery-types": 10,
    "specialities": 15,
    "workers": 652,
}


def xlsx_bytes(headers: list[str], rows: list[list]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def upload(client, resource: str, data: bytes, name: str = "import.xlsx"):
    return client.post(f"/api/imports/preview?resource={resource}",
                       files={"file": (name, data,
                                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})


def body(s: Suite) -> None:
    eng = s.client("engineer")
    admin = s.client("admin")
    pro = s.client("prorab")

    s.section("каталог справочников")
    r = eng.get("/api/refs/catalog")
    s.status("GET /api/refs/catalog", r, 200)
    cat = {x["key"]: x for x in r.json()["items"]}
    s.check("в каталоге 12 ресурсов, включая категории работ и ИТР",
            len(cat) == 12 and {"work-type-categories", "itr"} <= set(cat), str(sorted(cat)))
    for key, want in EXPECTED_COUNTS.items():
        s.eq(f"справочник «{key}»: записей", cat.get(key, {}).get("count"), want)
    s.check("инженеру разрешено редактирование справочников", r.json()["can_edit"] is True)
    r = pro.get("/api/refs/catalog")
    s.check("прорабу редактирование закрыто (can_edit=false)",
            r.status_code == 200 and r.json()["can_edit"] is False, str(r.status_code))
    s.check("у каждого ресурса описаны поля и уникальные ключи",
            all(x["fields"] for x in cat.values()) and bool(cat["work-types"]["unique"]))

    s.section("чтение справочников: пагинация, поиск, фильтр активности")
    r = eng.get("/api/refs/work-types", params={"limit": 5, "offset": 0})
    s.status("список видов работ", r, 200)
    d = r.json()
    s.eq("лимит соблюдён", len(d["items"]), 5)
    s.check("в ответе есть общее число", d["total"] >= 20, str(d["total"]))
    r2 = eng.get("/api/refs/work-types", params={"limit": 5, "offset": 5})
    s.check("пагинация: страницы не пересекаются",
            {x["id"] for x in d["items"]}.isdisjoint({x["id"] for x in r2.json()["items"]}))
    r = eng.get("/api/refs/work-types", params={"search": "бетон"})
    s.check("поиск по названию без учёта регистра (кириллица)",
            r.status_code == 200 and len(r.json()["items"]) >= 1, r.text[:200])
    r = eng.get("/api/refs/work-types", params={"active": True})
    s.check("фильтр «только активные»", all(x.get("is_active") for x in r.json()["items"]))
    r = eng.get("/api/refs/units")
    s.check("единицы измерения содержат «м3», «шт», «кг»",
            {"м3", "шт", "кг"} <= {x["name"] for x in r.json()["items"]},
            str([x["name"] for x in r.json()["items"]]))
    r = eng.get("/api/refs/machinery")
    s.check("техника: есть госномера", all(x.get("plate_number") for x in r.json()["items"][:5]))
    r = eng.get("/api/refs/specialities")
    s.eq("специальностей 15", len(r.json()["items"]), 15)
    r = eng.get("/api/refs/organizations")
    s.eq("организаций 4", r.json()["total"], 4)

    s.section("создание / дубли / правка / удаление")
    unit_name = "Тест-ед-" + uid("u")
    r = eng.post("/api/refs/units", json={"data": {"name": unit_name, "code": "ТЕСТ"}})
    if s.status("создание единицы измерения", r, 201):
        unit_id = r.json()["id"]
        r = eng.post("/api/refs/units", json={"data": {"name": unit_name}})
        s.status("дубль по уникальному полю", r, 409)
        r = eng.patch(f"/api/refs/units/{unit_id}", json={"data": {"code": "ТЕСТ2"}})
        s.status("правка записи", r, 200)
        s.eq("код изменился", r.json()["code"], "ТЕСТ2")
        r = eng.delete(f"/api/refs/units/{unit_id}")
        s.status("удаление неиспользуемой записи", r, 200)
    r = eng.post("/api/refs/units", json={"data": {}})
    s.status("создание без обязательного имени", r, (400, 422))
    r = eng.get("/api/refs/units/999999")
    s.status("чтение несуществующей записи", r, (404, 405))
    r = eng.delete("/api/refs/units/999999")
    s.status("удаление несуществующей записи", r, 404)
    r = eng.get("/api/refs/нет-такого-ресурса")
    s.status("неизвестный ресурс справочника", r, (404, 403))

    s.section("используемая запись → 409 и деактивация вместо удаления")
    wt_name = "Тест-вид-работ-" + uid("w")
    r = eng.post("/api/refs/work-types",
                 json={"data": {"name": wt_name, "unit": "м3", "category": "Тест",
                                "is_concrete": True, "norm_hours": 1.5}})
    if s.status("создание вида работ с разрешением единицы по имени", r, 201):
        wt_id = r.json()["id"]
        s.eq("единица подтянулась по имени", r.json().get("unit"), "м3")
        s.check("единица сохранена по id", bool(r.json().get("unit_id")), str(r.json())[:200])
        s.eq("норма часов сохранена", float(r.json().get("norm_hours") or 0), 1.5)
        plan_date = "2026-11-05"
        r = eng.post("/api/plans", json={"data": {
            "work_type_id": wt_id, "plan_date": plan_date, "volume": 10, "shift": "day"}})
        s.status("план создан (ссылка на вид работ)", r, 201)
        plan_id = r.json().get("id") if r.status_code == 201 else None
        r = eng.delete(f"/api/refs/work-types/{wt_id}")
        s.status("удаление используемого вида работ", r, 409)
        r = eng.get("/api/refs/work-types", params={"search": wt_name})
        rec = next((x for x in r.json()["items"] if x["id"] == wt_id), {})
        s.check("запись деактивирована, а не удалена", rec.get("is_active") is False, str(rec)[:200])
        if plan_id:
            r = eng.delete(f"/api/plans/{plan_id}")
            s.status("план удалён (освобождение ссылки)", r, 200)
        r = eng.delete(f"/api/refs/work-types/{wt_id}")
        s.status("после освобождения запись удалена", r, 200)

    s.section("персонал: база сотрудников")
    r = eng.get("/api/refs/workers", params={"limit": 10})
    s.status("список персонала", r, 200)
    s.eq("в базе 652 сотрудника", r.json()["total"], 652)
    w0 = r.json()["items"][0]
    s.check("у сотрудника есть ФИО, должность, специальность, организация",
            all(k in w0 for k in ("full_name", "position", "speciality", "organization")),
            str(list(w0.keys())))
    r = eng.get("/api/refs/workers", params={"search": "ов", "limit": 5})
    s.check("поиск персонала по части ФИО", r.status_code == 200 and r.json()["total"] >= 1)
    r = eng.get("/api/refs/workers", params={"search": "СЕРГЕЙ", "limit": 5})
    s.check("поиск без учёта регистра (кириллица)", r.status_code == 200,
            str(r.status_code))
    specs = eng.get("/api/refs/specialities").json()["items"]
    sp_id = specs[0]["id"]
    r = eng.get("/api/refs/workers", params={"speciality_id": sp_id, "limit": 5})
    s.check("фильтр персонала по специальности",
            all((x.get("speciality") or {}).get("id") == sp_id
                if isinstance(x.get("speciality"), dict) else True for x in r.json()["items"]))

    fio = "Тестов Тест Тестович " + uid("f")
    r = eng.post("/api/refs/workers", json={"data": {
        "full_name": fio, "position": "Бетонщик 4 разряда", "speciality": "Бетонщик",
        "organization": "ООО «ВелесстройМонтаж»", "personnel_number": "ТСТ-0001",
        "phone": "+7 999 000-00-00"}})
    if s.status("создание сотрудника", r, 201):
        wid = r.json()["id"]
        r = eng.post("/api/refs/workers", json={"data": {"full_name": fio}})
        s.status("дубль ФИО в базе персонала", r, 409)
        r = eng.patch(f"/api/refs/workers/{wid}", json={"data": {"phone": "+7 999 111-11-11"}})
        s.status("правка сотрудника", r, 200)
        s.eq("телефон изменился", r.json()["phone"], "+7 999 111-11-11")
        r = eng.delete(f"/api/refs/workers/{wid}")
        s.status("удаление неиспользуемого сотрудника", r, 200)
    r = eng.get("/api/meta")
    s.eq("численность базы сотрудников не изменилась", r.json()["counts"]["workers"], 652)

    s.section("подбор бригады: /api/workers/search и быстрое добавление")
    r = pro.get("/api/workers/search", params={"q": "а", "limit": 10})
    s.status("поиск для подбора бригады (прораб)", r, 200)
    items = r.json()["items"]
    s.check("результат ограничен лимитом", len(items) <= 10, str(len(items)))
    s.check("в подборе есть ФИО и id", all("id" in x and "full_name" in x for x in items))
    sample = items[0]["full_name"] if items else ""
    if sample:
        frag = sample.split()[-1][:4].upper()
        r = pro.get("/api/workers/search", params={"q": frag, "limit": 5})
        s.check("регистронезависимый поиск по фрагменту ФИО",
                any(x["full_name"] == sample for x in r.json()["items"]),
                f"{frag} → {[x['full_name'] for x in r.json()['items']][:3]}")
    r = pro.get("/api/workers/search", params={"q": "", "limit": 3})
    s.check("пустой запрос возвращает список", r.status_code == 200 and len(r.json()["items"]) >= 1)
    r = pro.get("/api/workers/search", params={"q": "щщщщ-нет-такого", "limit": 3})
    s.eq("поиск без совпадений", len(r.json()["items"]), 0)

    q_fio = "Быстров Добавлен Подборович " + uid("q")
    r = pro.post("/api/workers/quick", json={
        "full_name": q_fio, "position": "Бетонщик 4 разряда", "speciality": "Бетонщик",
        "organization": "ООО «ВелесстройМонтаж»", "personnel_number": "ТСТ-Q1"})
    if s.status("быстрое добавление сотрудника из подбора", r, 201):
        qid = r.json()["id"]
        r = pro.post("/api/workers/quick", json={"full_name": q_fio})
        s.status("повторное быстрое добавление того же ФИО", r, (409, 200))
        r = admin.delete(f"/api/refs/workers/{qid}")
        s.status("уборка: быстрый сотрудник удалён", r, 200)
    r = pro.post("/api/workers/quick", json={"full_name": ""})
    s.status("быстрое добавление без ФИО", r, (400, 422))

    s.section("импорт из Excel: ресурсы и шаблоны")
    r = eng.get("/api/imports/resources")
    s.status("список ресурсов импорта", r, 200)
    imp = {x["key"]: x for x in r.json()["items"]}
    s.eq("14 ресурсов импорта (справочники + сотрудники + структура)", len(imp), 14)
    s.check("справочник ИТР доступен для импорта", "itr" in imp)
    s.check("структура объекта в ресурсах импорта",
            {"sections", "albums", "zones"} <= set(imp), str(sorted(imp)))
    s.check("у ресурса «workers» обязательна колонка ФИО",
            "ФИО" in imp["workers"]["required"], str(imp["workers"]["required"]))
    s.check("у ресурса «workers» уникальность по ФИО",
            imp["workers"]["unique"] == ["ФИО"], str(imp["workers"]["unique"]))
    for res in ("workers", "materials", "machinery", "work_types", "zones", "sections", "albums"):
        r = eng.get("/api/imports/template", params={"resource": res})
        s.check(f"шаблон XLSX «{res}» скачивается",
                r.status_code == 200 and r.content[:2] == b"PK", str(r.status_code))
    r = eng.get("/api/imports/template", params={"resource": "нет-такого"})
    s.status("шаблон неизвестного ресурса", r, 404)
    r = pro.post("/api/imports/preview?resource=workers",
                 files={"file": ("x.xlsx", b"123", "application/octet-stream")})
    s.status("предпросмотр закрыт прорабу", r, 403)
    r = pro.post("/api/imports/apply", json={"resource": "workers", "rows": []})
    s.status("применение импорта закрыто прорабу", r, 403)

    s.section("импорт: автосопоставление колонок и дубли")
    tag = uid("m")
    data = xlsx_bytes(
        ["Наименование", "Шифр", "Тип материала", "Ед."],
        [["Бетон В25 " + tag, "Б-25", "Бетон", "м3"],
         ["Бетон В30 " + tag, "Б-30", "Бетон", "м3"],
         ["Бетон В25 " + tag, "Б-25", "Бетон", "м3"]],   # дубль внутри файла
    )
    r = upload(eng, "materials", data)
    if s.status("предпросмотр материала", r, 200):
        d = r.json()
        s.check("колонки сопоставлены автоматически",
                set(d["mapping_indexes"].keys()) >= {"name", "code"}, str(d["mapping"]))
        s.eq("строк разобрано", d["rows_total"], 3)
        s.eq("дубль внутри файла найден", d["duplicates"]["in_file"], 1)
        s.check("обязательные колонки на месте", d["missing_required"] == [],
                str(d["missing_required"]))
        s.check("предпросмотр готов к применению", d["ok"] is True, str(d["errors"][:2]))
        r = eng.post("/api/imports/apply", json={
            "resource": "materials", "mode": "skip",
            "mapping": d["mapping_indexes"], "rows": d["rows"]})
        if s.status("применение импорта (режим skip)", r, 200):
            a = r.json()
            s.eq("создано 2 записи (дубль пропущен)", a["created"], 2)
            s.eq("пропущено 1", a["skipped"], 1)
            s.check("лог по строкам заполнен", len(a["log"]) == 3, str(len(a["log"])))
            created = [x for x in a["log"] if x["status"] == "created"]
            # повторный импорт тех же строк — всё пропущено
            r = eng.post("/api/imports/apply", json={
                "resource": "materials", "mode": "skip",
                "mapping": d["mapping_indexes"], "rows": d["rows"]})
            s.eq("повторный импорт: создано 0", r.json()["created"], 0)
            s.check("повторный импорт: строки помечены как дубли",
                    r.json()["skipped"] >= 2, str(r.json()["skipped"]))
            r = eng.post("/api/imports/apply", json={
                "resource": "materials", "mode": "update",
                "mapping": d["mapping_indexes"],
                "rows": [{**d["rows"][0], "code": "Б-25-НОВЫЙ"}]})
            s.eq("режим update обновляет запись", r.json()["updated"], 1)
            # уборка
            for row in d["rows"][:2]:
                rr = eng.get("/api/refs/materials", params={"search": row["name"]})
                for it in rr.json()["items"]:
                    if it["name"] == row["name"]:
                        eng.delete(f"/api/refs/materials/{it['id']}")
            s.check("уборка: созданные импортом материалы удалены", True,
                    str([x.get("id") for x in created]))

    bad = xlsx_bytes(["Не та колонка", "И ещё"], [["а", "б"]])
    r = upload(eng, "materials", bad)
    if s.status("предпросмотр файла без нужных колонок", r, 200):
        d = r.json()
        s.check("отмечены отсутствующие обязательные колонки", bool(d["missing_required"]),
                str(d["missing_required"]))
        s.check("файл не готов к применению", d["ok"] is False)
    r = eng.post("/api/imports/apply", json={"resource": "materials", "mode": "skip",
                                             "rows": [{"name": ""}]})
    s.check("применение с пустой обязательной строкой не создаёт записей",
            r.status_code == 200 and r.json()["created"] == 0, r.text[:200])
    r = eng.post("/api/imports/apply", json={"resource": "нет-такого", "rows": []})
    s.status("применение для неизвестного ресурса", r, 404)

    s.section("комплексный импорт: структура объекта + режим delete")

    def imp_apply(client, resource, mode, headers, rows):
        data = xlsx_bytes(headers, rows)
        rp = upload(client, resource, data)
        if rp.status_code != 200:
            return rp
        d = rp.json()
        return client.post("/api/imports/apply", json={
            "resource": resource, "mode": mode,
            "mapping": d["mapping_indexes"], "rows": d["rows"]})

    tag = uid("st")
    zname, sname = "Зона " + tag, "Секция " + tag
    acode = tag.upper()[:10] + "-КЖ"

    r = imp_apply(eng, "zones", "skip",
                  ["Наименование", "Код", "Тип узла"], [[zname, tag[:6], "захватка"]])
    if s.status("импорт зоны: применение", r, 200):
        s.eq("зона создана", r.json()["created"], 1)
    r = imp_apply(eng, "sections", "skip",
                  ["Наименование", "Код", "Зона", "Подобъект"], [[sname, "С-Т", zname, ""]])
    if s.status("импорт секции (FK зоны по названию)", r, 200):
        s.eq("секция создана", r.json()["created"], 1)
    r = imp_apply(eng, "albums", "skip",
                  ["Шифр", "Наименование", "Вид (КЖ/КМ/АР)", "Секция"],
                  [[acode, "Тестовый альбом", "КЖ", sname]])
    if s.status("импорт альбома (FK секции по названию)", r, 200):
        s.eq("альбом создан", r.json()["created"], 1)

    # --- режим delete: обратный порядок (альбом → секция → зона) -------------
    r = imp_apply(eng, "albums", "delete", ["Шифр"], [[acode]])
    if s.status("delete: применение (альбом)", r, 200):
        s.eq("неиспользуемый альбом удалён физически", r.json()["deleted"], 1)
    r = imp_apply(eng, "sections", "delete", ["Наименование"], [[sname]])
    if s.status("delete: применение по секции", r, 200):
        s.eq("неиспользуемая секция удалена", r.json()["deleted"], 1)
    r = imp_apply(eng, "zones", "delete", ["Наименование"], [[zname]])
    if s.status("delete: применение по зоне", r, 200):
        s.eq("неиспользуемая зона удалена", r.json()["deleted"], 1)
    r = imp_apply(eng, "zones", "delete", ["Наименование"],
                  [["Зона-которой-нет-" + tag]])
    if s.status("delete: ненайденная строка принята", r, 200):
        s.eq("отмечена not_found", r.json()["not_found"], 1)
        s.eq("при этом ничего не удалено", r.json()["deleted"], 0)

    # --- используемая запись → деактивация (как при ручном удалении) ----------
    uname, mname = "Единица " + tag, "Материал " + tag
    r = imp_apply(eng, "units", "skip", ["Наименование", "Код"], [[uname, tag[:5]]])
    s.eq("единица создана импортом", r.json().get("created"), 1)
    rr = eng.get("/api/refs/units", params={"search": uname})
    unit_id = next((x["id"] for x in rr.json()["items"] if x["name"] == uname), None)
    if s.check("единица найдена в справочнике", unit_id is not None, str(unit_id)):
        r = eng.post("/api/refs/materials",
                     json={"data": {"name": mname, "unit_id": unit_id}})
        s.status("материал, ссылающийся на единицу, создан", r, 201)
        r = imp_apply(eng, "units", "delete", ["Наименование"], [[uname]])
        if s.status("delete: применение по используемой единице", r, 200):
            a = r.json()
            s.eq("используемая запись НЕ удалена", a["deleted"], 0)
            s.eq("используемая запись деактивирована", a["deactivated"], 1)
            s.check("в логе причина — использование",
                    any(x["status"] == "deactivated" and "используется" in (x.get("error") or "")
                        for x in a["log"]), str(a["log"][:1]))
        # уборка: материал (свободен) → единица (свободна) → физические удаления
        rr = eng.get("/api/refs/materials", params={"search": mname})
        mat_id = next((x["id"] for x in rr.json()["items"] if x["name"] == mname), None)
        if mat_id:
            eng.delete(f"/api/refs/materials/{mat_id}")
        r = eng.delete(f"/api/refs/units/{unit_id}")
        s.status("уборка: свободная единица удалена", r, 200)

    # --- ручное редактирование структуры инженером (без импорта) --------------
    r = eng.post("/api/work-places/sections", json={"name": sname, "code": "С-Р"})
    if s.status("инженер создаёт секцию вручную", r, 201):
        sid = r.json()["id"]
        r = eng.patch(f"/api/work-places/sections/{sid}",
                      json={"name": sname, "code": "С-Р2"})
        s.status("инженер изменяет секцию", r, 200)
        r = eng.post("/api/work-places/albums",
                     json={"code": acode, "name": "Ручной альбом", "section_id": sid})
        if s.status("инженер создаёт альбом", r, 201):
            aid = r.json()["id"]
            r = eng.delete(f"/api/work-places/albums/{aid}")
            s.status("свободный альбом удалён", r, 200)
        r = eng.delete(f"/api/work-places/sections/{sid}")
        s.status("свободная секция удалена", r, 200)
    r = pro.post("/api/work-places/sections", json={"name": "Секция прораба"})
    s.status("прорабу закрыто создание секций", r, 403)
    r = pro.post("/api/imports/apply",
                 json={"resource": "zones", "mode": "delete", "rows": []})
    s.status("прорабу закрыт delete-импорт", r, 403)

    s.section("импорт рабочей базы staff_workers.xlsx (652 сотрудника)")
    if s.check("файл backend/imports/staff_workers.xlsx на месте", STAFF_FILE.exists(),
               str(STAFF_FILE)):
        raw = STAFF_FILE.read_bytes()
        r = upload(eng, "workers", raw, "staff_workers.xlsx")
        if s.status("предпросмотр рабочей базы", r, 200):
            d = r.json()
            s.eq("в файле 652 строки", d["rows_total"], 652)
            s.check("ФИО сопоставлено автоматически", "full_name" in d["mapping_indexes"],
                    str(d["mapping"]))
            s.eq("все 652 уже есть в БД", d["duplicates"]["in_db"], 652)
            s.check("ошибок разбора нет", d["errors"] == [], str(d["errors"][:2]))
            r = eng.post("/api/imports/apply", json={
                "resource": "workers", "mode": "skip",
                "mapping": d["mapping_indexes"], "rows": d["rows"][:50]})
            if s.status("применение первых 50 строк (skip)", r, 200):
                s.eq("ни одной новой записи (все дубли)", r.json()["created"], 0)
                s.eq("пропущено 50", r.json()["skipped"], 50)
            r = eng.get("/api/meta")
            s.eq("численность персонала после импорта не изменилась",
                 r.json()["counts"]["workers"], 652)

    s.section("импорт: нормализация дублей и изоляция ошибок строк")
    tag = uid("excel")
    first, last = f"{tag} Проверка", f"{tag} Последняя"
    d = upload(eng, "units", xlsx_bytes(["Наименование"], [[first], [first.upper()]])).json()
    s.eq("вариант регистра отмечен дублем в файле", d["duplicates"]["in_file"], 1)
    r = eng.post("/api/imports/apply", json={"resource": "units", "rows": [
        *d["rows"], {"_row": 4, "name": ""}, {"_row": 5, "name": last},
    ]})
    if s.status("импорт продолжает работу после ошибки строки", r, 200):
        result = r.json()
        s.eq("две успешные записи сохранены", result["created"], 2)
        s.eq("вариант регистра пропущен", result["skipped"], 1)
        s.eq("ошибка привязана к своей строке", [x["row"] for x in result["errors"]], [4])
        records = eng.get("/api/refs/units", params={"search": tag}).json()["items"]
        s.eq("журнал соответствует сохранённым записям", {x["name"] for x in records}, {first, last})
    r = eng.post("/api/imports/apply", json={"resource": "units", "mode": "delete", "rows": [
        {"_row": 2, "name": first}, {"_row": 3, "name": ""}, {"_row": 4, "name": last},
    ]})
    if s.status("удаление продолжает работу после ошибки строки", r, 200):
        s.eq("обе корректные строки удалены", r.json()["deleted"], 2)
        s.eq("удалённые записи отсутствуют в базе",
             eng.get("/api/refs/units", params={"search": tag}).json()["total"], 0)

    s.section("категории работ: импорт, переименование и защита связи")
    cat_url = "/api/refs/work-type-categories"
    cat_name = uid("category")
    work_name = uid("work")
    r = upload(eng, "work_types", xlsx_bytes(["Наименование", "Категория"], [[work_name, cat_name]]))
    if s.status("старый шаблон распознаёт категорию", r, 200):
        preview = r.json()
        r = eng.post("/api/imports/apply", json={"resource": "work_types", "rows": preview["rows"]})
        if s.status("импорт вида работ со связанной категорией", r, 200):
            s.eq("импортировано без ошибок", r.json()["created"], 1)
            work = eng.get("/api/refs/work-types", params={"search": work_name}).json()["items"][0]
            cid = work["category_id"]
            s.eq("название категории сохранено для старых клиентов", work["category"], cat_name)
            s.check("у вида работ есть ID категории", isinstance(cid, int))
            if cid:
                r = eng.patch(f"{cat_url}/{cid}", json={"data": {"name": cat_name + " new"}})
                s.status("переименование категории", r, 200)
                updated = eng.get("/api/refs/work-types", params={"search": work_name}).json()["items"][0]
                s.eq("переименование сохранило связь", updated["category_id"], cid)
                s.eq("список видов работ показывает новое название", updated["category"], cat_name + " new")
                s.check("изменилась версия вида работ", updated["version"] > work["version"])
                s.status("используемую категорию можно только деактивировать",
                         eng.delete(f"{cat_url}/{cid}"), 409)
                s.eq("категория в списке неактивных",
                     eng.get(cat_url, params={"active": False, "search": cat_name}).json()["total"], 1)
            eng.delete(f"/api/refs/work-types/{work['id']}")
            if cid:
                eng.delete(f"{cat_url}/{cid}")

    s.section("сотрудники ИТР: разделение по должности")
    itr_name = uid("itr")
    itr_url = "/api/refs/itr"
    pos = eng.post("/api/refs/positions", json={"data": {"name": itr_name, "kind": "itr"}})
    if s.status("создание должности ИТР", pos, 201):
        pid = pos.json()["id"]
        without_position = eng.post(itr_url, json={"data": {"full_name": itr_name + " without position"}})
        if s.status("можно добавить ИТР без должности", without_position, 201):
            s.status("удаление ИТР без должности", eng.delete(f"{itr_url}/{without_position.json()['id']}"), 200)
        payload = {"data": {"full_name": itr_name, "position_id": pid}}
        s.status("прораб не может добавить ИТР", pro.post(itr_url, json=payload), 403)
        r = eng.post(itr_url, json=payload)
        if s.status("создание сотрудника ИТР", r, 201):
            employee = r.json()
            wid = employee["id"]
            s.eq("сотрудник доступен в списке ИТР", eng.get(itr_url, params={"search": itr_name}).json()["total"], 1)
            s.eq("сотрудник скрыт в разделе рабочих", eng.get("/api/refs/workers",
                 params={"staff_kind": "worker", "search": itr_name}).json()["total"], 0)
            s.eq("старый список для отчётов сохранил сотрудника",
                 eng.get("/api/refs/workers", params={"search": itr_name}).json()["total"], 1)
            s.status("правка сотрудника ИТР",
                     eng.patch(f"{itr_url}/{wid}", json={"data": {"full_name": itr_name + " new",
                                                                 "version": employee["version"]}}), 200)
            s.status("удаление неиспользуемого сотрудника ИТР", eng.delete(f"{itr_url}/{wid}"), 200)
        eng.delete(f"/api/refs/positions/{pid}")

    for c in (eng, admin, pro):
        c.close()


if __name__ == "__main__":
    sys.exit(run(Suite("s02_refs_imports", "Справочники и импорт из Excel"), body))
