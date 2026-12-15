"""Выгрузки Excel: полный отчёт (3 листа), техника, табель, журнал цеха,
склад арматуры, своды армирования и бетона, произвольная таблица центра отчётов.
"""
from __future__ import annotations

import io
from datetime import date as _date

from openpyxl import Workbook
from openpyxl.styles import Alignment
from sqlalchemy.orm import Session

from ..models import ShiftReport
from .shop_autofact import report_work_allocations
from .shift_xlsx import build_shift_report
from .xlsx import (
    ALT_FILL,
    BODY_BOLD,
    BRAND,
    BOX,
    CENTER,
    HEAD_FILL,
    HEAD_FONT,
    LEFT,
    RIGHT,
    SMALL_FONT,
    TOTAL_FILL,
    brand_header,
    ascii_filename,
    content_disposition,
    filename,
    fmt_date,
    fmt_num,
    freeze,
    set_landscape_a4,
    stream_table,
    table_header,
    to_bytes,
    write_row,
)
from .work_location import place_path

SHIFT_TITLE = {"day": "ДЕНЬ", "night": "НОЧЬ"}


# --------------------------------------------------------------------------- #
# отчёт прораба
# --------------------------------------------------------------------------- #
def full_report(db: Session, report: ShiftReport) -> bytes:
    """Полный отчёт — 3 листа: отчёт за смену, материалы, табель."""
    wb = build_shift_report(db, report)

    # лист 2 — материалы (свод по типам)
    ws = wb.create_sheet("Материалы")
    set_landscape_a4(ws)
    r = brand_header(ws, "Материалы, израсходованные за смену",
                     f"Отчёт прораба {report.foreman.full_name} от {fmt_date(report.report_date)} "
                     f"({SHIFT_TITLE.get(report.shift, report.shift)})", width=6)
    r = table_header(ws, r, ["№", "Тип материала", "Материал", "Ед. изм.", "Количество", "Примечание"],
                     [6, 30, 34, 10, 14, 30])
    by_type: dict[str, dict] = {}
    for i, m in enumerate(list(report.material_items or []), start=1):
        mt = m.material_type.name if m.material_type else "—"
        mat = m.manual_name or (m.material.name if m.material else "")
        if m.construction:
            mat += f" · {m.construction.designation} · {m.construction.name}"
        unit = m.unit.name if m.unit else ""
        r = write_row(ws, r, [i, mt, mat, unit, fmt_num(m.quantity, 3), m.note or ""],
                      fill=ALT_FILL if i % 2 == 0 else None)
        agg = by_type.setdefault(mt, {"q": 0.0, "unit": unit})
        agg["q"] += float(m.quantity or 0)
    if by_type:
        r += 1
        r = write_row(ws, r, ["", "СВОД ПО ТИПАМ", "", "", "", ""], bold=True, fill=TOTAL_FILL)
        for mt, agg in sorted(by_type.items()):
            r = write_row(ws, r, ["", mt, "", agg["unit"], fmt_num(agg["q"], 3), ""], bold=True)
    freeze(ws, "A5")

    # лист 3 — табель
    ws = wb.create_sheet("Табель")
    set_landscape_a4(ws)
    r = brand_header(ws, "Табель явки и отработанного времени",
                     f"{fmt_date(report.report_date)} · {SHIFT_TITLE.get(report.shift, report.shift)}", width=7)
    r = table_header(ws, r, ["№", "ФИО", "Специальность", "Должность", "Явка",
                             "Место выполнения работ", "Часы"],
                     [6, 32, 24, 24, 12, 34, 10])
    total = 0.0
    for i, rc in enumerate(list(report.rollcall or []), start=1):
        w = rc.worker
        place = place_path(rc.section, rc.album, rc.zone) or "—"
        total += rc.effective_hours
        r = write_row(ws, r, [
            i, w.full_name if w else f"#{rc.worker_id}",
            (w.speciality.name if w and w.speciality else ""),
            (w.position.name if w and w.position else ""),
            "вышел" if rc.present else (rc.absence_reason or "не вышел"),
            place, fmt_num(rc.effective_hours, 1) if rc.present else "",
        ], fill=ALT_FILL if i % 2 == 0 else None)
    r = write_row(ws, r, ["", f"ИТОГО: явка {sum(1 for x in (report.rollcall or []) if x.present)} чел.",
                          "", "", "", "Всего часов", fmt_num(total, 1)], bold=True, fill=TOTAL_FILL)
    freeze(ws, "A5")
    return to_bytes(wb)


