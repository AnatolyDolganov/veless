"""ЭТАЛОННАЯ ФОРМА ЗАКАЗЧИКА: «Отчёт за смену» (GET /api/reports/{id}/shift.xlsx).

Визуальный облик повторяет эталонный бланк заказчика
(«отчёт Терзич Горан 19.06.26 (1).xlsx»), но двуязычность исключена —
форма выводится только на русском языке. Одна таблица смены, в которой
ПОД каждой работой идут её подпозиции-детали (арматура) и привязанные
к работе материалы; справа — список рабочих с матрицей занятости по
номерам работ; внизу — «Сумма часов за смену»,
«По карнету» и подпись прораба.

Состав формы (по требованию заказчика):
  * шапка — объект, дата, подрядчик, ДЕНЬ/НОЧЬ, ФИО и шифр прораба;
  * колонка A — «№ п/п» (сквозная нумерация);
  * работы с подпозициями-деталями «Ф16 А500 = 2170 кг (поз., альбом, шт)»
    и автосуммой объёма из деталей;
  * материалы, привязанные к работе, отображаются под этой работой;
  * часы за смену в матрице и итогах;
  * матрица занятости рабочих по номерам работ (при >10 работ продолжается
    на том же листе — без ограничения в 10 колонок);
  * всего часов;
  * техника с гос. номером и машино-часами (и простоем);
  * сумма часов; блок «Итоги под каждый вид работ» ИСКЛЮЧЁН из формы;
  * подписи прораба и начальника участка.

A4, альбомная ориентация, нормализованные шрифты (Arial).
"""
from __future__ import annotations

import base64
from decimal import Decimal, ROUND_HALF_UP
from datetime import date as _date
from datetime import datetime
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import ShiftReport, User
from .shop_autofact import group_shop_records, is_shop_work, report_shop_records, report_work_allocations
from .xlsx import (
    BODY_BOLD,
    BODY_FONT,
    BOX,
    CENTER,
    HEAD_FILL,
    HEAD_FONT,
    LEFT,
    RIGHT,
    SMALL_FONT,
    TITLE_FONT,
    TOTAL_FILL,
    WARN_FILL,
    fmt_date,
    fmt_num,
    set_landscape_a4,
)

MACHINERY_HEADING = "2. Работа строительной техники (использованная техника)"

# Логотип из эталонного бланка заказчика («отчёт Терзич Горан 19.06.26 (1).xlsx»)
# — размещается в форме отчёта сверху слева, как в образце.
LOGO_PATH = Path(__file__).resolve().parent.parent / "static" / "images" / "report-logo.png"
LOGO_B64 = ""           # заполняется при импорте (для HTML-печати)
if LOGO_PATH.exists():
    LOGO_B64 = base64.b64encode(LOGO_PATH.read_bytes()).decode()

MONTHS = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
]


def _f(v, digits=1):
    if v is None or v == "":
        return "—"
    try:
        return f"{float(v):,.{digits}f}".replace(",", " ")
    except (TypeError, ValueError):
        return str(v)


def _met_fixed(value: float, digits: int = 1) -> str:
    # Match JavaScript toFixed in the web report, including exact ties.
    number = Decimal.from_float(float(value) or 0.0)
    return format(number.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP), "f")


def met_weather_line(report) -> str | None:
    data = report.met_weather
    if not data:
        return None
    instant = datetime.fromisoformat(data["updated_at"].replace("Z", "+00:00"))
    timezone_name = settings.rollcall_timezone
    time = instant.astimezone(ZoneInfo(timezone_name)).strftime("%d.%m.%Y %H:%M")
    period = data.get("precipitation_period_hours", 1)
    return (f'{data["text_ru"]}; {_met_fixed(data["temp_c"])} °C, ощущается {_met_fixed(data["feels_like_c"])} °C; '
            f'ветер {_met_fixed(data["wind_ms"])} м/с, направление {_met_fixed(data["wind_dir"], 0)}°; '
            f'влажность {_met_fixed(data["humidity"], 0)}%; '
            f'осадки {_met_fixed(data["precipitation_mm"], 1)} мм за {period} ч\n'
            f'{time} ({timezone_name}){" · данные устарели" if data.get("stale") else ""}')


