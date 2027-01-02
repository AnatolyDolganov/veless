"""Ежедневный отчёт прораба (модуль 3.6, docs/DAILY_REPORT.md).

Цикл по требованию заказчика:
  1. «перекличка» в начале смены — смена, погода, температура; бригада набирается
     ВЫБОРОМ ИЗ БАЗЫ СОТРУДНИКОВ (поиск по ФИО, отметки «вышел/не вышел»),
     место работ — номер секции и/или альбом РД; новое лицо можно быстро
     добавить в базу прямо из подбора (POST /api/workers/quick);
  2. черновик отчёта с привязкой к прорабу и дате — дозаполнение днём:
     работы + материалы (арматурные позиции в штуках → кг считает сервер),
     техника (тип, гос. номер, машино-часы), табель (часы по людям с привязкой
     к работам), свод материалов по типам;
  3. простая электронная подпись и отправка;
  4. офис проверяет электронно, печатает и возвращает при расхождениях.

Рабочее место прораба — БЕЗ дашборда: вход попадает сразу в «Ежедневный отчёт»,
заполнение за два и более подхода, все промежуточные сохранения — на сервере.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import date as _date
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import String, cast, delete, func, or_, select, update
from sqlalchemy.orm import Session

from ..catalog_translations import published as published_catalog_translations
from ..audit import write_audit
from ..config import settings
from ..database import get_db
from ..deps import (
    position_brief,
    get_or_404,
    parse_date,
    rebar_item_brief,
    report_brief,
    report_deadline,
    work_place,
)
from ..models import (
    AlbumConstruction,
    AlbumConstructionMember,
    AlbumMaterialItem,
    Contract,
    DrawingAlbum,
    ExcelHistoryRow,
    FactWorker,
    Machinery,
    Material,
    MaterialType,
    Photo,
    Project,
    RebarPosition,
    ShiftMachineryItem,
    ShiftMaterialItem,
    ShiftReport,
    ShiftRollcall,
    ShiftWorkItem,
    ShiftWorkRebarItem,
    ShiftWorkWorker,
    Site,
    Unit,
    User,
    Worker,
    WorkbookCatalogLink,
    WorkFact,
    WorkType,
    utcnow,
)
from ..notifications import notify
from ..schemas import (
    LANGS,
    MachineryItemIn,
    MaterialItemIn,
    ReportPatch,
    ReturnIn,
    RollcallIn,
    RollcallPatch,
    SignIn,
    WorkItemIn,
)
from ..services.staff_codes import normalize_code_letter, split_code_letter
from ..security import (
    ADMIN,
    ENGINEER,
    FOREMAN,
    is_foreman,
    MANAGER,
    OFFICE_ROLES,
    current_user,
    ensure_roles,
    make_signature,
    require_roles,
)
from ..services import album_constructions, exports, site_catalog
from ..services.rollcall_message import format_rollcall
from ..services.rollcall_guard import ensure_present_workers
from ..services.concrete import recalc_poured
from ..services.work_location import (
    PLACE_FIELDS, effective_location, effective_location_id, effective_location_label,
    has_effective_place, location_label, place_ids, place_input, place_path,
    resolve_location, resolve_place, set_place,
)
from ..services.rebar import position_weight, position_weight_per_meter, recalc_position_totals
from ..services.shop_autofact import (
    group_shop_records, is_shop_work, reconcile_legacy_shop_day, report_shop_records, report_work_allocations, sync_auto_fact,
)
from ..services.shift_xlsx import shift_report_bytes

router = APIRouter(tags=["reports"])
DbDep = Annotated[Session, Depends(get_db)]

STATUS_TITLES = {"draft": "черновик", "submitted": "отправлен",
                 "verified": "проверен", "returned": "возвращён"}


# --------------------------------------------------------------------------- #
# доступ и сериализация
# --------------------------------------------------------------------------- #
def ensure_report_access(db: Session, user: User, report: ShiftReport, *, write: bool = False) -> None:
    if user.effective_role == ADMIN:
        return
    if is_foreman(user):
        if report.foreman_id != user.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Чужой отчёт прорабу недоступен")
        if write and report.status in ("submitted", "verified"):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"Отчёт отправлен ({STATUS_TITLES[report.status]}) — правки возможны "
                "только после возврата офисом",
            )
        return
    # офис: чтение и возврат/проверка, но не редактирование содержимого
    if write:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Офис не редактирует отчёты прорабов — только просмотр, "
                            "проверка и возврат на доработку")


def _material_summary(report: ShiftReport) -> list[dict]:
    agg: dict[tuple, dict] = {}
    for m in (report.material_items or []):
        # ручная запись прораба без типа материала — группируем по названию
        mtype = (m.material_type.name if m.material_type
                 else (m.manual_name or "Прочее"))
        key = (m.material_type_id or 0, mtype, m.unit.name if m.unit else "")
        a = agg.setdefault(key, {"material_type_id": key[0], "material_type": key[1],
                                 "unit": key[2], "quantity": 0.0, "items": 0})
        a["quantity"] = round(a["quantity"] + float(m.quantity or 0), 3)
        a["items"] += 1
    return sorted(agg.values(), key=lambda x: x["material_type"])


def _review_status(item):
    if not item.manual_name:
        return None
    return "rejected" if item.review_rejection else "approved" if item.verified_at else "pending"


def _location_brief(loc) -> dict | None:
    if loc is None:
        return None
    return {"id": loc.id, "kind": loc.kind, "name": loc.name, "code": loc.code,
            "label": location_label(loc)}


def _report_work_item(report, work_item_id):
    return next((w for w in (report.work_items or []) if w.id == work_item_id), None)


def _material_location_id(m, r):
    if m.location_id:
        return m.location_id
    if m.work_item_id:
        work = _report_work_item(r, m.work_item_id)
        if work is not None:
            return effective_location_id(work, r)
    return r.location_id


def _material_location_label(m, r):
    if m.location_id:
        return location_label(m.location)
    if m.work_item_id:
        work = _report_work_item(r, m.work_item_id)
        if work is not None:
            return effective_location_label(work, r)
    return location_label(r.location)


def report_dict(db: Session, r: ShiftReport, *, full: bool = True) -> dict:
    d = report_brief(r)
    d["status_title"] = STATUS_TITLES.get(r.status, r.status)
    d["project"] = r.project.name if r.project else None
    d["project_id"] = r.project_id
    d["contract"] = r.contract.number if r.contract else None
    d["contract_id"] = r.contract_id
    d["wind"] = r.wind
    d["met_weather"] = r.met_weather
    d["work_place"] = work_place(r.section, r.album) or None
    d["location_id"] = r.location_id
    d["location"] = _location_brief(r.location)
    d["location_label"] = location_label(r.location)
    d["site_id"] = r.site_id
    d["zone_id"] = r.zone_id
    d["work_place_path"] = place_path(r.section, r.album, r.zone)
    d["note"] = r.note
    d["signature"] = r.signature
    d["office_signature"] = r.office_signature
    d["rollcall_submitted"] = bool(r.rollcall_at)
    d["rollcall_front"] = r.rollcall_front
    d["rollcall_updated_at"] = r.rollcall_updated_at.isoformat() if r.rollcall_updated_at else None
    d["rollcall_deadline"] = settings.rollcall_night_deadline if r.shift == "night" else settings.rollcall_day_deadline
    d["rollcall_timezone"] = settings.rollcall_timezone
    d["rollcall_late"] = bool(r.rollcall_at and r.rollcall_at > _rollcall_deadline_utc(r))
    d["shift_hours"] = float(settings.shift_hours)
    d["stages"] = {
        "rollcall": bool(r.rollcall_at),
        "works": len(r.work_items or []) > 0,
        "machinery": len(r.machinery_items or []) > 0,
        # «табель закрыт» считается по нормативу смены: если все вышедшие
        # авто-закрыты полной сменой (см. settings.shift_hours) — этап пройден,
        # даже когда явные часы не проставлены (столбцы «Часы»/«Работа»
        # из переклички убраны, система помнит длительность смены сама)
        "timesheet": any(x.effective_hours > 0 for x in (r.rollcall or []) if x.present)
        or (bool(r.rollcall_at) and any(x.present for x in (r.rollcall or []))),
        "materials": len(r.material_items or []) > 0,
        "signed": bool(r.signature),
        "submitted": bool(r.submitted_at),
        "verified": r.status == "verified",
        "returned": r.status == "returned",
    }
    d["deadline"] = report_deadline(r)
    d["late"] = bool(r.submitted_at and r.submitted_at > _deadline_dt(r))
    d["frozen"] = r.status in ("submitted", "verified")
    if not full:
        return d

    d["rollcall"] = [{
        "id": x.id, "worker_id": x.worker_id,
        "full_name": x.worker.full_name if x.worker else f"#{x.worker_id}",
        "speciality": x.worker.speciality.name if x.worker and x.worker.speciality else None,
        "position": x.worker.position.name if x.worker and x.worker.position else None,
        "organization": x.worker.organization.name if x.worker and x.worker.organization else None,
        "personnel_number": x.worker.personnel_number if x.worker else None,
        "present": x.present, "absence_reason": x.absence_reason, "hours": x.effective_hours,
        "section_id": x.section_id, "section": x.section.name if x.section else None,
        "album_id": x.album_id, "album": x.album.code if x.album else None,
        "zone_id": x.zone_id, "work_item_id": x.work_item_id,
        "work_place": work_place(x.section, x.album), "note": x.note,
        "work_place_path": place_path(x.section, x.album, x.zone),
        "inherits_place": bool(x.inherits_place),
    } for x in (r.rollcall or [])]

    items = []
    shop_records = report_shop_records(db, r)
    shop_albums = group_shop_records(shop_records)
    allocations = report_work_allocations(r)
    for no, it in enumerate(sorted(r.work_items or [], key=lambda x: (x.sort_order or 0, x.id)), 1):
        stored_ids = {w.worker_id: w.id for w in it.workers}
        items.append({
            "no": no, "id": it.id, "sort_order": it.sort_order,
            "work_type_id": it.work_type_id,
            "work_type": it.manual_name or (it.work_type.name if it.work_type else None),
            "manual_name": it.manual_name, "manual_unit_id": it.manual_unit_id,
            "review_status": _review_status(it), "review_rejection": it.review_rejection,
            "unit": ("кг" if it.rebar_items else it.manual_unit.name if it.manual_unit else
                     it.work_type.unit.name if it.work_type and it.work_type.unit else None),
            "is_shop": bool(it.work_type and it.work_type.is_shop),
            "is_rebar": bool(it.work_type and it.work_type.is_rebar),
            "is_hidden": it.is_hidden, "is_auto": it.is_auto,
            "fact_id": it.fact_id,
            "section_id": it.section_id,
            "section": it.section.name if it.section else None,
            "album_id": it.album_id,
            "construction_id": it.construction_id, "construction": album_constructions.brief(it.construction),
            "album": it.album.code if it.album else None,
            "inherits_place": bool(it.inherits_place),
            "zone_id": it.zone_id, "work_place": work_place(it.section, it.album),
            "work_place_path": place_path(it.section, it.album, it.zone),
            "location_id": effective_location_id(it, r),
            "location": _location_brief(effective_location(it, r)),
            "location_label": effective_location_label(it, r),
            "volume": it.volume, "planned_volume": it.planned_volume, "percent": it.percent,
            "status": it.status, "hours": it.hours,
            "deviation_reason": it.deviation_reason, "description": it.description,
            "shop_records": shop_records if is_shop_work(it) else [],
            "shop_albums": shop_albums if is_shop_work(it) else [],
            "rebar_items": [rebar_item_brief(x) for x in (it.rebar_items or [])],
            "rebar_total_kg": round(sum(float(x.weight or 0) for x in (it.rebar_items or [])), 1),
            "workers": [{
                "id": stored_ids.get(worker_id),
                "worker_id": worker_id,
                "full_name": worker.full_name if worker else f"#{worker_id}",
                "speciality": worker.speciality.name if worker and worker.speciality else None,
                "hours": hours,
            } for worker_id, worker, hours in allocations[it.id]],
            "hours_total": round(sum(float(hours or 0) for _, _, hours in allocations[it.id]), 1),
        })
    d["work_items"] = items

    d["machinery_items"] = [{
        "id": m.id, "machinery_id": m.machinery_id,
        "type": m.machinery.machinery_type.name if m.machinery and m.machinery.machinery_type else None,
        "plate_number": m.machinery.plate_number if m.machinery else None,
        "model": m.machinery.model if m.machinery else None,
        "hours_work": m.hours_work, "hours_idle": m.hours_idle, "idle_reason": m.idle_reason,
        "driver_id": m.driver_id, "driver": m.driver.full_name if m.driver else None,
        "note": m.note,
    } for m in (r.machinery_items or [])]

    d["material_items"] = [{
        "id": m.id, "work_item_id": m.work_item_id, "material_id": m.material_id,
        "construction_id": m.construction_id, "construction": album_constructions.brief(m.construction),
        "material": m.manual_name or (m.material.name if m.material else None),
        "review_status": _review_status(m), "review_rejection": m.review_rejection,
        "manual_name": m.manual_name,
        "is_manual": bool(m.manual_name),
        "verified_at": m.verified_at.isoformat() if m.verified_at else None,
        "material_type_id": m.material_type_id,
        "material_type": m.material_type.name if m.material_type else None,
        "quantity": m.quantity, "unit": m.unit.name if m.unit else None, "unit_id": m.unit_id,
        "location_id": _material_location_id(m, r),
        "location_label": _material_location_label(m, r),
        "note": m.note,
    } for m in (r.material_items or [])]
    d["material_summary"] = _material_summary(r)

    d["totals"] = {
        "works": len(items),
        "brigade_present": sum(1 for x in (r.rollcall or []) if x.present),
        "brigade_total": len(r.rollcall or []),
        "timesheet_hours": round(sum(x.effective_hours for x in (r.rollcall or []) if x.present), 1),
        "work_hours": round(sum(float(i["hours"] or 0) for i in items), 1),
        "matrix_hours": round(sum(w["hours"] or 0 for i in items for w in i["workers"]), 1),
        "machinery_hours": round(sum(float(m.hours_work or 0) for m in (r.machinery_items or [])), 1),
        "idle_hours": round(sum(float(m.hours_idle or 0) for m in (r.machinery_items or [])), 1),
        "rebar_kg": round(sum(float(x["weight"] or 0) for i in items
                              for x in (i["rebar_items"] or [])), 1),
        "hidden_works": sum(1 for i in items if i["is_hidden"]),
        "deviations": sum(1 for i in items if i["deviation_reason"]),
    }
    return d


def _deadline_dt(r: ShiftReport) -> datetime:
    raw = settings.day_shift_deadline if r.shift == "night" else settings.night_shift_deadline
    hh, mm = (int(x) for x in raw.split(":"))
    return datetime.combine(r.report_date, datetime.min.time()).replace(hour=hh, minute=mm)


def _rollcall_deadline_utc(r: ShiftReport) -> datetime:
    raw = settings.rollcall_night_deadline if r.shift == "night" else settings.rollcall_day_deadline
    hh, mm = (int(x) for x in raw.split(":"))
    local = datetime.combine(r.report_date, datetime.min.time()).replace(
        hour=hh, minute=mm, tzinfo=ZoneInfo(settings.rollcall_timezone))
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def get_report_or_404(db: Session, rid: int, *, lock=False) -> ShiftReport:
    if lock:
        db.execute(select(ShiftReport.id).where(ShiftReport.id == rid).with_for_update()).scalar_one_or_none()
    return get_or_404(db, ShiftReport, rid, "Отчёт")


def get_or_create_report(db: Session, user: User, day: _date, shift: str) -> ShiftReport:
    r = db.scalar(select(ShiftReport).where(
        ShiftReport.foreman_id == user.id, ShiftReport.report_date == day, ShiftReport.shift == shift))
    if r:
        return r
    # A request authenticated before account deletion must not create a report
    # after the deletion has collected the account's reports.
    account = db.execute(select(User.is_active, User.is_deleted)
                         .where(User.id == user.id).with_for_update()).one_or_none()
    if account is None or not account.is_active or account.is_deleted:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Пользователь не найден или отключён")
    r = db.scalar(select(ShiftReport).where(
        ShiftReport.foreman_id == user.id, ShiftReport.report_date == day, ShiftReport.shift == shift))
    if r:
        return r
    site = db.scalar(select(Site).order_by(Site.id))
    project = db.scalar(select(Project).where(Project.site_id == site.id).order_by(Project.id)) \
        if site else None
    contract = db.scalar(select(Contract).where(Contract.site_id == site.id).order_by(Contract.id)) \
        if site else None
    # место выполнения работ по умолчанию — секция прораба из базы (если назначена)
    last = db.scalar(select(ShiftReport).where(
        ShiftReport.foreman_id == user.id, ShiftReport.shift == shift)
        .order_by(ShiftReport.report_date.desc()).limit(1))
    site_id = site.id if site else 1
    previous = place_ids(last) if last and last.site_id == site_id else (None, None, None)
    candidates = [previous, (user.section_id, None, None)] if (
        not user.section_id or previous[0] == user.section_id
    ) else [(user.section_id, None, None)]
    section_id = album_id = zone_id = None
    for candidate in candidates:
        try:
            section_id, album_id, zone_id = resolve_place(db, site_id, *candidate)
            break
        except HTTPException:
            continue  # historical or inactive location; let the foreman choose
    r = ShiftReport(
        site_id=site.id if site else 1,
        project_id=project.id if project else None,
        contract_id=contract.id if contract else None,
        foreman_id=user.id, report_date=day, shift=shift,
        section_id=section_id, album_id=album_id, zone_id=zone_id,
        status="draft", started_at=utcnow(),
    )
    db.add(r)
    db.flush()
    # Выпуск может быть внесён в журнал до создания отчёта.
    sync_auto_fact(db, user.id, day, shift)
    db.commit()
    db.refresh(r)
    write_audit(db, action="report_create", user=user, entity="shift_report", entity_id=r.id,
                detail={"date": day.isoformat(), "shift": shift})
    return r


# --------------------------------------------------------------------------- #
# рабочее место прораба: вход сразу в «Ежедневный отчёт» (без дашборда)
# --------------------------------------------------------------------------- #
@router.get("/daily-report")
def daily_report(db: DbDep, user=Depends(current_user), on_date: str | None = None,
                 shift: str = "day", auto_weather: bool = True):
    day = parse_date(on_date) or datetime.now(ZoneInfo(settings.rollcall_timezone)).date()
    if not is_foreman(user):
        return {"office_view": True, "date": day.isoformat(),
                "reports": [report_dict(db, r, full=False) for r in db.scalars(
                    select(ShiftReport).where(ShiftReport.report_date == day)
                    .order_by(ShiftReport.foreman_id)).all()],
                "message": "Офис работает со сводным дашбордом и реестром отчётов"}
    report = get_or_create_report(db, user, day, shift)
    # автозаполнение погоды из открытого источника (Open-Meteo):
    # место выполнения работ — Аэропорт Горно-Алтайск, с. Майма.
    # Только для черновиков и только если поле пустое — ручной ввод приоритетнее.
    if auto_weather and settings.weather_auto and report.status == "draft" and not report.weather:
        try:
            from ..services.weather import fetch_weather
            # температура и ветер — по времени смены (день/ночь) и дате смены
            w = fetch_weather(day.isoformat(), shift=report.shift or "day")
            if w and w.get("weather"):
                report.weather = w["weather"][:32]
                if report.temperature_min is None:
                    report.temperature_min = w.get("temperature_min")
                if report.temperature_max is None:
                    report.temperature_max = w.get("temperature_max")
                if report.wind is None:
                    report.wind = w.get("wind")
                db.commit()
        except Exception:  # noqa: BLE001 — внешний источник не должен ломать страницу
            db.rollback()
    d = report_dict(db, report)
    d["office_view"] = False
    d["foreman"] = {"id": user.id, "full_name": user.full_name, "code": user.code,
                    "section_id": user.section_id,
                    "section": user.section.name if getattr(user, "section", None) else None}
    d["today"] = _date.today().isoformat()
    d["next_actions"] = _next_actions(d)
    return d


def _next_actions(d: dict) -> list[str]:
    out = []
    if not d["stages"]["rollcall"]:
        out.append("rollcall")
    if not d["stages"]["works"]:
        out.append("works")
    if not d["stages"]["timesheet"]:
        out.append("timesheet")
    if not d["stages"]["signed"]:
        out.append("sign")
    if not d["stages"]["submitted"]:
        out.append("submit")
    return out


@router.get("/daily-report/history")
def daily_history(db: DbDep, user=Depends(current_user), days: int = 14):
    q = select(ShiftReport).where(ShiftReport.report_date >= _date.today() - timedelta(days=days))
    if is_foreman(user):
        q = q.where(ShiftReport.foreman_id == user.id)
    items = list(db.scalars(q.order_by(ShiftReport.report_date.desc(), ShiftReport.id.desc())).all())
    return {"items": [report_dict(db, r, full=False) for r in items], "count": len(items)}


@router.get("/weather/auto")
def weather_auto(user=Depends(current_user), day: str | None = None, shift: str = "day"):
    """Погода на объекте (Аэропорт Горно-Алтайск, с. Майма) из открытого
    источника Open-Meteo — для автозаполнения блока «Погода» в ежедневном
    отчёте. `day` — ISO-дата смены; по умолчанию сегодня. `shift` — день/ночь:
    температура и ветер считаются по часам соответствующей смены.
    При недоступности источника отвечает {ok: false} — поле остаётся ручным."""
    from ..services.weather import fetch_weather
    if not settings.weather_auto:
        return {"ok": False, "message": "Автозаполнение погоды отключено (WEATHER_AUTO=0)"}
    d = fetch_weather(day, shift=shift if shift in ("day", "night") else "day")
    if d is None:
        return {"ok": False, "message": "Открытый источник погоды недоступен"}
    return {"ok": True, **d}


# --------------------------------------------------------------------------- #
# реестр отчётов (офис)
# --------------------------------------------------------------------------- #
@router.get("/reports")
def list_reports(db: DbDep, user=Depends(current_user), date_from: str | None = None,
                 date_to: str | None = None, foreman_id: int | None = None,
                 status_: str | None = Query(default=None, alias="status"),
                 shift: str | None = None, search: str | None = None,
                 code_letter: str | None = None, sort_by: Literal["date", "letter"] = "date",
                 limit: int = Query(default=200, le=2000), offset: int = 0):
    d1 = parse_date(date_from) or (_date.today() - timedelta(days=30))
    d2 = parse_date(date_to) or _date.today()
    conditions = [ShiftReport.report_date.between(d1, d2)]
    if is_foreman(user):
        conditions.append(ShiftReport.foreman_id == user.id)
    elif foreman_id:
        conditions.append(ShiftReport.foreman_id == foreman_id)
    if status_:
        conditions.append(ShiftReport.status == status_)
    if shift:
        conditions.append(ShiftReport.shift == shift)
    try:
        letter = normalize_code_letter(code_letter)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    q = select(ShiftReport).where(*conditions)
    if letter or sort_by == "letter":
        # Apply letter filtering and ordering before pagination, including Cyrillic
        # on SQLite where lower()/collations are not Unicode aware.
        candidates = list(db.execute(
            select(ShiftReport.id, User.code, User.full_name)
            .outerjoin(User, ShiftReport.foreman_id == User.id).where(*conditions)
            .order_by(ShiftReport.report_date.desc(), ShiftReport.id.desc())))
        if letter:
            candidates = [row for row in candidates if split_code_letter(row.code)[1] == letter]
        if search:
            term = search.strip().casefold()
            candidates = [row for row in candidates if term in (row.full_name or "").casefold()
                          or term in (row.code or "").casefold()]
        if sort_by == "letter":
            candidates.sort(key=lambda row: (split_code_letter(row.code)[1] is None,
                                             split_code_letter(row.code)[1] or ""))
        total = len(candidates)
        ids = [row.id for row in candidates[max(offset, 0):max(offset, 0) + limit]]
        by_id = {r.id: r for r in db.scalars(q.where(ShiftReport.id.in_(ids)))} if ids else {}
        items = [by_id[rid] for rid in ids if rid in by_id]
    else:
        total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
        items = list(db.scalars(q.order_by(ShiftReport.report_date.desc(), ShiftReport.id.desc())
                                .limit(limit).offset(offset)).all())
        if search:
            s = search.strip().lower()
            items = [r for r in items if r.foreman and (
                s in r.foreman.full_name.lower() or s in (r.foreman.code or "").lower())]
    return {
        "items": [report_dict(db, r, full=False) for r in items],
        "total": int(total), "limit": limit, "offset": offset,
        "period": {"from": d1.isoformat(), "to": d2.isoformat()},
        "by_status": {st: sum(1 for r in items if r.status == st) for st in STATUS_TITLES},
    }


@router.get("/reports/{rid}")
def report_detail(rid: int, db: DbDep, user=Depends(current_user)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r)
    d = report_dict(db, r)
    d["can_edit"] = user.effective_role == ADMIN or (is_foreman(user) and r.foreman_id == user.id
                                           and r.status in ("draft", "returned"))
    d["can_review_catalog"] = user.effective_role == ENGINEER and r.status in ("submitted", "verified")
    d["can_delete"] = user.effective_role == ADMIN
    d["can_correct_work"] = user.effective_role == ENGINEER
    d["can_verify"] = user.effective_role in OFFICE_ROLES and r.status == "submitted"
    d["can_return"] = user.effective_role in OFFICE_ROLES and r.status in ("submitted", "verified")
    return d


# --------------------------------------------------------------------------- #
# этап 1 — перекличка
# --------------------------------------------------------------------------- #
def _present_worker_ids(db: Session, report_id: int) -> set[int]:
    """worker_id сотрудников с отметкой «вышел» в перекличке отчёта."""
    return set(db.scalars(select(ShiftRollcall.worker_id).where(
        ShiftRollcall.report_id == report_id,
        ShiftRollcall.present.is_(True))).all())


def _ensure_present_workers(db: Session, report_id: int, worker_ids: list[int]) -> None:
    """Баг-фикс: в работы нельзя добавлять сотрудников без явки в перекличке.

    Реализация вынесена в services.rollcall_guard, чтобы проверку переиспользовали
    и другие пути записи (например, табель).
    """
    ensure_present_workers(db, report_id, worker_ids)


@router.post("/reports/rollcall", status_code=status.HTTP_201_CREATED)
def submit_rollcall(payload: RollcallIn, request: Request, db: DbDep, user=Depends(current_user)):
    """«Перекличка» в начале смены: бригада выбором из базы сотрудников."""
    if not is_foreman(user):
        ensure_roles(user, (ADMIN,))
    day = parse_date(getattr(payload, "day", None)) or _date.today()
    report = get_or_create_report(db, user, day, payload.shift)
    ensure_report_access(db, user, report, write=True)

    report.shift = payload.shift
    if payload.weather is not None:
        report.weather = payload.weather
    if payload.temperature_min is not None:
        report.temperature_min = payload.temperature_min
    if payload.temperature_max is not None:
        report.temperature_max = payload.temperature_max
    if payload.wind is not None:
        report.wind = payload.wind
    if payload.note is not None:
        report.note = payload.note

    default_place = place_input(payload)
    existing = {x.worker_id: x for x in (report.rollcall or [])}
    added = updated = 0
    for item in payload.brigade:
        w = get_or_404(db, Worker, item.worker_id, "Сотрудник")
        rc = existing.get(w.id)
        if rc is None:
            rc = ShiftRollcall(report_id=report.id, worker_id=w.id)
            db.add(rc)
            added += 1
        else:
            updated += 1
        rc.present = item.present
        rc.absence_reason = None if item.present else (item.absence_reason or "не вышел")
        if not item.present:
            rc.hours, rc.hours_manual = 0, False
        elif item.hours is not None:
            rc.hours, rc.hours_manual = float(item.hours), True
        elif rc.hours is None or (rc.hours == 0 and not rc.hours_manual):
            rc.hours, rc.hours_manual = float(settings.shift_hours), False
        explicit_place = place_input(item)
        if any(x is not None for x in explicit_place):
            set_place(rc, resolve_place(db, report.site_id, *explicit_place))
            rc.inherits_place = False
        elif rc.id is None:
            rc.inherits_place = not any(x is not None for x in default_place)
            set_place(rc, place_ids(report) if rc.inherits_place
                      else resolve_place(db, report.site_id, *default_place))
        rc.note = item.note
    report.rollcall_at = utcnow()
    if report.status == "returned":
        report.status = "draft"
    db.commit()
    db.refresh(report)
    write_audit(db, action="rollcall_submit", user=user, request=request, entity="shift_report",
                entity_id=report.id, detail={"added": added, "updated": updated,
                                             "brigade": len(payload.brigade)})
    return report_dict(db, report)


@router.patch("/reports/{rid}/rollcall/{rcid}")
def patch_rollcall(rid: int, rcid: int, payload: RollcallPatch, request: Request, db: DbDep,
                   user=Depends(current_user)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r, write=True)
    rc = db.get(ShiftRollcall, rcid)
    if not rc or rc.report_id != rid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Запись переклички не найдена")
    data = payload.model_dump(exclude_unset=True)
    _update_child_place(db, r, rc, data)
    data = {k: v for k, v in data.items() if k not in (*PLACE_FIELDS, "inherits_place")}
    # баг-фикс: привязка в табеле/перекличке только к явившимся сотрудникам
    if data.get("work_item_id") is not None and data.get("present", rc.present) is not False:
        _ensure_present_workers(db, rid, [rc.worker_id])
    if "present" in data and data["present"] is False and not rc.absence_reason:
        rc.absence_reason = "не вышел"
    if data.get("present") is True:
        rc.absence_reason = None
    for k, v in data.items():
        setattr(rc, k, v)
    if not rc.present:
        rc.hours, rc.hours_manual = 0, False
    elif "hours" in data and data["hours"] is not None:
        rc.hours_manual = True
    elif rc.hours is None or (rc.hours == 0 and not rc.hours_manual):
        rc.hours, rc.hours_manual = float(settings.shift_hours), False
    # баг-фикс: сотрудник «не вышел» — не может числиться исполнителем работ.
    # снимаем его со всех работ отчёта и убираем привязку к работе в табеле,
    # иначе в работах остаются неявившиеся люди (данные рассинхронизируются)
    if not rc.present:
        item_ids = [x.id for x in (r.work_items or [])]
        if item_ids:
            db.query(ShiftWorkWorker).filter(
                ShiftWorkWorker.work_item_id.in_(item_ids),
                ShiftWorkWorker.worker_id == rc.worker_id).delete(synchronize_session=False)
        rc.work_item_id = None
    db.commit()
    write_audit(db, action="rollcall_update", user=user, request=request, entity="shift_report",
                entity_id=rid, detail={"rollcall": rcid, **data})
    return report_dict(db, r)


@router.post("/reports/{rid}/rollcall")
def add_rollcall(rid: int, request: Request, db: DbDep, user=Depends(current_user),
                 worker_id: int = Body(..., embed=True), present: bool = Body(True, embed=True),
                 section_id: int | None = Body(None, embed=True),
                 album_id: int | None = Body(None, embed=True),
                 hours: float | None = Body(None, embed=True),
                 zone_id: int | None = Body(None, embed=True),
                 draft_only: bool = Body(False, embed=True)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r, write=True)
    w = get_or_404(db, Worker, worker_id, "Сотрудник")
    if db.scalar(select(ShiftRollcall).where(ShiftRollcall.report_id == rid,
                                            ShiftRollcall.worker_id == worker_id)):
        raise HTTPException(status.HTTP_409_CONFLICT, "Сотрудник уже в бригаде")
    selected = (section_id, album_id, zone_id)
    inherits = not any(x is not None for x in selected)
    manual = present and hours is not None
    rc = ShiftRollcall(report_id=rid, worker_id=w.id, present=present,
                       inherits_place=inherits, hours_manual=manual,
                       hours=hours if manual else (float(settings.shift_hours) if present else 0))
    set_place(rc, place_ids(r) if inherits else resolve_place(db, r.site_id, *selected))
    db.add(rc)
    if not draft_only and not r.rollcall_at:
        r.rollcall_at = utcnow()
    db.commit()
    write_audit(db, action="rollcall_add", user=user, request=request, entity="shift_report",
                entity_id=rid, detail={"worker": w.full_name})
    return report_dict(db, r)


@router.post("/reports/{rid}/rollcall/copy-yesterday")
def copy_yesterday_rollcall(rid: int, request: Request, db: DbDep, user=Depends(current_user),
                            draft_only: bool = Body(False, embed=True)):
    """Добавить вчерашних вышедших в эту смену, не изменяя существующие строки."""
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r, write=True)
    previous = db.scalar(select(ShiftReport).where(
        ShiftReport.foreman_id == r.foreman_id,
        ShiftReport.report_date == r.report_date - timedelta(days=1),
        ShiftReport.shift == r.shift,
    ))
    existing = {x.worker_id for x in r.rollcall}
    present = [x for x in (previous.rollcall if previous else []) if x.present or draft_only]
    inactive = sum(1 for x in present if not x.worker or not x.worker.is_active)
    added = 0
    for old in present:
        if not old.worker or not old.worker.is_active or old.worker_id in existing:
            continue
        is_present = old.present if draft_only else True
        rc = ShiftRollcall(report_id=r.id, worker_id=old.worker_id, present=is_present,
                           absence_reason=None if is_present else "неизвестно",
                           hours=float(settings.shift_hours) if is_present else 0, hours_manual=False,
                           inherits_place=True)
        set_place(rc, place_ids(r))
        db.add(rc)
        existing.add(old.worker_id)
        added += 1
    if added:
        if not draft_only and not r.rollcall_at:
            r.rollcall_at = utcnow()
        write_audit(db, action="rollcall_copy_yesterday", user=user, request=request,
                    entity="shift_report", entity_id=rid,
                    detail={"source_report_id": previous.id, "added": added}, commit=False)
        db.commit()
        db.refresh(r)
    result = report_dict(db, r)
    result["copy_yesterday"] = {"added": added, "present": len(present), "inactive": inactive}
    return result


@router.post("/reports/{rid}/rollcall/confirm")
def confirm_rollcall(rid: int, request: Request, db: DbDep, user=Depends(current_user),
                     front: str | None = Body(None, embed=True, max_length=4000)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r, write=True)
    front = front.strip() if front is not None else None
    if r.foreman.role != "reinforcement" and any(x.present for x in r.rollcall) and not front:
        raise HTTPException(422, "Укажите фронт работ")
    if any(not x.present and (not x.absence_reason or x.absence_reason == "не вышел")
           for x in r.rollcall):
        raise HTTPException(422, "Укажите причины отсутствия")
    if front is not None or r.foreman.role != "reinforcement":
        r.rollcall_front = front or None
    correction = bool(r.rollcall_at)
    if correction:
        r.rollcall_updated_at = utcnow()
    else:
        r.rollcall_at = utcnow()
    write_audit(db, action="rollcall_submit", user=user, request=request,
                entity="shift_report", entity_id=rid,
                detail={"brigade": len(r.rollcall), "present": sum(1 for x in r.rollcall if x.present)},
                commit=False)
    own_foreman_report = user.role in (FOREMAN, "reinforcement") and user.id == r.foreman_id
    message = format_rollcall(r, correction=correction) if own_foreman_report else None
    db.commit()
    db.refresh(r)
    result = report_dict(db, r)
    if message is not None:
        result["rollcall_message"] = message
    return result


@router.delete("/reports/{rid}/rollcall/{rcid}")
def remove_rollcall(rid: int, rcid: int, request: Request, db: DbDep, user=Depends(current_user)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r, write=True)
    rc = db.get(ShiftRollcall, rcid)
    if not rc or rc.report_id != rid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Запись переклички не найдена")
    db.execute(update(ShiftRollcall).where(ShiftRollcall.id == rcid).values(work_item_id=None))
    db.delete(rc)
    db.commit()
    write_audit(db, action="rollcall_remove", user=user, request=request, entity="shift_report",
                entity_id=rid, detail={"rollcall": rcid})
    return report_dict(db, r)


def _weather_in_shift(report: ShiftReport, observed: datetime) -> bool:
    # Shift date is the starting date; a night shift ends the following morning.
    local = observed.astimezone(ZoneInfo(settings.rollcall_timezone))
    day = report.report_date
    if report.shift == "night":
        return (local.date() == day and local.hour >= 20) or (
            local.date() == day + timedelta(days=1) and local.hour < 8)
    return local.date() == day and 8 <= local.hour < 20


@router.post("/reports/{rid}/met-weather")
def save_met_weather(rid: int, request: Request, db: DbDep, user=Depends(current_user)):
    """Capture a single observation in an unsigned, editable shift report."""
    from ..services.current_weather import WeatherUnavailable, current_weather

    report = get_report_or_404(db, rid)
    ensure_report_access(db, user, report, write=True)
    if report.status not in ("draft", "returned") or report.signature:
        raise HTTPException(409, "Подписанный или отправленный отчёт нельзя изменить")
    if report.met_weather:
        return {"met_weather": report.met_weather}
    try:
        weather = current_weather.get()
    except WeatherUnavailable as exc:
        raise HTTPException(502, "Нет доступных данных MET Norway") from exc
    if not _weather_in_shift(report, weather.updated_at):
        raise HTTPException(409, "Время данных MET Norway не относится к выбранной смене")
    snapshot = asdict(weather)
    snapshot["updated_at"] = weather.updated_at.isoformat()
    # JSON NULL may be stored as either SQL NULL or the JSON literal null.
    def json_empty(column):
        return or_(column.is_(None), cast(column, String) == "null")

    # The conditional write also protects SQLite, where SELECT FOR UPDATE is ignored.
    saved = db.execute(update(ShiftReport).where(
        ShiftReport.id == rid,
        ShiftReport.status.in_(("draft", "returned")),
        ShiftReport.report_date == report.report_date,
        ShiftReport.shift == report.shift,
        json_empty(ShiftReport.signature),
        json_empty(ShiftReport.met_weather),
    ).values(met_weather=snapshot).execution_options(synchronize_session=False))
    if saved.rowcount:
        write_audit(db, action="report_met_weather_capture", user=user, request=request,
                    entity="shift_report", entity_id=rid,
                    detail={"updated_at": snapshot["updated_at"], "stale": snapshot["stale"]}, commit=False)
        db.commit()
        return {"met_weather": snapshot}
    db.expire_all()
    report = get_report_or_404(db, rid)
    ensure_report_access(db, user, report, write=True)
    if report.status not in ("draft", "returned") or report.signature:
        raise HTTPException(409, "Подписанный или отправленный отчёт нельзя изменить")
    if report.met_weather:
        return {"met_weather": report.met_weather}
    raise HTTPException(409, "Параметры смены изменились, повторите попытку")


@router.patch("/reports/{rid}")
def patch_report(rid: int, payload: ReportPatch, request: Request, db: DbDep,
                 user=Depends(current_user)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r, write=True)
    data = payload.model_dump(exclude_unset=True)
    location_changed = "location_id" in data
    new_location = resolve_location(db, r.site_id, data.get("location_id")) if location_changed else None
    place_patch = {k: v for k, v in data.items() if k in PLACE_FIELDS}
    if place_patch:
        # Explicit section/zone selects that branch, without carrying a stale album.
        section_id = place_patch.get("section_id")
        album_id = place_patch.get("album_id")
        zone_id = place_patch.get("zone_id")
        if set(place_patch) == {"album_id"} and album_id is None:
            section_id, _, zone_id = place_ids(r)
        new_place = resolve_place(db, r.site_id, section_id, album_id, zone_id)
        if new_place != place_ids(r):
            set_place(r, new_place)
            for rc in r.rollcall:
                if rc.inherits_place:
                    set_place(rc, new_place)
            has_concrete = False
            for item in r.work_items:
                if item.inherits_place and not item.is_auto:
                    set_place(item, new_place)
                    if item.fact:
                        set_place(item.fact, new_place)
                        has_concrete |= bool(item.work_type.is_concrete)
            if has_concrete:
                db.flush()
                recalc_poured(db, commit=False)
    if location_changed:
        r.location_id = new_location.id if new_location else None
        for item in r.work_items:
            if item.inherits_place and not item.is_auto:
                item.location_id = r.location_id
                if item.fact:
                    item.fact.location_id = r.location_id
    for k, v in data.items():
        if k not in (*PLACE_FIELDS, "location_id") and v is not None:
            setattr(r, k, v)
    db.commit()
    write_audit(db, action="report_update", user=user, request=request, entity="shift_report",
                entity_id=rid, detail=data)
    return report_dict(db, r)


# --------------------------------------------------------------------------- #
# этап 2 — работы, материалы, техника, табель
# --------------------------------------------------------------------------- #
def _update_child_place(db, report, row, data):
    inherits = data.get("inherits_place")
    explicit = {key: data[key] for key in PLACE_FIELDS if key in data}
    has_location = "location_id" in data
    if inherits is True:
        set_place(row, place_ids(report))
        row.location_id = report.location_id
        row.inherits_place = True
    elif inherits is False or explicit or has_location:
        if explicit:
            section_id = explicit.get("section_id")
            album_id = explicit.get("album_id")
            zone_id = explicit.get("zone_id")
            if set(explicit) == {"album_id"} and album_id is None:
                section_id, _, zone_id = place_ids(row)
            set_place(row, resolve_place(db, report.site_id, section_id, album_id, zone_id))
        if has_location:
            loc = resolve_location(db, report.site_id, data.get("location_id"))
            row.location_id = loc.id if loc else None
        else:
            row.location_id = None
        row.inherits_place = False


def _validate_item_payload(db: Session, payload: WorkItemIn, site_id: int) -> WorkType | None:
    manual = (payload.manual_name or "").strip()
    if bool(payload.work_type_id) == bool(manual):
        raise HTTPException(422, "Выберите вид работ или впишите название вручную")
    wt = None
    if manual:
        if not payload.manual_unit_id or payload.fact_id is not None or payload.rebar_items:
            raise HTTPException(422, "Для ручной работы укажите единицу; детали свода требуют вида работ")
        get_or_404(db, Unit, payload.manual_unit_id, "Единица")
    else:
        wt = get_or_404(db, WorkType, payload.work_type_id, "Вид работ")
        if not wt.is_active or not site_catalog.is_available(db, "works", wt, site_id):
            raise HTTPException(400, "Вид работ недоступен на объекте")
        if wt.is_shop:
            raise HTTPException(400, f"«{wt.name}» — цеховая работа: позиция формируется автоматически из журнала цеха")
    return wt


def _sync_item_fact(db: Session, r: ShiftReport, item: ShiftWorkItem) -> WorkFact:
    """Факт работы создаётся/обновляется вместе с позицией отчёта."""
    fact = db.get(WorkFact, item.fact_id) if item.fact_id else None
    if fact is None:
        site = db.get(Site, r.site_id)
        fact = WorkFact(
            site_id=r.site_id, project_id=r.project_id, work_type_id=item.work_type_id,
            foreman_id=r.foreman_id, fact_date=r.report_date, shift=r.shift,
            section_id=item.section_id, album_id=item.album_id, zone_id=item.zone_id,
            construction_id=item.construction_id,
            location_id=effective_location_id(item, r),
            volume=item.volume, planned_volume=item.planned_volume, percent=item.percent,
            status=item.status, is_hidden=bool(item.is_hidden), weather=r.weather,
            temperature=r.temperature_max, deviation_reason=item.deviation_reason,
            description=item.description, report_id=r.id, source="manual",
        )
        db.add(fact)
        db.flush()
    else:
        fact.work_type_id = item.work_type_id
        fact.volume = item.volume
        fact.planned_volume = item.planned_volume
        fact.percent = item.percent
        fact.status = item.status
        fact.is_hidden = bool(item.is_hidden)
        fact.section_id = item.section_id
        fact.album_id = item.album_id
        fact.construction_id = item.construction_id
        fact.location_id = effective_location_id(item, r)
        fact.zone_id = item.zone_id
        fact.deviation_reason = item.deviation_reason
        fact.description = item.description
        fact.report_id = r.id
        db.flush()
    item.fact_id = fact.id
    if item.work_type and item.work_type.is_concrete:
        recalc_poured(db, commit=False)     # прогресс бетонирования в своде
    return fact


def _sync_fact_workers(db: Session, fact: WorkFact, workers) -> None:
    # Replace the mirrored executor list, leaving the rollcall as the source of attendance.
    fact.workers.clear()
    db.flush()
    distinct = {worker.worker_id: worker for worker in workers}
    fact.workers.extend(FactWorker(worker_id=w.worker_id, hours=w.hours, attendance="present")
                        for w in distinct.values())


def _check_workshop_hours(report, workers, replacing_id=None):
    if report.foreman.role != "reinforcement":
        return
    totals = {}
    for worker in workers:
        totals.setdefault(worker.worker_id, worker.hours)
    for item in report.work_items:
        if item.id == replacing_id or (item.is_auto and item.work_type and item.work_type.is_shop):
            continue
        for worker in item.workers:
            if worker.worker_id in totals:
                totals[worker.worker_id] += worker.hours or 0
    for row in report.rollcall:
        limit = 10.0 if row.automatic_hours else max(10.0, row.hours or 0)
        if totals.get(row.worker_id, 0) > limit + 1e-8:
            raise HTTPException(422, "Часы по работам превышают длительность смены. "
                                "Скорректируйте часы работ или задайте длительность вручную в табеле.")


@router.post("/reports/{rid}/work-items", status_code=status.HTTP_201_CREATED)
def add_work_item(rid: int, payload: WorkItemIn, request: Request, db: DbDep,
                  user=Depends(current_user)):
    r = get_report_or_404(db, rid, lock=True)
    ensure_report_access(db, user, r, write=True)
    wt = _validate_item_payload(db, payload, r.site_id)
    # исполнители работы — только сотрудники с явкой в перекличке
    _ensure_present_workers(db, rid, [w.worker_id for w in payload.workers])
    _check_workshop_hours(r, payload.workers)

    selected = (payload.section_id, payload.album_id, payload.zone_id)
    loc_obj = resolve_location(db, r.site_id, payload.location_id) if payload.location_id else None
    inherits = payload.inherits_place if payload.inherits_place is not None else (
        not any(x is not None for x in selected) and loc_obj is None)
    if inherits:
        location = place_ids(r)
    elif loc_obj is not None and not any(x is not None for x in selected):
        location = resolve_place(db, r.site_id, loc_obj.section_id, None, loc_obj.zone_id)
    else:
        location = resolve_place(db, r.site_id, *selected)
    if payload.construction_id and location[1] is None:
        # альбом-источник подставляется автоматически при выборе конструкции
        linked = db.get(AlbumConstruction, payload.construction_id)
        if linked is not None:
            location = resolve_place(db, r.site_id, location[0], linked.album_id, location[2])
    scope = album_constructions.resolve(db, payload.construction_id, location[1])

    if payload.fact_id is not None:
        fact = get_or_404(db, WorkFact, payload.fact_id, "Факт")
        already_linked = db.scalar(select(ShiftWorkItem.id).where(ShiftWorkItem.fact_id == fact.id).limit(1))
        if (fact.is_auto or already_linked or fact.report_id not in (None, r.id)
                or (fact.foreman_id, fact.site_id, fact.fact_date, fact.shift)
                != (r.foreman_id, r.site_id, r.report_date, r.shift)):
            raise HTTPException(409, "Факт нельзя привязать к этой строке отчёта")

    item = ShiftWorkItem(
        report_id=r.id, work_type_id=wt.id if wt else None, fact_id=payload.fact_id,
        manual_name=None if wt else payload.manual_name.strip(),
        manual_unit_id=None if wt else payload.manual_unit_id,
        inherits_place=inherits and scope is None, construction_id=scope.id if scope else None,
        location_id=(r.location_id if inherits else (loc_obj.id if loc_obj is not None else None)),
        volume=payload.volume, planned_volume=payload.planned_volume,
        percent=payload.percent,
        status=payload.status, is_hidden=bool(wt and wt.is_hidden) if payload.is_hidden is None else payload.is_hidden,
        deviation_reason=payload.deviation_reason, description=payload.description,
        hours=payload.hours,
        sort_order=payload.sort_order if payload.sort_order is not None else (
            (db.scalar(select(func.count(ShiftWorkItem.id)).where(ShiftWorkItem.report_id == rid)) or 0) + 1),
    )
    set_place(item, location)
    db.add(item)
    db.flush()

    touched: set[int] = set()
    for ri in payload.rebar_items:
        pos = db.get(RebarPosition, ri.position_id) if ri.position_id else None
        if pos:
            weight = position_weight(pos, ri.count, ri.length, ri.weight_per_meter)
            touched.add(pos.id)
        elif ri.weight is not None:
            weight = float(ri.weight)
        else:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                "Арматурная позиция: укажите позицию свода или вес в кг")
        db.add(ShiftWorkRebarItem(work_item_id=item.id, position_id=pos.id if pos else None,
                                  count=ri.count,
                                  length=ri.length if ri.length is not None else (pos.length if pos else None),
                                  weight_per_meter=position_weight_per_meter(pos, ri.weight_per_meter)
                                  if pos else ri.weight_per_meter,
                                  weight=round(weight, 3)))
    if touched:
        # автосумма объёма из деталей (позиции-детали в кг)
        db.flush()  # autoflush выключен — детали должны попасть в БД до агрегата
        total = db.scalar(select(func.coalesce(func.sum(ShiftWorkRebarItem.weight), 0.0))
                          .where(ShiftWorkRebarItem.work_item_id == item.id)) or 0
        item.volume = round(float(total), 3)
        recalc_position_totals(db, touched)
    for w in payload.workers:
        db.add(ShiftWorkWorker(work_item_id=item.id, worker_id=w.worker_id, hours=w.hours))
    db.flush()
    if wt:
        fact = _sync_item_fact(db, r, item)
        if "workers" in payload.model_fields_set:
            _sync_fact_workers(db, fact, payload.workers)
    db.commit()
    db.refresh(r)
    write_audit(db, action="report_work_add", user=user, request=request, entity="shift_report",
                entity_id=rid, detail={"work_type": wt.name if wt else item.manual_name, "volume": item.volume,
                                       "item": item.id, "fact_id": item.fact_id})
    return report_dict(db, r)


@router.patch("/reports/{rid}/work-items/{iid}")
def update_work_item(rid: int, iid: int, payload: WorkItemIn, request: Request, db: DbDep,
                     user=Depends(current_user)):
    r = get_report_or_404(db, rid, lock=True)
    correcting = user.effective_role == ENGINEER
    ensure_report_access(db, user, r, write=not correcting)
    item = db.get(ShiftWorkItem, iid)
    if not item or item.report_id != rid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Позиция работ не найдена")
    if item.is_auto:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "Авто-позиция цеха: объём живёт только из журнала изготовления")
    was_concrete = bool(item.work_type and item.work_type.is_concrete)
    old_volume = item.volume
    touched = set()
    wt = _validate_item_payload(db, payload, r.site_id)
    # исполнители работы — только сотрудники с явкой в перекличке
    if payload.workers is not None:
        _ensure_present_workers(db, rid, [w.worker_id for w in payload.workers])
        _check_workshop_hours(r, payload.workers, replacing_id=iid)
    if not wt and item.work_type_id is not None:
        raise HTTPException(409, "Добавьте новую ручную строку отдельно от учтённой работы")
    manual = None if wt else payload.manual_name.strip()
    unit_id = None if wt else payload.manual_unit_id
    if not wt and (item.manual_name, item.manual_unit_id) != (manual, unit_id):
        item.verified_at = item.verified_by_id = item.review_rejection = None
    if not (wt and item.verified_at and item.work_type_id == wt.id):
        item.manual_name, item.manual_unit_id = manual, unit_id
        if wt:
            item.verified_at = item.verified_by_id = item.review_rejection = None
    item.work_type = wt
    item.work_type_id = wt.id if wt else None
    _update_child_place(db, r, item, payload.model_dump(exclude_unset=True))
    target = payload.construction_id if "construction_id" in payload.model_fields_set else item.construction_id
    if target is not None and item.album_id is None:
        linked = db.get(AlbumConstruction, target)
        if linked is not None:
            item.album_id = linked.album_id
    item.construction = album_constructions.resolve(db, target, item.album_id)
    item.construction_id = target
    if target is not None:
        item.inherits_place = False
    for material in r.material_items:
        if material.work_item_id == iid and material.construction_id is not None:
            album_constructions.material_scope(db, material.construction_id, item, r)
    for k in ("volume", "planned_volume", "percent",
              "status", "deviation_reason", "description", "hours", "sort_order"):
        v = getattr(payload, k)
        if v is not None or (k in {"planned_volume", "deviation_reason", "description", "hours"}
                             and k in payload.model_fields_set):
            setattr(item, k, v)
    item.is_hidden = bool(wt and wt.is_hidden) if payload.is_hidden is None else payload.is_hidden

    if payload.rebar_items or payload.clear_rebar_items:
        old_positions = {x.position_id for x in (item.rebar_items or []) if x.position_id}
        for x in list(item.rebar_items or []):
            db.delete(x)
        db.flush()
        touched = set(old_positions)
        for ri in payload.rebar_items:
            pos = db.get(RebarPosition, ri.position_id) if ri.position_id else None
            if pos:
                weight = position_weight(pos, ri.count, ri.length, ri.weight_per_meter)
                touched.add(pos.id)
            elif ri.weight is not None:
                weight = float(ri.weight)
            else:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                    "Арматурная позиция: укажите позицию свода или вес")
            db.add(ShiftWorkRebarItem(work_item_id=item.id, position_id=pos.id if pos else None,
                                      count=ri.count,
                                      length=ri.length if ri.length is not None else (pos.length if pos else None),
                                      weight_per_meter=position_weight_per_meter(pos, ri.weight_per_meter)
                                  if pos else ri.weight_per_meter,
                                      weight=round(weight, 3)))
        db.flush()
        total = db.scalar(select(func.coalesce(func.sum(ShiftWorkRebarItem.weight), 0.0))
                          .where(ShiftWorkRebarItem.work_item_id == item.id)) or 0
        if payload.rebar_items:
            item.volume = round(float(total), 3)

    if "workers" in payload.model_fields_set:
        for x in list(item.workers or []):
            db.delete(x)
        db.flush()
        seen = set()
        for w in payload.workers:
            if w.worker_id in seen:
                continue
            seen.add(w.worker_id)
            db.add(ShiftWorkWorker(work_item_id=item.id, worker_id=w.worker_id, hours=w.hours))
        # табель: часы человека с привязкой к работе
        for rc in (r.rollcall or []):
            if rc.worker_id in seen:
                rc.work_item_id = item.id
            elif rc.work_item_id == item.id:
                rc.work_item_id = None
        db.flush()
    if wt:
        fact = _sync_item_fact(db, r, item)
        if "workers" in payload.model_fields_set:
            _sync_fact_workers(db, fact, payload.workers)
        if payload.rebar_items or payload.clear_rebar_items:
            touched.update(row.position_id for row in fact.rebar_items if row.position_id)
            fact.rebar_items.clear()
        db.flush()
    if was_concrete and not (wt and wt.is_concrete):
        recalc_poured(db, commit=False)
    if touched:
        recalc_position_totals(db, touched, commit=False)
    if correcting and r.status == "verified":
        r.status = "submitted"
        r.verified_at = r.verified_by_id = r.office_signature = None
    write_audit(db, action="report_work_correct" if correcting else "report_work_update", user=user, request=request,
                entity="shift_report", entity_id=rid, detail={"item": iid, "fact_id": item.fact_id,
                    "previous_volume": old_volume, "volume": item.volume, "engineer_correction": correcting}, commit=False)
    db.commit()
    db.refresh(r)
    return report_dict(db, r)


@router.delete("/reports/{rid}/work-items/{iid}")
def delete_work_item(rid: int, iid: int, request: Request, db: DbDep, user=Depends(current_user)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r, write=True)
    item = db.get(ShiftWorkItem, iid)
    if not item or item.report_id != rid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Позиция работ не найдена")
    if item.is_auto:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "Авто-позиция цеха удаляется только вместе с записями журнала")
    if any(material.work_item_id == iid for material in r.material_items):
        raise HTTPException(409, "Сначала удалите материалы, привязанные к этой строке работы")
    positions = {x.position_id for x in (item.rebar_items or []) if x.position_id}
    was_concrete = False
    if item.fact_id:
        fact = db.get(WorkFact, item.fact_id)
        if fact and fact.source != "auto":
            was_concrete = bool(fact.work_type and fact.work_type.is_concrete)
            db.delete(fact)
    db.execute(update(ShiftRollcall).where(ShiftRollcall.work_item_id == iid)
               .values(work_item_id=None))
    db.delete(item)
    db.flush()
    if was_concrete:
        recalc_poured(db, commit=False)     # прогресс бетонирования в своде
    db.commit()
    if positions:
        recalc_position_totals(db, positions)
    write_audit(db, action="report_work_delete", user=user, request=request,
                entity="shift_report", entity_id=rid, detail={"item": iid})
    return report_dict(db, get_report_or_404(db, rid))


@router.post("/reports/{rid}/machinery", status_code=status.HTTP_201_CREATED)
def add_machinery(rid: int, payload: MachineryItemIn, request: Request, db: DbDep,
                  user=Depends(current_user)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r, write=True)
    m = get_or_404(db, Machinery, payload.machinery_id, "Техника")
    if db.scalar(select(ShiftMachineryItem).where(ShiftMachineryItem.report_id == rid,
                                                 ShiftMachineryItem.machinery_id == m.id)):
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Техника {m.plate_number} уже указана в отчёте — измените запись")
    # машинист не выбран — берём из бригады переклички: если в ней ровно один
    # водитель/машинист, дублировать его выбор в модалке техники не нужно
    driver_id = payload.driver_id
    if driver_id is None:
        def _is_driver(w) -> bool:
            import re as _re
            txt = f"{w.position.name if w.position else ''} {w.speciality.name if w.speciality else ''}"
            return bool(_re.search(r"машинист|водитель|крановщик|тракторист|экскаваторщик", txt, _re.I))
        brigade_drivers = [x for x in (r.rollcall or []) if x.present and x.worker and _is_driver(x.worker)]
        if len(brigade_drivers) == 1:
            driver_id = brigade_drivers[0].worker_id
    item = ShiftMachineryItem(report_id=rid, machinery_id=m.id, hours_work=payload.hours_work,
                              hours_idle=payload.hours_idle, idle_reason=payload.idle_reason,
                              driver_id=driver_id, note=payload.note)
    db.add(item)
    db.commit()
    write_audit(db, action="report_machinery_add", user=user, request=request,
                entity="shift_report", entity_id=rid,
                detail={"plate": m.plate_number, "hours": payload.hours_work})
    return report_dict(db, get_report_or_404(db, rid))


@router.patch("/reports/{rid}/machinery/{mid}")
def update_machinery(rid: int, mid: int, payload: MachineryItemIn, request: Request, db: DbDep,
                     user=Depends(current_user)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r, write=True)
    item = db.get(ShiftMachineryItem, mid)
    if not item or item.report_id != rid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Запись техники не найдена")
    item.machinery_id = payload.machinery_id
    item.hours_work = payload.hours_work
    item.hours_idle = payload.hours_idle
    item.idle_reason = payload.idle_reason
    item.driver_id = payload.driver_id
    item.note = payload.note
    db.commit()
    write_audit(db, action="report_machinery_update", user=user, request=request,
                entity="shift_report", entity_id=rid, detail={"item": mid})
    return report_dict(db, get_report_or_404(db, rid))


@router.delete("/reports/{rid}/machinery/{mid}")
def delete_machinery(rid: int, mid: int, request: Request, db: DbDep, user=Depends(current_user)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r, write=True)
    item = db.get(ShiftMachineryItem, mid)
    if not item or item.report_id != rid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Запись техники не найдена")
    db.delete(item)
    db.commit()
    write_audit(db, action="report_machinery_delete", user=user, request=request,
                entity="shift_report", entity_id=rid, detail={"item": mid})
    return report_dict(db, get_report_or_404(db, rid))


@router.post("/reports/{rid}/materials", status_code=status.HTTP_201_CREATED)
def add_material(rid: int, payload: MaterialItemIn, request: Request, db: DbDep,
                 user=Depends(current_user)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r, write=True)
    manual_name = (payload.manual_name or "").strip() or None
    if not payload.material_id and not payload.material_type_id and not manual_name:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "Выберите материал из базы «Материалы» или впишите его вручную")
    work = None
    if payload.work_item_id is not None:
        work = db.get(ShiftWorkItem, payload.work_item_id)
        if not work or work.report_id != rid:
            raise HTTPException(422, "Работа не принадлежит этому отчёту")
    if payload.material_id is not None:
        obj = get_or_404(db, Material, payload.material_id, "Материал")
        if not obj.is_active or not site_catalog.is_available(db, "materials", obj, r.site_id):
            raise HTTPException(422, "Материал недоступен на объекте")
    if payload.unit_id is not None:
        get_or_404(db, Unit, payload.unit_id, "Единица")
    scope = album_constructions.material_scope(db, payload.construction_id, work, r)
    if payload.location_id is not None:
        material_location = resolve_location(db, r.site_id, payload.location_id)
    elif work is not None:
        material_location = effective_location(work, r)
    else:
        material_location = r.location
    item = ShiftMaterialItem(report_id=rid, work_item_id=payload.work_item_id,
                             construction_id=scope.id if scope else None,
                             location_id=material_location.id if material_location else None,
                             material_id=payload.material_id,
                             material_type_id=payload.material_type_id,
                             quantity=payload.quantity, unit_id=payload.unit_id,
                             note=payload.note,
                             # ручная запись прораба: в базу «Материалы» материал
                             # попадает только после отдельного решения инженера
                             manual_name=None if payload.material_id else manual_name)
    db.add(item)
    db.commit()
    write_audit(db, action="report_material_add", user=user, request=request,
                entity="shift_report", entity_id=rid,
                detail={"quantity": payload.quantity})
    return report_dict(db, get_report_or_404(db, rid))


@router.delete("/reports/{rid}/materials/{mid}")
def delete_material(rid: int, mid: int, request: Request, db: DbDep, user=Depends(current_user)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r, write=True)
    item = db.get(ShiftMaterialItem, mid)
    if not item or item.report_id != rid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Запись материала не найдена")
    db.delete(item)
    db.commit()
    return report_dict(db, get_report_or_404(db, rid))


@router.patch("/reports/{rid}/timesheet")
def update_timesheet(rid: int, request: Request, db: DbDep, user=Depends(current_user),
                     entries: list[dict[str, Any]] = Body(..., embed=True)):
    """Табель: часы по людям (с привязкой к работам)."""
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r, write=True)
    by_worker = {x.worker_id: x for x in (r.rollcall or [])}
    # баг-фикс: табель не должен прятать неявившихся в работы —
    # проверяем явку всех, кому ставят/меняют привязку к работе или часы
    linked = [int(e.get("worker_id", 0)) for e in entries
              if e.get("work_item_id") is not None]
    _ensure_present_workers(db, rid, linked)
    updated = 0
    for e in entries:
        rc = by_worker.get(int(e.get("worker_id", 0)))
        if not rc:
            continue
        wid = e.get("work_item_id")
        if (wid is not None or (e.get("hours") or 0)) and not rc.present:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "Сотрудник без явки в перекличке не может быть привязан к работе "
                f"или иметь часы: {rc.worker.full_name if rc.worker else rc.worker_id}")
        if "hours" in e and e["hours"] is not None:
            rc.hours, rc.hours_manual = float(e["hours"]), True
        if "present" in e:
            rc.present = bool(e["present"])
        if "work_item_id" in e:
            rc.work_item_id = e["work_item_id"]
        if "absence_reason" in e:
            rc.absence_reason = e["absence_reason"]
        # при снятии явки часы обнуляются, привязка к работе снимается
        # (синхронно с патчем переклички — см. patch_rollcall)
        if not rc.present:
            rc.hours, rc.hours_manual = 0, False
            rc.work_item_id = None
            item_ids = [x.id for x in (r.work_items or [])]
            if item_ids:
                db.query(ShiftWorkWorker).filter(
                    ShiftWorkWorker.work_item_id.in_(item_ids),
                    ShiftWorkWorker.worker_id == rc.worker_id).delete(
                    synchronize_session=False)
        elif rc.hours is None or (rc.hours == 0 and not rc.hours_manual):
            rc.hours, rc.hours_manual = float(settings.shift_hours), False
        updated += 1
    db.commit()
    write_audit(db, action="report_timesheet_update", user=user, request=request,
                entity="shift_report", entity_id=rid, detail={"updated": updated})
    return report_dict(db, get_report_or_404(db, rid))


# --------------------------------------------------------------------------- #
# этап 3 — подпись, отправка, проверка офиса
# --------------------------------------------------------------------------- #
@router.post("/reports/{rid}/sign")
def sign_report(rid: int, payload: SignIn, request: Request, db: DbDep, user=Depends(current_user)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r, write=True)
    if not (r.rollcall or []):
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "Не подана перекличка — бригада пуста, подпись невозможна")
    from ..services.signature_provider import get_provider, record_signature

    sig = get_provider().sign(user, note=payload.note, full_name=payload.full_name)
    r.signature = sig
    db.commit()
    record_signature(db, entity="shift_report", entity_id=r.id, user=user,
                     kind="foreman", signature=sig,
                     payload={"report_id": r.id, "report_date": r.report_date,
                              "shift": r.shift, "foreman_id": r.foreman_id,
                              "status": r.status, "signature": sig})
    write_audit(db, action="report_sign", user=user, request=request, entity="shift_report",
                entity_id=rid, detail=sig)
    return report_dict(db, get_report_or_404(db, rid))


def _submit_checks(db: Session, r: ShiftReport) -> list[str]:
    problems = []
    if not r.rollcall_at:
        problems.append("не подана перекличка (бригада)")
    if not (r.rollcall or []):
        problems.append("бригада пуста")
    if not (r.work_items or []):
        problems.append("нет работ за смену")
    if not r.signature:
        problems.append("отчёт не подписан (простая электронная подпись)")
    # баг-фикс: в работах не должно оставаться сотрудников без явки в перекличке
    present_ids = _present_worker_ids(db, r.id)
    for item in (r.work_items or []):
        absent = [w.worker.full_name for w in (item.workers or [])
                  if w.worker_id not in present_ids]
        if absent:
            problems.append(f"«{item.work_type.name if item.work_type else item.id}»: "
                            "в исполнителях без явки — " + ", ".join(absent))
    problems.extend(_place_construction_problems(r))
    return problems


def _place_construction_problems(r: ShiftReport) -> list[str]:
    """Проверка места выполнения и обязательной конструкции по категории."""
    problems = []
    for item in (r.work_items or []):
        # Авто-строка цеха — сводный выпуск изготовления, а не работа на площадке:
        # место/конструкция у неё не задаются (цеховой контур живёт отдельно).
        if item.is_auto and item.work_type and item.work_type.is_shop:
            continue
        label = item.work_type.name if item.work_type else (item.manual_name or f"строка {item.id}")
        if not has_effective_place(item, r):
            problems.append(f"«{label}»: укажите место выполнения работы")
        wt = item.work_type
        if wt is not None and getattr(wt, "requires_construction", False) and item.construction_id is None:
            category = wt.category or "требует маркированную конструкцию"
            problems.append(
                f"«{label}»: выберите конструкцию (категория «{category}» требует "
                "маркированную конструкцию, либо измените признак категории в справочнике)")
    return problems


@router.post("/reports/{rid}/submit")
def submit_report(rid: int, request: Request, db: DbDep, user=Depends(current_user)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r, write=True)
    problems = _submit_checks(db, r)
    if problems:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "Отчёт не готов к отправке: " + "; ".join(problems))
    r.status = "submitted"
    r.submitted_at = utcnow()
    r.return_reason = None
    # привязка фактов дня к отчёту (заморозка даты)
    for f in db.scalars(select(WorkFact).where(
            WorkFact.foreman_id == r.foreman_id, WorkFact.fact_date == r.report_date,
            WorkFact.shift == r.shift)).all():
        f.report_id = r.id
    db.commit()
    late = r.submitted_at > _deadline_dt(r)
    office_ids = [u.id for u in db.scalars(select(User).where(
        User.effective_role.in_((ENGINEER, MANAGER)), User.is_active.is_(True))).all()]
    notify(db, office_ids, kind="report_submitted",
           title=f"Отчёт прораба за {r.report_date:%d.%m.%Y} ({r.shift})",
           body=f"{r.foreman.full_name}: работ — {len(r.work_items or [])}, "
                f"бригада — {sum(1 for x in (r.rollcall or []) if x.present)} чел."
                + (" · ОТПРАВЛЕН ПОСЛЕ ДЕДЛАЙНА" if late else ""),
           link=f"/reports/{r.id}")
    write_audit(db, action="report_submit", user=user, request=request, entity="shift_report",
                entity_id=rid, detail={"late": late, "works": len(r.work_items or [])})
    return report_dict(db, get_report_or_404(db, rid))


@router.post("/reports/{rid}/verify")
def verify_report(rid: int, request: Request, db: DbDep, user=Depends(current_user)):
    """Офис проверяет отчёт электронно (подпись офиса)."""
    ensure_roles(user, OFFICE_ROLES)
    r = get_report_or_404(db, rid)
    if r.status not in ("submitted", "verified"):
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Проверять можно только отправленный отчёт (текущий статус: "
                            f"{STATUS_TITLES.get(r.status, r.status)})")
    problems = _place_construction_problems(r)
    if problems:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "Отчёт не готов к проверке: " + "; ".join(problems))
    r.status = "verified"
    r.verified_at = utcnow()
    r.verified_by_id = user.id
    from ..services.signature_provider import get_provider, record_signature

    office_sig = get_provider().sign(user)
    r.office_signature = office_sig
    db.commit()
    record_signature(db, entity="shift_report", entity_id=r.id, user=user,
                     kind="office", signature=office_sig,
                     payload={"report_id": r.id, "report_date": r.report_date,
                              "shift": r.shift, "status": r.status,
                              "verified_by_id": user.id, "signature": office_sig})
    notify(db, [r.foreman_id], kind="report_verified",
           title=f"Отчёт за {r.report_date:%d.%m.%Y} проверен",
           body=f"Проверил: {user.full_name}", link=f"/reports/{r.id}")
    write_audit(db, action="report_verify", user=user, request=request, entity="shift_report",
                entity_id=rid, detail={"signature": r.office_signature})
    return report_dict(db, get_report_or_404(db, rid))


@router.get("/reports/{rid}/catalog-translations/{language}")
def report_translations(rid: int, language: LANGS, response: Response, db: DbDep,
                        user=Depends(current_user)):
    report = get_report_or_404(db, rid)
    ensure_report_access(db, user, report)
    response.headers["Vary"] = "Authorization"
    response.headers["Cache-Control"] = "private, no-cache"
    if language == "ru":
        return {"report_id": rid, "language": language, "items": {}}
    work_ids = {row["id"] for row in site_catalog.catalog(db, report.site_id)["works"]}
    work_ids.update(row.work_type_id for row in report.work_items if row.work_type_id)
    return {"report_id": rid, "language": language,
            "items": published_catalog_translations(db, language, report.site_id, work_ids)}


@router.get("/reports/{rid}/catalog")
def report_catalog(rid: int, db: DbDep, user=Depends(current_user)):
    report = get_report_or_404(db, rid)
    ensure_report_access(db, user, report)
    from ..services import network_progress
    recent_work_type_ids = list(db.scalars(
        select(ShiftWorkItem.work_type_id)
        .join(ShiftReport, ShiftReport.id == ShiftWorkItem.report_id)
        .where(ShiftReport.foreman_id == report.foreman_id,
               ShiftWorkItem.work_type_id.is_not(None))
        .group_by(ShiftWorkItem.work_type_id)
        .order_by(func.max(ShiftReport.report_date).desc(), func.max(ShiftWorkItem.id).desc())
        .limit(8)
    ))
    return {"report_id": rid, **site_catalog.catalog(db, report.site_id),
            "constructions": album_constructions.choices(db, site_id=report.site_id),
            "recent_work_type_ids": recent_work_type_ids,
            **network_progress.catalog_for_site(db, report.site_id, report_id=rid)}


@router.get("/reports/{rid}/constructions/{cid}/rebar")
def construction_rebar(rid: int, cid: int, db: DbDep, user=Depends(current_user)):
    """Positions and material plans explicitly linked to this construction."""
    report = get_report_or_404(db, rid)
    ensure_report_access(db, user, report)
    node = get_or_404(db, AlbumConstruction, cid, "Конструкция")
    album = get_or_404(db, DrawingAlbum, node.album_id, "Альбом РД")
    if album.site_id != report.site_id or node.is_group or not album.is_active:
        raise HTTPException(422, "Выберите конструкцию активного альбома объекта")
    positions = list(db.scalars(select(RebarPosition).join(
        WorkbookCatalogLink, WorkbookCatalogLink.position_id == RebarPosition.id
    ).join(ExcelHistoryRow, ExcelHistoryRow.id == WorkbookCatalogLink.row_id).where(
        WorkbookCatalogLink.construction_id == cid, ExcelHistoryRow.album_id == album.id,
        ExcelHistoryRow.is_excluded.is_not(True), ExcelHistoryRow.stream == "rebar_plan", RebarPosition.album_id == album.id,
        RebarPosition.is_active.is_(True)).distinct().order_by(RebarPosition.position_no, RebarPosition.id)))
    # PDF positions carry the verified element mark; workbook links exist only for Excel imports.
    from ..services.album_pdf_plan import scope_key
    mark = scope_key(node.designation)
    matching_nodes = [n for n in db.scalars(select(AlbumConstruction).where(
        AlbumConstruction.album_id == album.id, AlbumConstruction.is_group.is_(False)))
        if mark and scope_key(n.designation) == mark]
    if len(matching_nodes) == 1:
        positions.extend(p for p in db.scalars(select(RebarPosition).where(
            RebarPosition.album_id == album.id, RebarPosition.source == "rd_pdf",
            RebarPosition.is_active.is_(True)).order_by(RebarPosition.position_no, RebarPosition.id))
            if p.element and scope_key(p.element) == mark)
    positions = sorted({p.id: p for p in positions}.values(), key=lambda p: (p.position_no or "", p.id))
    scope_ids = [cid, *db.scalars(select(AlbumConstructionMember.group_id).where(
        AlbumConstructionMember.member_id == cid))]
    plans = db.scalars(select(AlbumMaterialItem).where(
        AlbumMaterialItem.album_id == album.id, AlbumMaterialItem.construction_id.in_(scope_ids)))
    from ..services.album_specialty_plan import _MATERIAL_NAMES
    materials = []
    for plan in plans:
        material = plan.material
        kind = material.material_type
        if material.is_active and ((kind and kind.is_rebar) or any(
            _MATERIAL_NAMES["rebar"].search(site_catalog.normalize(name))
            for name in (material.name, kind.name if kind else None))):
            materials.append({"id": material.id, "name": material.name,
                              "unit": plan.unit.name if plan.unit else None,
                              "construction_id": plan.construction_id})
    return {"positions": [position_brief(p) for p in positions], "materials": materials}


class CatalogDecision(BaseModel):
    action: Literal["create", "link", "reject"]
    reference_id: int | None = None
    name: str | None = Field(default=None, max_length=255)
    unit_id: int | None = None
    reason: str | None = Field(default=None, max_length=2000)


@router.post("/reports/{rid}/catalog/{kind}/{iid}/review")
def review_catalog_item(rid: int, kind: Literal["works", "materials"], iid: int, payload: CatalogDecision,
                        request: Request, db: DbDep, user=Depends(current_user)):
    ensure_roles(user, (ENGINEER,))
    site_catalog.lock_catalog(db)
    # Serialize against returning the report while an engineer classifies a row.
    if db.bind.dialect.name != "sqlite":
        db.execute(select(ShiftReport.id).where(ShiftReport.id == rid).with_for_update())
    report = get_report_or_404(db, rid)
    if report.status not in ("submitted", "verified"):
        raise HTTPException(409, "Сначала прораб должен отправить отчёт")
    work = kind == "works"
    item = db.get(ShiftWorkItem if work else ShiftMaterialItem, iid)
    if not item or item.report_id != rid or not item.manual_name:
        raise HTTPException(404, "Ручная позиция не найдена в отчёте")
    if _review_status(item) != "pending":
        raise HTTPException(409, "Позиция уже проверена")
    obj = None
    if payload.action == "reject":
        reason = (payload.reason or "").strip()
        if not reason:
            raise HTTPException(422, "Укажите причину отказа")
        item.review_rejection = reason
    else:
        ref = site_catalog.ENTRIES[kind][0]
        original_unit = item.manual_unit_id if work else item.unit_id
        unit_id = payload.unit_id or original_unit
        if not unit_id or (original_unit and original_unit != unit_id):
            raise HTTPException(422, "Единица должна совпадать с указанной в отчёте")
        get_or_404(db, Unit, unit_id, "Единица")
        if payload.action == "link":
            if not payload.reference_id:
                raise HTTPException(422, "Выберите позицию справочника")
            obj = get_or_404(db, ref, payload.reference_id, "Позиция справочника")
            if obj.unit_id != unit_id or not obj.is_active or getattr(obj, "is_shop", False):
                raise HTTPException(422, "Выберите активную позицию с той же единицей измерения")
        else:
            name = (payload.name or item.manual_name).strip()
            if not name:
                raise HTTPException(422, "Укажите название")
            if any(site_catalog.normalize(value) == site_catalog.normalize(name)
                   for value in db.scalars(select(ref.name))):
                raise HTTPException(409, "Позиция уже есть в справочнике. Используйте «Связать».")
            obj = site_catalog.new_reference(db, kind, name, unit_id)
        site_catalog.link_to_site(db, kind, report.site_id, obj.id)
        if work:
            item.work_type = obj
            item.work_type_id = obj.id
            _sync_item_fact(db, report, item)
        else:
            item.material_id = obj.id
    item.verified_at = utcnow()
    item.verified_by_id = user.id
    write_audit(db, action="report_catalog_review", user=user, request=request, entity="shift_report",
                entity_id=rid, detail={"kind": kind, "item_id": iid, "decision": payload.action,
                                       "ref_id": obj.id if obj else None, "reason": item.review_rejection},
                commit=False)
    db.commit()
    return {"status": _review_status(item), "reference_id": obj.id if obj else None}


@router.get("/reports/{rid}/signature-history")
def signature_history(rid: int, db: DbDep, user=Depends(current_user)):
    """История подписей отчёта + проверка целостности хеш-цепочки.

    Доступ: админ, офис или прораб-владелец отчёта.
    """
    from ..models import SignatureHistory
    from ..services.signature_provider import verify_signature_chain

    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r)
    rows = list(db.scalars(select(SignatureHistory).where(
        SignatureHistory.entity == "shift_report",
        SignatureHistory.entity_id == rid).order_by(SignatureHistory.id)).all())
    users = {}
    ids = {x.user_id for x in rows if x.user_id}
    if ids:
        users = {u.id: u for u in db.scalars(select(User).where(User.id.in_(ids)))}
    return {
        "report_id": rid,
        "items": [{
            "id": x.id, "kind": x.kind, "provider": x.provider,
            "user": (users[x.user_id].full_name if x.user_id in users else None),
            "signature": x.signature,
            "data_hash": x.data_hash, "prev_hash": x.prev_hash,
            "chain_hash": x.chain_hash,
            "created_at": x.created_at.isoformat() if x.created_at else None,
        } for x in rows],
        "chain": verify_signature_chain(db, "shift_report", rid),
    }


# лента статусов: значимые действия аудита (создание → перекличка → подпись →
# отправка → проверка/возврат) + записи истории подписей с хэшами
_FEED_ACTIONS = {
    "report_create": ("create", "Отчёт создан"),
    "rollcall_submit": ("rollcall", "Перекличка подана"),
    "report_update": ("weather", "Смена/погода обновлены"),
    "report_submit": ("submit", "Отчёт отправлен в офис"),
    "report_verify": ("verify", "Проверен офисом"),
    "report_work_correct": ("correction", "Инженер исправил работу"),
    "report_return": ("return", "Возвращён на доработку"),
}


@router.get("/reports/{rid}/timeline")
def report_timeline(rid: int, db: DbDep, user=Depends(current_user)):
    """Лента статусов отчёта (этап D): хронология значимых событий + подписи.

    Доступ: админ, офис или прораб-владелец отчёта. Подписи берутся из
    signature_history (с хэшами цепочки), остальные события — из журнала аудита.
    """
    from ..models import AuditLog, SignatureHistory, User as UserModel
    from ..services.signature_provider import verify_signature_chain

    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r)
    items: list[dict] = []

    audits = db.scalars(select(AuditLog).where(
        AuditLog.entity == "shift_report",
        AuditLog.entity_id == str(rid),
        AuditLog.action.in_(tuple(_FEED_ACTIONS))).order_by(AuditLog.id)).all()
    for a in audits:
        kind, title = _FEED_ACTIONS[a.action]
        detail = a.detail or {}
        text = None
        if kind == "return":
            text = detail.get("reason") or detail.get("return_reason")
        elif kind == "correction":
            text = f"Строка #{detail.get('item')}: объём {detail.get('previous_volume')} → {detail.get('volume')}"
        items.append({
            "ts": a.ts.isoformat() if a.ts else None,
            "kind": kind, "title": title,
            "actor": (a.user.full_name if a.user else None) or a.username,
            "detail": text,
        })

    sigs = db.scalars(select(SignatureHistory).where(
        SignatureHistory.entity == "shift_report",
        SignatureHistory.entity_id == rid).order_by(SignatureHistory.id)).all()
    sig_users = {}
    ids = {x.user_id for x in sigs if x.user_id}
    if ids:
        sig_users = {u.id: u for u in db.scalars(
            select(UserModel).where(UserModel.id.in_(ids)))}
    for x in sigs:
        who = sig_users[x.user_id].full_name if x.user_id in sig_users else None
        items.append({
            "ts": x.created_at.isoformat() if x.created_at else None,
            "kind": f"sign_{x.kind}",
            "title": ("Подпись прораба" if x.kind == "foreman"
                      else "Подпись офиса" if x.kind == "office"
                      else f"Подпись ({x.kind})"),
            "actor": who,
            "detail": None,
            "provider": x.provider,
            "data_hash": x.data_hash, "chain_hash": x.chain_hash,
        })

    items.sort(key=lambda x: x["ts"] or "")
    return {"report_id": rid, "items": items, "count": len(items),
            "chain": verify_signature_chain(db, "shift_report", rid)}


@router.post("/reports/{rid}/return")
def return_report(rid: int, payload: ReturnIn, request: Request, db: DbDep,
                  user=Depends(current_user)):
    """Возврат отчёта на доработку: размораживает день прораба."""
    ensure_roles(user, OFFICE_ROLES)
    r = get_report_or_404(db, rid)
    if r.status == "draft":
        raise HTTPException(status.HTTP_409_CONFLICT, "Отчёт ещё не отправлен — возвращать нечего")
    r.status = "returned"
    r.returned_at = utcnow()
    r.returned_by_id = user.id
    r.return_reason = payload.reason.strip()
    r.return_count = (r.return_count or 0) + 1
    r.submitted_at = None
    db.flush()
    reconcile_legacy_shop_day(db, r.foreman_id, r.report_date)
    db.commit()
    notify(db, [r.foreman_id], kind="report_returned",
           title=f"Отчёт за {r.report_date:%d.%m.%Y} возвращён на доработку",
           body=payload.reason.strip(), link=f"/reports/{r.id}")
    write_audit(db, action="report_return", user=user, request=request, entity="shift_report",
                entity_id=rid, detail={"reason": payload.reason, "count": r.return_count})
    return report_dict(db, get_report_or_404(db, rid))


@router.delete("/reports/{rid}")
def delete_report(rid: int, request: Request, db: DbDep, user=Depends(require_roles(ADMIN))):
    _delete_report(db, rid, request, user)
    db.commit()
    return {"ok": True, "deleted": rid}


def _delete_report(db: Session, rid: int, request: Request, user: User) -> None:
    """Delete one report and its report-owned facts within the caller's transaction."""
    report = get_report_or_404(db, rid, lock=True)
    # Submission also tags standalone facts for freezing. A report work row
    # identifies facts entered into the report itself; the shop has its own source.
    linked_ids = {item.fact_id for item in report.work_items if item.fact_id and not item.is_auto}
    shared_ids = set(db.scalars(select(ShiftWorkItem.fact_id).where(
        ShiftWorkItem.report_id != rid, ShiftWorkItem.fact_id.in_(linked_ids))))
    facts = list(db.scalars(select(WorkFact).where(WorkFact.id.in_(linked_ids - shared_ids),
        WorkFact.is_auto.is_(False), WorkFact.source != "auto",
        (WorkFact.report_id == rid) | WorkFact.report_id.is_(None))))
    fact_ids = [fact.id for fact in facts]
    positions = {item.position_id for row in report.work_items if not row.is_auto
                 for item in row.rebar_items if item.position_id}
    positions.update(item.position_id for fact in facts for item in fact.rebar_items if item.position_id)
    db.execute(update(Photo).where(Photo.report_id == rid).values(report_id=None))
    if fact_ids:
        db.execute(update(Photo).where(Photo.fact_id.in_(fact_ids)).values(fact_id=None))
    db.execute(update(WorkFact).where(WorkFact.report_id == rid).values(report_id=None))
    # Remove report children before deleting the facts referenced by them.
    db.execute(delete(ShiftReport).where(ShiftReport.id == rid))
    for fact in facts:
        db.delete(fact)
    db.flush()
    recalc_poured(db, commit=False)
    if positions:
        recalc_position_totals(db, positions, commit=False)
    write_audit(db, action="report_delete", user=user, request=request, entity="shift_report",
                entity_id=rid, detail={"foreman_id": report.foreman_id, "date": report.report_date.isoformat(),
                                       "shift": report.shift, "status": report.status,
                                       "deleted_fact_ids": sorted(fact_ids)}, commit=False)