def machinery_export(db: Session, report: ShiftReport) -> bytes:
    ws_only = Workbook()
    ws = ws_only.active
    ws.title = "Техника"
    set_landscape_a4(ws)
    r = brand_header(ws, "Работа строительной техники",
                     f"Отчёт прораба {report.foreman.full_name} · {fmt_date(report.report_date)} · "
                     f"{SHIFT_TITLE.get(report.shift, report.shift)}", width=8)
    r = table_header(ws, r, ["№", "Тип техники", "Гос. номер", "Модель", "Организация",
                             "Машино-часы", "Простой, ч", "Причина простоя / мех-к"],
                     [6, 26, 14, 22, 26, 13, 12, 34])
    tw = ti = 0.0
    for i, m in enumerate(list(report.machinery_items or []), start=1):
        mach = m.machinery
        tw += float(m.hours_work or 0)
        ti += float(m.hours_idle or 0)
        r = write_row(ws, r, [
            i,
            mach.machinery_type.name if mach and mach.machinery_type else "—",
            mach.plate_number if mach else "",
            mach.model if mach else "",
            mach.organization.name if mach and mach.organization else "",
            fmt_num(m.hours_work, 1), fmt_num(m.hours_idle, 1),
            " / ".join([x for x in [m.idle_reason or "", m.driver.full_name if m.driver else ""] if x]),
        ], fill=ALT_FILL if i % 2 == 0 else None)
    r = write_row(ws, r, ["", "ИТОГО", "", "", "", fmt_num(tw, 1), fmt_num(ti, 1), ""],
                  bold=True, fill=TOTAL_FILL)
    freeze(ws, "A5")
    return to_bytes(ws_only)


def timesheet_export(db: Session, report: ShiftReport) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Табель"
    set_landscape_a4(ws)
    r = brand_header(ws, "Табель учёта рабочего времени",
                     f"{fmt_date(report.report_date)} · {SHIFT_TITLE.get(report.shift, report.shift)} · "
                     f"прораб {report.foreman.full_name}", width=8)
    r = table_header(ws, r, ["№", "ФИО", "Табельный №", "Специальность", "Организация",
                             "Явка", "Часы", "Работы (номера)"],
                     [6, 30, 12, 22, 24, 12, 9, 22])
    works_by_worker: dict[int, list[int]] = {}
    allocations = report_work_allocations(report)
    for no, item in enumerate(sorted(report.work_items, key=lambda x: (x.sort_order or 0, x.id)), start=1):
        for worker_id, _, _ in allocations[item.id]:
            works_by_worker.setdefault(worker_id, []).append(no)
    total = 0.0
    for i, rc in enumerate(list(report.rollcall or []), start=1):
        w = rc.worker
        total += rc.effective_hours
        r = write_row(ws, r, [
            i, w.full_name if w else f"#{rc.worker_id}",
            (w.personnel_number if w else "") or "",
            (w.speciality.name if w and w.speciality else ""),
            (w.organization.name if w and w.organization else ""),
            "вышел" if rc.present else (rc.absence_reason or "не вышел"),
            fmt_num(rc.effective_hours, 1) if rc.present else "",
            ", ".join(str(x) for x in sorted(works_by_worker.get(rc.worker_id, []))) or "—",
        ], fill=ALT_FILL if i % 2 == 0 else None)
    r = write_row(ws, r, ["", "ИТОГО ЧАСОВ", "", "", "", "", fmt_num(total, 1), ""],
                  bold=True, fill=TOTAL_FILL)
    freeze(ws, "A5")
    return to_bytes(wb)


