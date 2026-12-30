"""Утренняя численность офиса (страница «Численность», /headcount).

Сколько сотрудников на работах за дату — с сортировкой по местам выполнения
работ (секция/альбом), списками людей, разрезом по прорабам и предупреждением
«перекличка не подана». Доступ — офис (прораб получает 403).
"""
from __future__ import annotations

from collections import Counter
from datetime import date as _date
from datetime import datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import HTMLResponse
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, lazyload, load_only

from ..database import get_db
from ..config import settings
from ..deps import parse_date
from ..services.work_location import place_path
from ..models import (
    DrawingAlbum,
    Section,
    ShiftReport,
    ShiftRollcall,
    Site,
    User,
    Worker,
)
from ..security import FOREMAN, OFFICE_ROLES, current_user, ensure_page_read_roles, has_granted_page_read
from ..services.xlsx import (
    ALT_FILL,
    TOTAL_FILL,
    brand_header,
    filename,
    fmt_date,
    fmt_num,
    freeze,
    set_landscape_a4,
    table_header,
    to_bytes,
    write_row,
)

router = APIRouter(prefix="/headcount", tags=["headcount"])
DbDep = Annotated[Session, Depends(get_db)]
SHIFT_TITLE = {"day": "ДЕНЬ", "night": "НОЧЬ"}


def _office(user: User) -> None:
    if user.effective_role == FOREMAN and not has_granted_page_read(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "«Утренняя численность» — офисный экран (прорабу недоступен)")
    ensure_page_read_roles(user, OFFICE_ROLES)


def _collect(db: Session, day: _date, shift: str | None) -> dict:
    q = select(ShiftReport).where(ShiftReport.report_date == day)
    if shift:
        q = q.where(ShiftReport.shift == shift)
    reports = list(db.scalars(q.order_by(ShiftReport.foreman_id)).all())
    foremen = list(db.scalars(select(User).where(User.effective_role == FOREMAN,
                                                 User.is_active.is_(True))).all())

    people: dict[int, dict] = {}
    by_place: dict[tuple, dict] = {}
    by_foreman: list[dict] = []
    missing: list[dict] = []
    total_hours = 0.0

    for r in reports:
        brigade = [x for x in (r.rollcall or []) if x.present] if r.rollcall_at else []
        by_foreman.append({
            "foreman_id": r.foreman_id,
            "foreman": r.foreman.full_name if r.foreman else f"#{r.foreman_id}",
            "code": (r.foreman.code if r.foreman else None) or "",
            "shift": r.shift,
            "report_id": r.id,
            "status": r.status,
            "rollcall_at": r.rollcall_at.isoformat() if r.rollcall_at else None,
            "brigade": len(brigade),
            "brigade_listed": len(r.rollcall or []) if r.rollcall_at else 0,
            "absent": sum(1 for x in (r.rollcall or []) if not x.present) if r.rollcall_at else 0,
            "hours": round(sum(x.effective_hours for x in brigade), 1),
            "rollcall_submitted": bool(r.rollcall_at),
            "places": sorted({place_path(x.section, x.album, x.zone) or "не указано" for x in brigade}),
        })
        total_hours += sum(x.effective_hours for x in brigade)
        if not r.rollcall_at:
            missing.append({
                "foreman_id": r.foreman_id,
                "foreman": r.foreman.full_name if r.foreman else f"#{r.foreman_id}",
                "shift": r.shift, "report_id": r.id,
                "warning": "перекличка не подана",
            })
        for x in brigade:
            w = x.worker
            key = (x.zone_id, x.section_id, x.album_id)
            bucket = by_place.setdefault(key, {
                "place": place_path(x.section, x.album, x.zone) or "Место работ не указано",
                "section": x.section.name if x.section else None,
                "section_id": x.section_id,
                "album": x.album.code if x.album else None,
                "album_id": x.album_id,
                "count": 0, "hours": 0.0, "people": [], "foremen": set(),
            })
            bucket["count"] += 1
            bucket["hours"] += x.effective_hours
            bucket["people"].append({
                "worker_id": x.worker_id,
                "full_name": w.full_name if w else f"#{x.worker_id}",
                "speciality": (w.speciality.name if w and w.speciality else None),
                "position": (w.position.name if w and w.position else None),
                "organization": (w.organization.name if w and w.organization else None),
                "hours": x.effective_hours,
                "foreman": r.foreman.full_name if r.foreman else None,
                "foreman_id": r.foreman_id,
                "shift": r.shift,
            })
            bucket["foremen"].add(r.foreman.full_name if r.foreman else "")
            people[x.worker_id] = bucket["people"][-1]

    # прорабы, у которых отчёта за дату нет вовсе
    reported = {r.foreman_id for r in reports}
    for f in foremen:
        if f.id not in reported:
            missing.append({"foreman_id": f.id, "foreman": f.full_name, "shift": None,
                            "report_id": None, "warning": "перекличка не подана (отчёт не создан)"})

    places = []
    for b in by_place.values():
        b["hours"] = round(b["hours"], 1)
        b["foremen"] = sorted(x for x in b["foremen"] if x)
        places.append(b)
    places.sort(key=lambda x: (x["section"] or "яяя", x["album"] or "", -x["count"]))
    return {
        "date": day.isoformat(),
        "shift": shift,
        "reports": len(reports),
        "foremen_expected": len(foremen),
        "total_people": len(people),
        "entries": sum(b["count"] for b in places),
        "total_hours": round(total_hours, 1),
        "places": places,
        "by_foreman": by_foreman,
        "missing_rollcall": missing,
        "warnings": [m["warning"] + f": {m['foreman']}" for m in missing],
    }


