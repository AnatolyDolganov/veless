"""Дашборды по ролям (модуль 3.2) и раздел «Этап 2».

ВАЖНО (требование заказчика): рабочее место ПРОРАБА — утилитарное, БЕЗ дашборда.
Вход прораба попадает сразу в «Ежедневный отчёт» (/daily-report), поэтому
`/api/dashboard` для роли foreman возвращает перенаправление и минимальный набор
KPI дня, который используется внутри экрана отчёта (не отдельный дашборд).

Офис (инженер / руководитель / админ) получает сводный дашборд: прогресс,
просрочки, очередь проверки отчётов, отчётность прорабов.
"""
from __future__ import annotations

from datetime import date as _date
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import settings
from ..database import get_db
from ..deps import parse_date, report_brief
from ..models import (
    DrawingAlbum,
    Section,
    ShiftReport,
    ShopRecord,
    Site,
    User,
    WorkFact,
    WorkType,
)
from ..security import FOREMAN, OFFICE_ROLES, current_user, ensure_page_read_roles, has_granted_page_read
from ..services.concrete import concrete_view
from ..services.rebar import rebar_kpi, rebar_view
from ..services.album_accounting import rd_work_rows
from ..services.excel_history import dated_work, workbook_entries
from ..services.report_center import DAY_SHIFT_DEADLINE, NIGHT_SHIFT_DEADLINE

router = APIRouter(tags=["dashboard"])
DbDep = Annotated[Session, Depends(get_db)]
SHIFT_TITLE = {"day": "ДЕНЬ", "night": "НОЧЬ"}


@router.get("/dashboard")
def dashboard(db: DbDep, user=Depends(current_user), on_date: str | None = None):
    if user.effective_role == FOREMAN and not has_granted_page_read(user):
        return {
            "role": "foreman",
            "no_dashboard": True,
            "redirect": "/daily-report",
            "message": "Рабочее место прораба — без дашборда (требование заказчика): "
                       "вход сразу в «Ежедневный отчёт»",
            "kpi_day": _foreman_day(db, user, parse_date(on_date) or _date.today()),
        }
    ensure_page_read_roles(user, OFFICE_ROLES)
    return office_dashboard(db, user, parse_date(on_date) or _date.today())


def _foreman_day(db: Session, user: User, day: _date) -> dict:
    """KPI дня прораба (внутри экрана «Ежедневный отчёт», не отдельный дашборд)."""
    reports = list(db.scalars(select(ShiftReport).where(
        ShiftReport.foreman_id == user.id, ShiftReport.report_date == day)).all())
    facts = list(db.scalars(select(WorkFact).where(
        WorkFact.foreman_id == user.id, WorkFact.fact_date == day)).all())
    week_from = day - timedelta(days=6)
    week_reports = list(db.scalars(select(ShiftReport).where(
        ShiftReport.foreman_id == user.id,
        ShiftReport.report_date.between(week_from, day))).all())
    return {
        "date": day.isoformat(),
        "reports": [report_brief(r) for r in reports],
        "facts_today": len(facts),
        "volume_today": round(sum(float(f.volume or 0) for f in facts), 2),
        "week": {
            "reports": len(week_reports),
            "submitted": sum(1 for r in week_reports if r.status in ("submitted", "verified")),
            "verified": sum(1 for r in week_reports if r.status == "verified"),
            "returned": sum(1 for r in week_reports if r.status == "returned"),
            "draft": sum(1 for r in week_reports if r.status == "draft"),
        },
    }