# --------------------------------------------------------------------------- #
# журнал цеха
# --------------------------------------------------------------------------- #
def shop_journal(rows: list[dict], meta: dict | None = None) -> bytes:
    """Журнал изготовления арматурных изделий (вкладка «Цех»)."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Журнал цеха"
    set_landscape_a4(ws)
    meta = meta or {}
    r = brand_header(ws, "Журнал изготовления арматурных изделий (цех)",
                     meta.get("subtitle") or f"Записей: {meta.get('count', len(rows))}; "
                                             f"вес: {fmt_num(meta.get('weight', 0), 1)} кг", width=11)
    r = table_header(ws, r, ["№", "Дата", "Альбом РД", "Конструктив", "Элемент", "Поз.",
                             "Ø", "Класс", "Кол-во, шт", "Длина, м", "Вес, кг"],
                     [6, 11, 13, 30, 26, 8, 6, 8, 12, 10, 12])
    total_c = total_w = 0.0
    for i, row in enumerate(rows, start=1):
        total_c += float(row.get("count") or 0)
        total_w += float(row.get("weight") or 0)
        r = write_row(ws, r, [
            i, fmt_date(row.get("record_date")), row.get("album_code") or "",
            row.get("construct") or "", row.get("element") or "", row.get("position_no") or "",
            int(row["diameter"]) if row.get("diameter") else "", row.get("grade") or "",
            fmt_num(row.get("count"), 0), fmt_num(row.get("length"), 2), fmt_num(row.get("weight"), 1),
        ], fill=ALT_FILL if i % 2 == 0 else None)
    r = write_row(ws, r, ["", "ИТОГО", "", "", "", "", "", "",
                          fmt_num(total_c, 0), "", fmt_num(total_w, 1)], bold=True, fill=TOTAL_FILL)
    freeze(ws, "A5")
    return to_bytes(wb)


def shop_dynamics(days: list[dict], albums: list[dict]) -> bytes:
    """Динамика выпуска по дням + прогресс по альбомам РД."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Динамика по дням"
    r = brand_header(ws, "Динамика выпуска арматурных изделий по дням", width=5)
    r = table_header(ws, r, ["Дата", "Записей", "Изготовлено, кг", "Среднее, кг/запись", "Примечание"],
                     [13, 10, 18, 18, 30])
    tw = 0.0
    for d in days:
        tw += float(d.get("weight") or 0)
        r = write_row(ws, r, [fmt_date(d.get("date")), int(d.get("records") or 0),
                              fmt_num(d.get("weight"), 1), fmt_num(d.get("avg"), 1), d.get("note") or ""])
    r = write_row(ws, r, ["ИТОГО", "", fmt_num(tw, 1), "", ""], bold=True, fill=TOTAL_FILL)

    ws2 = wb.create_sheet("Прогресс по альбомам")
    set_landscape_a4(ws2)
    r = brand_header(ws2, "Прогресс по альбомам РД", width=8)
    r = table_header(ws2, r, ["Альбом РД", "Наименование", "Объём работ по РД (кг)", "Изготовлено, кг",
                              "Смонтировано, кг", "Остаток монтажа, кг", "% изготовления", "% монтажа"],
                     [14, 40, 23, 15, 15, 13, 14, 12])
    for a in albums:
        r = write_row(ws2, r, [a.get("code") or "—", a.get("name") or "", fmt_num(a.get("planned"), 1),
                               fmt_num(a.get("manufactured"), 1), fmt_num(a.get("installed"), 1),
                               fmt_num(a.get("remaining"), 1), fmt_num(a.get("manufacture_percent"), 2),
                               fmt_num(a.get("install_percent"), 2)])
    freeze(ws2, "A5")
    return to_bytes(wb)


# --------------------------------------------------------------------------- #
# склад арматуры
# --------------------------------------------------------------------------- #
STOCK_TITLES = {
    "section": "Остатки арматуры по секциям и подобъектам",
    "album": "Остатки арматуры по альбомам РД",
    "type": "Остатки арматуры по типу (Ø + класс)",
    "position": "Остатки арматуры по каждой позиции",
}


