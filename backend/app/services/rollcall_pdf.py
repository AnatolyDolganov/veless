"""Табель явки по текущим данным сохранённой переклички."""
from reportlab.lib import colors
from reportlab.lib.units import mm

from .pdf import build_pdf
from .work_location import place_path


def rollcall_pdf(report) -> bytes:
    rows = sorted(report.rollcall, key=lambda row: (row.worker.full_name if row.worker else "", row.worker_id))
    present = sum(bool(row.present) for row in rows)
    default_place = place_path(report.section, report.album, report.zone) or report.site.name
    table = []
    for index, row in enumerate(rows, 1):
        worker = row.worker
        location = (place_path(row.section, row.album, row.zone) if not row.inherits_place else "") or default_place
        table.append([
            index, worker.full_name if worker else f"#{row.worker_id}",
            "Вышел" if row.present else f"Не вышел: {row.absence_reason or 'не указано'}",
            location if row.present else "—",
        ])
    shift = "Ночная" if report.shift == "night" else "Дневная"
    return build_pdf("Табель на начало смены", [
        ("kv", [
            ("Дата и смена", f"{report.report_date:%d.%m.%Y} · {shift}"),
            ("Прораб", report.foreman.full_name),
            ("Объект", report.site.name),
            ("Численность", f"По списку: {len(rows)} · вышло: {present} · отсутствуют: {len(rows) - present}"),
        ]),
        ("note", "Текущие сохранённые данные переклички на момент формирования. Отработанные часы не указаны."),
        ("table", ["№", "ФИО", "Явка / причина отсутствия", "Место работ"],
         table, [10 * mm, 55 * mm, 47 * mm, 72 * mm]),
    ], landscape_=False, table_header_text_color=colors.white)
