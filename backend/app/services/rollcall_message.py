"""Plain text copy of the submitted rollcall."""
from __future__ import annotations

from ..models import ShiftReport
from .work_location import place_path


def format_rollcall(report: ShiftReport, *, correction: bool) -> str:
    heading = "Уточнение переклички" if correction else "Перекличка"
    shift = "Ночная" if report.shift == "night" else "Дневная"
    present = [row for row in report.rollcall if row.present]
    absent = [
        f"• {row.worker.full_name if row.worker else f'#{row.worker_id}'} — {row.absence_reason}"
        for row in report.rollcall if not row.present
    ]

    def short_place(section, album, zone):
        return place_path(section, album, zone, max_parts=3)

    report_place = short_place(report.section, report.album, report.zone)
    places = dict.fromkeys(
        (short_place(row.section, row.album, row.zone) if not row.inherits_place else "")
        or report_place for row in present
    )
    location = " / ".join(filter(None, places)) or report_place
    site = report.site.name
    return "\n".join([
        f"{heading} · {report.report_date:%d.%m.%Y} · {shift} смена",
        f"Прораб: {report.foreman.full_name}",
        f"По табелю: {len(report.rollcall)} · На выходе: {len(present)}",
        f"Место работ: {location or site}",
        f"Фронт работ: {report.rollcall_front or 'не указан'}",
        *(["Отсутствуют:", *absent] if absent else ["Отсутствующих нет"]),
    ])