@router.get("")
def headcount(db: DbDep, user=Depends(current_user), on_date: str | None = None,
              shift: str | None = None, section_id: int | None = None,
              album_id: int | None = None, sort: str = "place"):
    """Сколько сотрудников на работах за дату (сортировка по местам выполнения работ)."""
    _office(user)
    day = parse_date(on_date) or _date.today()
    data = _collect(db, day, shift)
    if section_id:
        data["places"] = [p for p in data["places"] if p["section_id"] == section_id]
    if album_id:
        data["places"] = [p for p in data["places"] if p["album_id"] == album_id]
    if sort == "count":
        data["places"].sort(key=lambda p: -p["count"])
    elif sort == "hours":
        data["places"].sort(key=lambda p: -p["hours"])
    data["filters"] = {"section_id": section_id, "album_id": album_id, "sort": sort}
    return data


def _daily_object(path: str) -> str | None:
    # Match the same nearest named branch as the object KPI cards.
    for part in reversed(path.split("→")):
        name = part.strip().casefold()
        if name == "взис":
            return "vzis"
        if name == "аэровокзальный комплекс":
            return "terminal"
    return None


@router.get("/daily-dashboard")
def daily_dashboard(db: DbDep, user=Depends(current_user), on_date: _date | None = None):
    """Сводка поданных перекличек за ночь до даты и день даты."""
    _office(user)
    day = on_date or datetime.now(ZoneInfo(settings.rollcall_timezone)).date()
    if day == _date.min:
        raise HTTPException(422, "Для выбранной даты нет предыдущего дня")
    night = day - timedelta(days=1)
    rows = db.execute(
        select(ShiftReport.id, ShiftReport.report_date, ShiftReport.shift,
               ShiftReport.rollcall_at, ShiftReport.rollcall_updated_at, ShiftReport.rollcall_front,
               User.id.label("foreman_id"), User.full_name, User.code, ShiftRollcall)
        .join(User, User.id == ShiftReport.foreman_id)
        .outerjoin(ShiftRollcall, and_(ShiftRollcall.report_id == ShiftReport.id,
                                      ShiftReport.rollcall_at.is_not(None)))
        .options(load_only(ShiftRollcall.present, ShiftRollcall.absence_reason,
                           ShiftRollcall.section_id, ShiftRollcall.album_id, ShiftRollcall.zone_id),
                 lazyload(ShiftRollcall.worker))
        .where(or_(and_(ShiftReport.report_date == night, ShiftReport.shift == "night"),
                   and_(ShiftReport.report_date == day, ShiftReport.shift == "day")))
        .order_by(ShiftReport.report_date, ShiftReport.shift, User.full_name, ShiftReport.id)
    ).all()
    shifts = {"night": {"date": night.isoformat(), "people": 0, "submitted": 0},
              "day": {"date": day.isoformat(), "people": 0, "submitted": 0}}
    reports_by_id = {}
    for row in rows:
        submitted = row.rollcall_at is not None
        if row.id not in reports_by_id:
            if submitted:
                shifts[row.shift]["submitted"] += 1
            reports_by_id[row.id] = {
                "report_id": row.id, "date": row.report_date.isoformat(), "shift": row.shift,
                "foreman_id": row.foreman_id, "foreman": row.full_name, "code": row.code or "",
                "people": 0 if submitted else None, "brigade_size": 0 if submitted else None,
                "rollcall_at": row.rollcall_at.isoformat() if submitted else None,
                "rollcall_updated_at": row.rollcall_updated_at.isoformat() if row.rollcall_updated_at else None,
                "front": ((row.rollcall_front or "").strip() or None) if submitted else None,
                "absence_reasons": Counter(), "places": Counter(), "albums": Counter(),
                "terminal_albums": Counter(),
            }
        rollcall = row.ShiftRollcall
        if rollcall is None:
            continue
        report = reports_by_id[row.id]
        report["brigade_size"] += 1
        if rollcall.present:
            report["people"] += 1
            shifts[row.shift]["people"] += 1
            path = place_path(rollcall.section, rollcall.album, rollcall.zone)
            report["places"][path or None] += 1
            album = rollcall.album
            report["albums"][(rollcall.album_id, album.code if album else None)] += 1
            if album and _daily_object(path) == "terminal":
                report["terminal_albums"][(album.id, album.code)] += 1
        else:
            reason = (rollcall.absence_reason or "").strip().lower()
            report["absence_reasons"][None if reason in ("", "не вышел", "неизвестно") else reason] += 1
    reports = list(reports_by_id.values())
    for report in reports:
        for key, label in (("absence_reasons", "reason"), ("places", "path")):
            report[key] = [{label: name, "count": count}
                           for name, count in sorted(report[key].items(), key=lambda item: item[0] or "")]
        report["albums"] = [{"album_id": album_id, "code": code, "count": count}
                            for (album_id, code), count in sorted(
                                report["albums"].items(), key=lambda item: (item[0][0] is None, item[0][0] or 0))]
        report["terminal_albums"] = [{"album_id": album_id, "code": code, "count": count}
                                     for (album_id, code), count in sorted(report["terminal_albums"].items())]
    return {"date": day.isoformat(), "shifts": shifts,
            "total_people": shifts["night"]["people"] + shifts["day"]["people"], "reports": reports}