def stock_export(cut: str, data: dict, meta: dict | None = None) -> bytes:
    meta = meta or {}
    wb = Workbook()
    ws = wb.active
    ws.title = "Склад"
    set_landscape_a4(ws)
    r = brand_header(ws, STOCK_TITLES.get(cut, "Остатки арматуры"),
                     f"Остаток монтажа = объём по РД − смонтировано по позициям с указанным объёмом · "
                     f"на {meta.get('as_of') or fmt_date(_date.today())}", width=9)
    headers = ["№", "Разрез / позиция", "Количество по РД (шт)", "Объём работ по РД (кг)", "Изготовлено, шт", "Изготовлено, кг",
               "Смонтировано, шт", "Смонтировано, кг", "Остаток монтажа, кг", "% монтажа", "Готовность по РД, %"]
    widths = [6, 54, 16, 23, 14, 14, 15, 15, 13, 11, 16]
    if cut == "position":
        headers = ["№", "Позиция (альбом / конструктив / элемент / поз. / Ø класс)", "Количество по РД (шт)", "Объём работ по РД (кг)",
                   "Изготовлено, шт", "Изготовлено, кг", "Смонтировано, шт", "Смонтировано, кг",
                   "Остаток монтажа, кг", "% монтажа", "Готовность по РД, %"]
    r = table_header(ws, r, headers, widths)

    def _row(i: int, row: dict, *, bold: bool = False, fill=None, indent: int = 0):
        nonlocal r
        r = write_row(ws, r, [
            "" if bold else i, ("    " * indent) + (row.get("title") or ""),
            fmt_num(row.get("planned_count"), 0), fmt_num(row.get("planned_weight"), 1),
            fmt_num(row.get("manufactured_count"), 0), fmt_num(row.get("manufactured_weight"), 1),
            fmt_num(row.get("installed_count"), 0), fmt_num(row.get("installed_weight"), 1),
            fmt_num(row.get("remaining_weight"), 1), fmt_num(row.get("install_percent"), 2),
            fmt_num(row.get("plan_percent"), 2),
        ], bold=bold, fill=fill)

    i = 0
    for row in data.get("rows", []):
        i += 1
        _row(i, row, fill=ALT_FILL if i % 2 == 0 else None)
        for child in row.get("children", []) or []:
            i += 1
            _row(i, child, fill=None, indent=1)
    total = data.get("total") or {}
    if total:
        _row(0, {**total, "title": "ИТОГО"}, bold=True, fill=TOTAL_FILL)
    u = (meta or {}).get("unlinked")
    if u and (u.get("records") or 0):
        r += 1
        r = write_row(ws, r, ["", f"Выпуск цеха без привязки к позициям свода: {u['records']} записей, "
                                  f"{fmt_num(u['count_pieces'], 0)} шт, {fmt_num(u['weight'], 1)} кг",
                              "", "", fmt_num(u.get("count_pieces"), 0), fmt_num(u.get("weight"), 1),
                              "", "", "", "", ""], bold=True, fill=TOTAL_FILL)
    freeze(ws, "A6")
    return to_bytes(wb)


# --------------------------------------------------------------------------- #
# своды: армирование и бетон
# --------------------------------------------------------------------------- #
def rebar_registry(rows: list[dict], meta: dict | None = None) -> bytes:
    meta = meta or {}
    wb = Workbook()
    ws = wb.active
    ws.title = "Свод армирования"
    set_landscape_a4(ws)
    r = brand_header(ws, "Свод армирования (реестр позиций)",
                     f"Позиций: {meta.get('count', len(rows))}; объём работ по РД: {fmt_num(meta.get('planned', 0), 1)} кг; "
                     f"альбомов РД: {meta.get('albums', '—')}", width=16)
    r = table_header(ws, r, ["№", "Альбом РД", "Секция", "Конструктив", "Элемент", "Поз.", "Ø", "Класс",
                             "Длина, м", "Кол-во, шт", "Вес 1 м, кг", "Объём работ по РД (кг)", "Готовность, %",
                             "Изготовлено, кг", "Смонтировано, кг", "Осталось смонтировать, кг"],
                     [6, 12, 14, 28, 24, 8, 6, 8, 10, 12, 12, 23, 13, 15, 15, 15])
    for i, p in enumerate(rows, start=1):
        planned = float(p.get("planned_weight") or 0)
        inst = float(p.get("installed_weight") or 0)
        r = write_row(ws, r, [
            i, p.get("album_code") or "", p.get("section") or "", p.get("construct") or "",
            p.get("element") or "", p.get("position_no") or "",
            int(p["diameter"]) if p.get("diameter") else "", p.get("grade") or "",
            fmt_num(p.get("length"), 2), fmt_num(p.get("total_count"), 0),
            fmt_num(p.get("weight_per_meter"), 3), fmt_num(p.get("planned_weight"), 1),
            fmt_num(inst / planned * 100 if planned else None, 1),
            fmt_num(p.get("manufactured_weight"), 1), fmt_num(inst, 1),
            fmt_num(p.get("remaining_weight"), 1),
        ], fill=ALT_FILL if i % 2 == 0 else None, small=True)
    freeze(ws, "A6")
    return to_bytes(wb)


