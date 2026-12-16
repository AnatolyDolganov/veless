"""Центр отчётов (модуль 3.13): 15 обязательных отчётов, конструктор,
шаблоны (личные/общие), экспорт XLSX/CSV/PDF (кириллица), рассылка по расписанию.

Доступ: офис (инженер / руководитель / админ). Прорабу раздел закрыт (403).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..audit import write_audit
from ..database import get_db
from ..deps import get_or_404, parse_date
from ..models import (
    DrawingAlbum,
    Notification,
    ReportDelivery,
    ReportSchedule,
    ReportTemplate,
    Section,
    User,
    WorkType,
)
from ..page_access import lock_access, validate_schedule_roles
from ..schemas import ReportRunIn, ScheduleIn, TemplateIn
from ..security import ADMIN, OFFICE_ROLES, current_user, require_roles
from ..services import report_center as rc
from ..services.exports import csv_export, filename
from ..services.xlsx import content_disposition, fmt_date

router = APIRouter(prefix="/reports-center", tags=["reports-center"])
DbDep = Annotated[Session, Depends(get_db)]
OfficeDep = Annotated[User, Depends(require_roles(*OFFICE_ROLES))]
OfficeReadDep = Annotated[User, Depends(require_roles(*OFFICE_ROLES, allow_page_read=True))]


def _export_response(fmt: str, title: str, rows: list[dict], columns: list[str]) -> Response:
    if fmt == "csv":
        data = rc.to_csv(rows, columns)
        media = "text/csv; charset=utf-8"
        name = filename(title).replace(".xlsx", ".csv")
    elif fmt == "pdf":
        data = rc.to_pdf(title, rows, columns)
        media = "application/pdf"
        name = filename(title).replace(".xlsx", ".pdf")
    else:
        data = rc.to_xlsx(title, rows, columns)
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        name = filename(title)
    return Response(data, media_type=media, headers=content_disposition(name))


@router.get("/list")
def reports_list(db: DbDep, office: OfficeReadDep):
    items = []
    for code, spec in rc.REPORTS.items():
        items.append({
            "code": code, "title": spec["title"], "module": spec["module"],
            "desc": spec["desc"], "required": code in rc.REQUIRED_REPORTS,
            "filter_fields": rc.report_filters(code),
        })
    return {
        "items": items,
        "required_count": len(rc.REQUIRED_REPORTS),
        "total": len(items),
        "filters_meta": _filters_meta(db),
    }


def _filters_meta(db: Session) -> dict:
    return {
        "foremen": [{"id": u.id, "name": u.full_name, "code": u.code}
                    for u in db.scalars(select(User).where(User.effective_role == "foreman")
                                        .order_by(User.full_name)).all()],
        "work_types": [{"id": w.id, "name": w.name}
                       for w in db.scalars(select(WorkType).order_by(WorkType.name)).all()],
        "sections": [{"id": s.id, "name": s.name}
                     for s in db.scalars(select(Section).order_by(Section.sort_order)).all()],
        "albums": [{"id": a.id, "code": a.code}
                   for a in db.scalars(select(DrawingAlbum).order_by(DrawingAlbum.code)).all()],
        "statuses": ["draft", "submitted", "verified", "returned"],
        "default_period_days": 30,
    }


@router.get("/columns")
def report_columns(code: str, db: DbDep, office: OfficeReadDep):
    if code not in rc.REPORTS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Отчёт «{code}» не найден")
    spec = rc.REPORTS[code]
    if spec.get("static_columns") and spec.get("numeric_columns"):
        columns, numeric = spec["static_columns"], spec["numeric_columns"]
    else:
        rows = rc.run_report(db, code, {"date_from": (datetime.now() - timedelta(days=7)).date(),
                                        "date_to": datetime.now().date()}, limit=1)
        columns = list(rows[0].keys()) if rows else spec.get("static_columns", [])
        numeric = ([c for c in columns if isinstance(rows[0].get(c), (int, float))
                    and not isinstance(rows[0].get(c), bool)] if rows
                   else spec.get("numeric_columns", []))
    return {"code": code, "title": rc.REPORTS[code]["title"], "columns": columns,
            "numeric_columns": numeric,
            "groupable": [c for c in columns if c not in numeric and c != "ID"]}


@router.post("/{code}/run")
def run(code: str, payload: ReportRunIn, db: DbDep, office: OfficeReadDep):
    if code not in rc.REPORTS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Отчёт «{code}» не найден")
    rows = rc.run_report(db, code, payload.filters, payload.groupings or None,
                         payload.columns or None, payload.limit, payload.search)
    columns = rc.column_labels(code, payload.columns) or (
        list(rows[0].keys()) if rows else rc.REPORTS[code].get("static_columns", []))
    numeric = [c for c in columns if rows and isinstance(rows[0].get(c), (int, float))
               and not isinstance(rows[0].get(c), bool)]
    totals = {} if rc.REPORTS[code].get("mixed_units") else {
        c: round(sum(float(r.get(c) or 0) for r in rows), 2) for c in numeric
    }
    return {
        "code": code, "title": rc.REPORTS[code]["title"],
        "rows": rows, "columns": columns, "count": len(rows),
        "groupings": rc.column_labels(code, payload.groupings), "filters": payload.filters,
        "totals": totals,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }


# --------------------------------------------------------------------------- #
# шаблоны (личные / общие)
# --------------------------------------------------------------------------- #
def _tpl(t: ReportTemplate) -> dict:
    return {
        "id": t.id, "name": t.name, "report_code": t.report_code,
        "owner_id": t.owner_id, "owner": t.owner.full_name if t.owner else None,
        "is_shared": t.is_shared, "config": rc.report_config(t.report_code, t.config),
        "created_at": t.created_at.isoformat() if t.created_at else None,
        "updated_at": t.updated_at.isoformat() if t.updated_at else None,
    }


@router.get("/templates")
def list_templates(db: DbDep, office: OfficeReadDep, report_code: str | None = None):
    q = select(ReportTemplate)
    items = list(db.scalars(q.order_by(ReportTemplate.name)).all())
    items = [t for t in items if t.is_shared or t.owner_id == office.id or office.effective_role == ADMIN]
    if report_code:
        items = [t for t in items if t.report_code == report_code]
    return {"items": [_tpl(t) for t in items], "count": len(items)}


@router.post("/templates", status_code=status.HTTP_201_CREATED)
def create_template(payload: TemplateIn, request: Request, db: DbDep, office: OfficeDep):
    if payload.report_code not in rc.REPORTS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            f"Отчёт «{payload.report_code}» не найден")
    if payload.is_shared and office.effective_role != ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Общий шаблон может создать только администратор")
    t = ReportTemplate(name=payload.name.strip(), report_code=payload.report_code,
                       owner_id=None if payload.is_shared else office.id,
                       is_shared=payload.is_shared, config=payload.config)
    db.add(t)
    db.commit()
    db.refresh(t)
    write_audit(db, action="report_template_create", user=office, request=request,
                entity="report_template", entity_id=t.id, detail={"name": t.name})
    return _tpl(t)


@router.patch("/templates/{tid}")
def update_template(tid: int, payload: TemplateIn, request: Request, db: DbDep, office: OfficeDep):
    t = get_or_404(db, ReportTemplate, tid, "Шаблон отчёта")
    if t.owner_id != office.id and office.effective_role != ADMIN and not t.is_shared:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Чужой личный шаблон недоступен")
    if (t.is_shared or payload.is_shared) and office.effective_role != ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Общие шаблоны меняет только администратор")
    t.name = payload.name.strip()
    t.config = payload.config
    t.is_shared = payload.is_shared
    db.commit()
    write_audit(db, action="report_template_update", user=office, request=request,
                entity="report_template", entity_id=tid)
    return _tpl(t)


@router.delete("/templates/{tid}")
def delete_template(tid: int, request: Request, db: DbDep, office: OfficeDep):
    t = get_or_404(db, ReportTemplate, tid, "Шаблон отчёта")
    if t.owner_id != office.id and office.effective_role != ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Нельзя удалить чужой шаблон")
    db.delete(t)
    db.commit()
    write_audit(db, action="report_template_delete", user=office, request=request,
                entity="report_template", entity_id=tid)
    return {"ok": True, "deleted": tid}


# --------------------------------------------------------------------------- #
# расписания рассылки
# --------------------------------------------------------------------------- #
def _sched(s: ReportSchedule) -> dict:
    return {
        "id": s.id, "name": s.name, "report_code": s.report_code,
        "report_title": rc.REPORTS.get(s.report_code, {}).get("title", s.report_code),
        "frequency": s.frequency, "weekday": s.weekday, "time": s.time,
        "recipients": s.recipients or [], "roles": s.roles or [], "formats": s.formats or ["xlsx"],
        "config": rc.report_config(s.report_code, s.config), "is_active": s.is_active,
        "last_run_at": s.last_run_at.isoformat() if s.last_run_at else None,
        "next_run_at": s.next_run_at.isoformat() if s.next_run_at else None,
        "created_by": s.created_by.full_name if s.created_by else None,
    }


@router.get("/schedules")
def list_schedules(db: DbDep, office: OfficeReadDep):
    items = list(db.scalars(select(ReportSchedule).order_by(ReportSchedule.name)).all())
    return {"items": [_sched(s) for s in items], "count": len(items)}


@router.post("/schedules", status_code=status.HTTP_201_CREATED)
def create_schedule(payload: ScheduleIn, request: Request, db: DbDep,
                    admin=Depends(require_roles(ADMIN))):
    lock_access(db, admin)
    validate_schedule_roles(db, payload.roles)
    if payload.report_code not in rc.REPORTS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            f"Отчёт «{payload.report_code}» не найден")
    if payload.frequency == "weekly" and payload.weekday is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "Для еженедельной рассылки укажите день недели (0=пн … 6=вс)")
    if not payload.recipients and not payload.roles:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "Укажите адресатов (e-mail) и/или роли-получатели")
    s = ReportSchedule(
        name=payload.name.strip(), report_code=payload.report_code, config=payload.config,
        frequency=payload.frequency, weekday=payload.weekday, time=payload.time,
        recipients=payload.recipients, roles=payload.roles, formats=payload.formats,
        is_active=payload.is_active, created_by_id=admin.id,
    )
    _set_next_run(s)
    db.add(s)
    db.commit()
    db.refresh(s)
    write_audit(db, action="report_schedule_create", user=admin, request=request,
                entity="report_schedule", entity_id=s.id, detail={"name": s.name})
    return _sched(s)


def _set_next_run(s: ReportSchedule, now: datetime | None = None) -> None:
    now = now or datetime.now()
    hh, mm = (int(x) for x in (s.time or "08:00").split(":")[:2])
    candidate = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if s.frequency == "weekly":
        wd = s.weekday or 0
        delta = (wd - candidate.weekday()) % 7
        candidate = candidate + timedelta(days=delta)
        if candidate <= now:
            candidate += timedelta(days=7)
    elif candidate <= now:
        candidate += timedelta(days=1)
    s.next_run_at = candidate


@router.patch("/schedules/{sid}")
def update_schedule(sid: int, payload: ScheduleIn, request: Request, db: DbDep,
                    admin=Depends(require_roles(ADMIN))):
    lock_access(db, admin)
    validate_schedule_roles(db, payload.roles)
    s = get_or_404(db, ReportSchedule, sid, "Расписание рассылки")
    s.name = payload.name.strip()
    s.report_code = payload.report_code
    s.config = payload.config
    s.frequency = payload.frequency
    s.weekday = payload.weekday
    s.time = payload.time
    s.recipients = payload.recipients
    s.roles = payload.roles
    s.formats = payload.formats
    s.is_active = payload.is_active
    _set_next_run(s)
    db.commit()
    write_audit(db, action="report_schedule_update", user=admin, request=request,
                entity="report_schedule", entity_id=sid, detail={"name": s.name})
    return _sched(s)


@router.delete("/schedules/{sid}")
def delete_schedule(sid: int, request: Request, db: DbDep, admin=Depends(require_roles(ADMIN))):
    s = get_or_404(db, ReportSchedule, sid, "Расписание рассылки")
    # журнал доставок сохраняется (история рассылок), ссылка на расписание снимается
    db.execute(update(ReportDelivery).where(ReportDelivery.schedule_id == sid)
               .values(schedule_id=None))
    db.delete(s)
    db.commit()
    write_audit(db, action="report_schedule_delete", user=admin, request=request,
                entity="report_schedule", entity_id=sid)
    return {"ok": True, "deleted": sid}


@router.post("/schedules/{sid}/run")
def run_schedule(sid: int, request: Request, db: DbDep, admin=Depends(require_roles(ADMIN))):
    """Ручной запуск рассылки (тот же код, что у фонового планировщика)."""
    from ..services.scheduler import run_schedule_once

    s = get_or_404(db, ReportSchedule, sid, "Расписание рассылки")
    result = run_schedule_once(db, s, trigger="manual", user=admin)
    write_audit(db, action="report_schedule_run", user=admin, request=request,
                entity="report_schedule", entity_id=sid, detail=result)
    return result


@router.get("/deliveries")
def deliveries(db: DbDep, office: OfficeReadDep, limit: int = Query(default=100, le=1000)):
    items = list(db.scalars(select(ReportDelivery).order_by(ReportDelivery.ran_at.desc())
                            .limit(limit)).all())
    return {"items": [{
        "id": d.id, "schedule_id": d.schedule_id,
        "schedule": d.schedule.name if d.schedule else None,
        "report_code": d.report_code, "ran_at": d.ran_at.isoformat() if d.ran_at else None,
        "status": d.status, "recipients": d.recipients or [], "formats": d.formats or [],
        "message": d.message,
    } for d in items], "count": len(items)}


@router.get("/{code}/export")
def export(code: str, db: DbDep, office: OfficeReadDep,
           fmt: str = Query(default="xlsx", pattern="^(xlsx|csv|pdf)$"),
           date_from: str | None = None, date_to: str | None = None,
           foreman_id: int | None = None, section_id: int | None = None,
           album_id: int | None = None, zone_id: int | None = None, work_type_id: int | None = None,
           status_: str | None = Query(default=None, alias="status"),
           search: str | None = None, groupings: str | None = None,
           columns: str | None = None, limit: int | None = Query(default=None, ge=1)):
    """Экспорт отчёта: XLSX / CSV / PDF (кириллица — TTF-шрифты)."""
    if code not in rc.REPORTS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Отчёт «{code}» не найден")
    filters = {k: v for k, v in {
        "date_from": date_from, "date_to": date_to, "foreman_id": foreman_id,
        "section_id": section_id, "album_id": album_id, "zone_id": zone_id, "work_type_id": work_type_id,
        "status": status_,
    }.items() if v not in (None, "")}
    requested_columns = rc.query_labels(code, columns)
    rows = rc.run_report(db, code, filters, rc.query_labels(code, groupings) or None,
                         requested_columns or None, limit, search)
    cols = requested_columns or (list(rows[0].keys()) if rows else [])
    title = rc.REPORTS[code]["title"]
    write_audit(db, action="report_center_export", user=office, entity="report_center",
                entity_id=code, detail={"fmt": fmt, "rows": len(rows)})
    return _export_response(fmt, title, rows, cols)