def office_dashboard(db: Session, user: User, day: _date) -> dict:
    week_from = day - timedelta(days=6)
    site = db.scalar(select(Site).order_by(Site.id))
    reports_week = list(db.scalars(select(ShiftReport).where(
        ShiftReport.report_date.between(week_from, day))).all())
    facts_week = list(db.scalars(select(WorkFact).where(
        WorkFact.fact_date.between(week_from, day))).all())

    # очередь проверки
    queue = list(db.scalars(select(ShiftReport).where(ShiftReport.status == "submitted")
                            .order_by(ShiftReport.submitted_at)).all())
    # возвраты и просрочки
    returned = [r for r in reports_week if r.status == "returned"]
    late = []
    for r in reports_week:
        if not r.submitted_at:
            continue
        hh, mm = DAY_SHIFT_DEADLINE if r.shift == "night" else NIGHT_SHIFT_DEADLINE
        dl = datetime.combine(r.report_date, datetime.min.time()).replace(hour=hh, minute=mm)
        if r.submitted_at > dl:
            late.append({"report": report_brief(r),
                         "late_hours": round((r.submitted_at - dl).total_seconds() / 3600, 1)})

    # перекличка не подана за сегодня
    foremen = list(db.scalars(select(User).where(User.effective_role == FOREMAN,
                                                 User.is_active.is_(True))).all())
    today_reports = list(db.scalars(select(ShiftReport).where(
        ShiftReport.report_date == day)).all())
    missing = [f.full_name for f in foremen if f.id not in {r.foreman_id for r in today_reports if r.rollcall_at}]

    rb = rebar_kpi(db)
    concrete_rows, _ = concrete_view(db)
    concrete = {
        "structures": len(concrete_rows),
        "volume": round(sum(c.volume or 0 for c in concrete_rows), 1),
        "poured": round(sum(c.poured_volume or 0 for c in concrete_rows), 1),
    }
    concrete["percent"] = round(concrete["poured"] / concrete["volume"] * 100, 1) if concrete["volume"] else 0.0

    hours_week = round(sum(x.effective_hours for r in reports_week
                           for x in (r.rollcall or []) if x.present), 1)
    machinery_week = round(sum(float(m.hours_work or 0) for r in reports_week
                               for m in (r.machinery_items or [])), 1)

    # прогресс по видам работ
    wt_rows = db.execute(
        select(WorkType.name, func.count(WorkFact.id), func.coalesce(func.sum(WorkFact.volume), 0.0),
               WorkType.unit_id)
        .join(WorkFact, WorkFact.work_type_id == WorkType.id)
        .where(WorkFact.fact_date.between(week_from, day))
        .group_by(WorkType.name, WorkType.unit_id)
        .order_by(func.sum(WorkFact.volume).desc())
    ).all()

    history = list(dated_work(db, week_from, day))
    combined = {name: [count, volume] for name, count, volume, _ in wt_rows}
    for r in history:
        totals = combined.setdefault(r["work_type"], [0, 0])
        totals[0] += 1
        totals[1] += r["volume"]
    return {
        "role": user.role,
        "date": day.isoformat(),
        "site": {"id": site.id, "name": site.name} if site else None,
        "kpi": {
            "reports_week": len(reports_week),
            "reports_submitted": sum(1 for r in reports_week if r.status in ("submitted", "verified")),
            "reports_verified": sum(1 for r in reports_week if r.status == "verified"),
            "reports_returned": len(returned),
            "reports_draft": sum(1 for r in reports_week if r.status == "draft"),
            "facts_week": len(facts_week) + len(history),
            "hours_week": hours_week,
            "machinery_hours_week": machinery_week,
            "deviations_week": sum(1 for f in facts_week if f.deviation_reason),
            "hidden_week": sum(1 for f in facts_week if f.is_hidden),
            "people_today": sum(1 for r in today_reports if r.rollcall_at for x in (r.rollcall or []) if x.present),
        },
        "queue_verification": [report_brief(r) for r in queue][:20],
        "returned": [report_brief(r) for r in returned][:20],
        "late": late[:20],
        "missing_rollcall_today": missing,
        "progress": {
            "rebar": rb,
            "concrete": concrete,
            "work_types": [{"name": n, "facts": int(c), "volume": round(float(v or 0), 2)}
                           for n, (c, v) in sorted(combined.items(), key=lambda item: -item[1][1])][:12],
        },
        "deadlines": {
            "day_shift": settings.day_shift_deadline,
            "night_shift": settings.night_shift_deadline,
        },
        "discipline": _discipline(db, week_from, day),
    }


def _discipline(db: Session, d1: _date, d2: _date) -> list[dict]:
    out = []
    for u in db.scalars(select(User).where(User.effective_role == FOREMAN, User.is_active.is_(True))).all():
        reps = [r for r in db.scalars(select(ShiftReport).where(
            ShiftReport.foreman_id == u.id, ShiftReport.report_date.between(d1, d2))).all()]
        submitted = [r for r in reps if r.submitted_at]
        out.append({
            "foreman": u.full_name, "code": u.code or "",
            "reports": len(reps), "submitted": len(submitted),
            "verified": sum(1 for r in reps if r.status == "verified"),
            "returned": sum(1 for r in reps if r.status == "returned"),
            "percent": round(len(submitted) / max(len(reps), 1) * 100, 1),
        })
    return sorted(out, key=lambda x: -x["percent"])