def concrete_registry(rows: list[dict], meta: dict | None = None) -> bytes:
    meta = meta or {}
    wb = Workbook()
    ws = wb.active
    ws.title = "Свод по бетону"
    set_landscape_a4(ws)
    r = brand_header(ws, "Конструкции и объёмы бетонирования (вкладка «Свод»)",
                     f"Конструкций: {meta.get('structures', len(rows))}; работ: {meta.get('works', '—')}; "
                     f"объём работ по РД: {fmt_num(meta.get('volume', 0), 1)} м³", width=10)
    r = table_header(ws, r, ["№", "Альбом РД", "Секция", "Конструкция", "Элемент", "Марка",
                             "Объём работ по РД (м³)", "Уложено, м³", "Остаток, м³", "Источник"],
                     [6, 13, 16, 34, 26, 12, 23, 13, 13, 15])
    tv = 0.0
    for i, c in enumerate(rows, start=1):
        tv += float(c.get("volume") or 0)
        r = write_row(ws, r, [i, c.get("album_code") or "", c.get("section") or "", c.get("name") or "",
                              c.get("element") or "", c.get("mark") or "", fmt_num(c.get("volume"), 2),
                              fmt_num(c.get("poured_volume"), 2), fmt_num(c.get("remaining"), 2),
                              c.get("source") or ""],
                      fill=ALT_FILL if i % 2 == 0 else None, small=True)
    r = write_row(ws, r, ["", "ИТОГО", "", "", "", "", fmt_num(tv, 2), ""], bold=True, fill=TOTAL_FILL)
    freeze(ws, "A6")
    return to_bytes(wb)


# --------------------------------------------------------------------------- #
# центр отчётов / импорт
# --------------------------------------------------------------------------- #
def generic_table(title: str, headers: list[str], rows, widths: list[int] | None = None,
                  subtitle: str | None = None) -> bytes:
    """Таблица центра отчётов — стриминговая сборка (write-only, этап C):
    прежний контракт и оформление, константная память на строку.
    `rows` может быть списком или генератором."""
    return stream_table(title, headers, rows, widths, subtitle)


def csv_export(headers: list[str], rows: list[list], sep: str = ";") -> bytes:
    import csv

    out = io.StringIO()
    out.write("\ufeff")  # BOM для Excel
    w = csv.writer(out, delimiter=sep, lineterminator="\r\n")
    w.writerow(headers)
    for row in rows:
        w.writerow(["" if v is None else v for v in row])
    return out.getvalue().encode("utf-8")


def import_template(sheet: str, columns: list[str], example: list | None = None) -> bytes:
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    # openpyxl запрещает \ / * ? : [ ] в имени листа — sanitize (как в выгрузках)
    import re as _re
    ws.title = (_re.sub(r"[\\/*?:\[\]]", "-", sheet)[:31].strip() or "Шаблон")
    ws.merge_cells(f"A1:{get_column_letter(max(len(columns), 1))}1")
    c = ws.cell(row=1, column=1, value=f"{BRAND} · шаблон импорта: {sheet}")
    c.font = BODY_BOLD
    c.alignment = LEFT
    for i, h in enumerate(columns, start=1):
        cell = ws.cell(row=2, column=i, value=h)
        cell.font = HEAD_FONT
        cell.fill = HEAD_FILL
        cell.border = BOX
        cell.alignment = CENTER
        ws.column_dimensions[get_column_letter(i)].width = 22
    if example:
        for i, v in enumerate(example, start=1):
            cell = ws.cell(row=3, column=i, value=v)
            cell.font = SMALL_FONT
            cell.border = BOX
    return to_bytes(wb)