def _ru_date(d) -> str:
    if isinstance(d, str):
        return d
    if not isinstance(d, _date):
        d = getattr(d, "date", lambda: d)()
    return f"«{d.day:02d}» {MONTHS[d.month - 1]} {d.year} г."


def _num(v, digits=1):
    if v is None:
        return ""
    try:
        return round(float(v), digits)
    except (TypeError, ValueError):
        return v


def _style(cell, *, font=BODY_FONT, align=LEFT, fill=None, border=BOX):
    cell.font = font
    cell.alignment = align
    if fill:
        cell.fill = fill
    if border:
        cell.border = border
    return cell


# Измеряем текст для высоты строк; ширина столбцов задаётся макетом.
CELL_PAD_UNITS = 2.0

_FONT_FILES = {
    (False, False): "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    (True, False): "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    (False, True): "/usr/share/fonts/truetype/liberation/LiberationSans-Italic.ttf",
    (True, True): "/usr/share/fonts/truetype/liberation/LiberationSans-BoldItalic.ttf",
}
_font_cache: dict = {}


def _pil_font(pt: float, bold: bool, italic: bool):
    key = (round(pt * 2), bold, italic)
    if key not in _font_cache:
        path = _FONT_FILES.get((bold, italic))
        try:
            from PIL import ImageFont
            _font_cache[key] = ImageFont.truetype(path, max(4, int(round(pt * 4))))
        except Exception:                   # pragma: no cover — нет PIL/шрифта
            _font_cache[key] = None
    return _font_cache[key]


def _text_units(text, pt: float = 10.0, bold: bool = False,
                italic: bool = False) -> float:
    """Ширина однострочного текста в символьных единицах ширины колонок
    Excel (при базовом шрифте 10 pt); перенос не допускается."""
    s = " ".join(str(text or "").split())
    if not s:
        return 0.0
    f = _pil_font(pt, bold, italic)
    reference = _pil_font(10.0, False, False)
    if f is not None and reference is not None:
        # Excel задаёт ширину в количестве цифр стандартного шрифта, не в em.
        return f.getlength(s) / reference.getlength("0")
    return len(s) * pt / 10.0  # консервативная оценка при отсутствии шрифта


def _put(ws, row, col, value, *, font=BODY_FONT, align=LEFT, fill=None,
         border=BOX, avail_width=None):
    if avail_width is not None and isinstance(value, str) and value.strip():
        align = Alignment(horizontal=align.horizontal, vertical="center", wrap_text=True)
        capacity = max(avail_width - CELL_PAD_UNITS, 1)
        pt = font.size or 10
        lines = 0
        for paragraph in value.split("\n"):
            lines += 1
            line = ""
            for word in paragraph.split():
                candidate = f"{line} {word}".lstrip()
                if line and _text_units(candidate, pt, font.bold, font.italic) > capacity:
                    lines += 1
                    line = word
                else:
                    line = candidate
                # Excel переносит также непрерывный текст, если он шире ячейки.
                while _text_units(line, pt, font.bold, font.italic) > capacity and len(line) > 1:
                    end = 1
                    while end < len(line) and _text_units(line[:end + 1], pt, font.bold, font.italic) <= capacity:
                        end += 1
                    line = line[end:]
                    if line:
                        lines += 1
        height = min(409, lines * (pt + 3) + 3)
        ws.row_dimensions[row].height = max(ws.row_dimensions[row].height or 0, height)
    cell = ws.cell(row=row, column=col, value=value)
    if isinstance(value, str):
        cell.data_type = "s"
    return _style(cell, font=font, align=align, fill=fill, border=border)