@router.get("/summary")
def headcount_summary(db: DbDep, user=Depends(current_user), days: int = 7,
                      date_to: str | None = None):
    """Динамика численности по дням и прорабам."""
    _office(user)
    end = parse_date(date_to) or _date.today()
    rows = []
    for i in range(max(min(days, 60), 1)):
        day = end - timedelta(days=i)
        d = _collect(db, day, None)
        rows.append({
            "date": day.isoformat(),
            "people": d["total_people"],
            "hours": d["total_hours"],
            "reports": d["reports"],
            "missing_rollcall": len(d["missing_rollcall"]),
            "by_foreman": {x["foreman"]: x["brigade"] for x in d["by_foreman"]},
        })
    rows.reverse()
    return {"items": rows, "period": {"from": rows[0]["date"] if rows else None,
                                      "to": end.isoformat()}}


@router.get("/export")
def headcount_export(db: DbDep, user=Depends(current_user), on_date: str | None = None,
                     shift: str | None = None):
    _office(user)
    day = parse_date(on_date) or _date.today()
    data = _collect(db, day, shift)
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Численность"
    set_landscape_a4(ws)
    r = brand_header(ws, "Утренняя численность на работах",
                     f"{fmt_date(day)}" + (f" · смена {SHIFT_TITLE[shift]}" if shift else "")
                     + f" · людей: {data['total_people']}, часов: {fmt_num(data['total_hours'], 1)}",
                     width=8)
    r = table_header(ws, r, ["№", "Место выполнения работ", "Секция", "Альбом РД",
                             "Сотрудников", "Часов", "Прорабы", "Специальности"],
                     [6, 34, 16, 14, 13, 10, 26, 40])
    for i, p in enumerate(data["places"], start=1):
        specs = sorted({x["speciality"] for x in p["people"] if x["speciality"]})
        r = write_row(ws, r, [i, p["place"], p["section"] or "", p["album"] or "",
                              p["count"], fmt_num(p["hours"], 1),
                              ", ".join(p["foremen"]), ", ".join(specs)],
                      fill=ALT_FILL if i % 2 == 0 else None)
    r = write_row(ws, r, ["", "ИТОГО", "", "", data["total_people"],
                          fmt_num(data["total_hours"], 1), "", ""], bold=True, fill=TOTAL_FILL)
    if data["missing_rollcall"]:
        r += 1
        for m in data["missing_rollcall"]:
            r = write_row(ws, r, ["", f"ВНИМАНИЕ: {m['warning']} — {m['foreman']}", "", "", "", "", "", ""],
                          bold=True, fill=TOTAL_FILL)

    ws2 = wb.create_sheet("Списки людей")
    set_landscape_a4(ws2)
    r = brand_header(ws2, "Списки сотрудников по местам выполнения работ", fmt_date(day), width=8)
    r = table_header(ws2, r, ["№", "Место работ", "ФИО", "Специальность", "Должность",
                              "Организация", "Прораб", "Часы"],
                     [6, 26, 30, 20, 22, 26, 22, 8])
    i = 0
    for p in data["places"]:
        for person in p["people"]:
            i += 1
            r = write_row(ws2, r, [i, p["place"], person["full_name"], person["speciality"] or "",
                                   person["position"] or "", person["organization"] or "",
                                   person["foreman"] or "", fmt_num(person["hours"], 1)],
                          small=True, fill=ALT_FILL if i % 2 == 0 else None)
    freeze(ws2, "A6")

    ws3 = wb.create_sheet("Разрез по прорабам")
    set_landscape_a4(ws3)
    r = brand_header(ws3, "Численность в разрезе прорабов", fmt_date(day), width=8)
    r = table_header(ws3, r, ["№", "Прораб", "Шифр", "Смена", "Перекличка", "Бригада",
                              "Не вышли", "Часы"],
                     [6, 28, 10, 10, 20, 10, 11, 9])
    for i, f in enumerate(data["by_foreman"], start=1):
        r = write_row(ws3, r, [i, f["foreman"], f["code"], SHIFT_TITLE.get(f["shift"], f["shift"] or ""),
                               f["rollcall_at"] or "НЕ ПОДАНА", f["brigade"], f["absent"],
                               fmt_num(f["hours"], 1)],
                      fill=TOTAL_FILL if not f["rollcall_at"] else None)
    freeze(ws3, "A6")
    return Response(to_bytes(wb),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":
                             f'attachment; filename="{filename("chislennost", day)}"'})