# --------------------------------------------------------------------------- #
# печать и Excel
# --------------------------------------------------------------------------- #
@router.get("/reports/{rid}/shift.xlsx")
def shift_xlsx(rid: int, db: DbDep, user=Depends(current_user)):
    """Эталонная форма «Отчёт за смену» (шаблон заказчика)."""
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r)
    data = shift_report_bytes(db, r)
    name = f"otchet_za_smenu_{r.report_date:%Y-%m-%d}_{r.shift}.xlsx"
    write_audit(db, action="report_export_shift_xlsx", user=user, entity="shift_report",
                entity_id=rid)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/reports/{rid}/full.xlsx")
def full_xlsx(rid: int, db: DbDep, user=Depends(current_user)):
    """Внутренняя выгрузка: полный отчёт (3 листа)."""
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r)
    data = exports.full_report(db, r)
    name = f"otchet_polnyy_{r.report_date:%Y-%m-%d}_{r.shift}.xlsx"
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/reports/{rid}/machinery.xlsx")
def machinery_xlsx(rid: int, db: DbDep, user=Depends(current_user)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r)
    return Response(exports.machinery_export(db, r),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":
                             f'attachment; filename="{exports.filename("tehnika", r.report_date)}"'})


@router.get("/reports/{rid}/timesheet.xlsx")
def timesheet_xlsx(rid: int, db: DbDep, user=Depends(current_user)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r)
    return Response(exports.timesheet_export(db, r),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":
                             f'attachment; filename="{exports.filename("tabel", r.report_date)}"'})