def _work_place(item) -> str:
    parts = []
    if getattr(item, "section", None):
        parts.append(f"секция {item.section.name}")
    if getattr(item, "album", None):
        parts.append(f"альбом {item.album.code}")
    if item.construction:
        parts.append(f"{item.construction.designation} · {item.construction.name}")
    return ", ".join(parts)


def _detail_text(ri) -> str:
    """Подпозиция-деталь: «Ф16 А500 = 2170 кг (поз. 12, КЖ-15.1, 140 шт)»."""
    pos = ri.position
    d = int(pos.diameter) if pos and pos.diameter else None
    grade = (pos.grade if pos else "") or ""
    head = f"Ф{d} {grade}".strip() if d else "Арматура"
    album = pos.album_code if pos else ""
    pno = pos.position_no if pos else ""
    bits = [b for b in [f"поз. {pno}" if pno else "", album] if b]
    return f"{head} = {fmt_num(ri.weight, 1)} кг ({', '.join(bits)}, {fmt_num(ri.count, 0)} шт)"



def _shop_detail_text(record: dict) -> str:
    parts = [
        f"альбом РД {record['album_code'] or '—'}",
        record["construct"] or "",
        record["element"] or "",
        f"поз. {record['position_no'] or '—'}",
        f"Ø{fmt_num(record['diameter'], 2)}" if record["diameter"] else "",
        record["grade"] or "",
        f"{fmt_num(record['count'], 3)} шт",
        f"{fmt_num(record['length'], 3)} м" if record["length"] is not None else "",
        f"{fmt_num(record['weight_per_meter'], 3)} кг/м" if record["weight_per_meter"] is not None else "",
        f"{fmt_num(record['weight'], 3)} кг",
    ]
    return " · ".join(p for p in parts if p)


def _material_text(mi) -> str:
    """Материал, привязанный к работе: «Материал — 25.0 шт · примечание»."""
    name = (mi.manual_name or (mi.material.name if mi.material else None)
            or (mi.material_type.name if mi.material_type else None) or "Материал")
    unit = mi.unit.name if mi.unit else ""
    txt = f"{name} — {fmt_num(mi.quantity, 3)} {unit}".rstrip()
    if mi.construction:
        txt += f" · {mi.construction.designation} · {mi.construction.name}"
    if mi.note:
        txt += f" · {mi.note}"
    return txt


def _materials_of(item) -> list:
    """Материалы, привязанные к этой работе (отображаются под ней в форме)."""
    report = item.report
    return [m for m in (report.material_items or []) if m.work_item_id == item.id]