@router.get("/dashboard/progress")
def progress(db: DbDep, request: Request, user=Depends(current_user), date_from: str | None = None,
             date_to: str | None = None):
    """Прогресс по ведомостям РД, бетону и арматуре."""
    ensure_page_read_roles(user, OFFICE_ROLES)
    d2 = parse_date(date_to) or _date.today()
    d1 = parse_date(date_from) or (d2 - timedelta(days=30))

    from collections import defaultdict

    rebar_by_album = defaultdict(list)
    concrete_by_album = defaultdict(list)
    for p in rebar_view(db):
        rebar_by_album[p.album_id].append(p)
    for c in concrete_view(db)[0]:
        concrete_by_album[c.album_id].append(c)
    albums = []
    for a in db.scalars(select(DrawingAlbum).order_by(DrawingAlbum.code)).all():
        rb = rebar_by_album[a.id]
        cs = concrete_by_album[a.id]
        planned = sum(p.planned_weight or 0 for p in rb)
        man = sum(p.manufactured_weight or 0 for p in rb)
        inst = sum(p.installed_weight or 0 for p in rb)
        concrete = sum(c.volume or 0 for c in cs)
        poured = sum(c.poured_volume or 0 for c in cs)
        albums.append({
            "album": a.code, "name": a.name, "section": a.section.name if a.section else None,
            "rebar_planned": round(planned, 1), "rebar_manufactured": round(man, 1),
            "rebar_installed": round(inst, 1),
            "rebar_percent": round(inst / planned * 100, 1) if planned else 0.0,
            "concrete_volume": round(concrete, 1), "concrete_poured": round(poured, 1),
            "concrete_percent": round(poured / concrete * 100, 1) if concrete else 0.0,
        })

    historical_shop = [r for _, r in workbook_entries(db, ("rebar_shop",))]
    return {
        "period": {"from": d1.isoformat(), "to": d2.isoformat()},
        "rd_work": rd_work_rows(db, album_id=request.query_params.get("album_id"), section_id=request.query_params.get("section_id"), construction_type_id=request.query_params.get("construction_type_id"), category_id=request.query_params.get("category_id"), q=request.query_params.get("q")),
        "albums": albums,
        "rebar": rebar_kpi(db),
        "shop": {
            "records": (db.scalar(select(func.count(ShopRecord.id))) or 0) + len(historical_shop),
            "weight": round(float(db.scalar(select(func.coalesce(func.sum(ShopRecord.weight), 0.0))) or 0) + sum(r.amount for r in historical_shop), 1),
            "period_weight": round(float(db.scalar(
                select(func.coalesce(func.sum(ShopRecord.weight), 0.0))
                .where(ShopRecord.record_date.between(d1, d2))) or 0) + sum(r.amount for r in historical_shop if d1 <= r.record_date <= d2), 1),
        },
    }


@router.get("/dashboard/overdue")
def overdue(db: DbDep, user=Depends(current_user), days: int = 30):
    """Просрочки сменных отчётов."""
    ensure_page_read_roles(user, OFFICE_ROLES)
    d1 = _date.today() - timedelta(days=days)
    reports = []
    for r in db.scalars(select(ShiftReport).where(ShiftReport.report_date >= d1)).all():
        hh, mm = DAY_SHIFT_DEADLINE if r.shift == "night" else NIGHT_SHIFT_DEADLINE
        dl = datetime.combine(r.report_date, datetime.min.time()).replace(hour=hh, minute=mm)
        if r.submitted_at is None and datetime.now() > dl and r.status == "draft":
            reports.append({"report": report_brief(r), "deadline": dl.isoformat(),
                            "state": "не отправлен"})
        elif r.submitted_at and r.submitted_at > dl:
            reports.append({"report": report_brief(r), "deadline": dl.isoformat(),
                            "state": "отправлен с опозданием"})
    return {
        "reports": reports,
        "counts": {"reports": len(reports)},
    }