@router.get("/reports/{rid}/rollcall.pdf")
def rollcall_pdf(rid: int, db: DbDep, user=Depends(current_user)):
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r)
    if not r.rollcall_at:
        raise HTTPException(status.HTTP_409_CONFLICT, "Сначала подайте перекличку")
    from ..services.rollcall_pdf import rollcall_pdf as build_rollcall_pdf

    name = f"tabel_nachalo_smeny_{r.report_date:%Y-%m-%d}_{r.shift}.pdf"
    return Response(build_rollcall_pdf(r), media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{name}"',
        "Cache-Control": "no-store, must-revalidate",
    })


@router.get("/reports/{rid}/print", response_class=HTMLResponse)
def print_report(rid: int, db: DbDep, user=Depends(current_user)):
    """Печать A4 (HTML): форма «Отчёт за смену»."""
    r = get_report_or_404(db, rid)
    ensure_report_access(db, user, r)
    from ..services.print_html import render_shift_report

    # no-store: браузер не должен подставлять в новую вкладку HTML-кэш
    # предыдущей версии формы (частая причина «изменений нет» после деплоя)
    html = render_shift_report(db, r, deadline=report_deadline(r),
                               late=bool(r.submitted_at and r.submitted_at > _deadline_dt(r)))
    write_audit(db, action="report_print", user=user, entity="shift_report", entity_id=rid)
    return HTMLResponse(html, headers={"Cache-Control": "no-store, must-revalidate",
                                       "Pragma": "no-cache"})