# --------------------------------------------------------------------------- #
def build_shift_report(db: Session, report: ShiftReport, *, site_name: str | None = None) -> Workbook:
    """Сборка книги «Отчёт за смену» — по образцу бланка заказчика."""
    foreman: User = report.foreman
    site_name = site_name or (report.site.name if report.site else "—")
    contractor = (foreman.organization.name if foreman.organization else site_name)

    wb = Workbook()
    ws: Worksheet = wb.active
    ws.title = "Отчёт за смену"
    set_landscape_a4(ws)

    items = list(report.work_items)
    allocations = report_work_allocations(report)
    shop_albums = group_shop_records(report_shop_records(db, report))
    present = [rc for rc in (report.rollcall or []) if rc.present]
    # Работы A:E, рабочие F:G, справа — номера работ и итог.
    total_col = 8 + len(items)
    n_cols = max(9, total_col)
    last_col = get_column_letter(n_cols)
    widths = [12, 43, 22, 11, 12, 14, 32] + [6] * len(items) + [24]
    if not items:
        widths.append(12)
    for col, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col)].width = width

    def put(row, first, last, value, **style):
        if first < last:
            ws.merge_cells(start_row=row, start_column=first, end_row=row, end_column=last)
        return _put(ws, row, first, value, avail_width=sum(widths[first - 1:last]), **style)

    worker_names = {rc.worker_id: rc.worker.full_name if rc.worker else f"#{rc.worker_id}"
                    for rc in present}
    hours_by_worker: dict[int, dict[int, float]] = {rc.worker_id: {} for rc in present}
    machinery = list(report.machinery_items or [])
    loose_materials = [m for m in (report.material_items or []) if not m.work_item_id]
    r = 1

    # --- шапка -------------------------------------------------------------
    # Логотип — сверху слева, как в эталонном бланке заказчика.
    if LOGO_PATH.exists():
        try:
            logo = XLImage(str(LOGO_PATH))          # 420×65 px
            logo.width, logo.height = 370, logo.height * 370 / logo.width
            logo.anchor = "A1"
            ws.add_image(logo)
        except Exception:                           # pragma: no cover
            pass
    ws.row_dimensions[1].height = 30                # место под логотип (слева)
    put(1, 3, n_cols, "ОТЧЁТ О ВЫПОЛНЕННЫХ РАБОТАХ ЗА СМЕНУ",
        font=TITLE_FONT, align=CENTER, border=None)
    r = 3

    shift_mark = ("☑ ДЕНЬ      ☐ НОЧЬ" if report.shift == "day"
                  else "☐ ДЕНЬ      ☑ НОЧЬ")
    head_rows = [
        ("Объект", site_name,
         "Обозначить", shift_mark),
        ("Дата смены", _ru_date(report.report_date),
         "Подрядчик", contractor),
        ("Ф.И.О. прораба (мастера)", foreman.full_name,
         "Шифр прораба", foreman.code or "—"),
        ("Погода · MET Norway", met_weather_line(report) or "Нет данных для этой смены",
         "Статус отчёта", {"draft": "черновик", "submitted": "отправлен",
                           "verified": "проверен", "returned": "возвращён"}.get(report.status, report.status)),
    ]
    for left_label, left_val, right_label, right_val in head_rows:
        put(r, 1, 2, left_label, font=BODY_BOLD, fill=TOTAL_FILL)
        put(r, 3, 6, left_val, align=CENTER)
        put(r, 7, 7, right_label, font=BODY_BOLD, fill=TOTAL_FILL)
        put(r, 8, n_cols, right_val, align=CENTER)
        r += 1
    r += 1

    put(r, 1, n_cols, "1. Выполнение работ за смену (материалы указаны под своей работой)",
        font=BODY_BOLD, border=None)
    r += 1
    head_row = r
    headers = [(1, 1, "№ п/п"),
               (2, 3, "Наименование вида строительных работ, оси, отметки"),
               (4, 4, "Ед. изм."), (5, 5, "Итого выполнено"),
               (6, 7, "Список рабочих")]
    headers.extend((7 + no, 7 + no, str(no)) for no in range(1, len(items) + 1))
    headers.append((total_col, n_cols, "К-во отработанных часов"))
    for first, last, label in headers:
        put(r, first, last, label, font=HEAD_FONT, align=CENTER, fill=HEAD_FILL)
    ws.row_dimensions[r].height = max(24, ws.row_dimensions[r].height)
    body_start = r = r + 1

    def detail(row, label, value, **style):
        _style(ws.cell(row=row, column=1, value=label), font=SMALL_FONT, align=CENTER)
        put(row, 2, 5, value, font=SMALL_FONT, **style)

    for no, item in enumerate(items, start=1):
        wt = item.work_type
        unit = item.manual_unit.name if item.manual_unit else (wt.unit.name if wt and wt.unit else "")
        details = list(item.rebar_items or [])
        shop_work = is_shop_work(item)
        if details:
            unit = "кг"
        volume = (round(sum(float(d.weight or 0) for d in details), 3)
                  if details else float(item.volume or 0))
        place = _work_place(item)
        title = (item.manual_name or (wt.name if wt else "Работа")) + (f" ({place})" if place else "")
        if item.is_hidden:
            title += " · скрытые работы"

        _style(ws.cell(row=r, column=1, value=no), align=CENTER)
        put(r, 2, 3, title, font=BODY_BOLD, fill=WARN_FILL if item.is_hidden else None)
        put(r, 4, 4, unit, align=CENTER)
        put(r, 5, 5, fmt_num(volume, 3 if shop_work else 2), align=RIGHT)
        r += 1
        if item.deviation_reason:
            detail(r, None, f"Причина отклонения: {item.deviation_reason}", fill=WARN_FILL)
            r += 1
        for k, entry in enumerate(details, start=1):
            detail(r, f"{no}.{k}", _detail_text(entry))
            r += 1
        if shop_work:
            for k, album in enumerate(shop_albums, start=1):
                label = f"{no}.{len(details) + k}"
                title = f"Альбом РД {album['album_code']}" if album["album_code"] else "Без альбома РД"
                if album["album_name"]:
                    title += f" · {album['album_name']}"
                _style(ws.cell(row=r, column=1, value=label), font=SMALL_FONT, align=CENTER)
                put(r, 2, 3, title, font=BODY_BOLD)
                put(r, 4, 4, "кг", align=CENTER)
                put(r, 5, 5, fmt_num(album["weight"], 3), align=RIGHT)
                r += 1
                for j, record in enumerate(album["records"], start=1):
                    detail(r, f"{label}.{j}", _shop_detail_text(record))
                    r += 1
        for k, material in enumerate(_materials_of(item), start=1):
            detail(r, f"м.{no}.{k}", "Материал: " + _material_text(material))
            r += 1
        for worker_id, worker, hours in allocations[item.id]:
            worker_names.setdefault(worker_id, worker.full_name if worker else f"#{worker_id}")
            per = hours_by_worker.setdefault(worker_id, {})
            per[no] = per.get(no, 0.0) + float(hours or 0)

    for k, material in enumerate(loose_materials, start=1):
        detail(r, f"м.{k}", "Материал (без привязки к работе): " + _material_text(material))
        r += 1

    worker_end = body_start
    for wid in sorted(worker_names, key=worker_names.get):
        per = hours_by_worker[wid]
        put(worker_end, 6, 7, worker_names[wid])
        for no in range(1, len(items) + 1):
            value = per.get(no)
            _style(ws.cell(row=worker_end, column=7 + no, value=fmt_num(value, 1) if value else None),
                   align=CENTER)
        put(worker_end, total_col, n_cols, fmt_num(sum(per.values()), 1), align=CENTER, font=BODY_BOLD)
        worker_end += 1

    for row in range(body_start, max(r, worker_end)):
        for col in range(1, n_cols + 1):
            cell = ws.cell(row=row, column=col)
            if not cell.has_style:
                _style(cell)
    r = max(r, worker_end)
    put(r, 1, 5, None, fill=TOTAL_FILL)
    put(r, 6, 7, "Итого часов по работам", font=BODY_BOLD, fill=TOTAL_FILL)
    col_sum = 0.0
    for no in range(1, len(items) + 1):
        value = sum(per.get(no, 0.0) for per in hours_by_worker.values())
        col_sum += value
        _style(ws.cell(row=r, column=7 + no, value=fmt_num(value, 1) if value else None),
               align=CENTER, font=BODY_BOLD, fill=TOTAL_FILL)
    put(r, total_col, n_cols, fmt_num(col_sum, 1), font=BODY_BOLD, align=CENTER, fill=TOTAL_FILL)
    r += 1

    # --- техника (справочный блок под таблицей смены) ----------------------
    put(r, 1, n_cols, MACHINERY_HEADING,
        font=BODY_BOLD, border=None)
    r += 1
    for first, last, label in [(1, 1, "№"), (2, 3, "Тип техники"), (4, 4, "Гос. номер"),
                               (5, 5, "Машино-часы"), (6, 6, "Простой, ч"), (7, n_cols, "Причина простоя")]:
        put(r, first, last, label, font=HEAD_FONT, align=CENTER, fill=HEAD_FILL)
    r += 1
    total_mh = total_idle = 0.0
    if not machinery:
        put(r, 1, n_cols, "Техника в смену не задействована", font=SMALL_FONT)
        r += 1
    for i, m in enumerate(machinery, start=1):
        machine = m.machinery
        mt = machine.machinery_type.name if machine and machine.machinery_type else "—"
        total_mh += float(m.hours_work or 0)
        total_idle += float(m.hours_idle or 0)
        put(r, 1, 1, i, align=CENTER)
        put(r, 2, 3, mt)
        put(r, 4, 4, (machine.plate_number if machine else "") or "", align=CENTER)
        put(r, 5, 5, fmt_num(m.hours_work, 1), align=RIGHT)
        put(r, 6, 6, fmt_num(m.hours_idle, 1), align=RIGHT)
        put(r, 7, n_cols, m.idle_reason or "", font=SMALL_FONT)
        r += 1
    if machinery:
        put(r, 1, 4, "ИТОГО машино-часов", font=BODY_BOLD, fill=TOTAL_FILL)
        put(r, 5, 5, fmt_num(total_mh, 1), font=BODY_BOLD, align=RIGHT, fill=TOTAL_FILL)
        put(r, 6, 6, fmt_num(total_idle, 1), font=BODY_BOLD, align=RIGHT, fill=TOTAL_FILL)
        put(r, 7, n_cols, None, fill=TOTAL_FILL)
        r += 1
    r += 1

    # --- сумма часов -------------------------------------------------------
    rollcall = list(report.rollcall or [])
    present = [x for x in rollcall if x.present]
    timesheet_hours = sum(x.effective_hours for x in present)
    put(r, 1, 3, "Сумма часов за смену", font=BODY_BOLD, fill=TOTAL_FILL)
    put(r, 4, 4, fmt_num(max(col_sum, timesheet_hours), 1), font=TITLE_FONT, align=CENTER, fill=TOTAL_FILL)
    put(r, 5, n_cols,
        f"(по работам (часы исполнителей) — {fmt_num(col_sum, 1)} ч; табель / по карнету — "
        f"{fmt_num(timesheet_hours, 1)} ч; явка — {len(present)} чел. из "
        f"{len(rollcall)}; техника — {fmt_num(total_mh, 1)} маш.-ч, простой "
        f"{fmt_num(total_idle, 1)} ч)",
        font=SMALL_FONT, fill=TOTAL_FILL)
    r += 2

    # --- подписи -----------------------------------------------------------
    chief = db.scalar(select(User).where(User.effective_role == "manager", User.is_active.is_(True)))
    for label, sig, verb, name, unsigned in [
        ("Подпись прораба", report.signature, "подписано", foreman.full_name, "не подписан"),
        ("Начальник участка", report.office_signature, "ознакомлен", chief.full_name if chief else "", "—"),
    ]:
        put(r, 1, 3, label, font=BODY_BOLD, border=None)
        stamp = f"{verb} {sig.get('signed_at', '')[:16].replace('T', ' ')}" if sig else unsigned
        put(r, 4, 5, stamp, font=SMALL_FONT, border=None)
        put(r, 6, n_cols, "________________ / " + (name or ""), border=None)
        r += 1
    r += 1
    if report.return_reason:
        put(r, 1, n_cols, f"Замечания офиса (возврат №{report.return_count}): {report.return_reason}",
            font=SMALL_FONT, fill=WARN_FILL)
        r += 1

    # нормализованные шрифты + печать
    for row in ws.iter_rows(min_row=1, max_row=r, max_col=n_cols):
        for c in row:
            if c.font is None or not c.font.name:
                c.font = BODY_FONT
    ws.print_title_rows = f"{head_row}:{head_row}"
    ws.print_area = f"A1:{last_col}{r}"
    return wb


def shift_report_bytes(db: Session, report: ShiftReport, site_name: str | None = None) -> bytes:
    from .xlsx import to_bytes

    return to_bytes(build_shift_report(db, report, site_name=site_name))