@router.get("/dashboard/reporting")
def reporting(db: DbDep, user=Depends(current_user), days: int = 14):
    """Отчётность прорабов по дням (офисный контроль)."""
    ensure_page_read_roles(user, OFFICE_ROLES)
    d2 = _date.today()
    d1 = d2 - timedelta(days=days - 1)
    foremen = list(db.scalars(select(User).where(User.effective_role == FOREMAN,
                                                 User.is_active.is_(True))).all())
    reports = list(db.scalars(select(ShiftReport).where(
        ShiftReport.report_date.between(d1, d2))).all())
    days = []
    day = d1
    while day <= d2:
        row = {"date": day.isoformat(),
               "weekday": ["пн", "вт", "ср", "чт", "пт", "сб", "вс"][day.weekday()]}
        for f in foremen:
            rs = [r for r in reports if r.report_date == day and r.foreman_id == f.id]
            row[f.username] = {
                "day": next((r.status for r in rs if r.shift == "day"), None),
                "night": next((r.status for r in rs if r.shift == "night"), None),
                "people": sum(1 for r in rs for x in (r.rollcall or []) if x.present),
            }
        row["total"] = sum(v["people"] for k, v in row.items() if isinstance(v, dict))
        days.append(row)
        day += timedelta(days=1)
    return {"days": days,
            "foremen": [{"username": f.username, "full_name": f.full_name, "code": f.code}
                        for f in foremen],
            "period": {"from": d1.isoformat(), "to": d2.isoformat()}}


@router.get("/phase2")
def phase2(db: DbDep, user=Depends(current_user)):
    """Раздел «Этап 2» меню: заглушки следующих очередей с описанием планов.
    Доступен только офисным ролям: прорабу роадмап не показывается."""
    ensure_page_read_roles(user, OFFICE_ROLES)
    done = {
        "refs_crud": "Справочники (CRUD) — добавление/правка/удаление, деактивация используемых записей",
        "excel_import": "Импорт из Excel — шаблон, предпросмотр с автосопоставлением колонок, дубли, skip/update",
        "zones_editor": "Структура объекта — редактор дерева зон с защитой от удаления используемых узлов",
        "reports_center": "Центр отчётов — 15 обязательных отчётов, конструктор, шаблоны, экспорт, рассылка",
        "work_places": "Место выполнения работ — секции 1–4 и подобъекты, альбомы РД с прежними шифрами",
        "rebar": "Арматура — свод позиций (2018), 18 альбомов РД, материалы Ø8–28",
        "shop": "Цех — журнал изготовления, ежедневный ввод прорабом, авто-факт в отчёте",
        "stock": "Изготовление и монтаж по секциям/альбомам/типам/позициям, экспорт",
    }
    planned = [
        {"key": "planning", "title": "Планирование (модуль 3.4)",
         "desc": "Календарное планирование по проектам и зонам, сменные задания, "
                 "план/факт с автоматическим контролем сроков, диаграмма Ганта."},
        {"key": "acceptance", "title": "Приёмка работ (модуль 3.7)",
         "desc": "Комиссионная приёмка, акты, накопительные ведомости, связь с реестром "
                 "скрытых работ и журналом работ."},
        {"key": "remarks", "title": "Замечания и предписания (модуль 3.8)",
         "desc": "Реестр замечаний с фото (после восстановления фотофиксации), сроки устранения, "
                 "контроль исполнения, уведомления."},
        {"key": "documents", "title": "Документы (модуль 3.9)",
         "desc": "Проектная и исполнительная документация, версии, альбомы РД, "
                 "журналы, соглашения, контроль актуальности."},
        {"key": "materials", "title": "Движение материалов (модуль 3.14)",
         "desc": "Приход/расход/остатки по складам, лимитно-заборные карты, "
                 "списание в факты, инвентаризация."},
        {"key": "integrations", "title": "Интеграции",
         "desc": "По ТЗ не входят в объём: 1С, мессенджеры, BIM, IoT, геолокация, QR, "
                 "голосовой ввод, нативные приложения."},
    ]
    return {"done": [{"key": k, "title": v} for k, v in done.items()],
            "planned": planned,
            "counts": {"done": len(done), "planned": len(planned)}}