def _headcount_html_fragments(data: dict) -> tuple[str, str]:
    """HTML-строки и предупреждения печатной формы с обязательным экранированием."""
    from html import escape

    rows = []
    for i, p in enumerate(data["places"], start=1):
        names = ", ".join(escape(str(x["full_name"] or "")) for x in p["people"])
        foremen = ", ".join(escape(str(f or "")) for f in p["foremen"])
        place = escape(str(p["place"] or ""))
        rows.append(f'<tr><td class="c">{i}</td><td><b>{place}</b>'
                    f'<div class="small">{names}</div></td>'
                    f'<td class="c">{int(p["count"])}</td><td class="n">{escape(str(p["hours"]))}</td>'
                    f'<td class="small">{foremen}</td></tr>')
    warn = "".join(f'<div class="warn">ВНИМАНИЕ: {escape(str(w))}</div>' for w in data["warnings"])
    return "".join(rows), warn


@router.get("/print", response_class=HTMLResponse)
def headcount_print(db: DbDep, user=Depends(current_user), on_date: str | None = None,
                    shift: str | None = None):
    """Печать утренней численности (A4)."""
    _office(user)
    day = parse_date(on_date) or _date.today()
    data = _collect(db, day, shift)
    from ..services.print_html import CSS

    rows_html, warn = _headcount_html_fragments(data)
    return HTMLResponse(f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<title>Утренняя численность · {fmt_date(day)}</title><style>{CSS}</style></head><body>
<div class="toolbar"><button onclick="window.print()">Печать (A4)</button></div>
<h1>ВЕЛЕССТРОЙМОНТАЖ · УТРЕННЯЯ ЧИСЛЕННОСТЬ</h1>
<div class="sub">Аэровокзальный комплекс «Аэропорт Горно-Алтайск» · {fmt_date(day)}
{('· смена ' + SHIFT_TITLE[shift]) if shift else ''}</div>
<p><b>Сотрудников на работах: {data['total_people']}</b> · часов: {data['total_hours']} ·
отчётов: {data['reports']} из {data['foremen_expected']} прорабов</p>
{warn}
<table><thead><tr><th style="width:5%">№</th><th>Место выполнения работ (секция / альбом РД) и люди</th>
<th style="width:10%">Человек</th><th style="width:10%">Часов</th>
<th style="width:20%">Прорабы</th></tr></thead><tbody>
{rows_html or '<tr><td colspan="5" class="small">Нет данных — перекличка не подана</td></tr>'}
<tr class="total"><td></td><td>ИТОГО</td><td class="c">{data['total_people']}</td>
<td class="n">{data['total_hours']}</td><td></td></tr>
</tbody></table>
</body></html>""")


# --------------------------------------------------------------------------- #
# Табель сотрудников рабочих специальностей (страница «Табель персонала»)
# --------------------------------------------------------------------------- #
def _month_bounds(d: _date) -> tuple[_date, _date]:
    first = d.replace(day=1)
    next_m = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    return first, next_m - timedelta(days=1)


def _week_bounds(d: _date) -> tuple[_date, _date]:
    monday = d - timedelta(days=d.weekday())
    return monday, monday + timedelta(days=6)


def _period_bounds(period: str, on_date: _date, date_from: str | None, date_to: str | None):
    """Границы выбранного периода: смена / неделя / месяц / весь / произвольный."""
    if date_from or date_to:
        period = "custom"
    if period == "day":
        return period, on_date, on_date
    if period == "week":
        a, b = _week_bounds(on_date)
        return period, a, b
    if period == "month":
        a, b = _month_bounds(on_date)
        return period, a, b
    if period == "custom":
        a = parse_date(date_from)
        b = parse_date(date_to)
        return "custom", a, b
    return "all", None, None


@router.get("/timesheet")
def worker_timesheet(db: DbDep, user=Depends(current_user),
                     on_date: str | None = None,
                     period: str = Query("month", pattern="^(day|week|month|all|custom)$"),
                     date_from: str | None = None, date_to: str | None = None,
                     shift: str | None = None,
                     foreman_id: int | None = None, worker_id: int | None = None,
                     section_id: int | None = None, album_id: int | None = None,
                     organization_id: int | None = None, speciality_id: int | None = None,
                     search: str | None = None,
                     sort: str = Query("hours_period", pattern="^(name|hours_day|hours_week|"
                                                               "hours_month|hours_all|hours_period|days)$"),
                     order: str = Query("desc", pattern="^(asc|desc)$"),
                     limit: int = Query(100, le=1000), offset: int = 0):
    """Табель рабочих: ФИО, отработанное время за смену/неделю/месяц/весь период,
    места выполнения работ и у какого прораба в бригаде был каждый день.

    Доступ — офисные роли (прораб: 403).
    """
    _office(user)
    day = parse_date(on_date) or _date.today()
    period_key, p_from, p_to = _period_bounds(period, day, date_from, date_to)
    d_set = {day}
    w_from, w_to = _week_bounds(day)
    m_from, m_to = _month_bounds(day)

    q = (
        select(ShiftRollcall, ShiftReport, Worker)
        .join(ShiftReport, ShiftRollcall.report_id == ShiftReport.id)
        .join(Worker, ShiftRollcall.worker_id == Worker.id)
    )
    if shift:
        q = q.where(ShiftReport.shift == shift)
    if foreman_id:
        q = q.where(ShiftReport.foreman_id == foreman_id)
    if worker_id:
        q = q.where(ShiftRollcall.worker_id == worker_id)
    if section_id:
        q = q.where(ShiftRollcall.section_id == section_id)
    if album_id:
        q = q.where(ShiftRollcall.album_id == album_id)
    if organization_id:
        q = q.where(Worker.organization_id == organization_id)
    if speciality_id:
        q = q.where(Worker.speciality_id == speciality_id)
    if p_from:
        q = q.where(ShiftReport.report_date >= p_from)
    if p_to:
        q = q.where(ShiftReport.report_date <= p_to)
    rows = list(db.execute(q.order_by(ShiftReport.report_date, ShiftRollcall.id)).all())

    s = (search or "").strip().casefold()
    foremen_facet: dict[int, str] = {}
    section_facet: dict[int, str] = {}
    album_facet: dict[int, str] = {}
    org_facet: dict[int, str] = {}
    spec_facet: dict[int, str] = {}

    acc: dict[int, dict] = {}
    for rc, rep, wk in rows:
        fname = wk.full_name or ""
        if s and s not in fname.casefold():
            continue
        foreman_name = (rep.foreman.full_name if rep.foreman else f"#{rep.foreman_id}")
        foremen_facet.setdefault(rep.foreman_id, foreman_name)
        if rc.section_id and rc.section:
            section_facet.setdefault(rc.section_id, rc.section.name)
        if rc.album_id and rc.album:
            album_facet.setdefault(rc.album_id, rc.album.code)
        if wk.organization_id and wk.organization:
            org_facet.setdefault(wk.organization_id, wk.organization.name)
        if wk.speciality_id and wk.speciality:
            spec_facet.setdefault(wk.speciality_id, wk.speciality.name)

        a = acc.setdefault(wk.id, {
            "worker_id": wk.id, "full_name": fname,
            "speciality": wk.speciality.name if wk.speciality else None,
            "organization": wk.organization.name if wk.organization else None,
            "personnel_number": wk.personnel_number,
            "hours_day": 0.0, "hours_week": 0.0, "hours_month": 0.0, "hours_all": 0.0,
            "hours_period": 0.0, "days": set(), "absences": 0,
            "places": {}, "foremen": {}, "days_rows": [],
        })
        hours = rc.effective_hours
        rdate = rep.report_date
        if rc.present:
            a["hours_all"] += hours
            if rdate in d_set:
                a["hours_day"] += hours
            if w_from <= rdate <= w_to:
                a["hours_week"] += hours
            if m_from <= rdate <= m_to:
                a["hours_month"] += hours
            a["hours_period"] += hours
            a["days"].add(rdate)
            place = place_path(rc.section, rc.album, rc.zone) or "не указано"
            a["places"][place] = a["places"].get(place, 0) + 1
            f = a["foremen"].setdefault(rep.foreman_id, {"id": rep.foreman_id, "name": foreman_name,
                                                         "days": set(), "hours": 0.0})
            f["days"].add(rdate)
            f["hours"] += hours
        else:
            a["absences"] += 1
        a["days_rows"].append({
            "date": rdate.isoformat(), "shift": rep.shift,
            "foreman_id": rep.foreman_id, "foreman": foreman_name,
            "present": bool(rc.present), "hours": hours if rc.present else None,
            "absence_reason": rc.absence_reason,
            "section": rc.section.name if rc.section else None,
            "album": rc.album.code if rc.album else None,
            "work_place": place_path(rc.section, rc.album, rc.zone),
            "report_id": rep.id, "report_status": rep.status,
        })

    items = []
    for a in acc.values():
        items.append({
            **{k: a[k] for k in ("worker_id", "full_name", "speciality", "organization",
                                 "personnel_number", "hours_day", "hours_week", "hours_month",
                                 "hours_all", "hours_period", "absences")},
            "hours_period": round(a["hours_period"], 1),
            "hours_day": round(a["hours_day"], 1),
            "hours_week": round(a["hours_week"], 1),
            "hours_month": round(a["hours_month"], 1),
            "hours_all": round(a["hours_all"], 1),
            "days": len(a["days"]),
            "places": sorted(a["places"]),
            "foremen": [{"id": f["id"], "name": f["name"], "days": len(f["days"]),
                         "hours": round(f["hours"], 1)}
                        for f in sorted(a["foremen"].values(), key=lambda x: -len(x["days"]))],
            "days_rows": sorted(a["days_rows"], key=lambda r: r["date"], reverse=True),
        })

    reverse = order == "desc"
    if sort == "name":
        items.sort(key=lambda x: x["full_name"].casefold(), reverse=(order == "desc"))
    else:
        items.sort(key=lambda x: (x[sort], x["full_name"].casefold()), reverse=reverse)

    total = len(items)
    page_items = items[offset:offset + limit]
    kpi = {
        "workers": total,
        "hours_period": round(sum(i["hours_period"] for i in items), 1),
        "hours_day": round(sum(i["hours_day"] for i in items), 1),
        "hours_week": round(sum(i["hours_week"] for i in items), 1),
        "hours_month": round(sum(i["hours_month"] for i in items), 1),
        "hours_all": round(sum(i["hours_all"] for i in items), 1),
        "person_days": sum(i["days"] for i in items),
        "absences": sum(i["absences"] for i in items),
    }
    return {
        "on_date": day.isoformat(), "period": period_key,
        "date_from": p_from.isoformat() if p_from else None,
        "date_to": p_to.isoformat() if p_to else None,
        "shift": shift, "sort": sort, "order": order,
        "kpi": kpi, "items": page_items, "total": total, "limit": limit, "offset": offset,
        "facets": {
            "foremen": [{"id": k, "title": v} for k, v in sorted(foremen_facet.items(), key=lambda kv: kv[1])],
            "sections": [{"id": k, "title": v} for k, v in sorted(section_facet.items(), key=lambda kv: kv[1])],
            "albums": [{"id": k, "title": v} for k, v in sorted(album_facet.items(), key=lambda kv: kv[1])],
            "organizations": [{"id": k, "title": v} for k, v in sorted(org_facet.items(), key=lambda kv: kv[1])],
            "specialities": [{"id": k, "title": v} for k, v in sorted(spec_facet.items(), key=lambda kv: kv[1])],
        },
    }


@router.get("/timesheet/export")
def worker_timesheet_export(db: DbDep, user=Depends(current_user),
                            on_date: str | None = None,
                            period: str = Query("month", pattern="^(day|week|month|all|custom)$"),
                            date_from: str | None = None, date_to: str | None = None,
                            shift: str | None = None,
                            foreman_id: int | None = None, worker_id: int | None = None,
                            section_id: int | None = None, album_id: int | None = None,
                            organization_id: int | None = None, speciality_id: int | None = None,
                            search: str | None = None,
                            sort: str = Query("hours_period", pattern="^(name|hours_day|hours_week|"
                                                                      "hours_month|hours_all|hours_period|days)$"),
                            order: str = Query("desc", pattern="^(asc|desc)$")):
    """Выгрузка табеля персонала (XLSX): свод по сотрудникам + разбивка по дням."""
    day = parse_date(on_date) or _date.today()
    data = worker_timesheet(db, user, on_date=on_date, period=period, date_from=date_from,
                            date_to=date_to, shift=shift, foreman_id=foreman_id,
                            worker_id=worker_id, section_id=section_id, album_id=album_id,
                            organization_id=organization_id, speciality_id=speciality_id,
                            search=search, sort=sort, order=order, limit=100000, offset=0)
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Табель персонала"
    title = f"Табель сотрудников рабочих специальностей · период: {data['period']}"
    if data["date_from"]:
        title += f" {fmt_date(_date.fromisoformat(data['date_from']))} — {fmt_date(_date.fromisoformat(data['date_to']))}"
    else:
        title += " · весь период"
    r = brand_header(ws, title, f"на {fmt_date(_date.fromisoformat(data['on_date']))}", width=12)
    head = ["ФИО", "Специальность", "Организация", "Таб. №", "Часы за смену", "Часы за неделю",
            "Часы за месяц", "Часы за весь период", f"Часы за выбранный период", "Дней в бригаде",
            "Места выполнения работ", "Прорабы (дней)"]
    r = table_header(ws, r, head)
    for i in data["items"]:
        vals = [i["full_name"], i["speciality"] or "", i["organization"] or "", i["personnel_number"] or "",
                fmt_num(i["hours_day"]), fmt_num(i["hours_week"]), fmt_num(i["hours_month"]),
                fmt_num(i["hours_all"]), fmt_num(i["hours_period"]), i["days"],
                ", ".join(i["places"]),
                "; ".join(f"{f['name']} ({f['days']})" for f in i["foremen"])]
        for c, v in enumerate(vals, 1):
            ws.cell(row=r, column=c, value=v)
        r += 1
    from openpyxl.styles import Font as _Font
    ws.cell(row=r, column=1, value="ИТОГО").font = _Font(bold=True)
    for c, key in ((5, "hours_day"), (6, "hours_week"), (7, "hours_month"), (8, "hours_all"),
                   (9, "hours_period")):
        cell = ws.cell(row=r, column=c, value=fmt_num(data["kpi"][key]))
        cell.fill = TOTAL_FILL
    ws.cell(row=r, column=10, value=data["kpi"]["person_days"]).fill = TOTAL_FILL
    freeze(ws, "A5")
    widths = [34, 22, 26, 10, 12, 13, 12, 16, 16, 12, 34, 40]
    for c, w in enumerate(widths, 1):
        ws.column_dimensions[ws.cell(row=5, column=c).column_letter].width = w

    ws2 = wb.create_sheet("По дням")
    r = brand_header(ws2, "Табель: у какого прораба в бригаде был каждый день",
                     fmt_date(_date.fromisoformat(data["on_date"])), width=9)
    r = table_header(ws2, r, ["Дата", "Смена", "ФИО", "Прораб", "Явка", "Часы",
                              "Место выполнения работ", "Отчёт", "Статус отчёта"])
    for i in data["items"]:
        for d in sorted(i["days_rows"], key=lambda x: (x["date"], x["foreman"])):
            for c, v in enumerate([d["date"], "день" if d["shift"] == "day" else "ночь",
                                   i["full_name"], d["foreman"],
                                   "вышел" if d["present"] else f"не вышел{': ' + d['absence_reason'] if d['absence_reason'] else ''}",
                                   fmt_num(d["hours"]) if d["hours"] else "",
                                   d["work_place"] or "—", f"#{d['report_id']}", d["report_status"]], 1):
                ws2.cell(row=r, column=c, value=v)
            r += 1
    freeze(ws2, "A5")
    for c, w in enumerate([12, 8, 34, 26, 22, 8, 30, 10, 14], 1):
        ws2.column_dimensions[ws2.cell(row=5, column=c).column_letter].width = w

    return Response(to_bytes(wb),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":
                             f'attachment; filename="{filename("tabel_personala", day)}"'})
