"""Сводный анализ альбома РД для страницы «Проверка РД».

Все числовые показатели и контрольные сверки вычисляются детерминированно в Python
из уже проверенных данных (Document или строк SQLite), а не текстом LLM.
LLM-мост дополняет заключение только пояснительным текстом, замечаниями по чертежам
и рекомендациями, которые проходят строгую санитизацию.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
from typing import Any

ANALYSIS_VERSION = 2

KIND_LABELS = {
    "spec_concrete": "Бетон", "spec_rebar": "Арматура", "spec_coupler": "Муфты",
    "spec_embedded": "Закладные", "spec_anchor": "Анкерные блоки", "spec_assembly": "Каркасы",
    "spec_aux": "Вспомогательные материалы", "spec_metal": "Металлопрокат",
    "spec_network": "Спецификация материалов", "work_quantities": "Объёмы работ",
    "vrs": "ВРС", "vrs_opening": "ВРС · обрамление", "details": "Ведомость деталей",
}

_SEVERITIES = {"error", "warning", "info"}
_CATEGORIES = {"structure", "drawing", "calc", "gost", "data"}
_BASES = {"verified_pdf", "to_verify", "program"}


def _dec(value) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value).replace(",", ".").strip())
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None


def _num(value: Decimal | None) -> float | None:
    if value is None:
        return None
    return float(round(value, 4))


def _int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


_NUMERIC_SHEET_LABEL = re.compile(r"\d+(?:\.\d+)*")


def _clean_sheet_label(stamp: dict, sheet_no) -> str | None:
    raw = str(stamp.get("sheet_label") or "").strip()
    if _NUMERIC_SHEET_LABEL.fullmatch(raw):
        return raw
    return str(sheet_no) if sheet_no and sheet_no > 0 else None


def _sheet_input_from_model(sheet) -> dict:
    stamp = sheet.stamp.model_dump(mode="json")
    tables = []
    for t in sheet.tables:
        tables.append({
            "kind": str(t.kind.value if hasattr(t.kind, "value") else t.kind),
            "title_raw": t.title_raw or "",
            "rows": [r.model_dump(mode="json") for r in t.rows],
            "vrs": [r.model_dump(mode="json") for r in t.vrs],
            "details": [d.model_dump(mode="json") for d in t.details],
        })
    return {
        "sheet_no": sheet.sheet_no,
        "page_index": sheet.page_index,
        "title": stamp.get("title") or "",
        "format_label": stamp.get("format_label"),
        "stamp": stamp,
        "tables": tables,
    }


def payload_from_document(doc) -> dict:
    return {
        "cipher_norm": doc.cipher_norm,
        "revision": doc.revision,
        "object_name": next((s.stamp.object_name for s in doc.sheets if s.stamp.object_name), None),
        "section": next((s.stamp.section for s in doc.sheets if s.stamp.section), None),
        "designer_org": next((s.stamp.designer_org for s in doc.sheets if s.stamp.designer_org), None),
        "sheets": [_sheet_input_from_model(s) for s in sorted(doc.sheets, key=lambda x: x.page_index)],
    }


def issues_from_document(doc) -> list[dict]:
    return [i.model_dump(mode="json") for i in doc.issues]


def payload_from_db(db, revision_id: int) -> dict:
    from . import repository as rd

    record = rd.revision(db, revision_id) or {}
    sheets = []
    for row in rd.sheets(db, revision_id):
        item = rd.unpack_sheet(row)
        tables = []
        for t in rd.sheet_tables(db, row["id"]):
            tables.append({"kind": t["kind"], "title_raw": t["title_raw"] or "",
                           "rows": t["rows"], "vrs": t["vrs"], "details": t["details"]})
        sheets.append({
            "sheet_no": item["sheet_no"], "page_index": item["page_index"],
            "title": item.get("title") or "", "format_label": item.get("format_label"),
            "stamp": item["stamp"], "tables": tables,
        })
    return {
        "cipher_norm": record.get("cipher_norm") or "",
        "revision": record.get("revision") or "",
        "object_name": next((s["stamp"].get("object_name") for s in sheets if s["stamp"].get("object_name")), None),
        "section": next((s["stamp"].get("section") for s in sheets if s["stamp"].get("section")), None),
        "designer_org": next((s["stamp"].get("designer_org") for s in sheets if s["stamp"].get("designer_org")), None),
        "sheets": sheets,
    }


def issues_from_db(db, revision_id: int) -> list[dict]:
    from . import repository as rd

    return rd.issues(db, revision_id)


def _hash_projection(payload: dict) -> dict:
    """Только инженерное содержимое — без id, координат и отметок «принято»."""
    sheets = []
    for s in payload["sheets"]:
        stamp = s.get("stamp") or {}
        tables = []
        for t in s["tables"]:
            rows = []
            for r in t["rows"]:
                rows.append({k: r.get(k) for k in (
                    "pos", "name", "group", "diameter_mm", "length_mm", "qty", "mass_unit_kg",
                    "mass_total_kg", "steel_class", "concrete_class", "concrete_grade", "volume_m3",
                    "volume_basis", "volume_total_m3", "length_is_total", "parent_pos", "element_mark", "note",
                )})
            tables.append({"kind": t["kind"], "title": t["title_raw"], "rows": rows,
                           "vrs": t["vrs"], "details": t["details"]})
        sheets.append({"page_index": s["page_index"], "sheet_no": s["sheet_no"],
                       "title": s["title"], "cipher": stamp.get("cipher_norm"),
                       "revision": stamp.get("revision"), "label": stamp.get("sheet_label"),
                       "tables": tables})
    return sheets


def content_hash(payload: dict) -> str:
    raw = json.dumps({"v": ANALYSIS_VERSION, "sheets": _hash_projection(payload)},
                     ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _classify_table(kind: str, title: str, has_vrs: bool) -> str:
    if has_vrs or kind in ("vrs", "vrs_opening"):
        return "summary"
    low = (title or "").casefold()
    if kind != "details" and ("ведомость" in low or "сводн" in low or "общая спецификация" in low):
        return "summary"
    return "fragmentary"


def _clean_str(value, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:limit] if value else None


def _sanitize_llm(llm: Any) -> dict:
    if not isinstance(llm, dict):
        return {}
    remarks = []
    for raw in (llm.get("remarks") or [])[:60]:
        if not isinstance(raw, dict):
            continue
        text = _clean_str(raw.get("text"), 1200)
        if not text:
            continue
        severity = raw.get("severity") if raw.get("severity") in _SEVERITIES else "warning"
        category = raw.get("category") if raw.get("category") in _CATEGORIES else "data"
        basis = raw.get("basis") if raw.get("basis") in _BASES else "to_verify"
        sheet_no = _int(raw.get("sheet_no"), None)
        page_index = _int(raw.get("page_index"), None)
        if page_index is not None and (page_index < 0 or page_index > 10000):
            page_index = None
        remarks.append({"severity": severity, "category": category, "basis": basis,
                        "sheet_no": sheet_no, "page_index": page_index, "text": text})
    recommendations = []
    for item in (llm.get("recommendations") or [])[:15]:
        text = _clean_str(item, 600)
        if text:
            recommendations.append(text)
    return {
        "summary_text": _clean_str(llm.get("summary_text"), 6000),
        "remarks": remarks,
        "recommendations": recommendations,
    }


def _concrete_volume(row: dict) -> Decimal | None:
    total = _dec(row.get("volume_total_m3"))
    if total is not None:
        return total
    unit_vol = _dec(row.get("volume_m3"))
    qty = _dec(row.get("qty"))
    basis = row.get("volume_basis")
    if unit_vol is None:
        return None
    if basis == "per_unit" and qty is not None:
        return unit_vol * qty
    if basis == "total":
        return unit_vol
    return None


def build_analysis(payload: dict, issues: list[dict], *, file_sha256: str,
                   llm_analysis: Any = None, mode: str | None = None) -> dict:
    sheets = sorted(payload["sheets"], key=lambda s: s["page_index"])
    llm = _sanitize_llm(llm_analysis)
    used_mode = mode or ("ai+program" if llm_analysis else "program")

    numbered = [s for s in sheets if s["sheet_no"] > 0]
    fragments = [s["page_index"] + 1 for s in sheets
                 if s["sheet_no"] <= 0 and not (s["stamp"].get("sheet_label")) and s["title"] == "Фрагмент без штампа"]
    numbers = Counter(s["sheet_no"] for s in numbered)
    duplicates = sorted(n for n, count in numbers.items() if count > 1)
    declared_total = next((s["stamp"].get("sheets_total") for s in numbered if s["stamp"].get("sheets_total")), None)
    mismatched_revision = [s["sheet_no"] for s in numbered
                          if s["stamp"].get("revision") and s["stamp"].get("revision") != payload.get("revision")
                          and s["stamp"].get("cipher_norm") == payload.get("cipher_norm")]

    concrete_by_class: dict[str, Decimal] = defaultdict(Decimal)
    concrete_positions = 0
    concrete_unconfirmed = 0
    concrete_reference_items: list[dict] = []
    _concrete_ref_seen: set[tuple[str, str]] = set()
    vrs_by_sheet: list[dict] = []
    vrs_total = Decimal(0)
    details_mass = Decimal(0)
    summary_tables_count = 0
    fragmentary_tables_count = 0
    register = []

    for s in sheets:
        stamp = s["stamp"]
        kinds = Counter()
        table_roles = set()
        sheet_vrs = Decimal(0)
        for t in s["tables"]:
            kinds[KIND_LABELS.get(t["kind"], t["kind"])] += 1
            role = _classify_table(t["kind"], t["title_raw"], bool(t["vrs"]))
            table_roles.add(role)
            if role == "summary":
                summary_tables_count += 1
            else:
                fragmentary_tables_count += 1
            if t["kind"] == "spec_concrete":
                for r in t["rows"]:
                    if r.get("group") == "Материалы":
                        continue
                    volume = _concrete_volume(r)
                    if volume is not None and not r.get("uncertain"):
                        label = r.get("concrete_class") or r.get("concrete_grade") or "Класс не указан"
                        concrete_by_class[str(label)] += volume
                        concrete_positions += 1
                    elif r.get("volume_m3") is not None:
                        concrete_unconfirmed += 1
            if t["kind"] in ("vrs", "vrs_opening", "spec_aux", "spec_network", "work_quantities"):
                # Справочные объёмы бетона из ведомости материалов/стали: в них «Материалы»
                # и отсутствует класс бетона, поэтому в спецификационный итог они не идут,
                # но должны показываться проверяющему отдельным списком со страницами PDF.
                for r in t["rows"]:
                    if r.get("is_subtotal"):
                        continue
                    volume = _dec(r.get("volume_m3"))
                    text_blob = f"{r.get('name') or ''} {r.get('element_mark') or ''} {r.get('note') or ''}".casefold()
                    is_material_group = str(r.get("group") or "").strip().casefold() == "материалы"
                    if volume is None or volume <= 0 or ("бетон" not in text_blob and not is_material_group):
                        continue
                    pos = str(r.get("pos") or r.get("element_mark") or r.get("name") or "").strip()
                    dedupe_key = (pos, str(volume))
                    if dedupe_key in _concrete_ref_seen:
                        continue
                    _concrete_ref_seen.add(dedupe_key)
                    concrete_reference_items.append({
                        "pos": pos or None,
                        "name": r.get("name") or "",
                        "volume_m3": _num(volume),
                        "concrete_class": r.get("concrete_class") or r.get("concrete_grade"),
                        "page_index": s["page_index"],
                        "sheet_no": s["sheet_no"],
                        "sheet_label": _clean_sheet_label(stamp, s["sheet_no"]),
                    })
            if t["vrs"]:
                for r in t["vrs"]:
                    if not r.get("is_subtotal"):
                        mass = _dec(r.get("mass_kg")) or Decimal(0)
                        sheet_vrs += mass
            if t["kind"] == "details":
                # Ведомость деталей — справочная по сборке, отдельно не суммируем с ВРС.
                for r in t["rows"]:
                    if not r.get("parent_pos"):
                        details_mass += _dec(r.get("mass_total_kg")) or Decimal(0)
        vrs_by_sheet.append({"sheet_no": s["sheet_no"], "page_index": s["page_index"], "mass_kg": _num(sheet_vrs)})
        vrs_total += sheet_vrs
        if s["title"] in ("Титул", "Общие данные") and not s["tables"]:
            category = "cover"
        elif table_roles == {"summary"}:
            category = "summary"
        elif "summary" in table_roles:
            category = "mixed"
        elif table_roles == {"fragmentary"}:
            category = "fragmentary"
        else:
            category = "graphic"
        register.append({
            "sheet_no": s["sheet_no"],
            "page_index": s["page_index"],
            "page_label": f"Лист {stamp.get('sheet_label') or s['sheet_no']}" if s["sheet_no"] > 0 or stamp.get("sheet_label")
                          else f"Страница PDF {s['page_index'] + 1}",
            "title": s["title"],
            "revision": stamp.get("revision"),
            "format_label": s.get("format_label"),
            "table_count": len(s["tables"]),
            "kinds": sorted(kinds),
            "category": category,
        })

    by_code = Counter(i.get("code") for i in issues if not i.get("resolved"))
    severity_counts = Counter(i.get("severity") for i in issues if not i.get("resolved"))

    def status_for(error_codes=(), warn_codes=(), na=False):
        if na:
            return "na"
        if sum(by_code[c] for c in error_codes):
            return "error"
        if sum(by_code[c] for c in warn_codes):
            return "warning"
        return "ok"

    has_vrs = any(t["vrs"] for s in sheets for t in s["tables"])
    has_rebar_spec = any(t["kind"] == "spec_rebar" and t["rows"] for s in sheets for t in s["tables"])
    concrete_reference_total = sum((_dec(i["volume_m3"]) or Decimal(0)) for i in concrete_reference_items)
    concrete_reference_pages = sorted({i["page_index"] + 1 for i in concrete_reference_items if i["page_index"] is not None})
    if concrete_by_class:
        concrete_check_status = "warning" if concrete_unconfirmed else "ok"
        concrete_check_detail = (
            f"Подтверждено объёмов по спецификациям: {_num(sum(concrete_by_class.values(), Decimal(0)))} м³. "
            + (f"Требуют ручного уточнения объёма или основания: {concrete_unconfirmed} поз."
               if concrete_unconfirmed else "Все распознанные объёмы бетона имеют подтверждённую базу пересчёта."))
    elif concrete_reference_items:
        concrete_check_status = "warning"
        concrete_check_detail = (
            f"По ведомости материалов/стали (стр. PDF {', '.join(map(str, concrete_reference_pages))}) выявлено "
            f"{len(concrete_reference_items)} поз. бетона на суммарный объём {_num(concrete_reference_total):g} м³. "
            "Спецификации бетона с подтверждённым объёмом не распознаны, класс бетона в строках ведомости не указан — "
            "сверьте класс бетона с листами опалубки этих конструкций.")
    elif concrete_unconfirmed:
        concrete_check_status = "warning"
        concrete_check_detail = (f"Позиций бетона с неподтверждённым объёмом или базой пересчёта: {concrete_unconfirmed}.")
    else:
        concrete_check_status = "na"
        concrete_check_detail = "Объёмы бетона в распознанных таблицах альбома не найдены."

    e114_pages = set()
    for issue in issues:
        if issue.get("resolved") or issue.get("code") != "E114":
            continue
        pidx = issue.get("page_index")
        if pidx is None and issue.get("sheet_no") and issue["sheet_no"] < 0:
            pidx = -issue["sheet_no"]
        if pidx is not None:
            e114_pages.add(pidx + 1)

    e114_pages_text = ", ".join(map(str, sorted(e114_pages)))
    checks = [
        {"code": "stamp_identity", "title": "Штампы, шифр и ревизия листов",
         "status": status_for(("E114",), na=False),
         "detail": (f"Замечаний о неподтверждённом штампе (код E114): {by_code['E114']}"
                    + (f" на страницах PDF {e114_pages_text}" if e114_pages_text else "") +
                    " — "
                    "точное место каждого указано в списке замечаний ниже. "
                    if by_code["E114"] else
                    (f"Страниц без подтверждённого номера листа: {len(fragments)} (стр. PDF {', '.join(map(str, fragments))}). "
                     if fragments else "Все страницы идентифицированы. ")) +
                   (f"Дубли номеров листов: {duplicates}. " if duplicates else "") +
                   (f"Отличается ревизия («Изм.») на листах {mismatched_revision} от общей {payload.get('revision') or '—'} — "
                    "при внесённых изменениях это допустимо, сверьте с ведомостью изменений." if mismatched_revision else "")},
        {"code": "mass_arithmetic", "title": "Арифметика масс (количество × масса единицы)",
         "status": status_for(("E102",), na=False),
         "detail": (f"Расхождений арифметики: {by_code['E102']}." if by_code["E102"] else
                    "Расхождений «количество × масса единицы» не выявлено.")},
        {"code": "vrs_spec_match", "title": "Сверка спецификаций с ведомостью расхода стали (ВРС)",
         "status": status_for(("E104", "E106"), ("W107",), na=not (has_vrs and has_rebar_spec)),
         "detail": ("Ведомость ВРС или спецификации арматуры отсутствуют — автосверка недоступна."
                    if not (has_vrs and has_rebar_spec) else
                    f"Позиций с расхождением масс по диаметрам: {by_code['E104']}, нарушений массы каркасов: {by_code['E106']}."
                    if (by_code["E104"] or by_code["E106"]) else "Масса спецификаций по диаметрам совпадает с ВРС.")},
        {"code": "vrs_subtotals", "title": "Внутренняя сходимость колонок ВРС",
         "status": status_for((), ("W105",), na=not has_vrs),
         "detail": ("ВРС в альбоме не найдена." if not has_vrs else
                    f"Строк с расхождением итога колонки ВРС: {by_code['W105']}." if by_code["W105"]
                    else "Колонки ВРС сходятся с заявленными итогами.")},
        {"code": "steel_gost_mass", "title": "Удельная масса арматуры (ГОСТ 34028-2016)",
         "status": status_for((), ("W103",), na=False),
         "detail": (f"Позиций с отклонением удельной массы от ГОСТ 34028-2016: {by_code['W103']}." if by_code["W103"]
                    else "Отклонений удельной массы арматуры от табличных значений ГОСТ 34028-2016 не найдено.")},
        {"code": "missing_refs", "title": "Ссылки на смежные листы и комплекты",
         "status": status_for(("E110",), na=False),
         "detail": (f"Ссылки на листы, отсутствующие в PDF: {by_code['E110']}. "
                    "Для каждой ссылки ниже указаны лист и страница PDF, откуда она дана (код E110)." if by_code["E110"]
                    else "Битых ссылок на отсутствующие листы этого комплекта не выявлено.")},
        {"code": "concrete_volume_basis", "title": "Объёмы бетона и основание их подсчёта",
         "status": concrete_check_status, "detail": concrete_check_detail},
    ]

    # Примечания к сводке
    concrete_summary = ", ".join(f"{k}: {_num(v):g} м³" for k, v in sorted(concrete_by_class.items())) or "не подтверждён"
    concrete_summary_phrase = (
        f"Подтверждённый объём бетона по спецификациям: {concrete_summary}. "
        if concrete_by_class else
        (f"Объём бетона по ведомости материалов/стали: {_num(concrete_reference_total):g} м³ "
         f"({len(concrete_reference_items)} поз., стр. PDF {', '.join(map(str, concrete_reference_pages))}; "
         "класс бетона в строках ведомости не указан). "
         if concrete_reference_items else "Подтверждённый объём бетона по спецификациям: не подтверждён. ")
    )
    program_summary = (
        f"Альбом {payload.get('cipher_norm') or 'шифр не определён'}, ревизия {payload.get('revision') or '00'}: "
        f"{len(sheets)} страниц PDF, распознано листов с номером — {len(numbered)}, страниц без номера листа — {len(fragments)}. "
        f"Сводных таблиц (ВРС/ведомости): {summary_tables_count}, фрагментарных таблиц и ведомостей деталей: {fragmentary_tables_count} "
        f"(фрагментарные таблицы не суммируются повторно со сводными). "
        f"{concrete_summary_phrase}"
        f"Открытых замечаний проверки: ошибок — {severity_counts.get('error', 0)}, предупреждений — {severity_counts.get('warning', 0)}."
    )
    summary_text = llm.get("summary_text") or program_summary

    program_remarks = []
    if len(fragments) >= 3:
        program_remarks.append({
            "severity": "warning", "category": "structure", "basis": "program",
            "sheet_no": None, "page_index": None,
            "text": f"В PDF {len(fragments)} страниц без распознанного номера листа (страницы PDF: {', '.join(map(str, fragments))}). "
                    "Проверьте, не потеряны ли штампы при сканировании или сборке альбома.",
        })
    if declared_total and len(numbered) < declared_total and not duplicates:
        program_remarks.append({
            "severity": "warning", "category": "structure", "basis": "program",
            "sheet_no": None, "page_index": None,
            "text": f"В штампе указано «листов {declared_total}», а в PDF распознано {len(numbered)} пронумерованных листов. "
                    "Сверьте полноту загруженного комплекта (возможны вставки, приложения или нечитаемые штампы).",
        })

    # Отбрасываем дубли LLM-замечаний
    seen = set()
    remarks = []
    for r in [*program_remarks, *llm.get("remarks", [])]:
        key = (r["sheet_no"], r["text"][:100])
        if key in seen:
            continue
        seen.add(key)
        remarks.append(r)

    return {
        "version": ANALYSIS_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "data_hash": content_hash(payload),
        "mode": used_mode,
        "llm_used": bool(llm_analysis),
        "summary_text": summary_text,
        "program_summary": program_summary,
        "overview": {
            "cipher_norm": payload.get("cipher_norm"),
            "revision": payload.get("revision"),
            "object_name": payload.get("object_name"),
            "section": payload.get("section"),
            "designer_org": payload.get("designer_org"),
            "pages_pdf": len(sheets),
            "numbered_sheets": len(numbered),
            "fragment_pages": fragments,
            "declared_sheets_total": declared_total,
            "concrete_total_m3": _num(sum(concrete_by_class.values(), Decimal(0)) if concrete_by_class
                                       else (concrete_reference_total if concrete_reference_items else Decimal(0))),
            "concrete_by_class": [{"concrete_class": k, "volume_m3": _num(v)} for k, v in sorted(concrete_by_class.items())],
            "concrete_source": "spec_concrete" if concrete_by_class else ("vrs_materials" if concrete_reference_items else None),
            "concrete_reference_total_m3": _num(concrete_reference_total) if concrete_reference_items else None,
            "concrete_reference_items": concrete_reference_items,
            "concrete_unconfirmed": concrete_unconfirmed,
            "vrs_total_kg": _num(vrs_total),
            "vrs_sheets_count": sum(1 for v in vrs_by_sheet if v["mass_kg"]),
            "summary_tables_count": summary_tables_count,
            "fragmentary_tables_count": fragmentary_tables_count,
            "open_errors": severity_counts.get("error", 0),
            "open_warnings": severity_counts.get("warning", 0),
        },
        "checks": checks,
        "sheet_register": register,
        "remarks": remarks,
        "recommendations": llm.get("recommendations", []),
    }


def build_for_revision(db, revision_id: int, file_sha256: str, *, llm_analysis=None, mode=None) -> dict:
    payload = payload_from_db(db, revision_id)
    issues = issues_from_db(db, revision_id)
    return build_analysis(payload, issues, file_sha256=file_sha256, llm_analysis=llm_analysis, mode=mode)
