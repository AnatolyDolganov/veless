"""Факт выполнения работ (модули 3.5, 5.1–5.7).

Правила:
  * прораб создаёт и правит только СВОИ факты (403 на чужие);
  * инженер/руководитель не редактируют факты прорабов — только чтение;
  * после отправки отчёта факты за эту дату заморожены (409) до возврата отчёта;
  * примечание к фактическому объёму необязательно;
  * работа с флагом «Армирование» принимает арматурные позиции в штуках —
    вес пересчитывает сервер (штуки × длина × вес 1 м);
  * цеховая работа «Изготовление арматурных деталей» вручную не создаётся —
    объём живёт только из журнала цеха (400/409);
  * офлайн-очередь PWA синхронизируется пакетом с дедупликацией по client_uid.
"""
from __future__ import annotations

from datetime import date as _date
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit import write_audit
from ..database import get_db
from ..deps import fact_brief, fact_full, get_or_404, parse_date
from ..models import (
    AlbumConstruction,
    FactMachinery,
    FactMaterial,
    FactRebarItem,
    FactWorker,
    RebarPosition,
    ShiftReport,
    User,
    WorkFact,
    WorkPlan,
    WorkType,
)
from ..schemas import (
    FactIn,
    FactMachineryIn,
    FactMaterialIn,
    FactPatch,
    FactRebarIn,
    FactWorkerIn,
    SyncIn,
)
from ..security import (
    ADMIN,
    EDIT_REF_ROLES,
    ENGINEER,
    is_foreman,
    MANAGER,
    OFFICE_ROLES,
    current_user,
    ensure_roles,
    require_roles,
)
from ..services import album_constructions
from ..services.concrete import recalc_poured
from ..services.work_location import location_label, resolve_location
from ..services.rebar import position_weight, position_weight_per_meter, recalc_position_totals

router = APIRouter(tags=["facts"])
DbDep = Annotated[Session, Depends(get_db)]

EDITABLE_FACT_STATUS_AFTER_SUBMIT = ("submitted", "verified")


# --------------------------------------------------------------------------- #
# проверки
# --------------------------------------------------------------------------- #
def frozen_report(db: Session, foreman_id: int, fact_date: _date, shift: str,
                  exclude_report_id: int | None = None) -> ShiftReport | None:
    """Отправленный (не возвращённый) отчёт замораживает день прораба."""
    q = select(ShiftReport).where(
        ShiftReport.foreman_id == foreman_id,
        ShiftReport.report_date == fact_date,
        ShiftReport.status.in_(EDITABLE_FACT_STATUS_AFTER_SUBMIT),
    )
    if shift:
        q = q.where(ShiftReport.shift == shift)
    rep = db.scalar(q)
    if rep and (exclude_report_id is None or rep.id != exclude_report_id):
        return rep
    return None


def ensure_fact_editable(db: Session, user: User, fact: WorkFact) -> None:
    if user.effective_role in (ENGINEER, MANAGER):
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Офис не редактирует факты прорабов — только просмотр и возврат отчёта")
    if is_foreman(user) and fact.foreman_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Нельзя изменять чужой факт")
    if fact.is_auto:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Авто-факт цеховой работы: объём формируется только из журнала цеха",
        )
    rep = frozen_report(db, fact.foreman_id, fact.fact_date, fact.shift)
    if rep and user.effective_role != ADMIN:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Отчёт за {fact.fact_date:%d.%m.%Y} ({rep.shift}) отправлен — день заморожен "
            f"до возврата отчёта офисом (отчёт #{rep.id})",
        )


def _validate_work_type(db: Session, work_type_id: int) -> WorkType:
    wt = get_or_404(db, WorkType, work_type_id, "Вид работ")
    if not wt.is_active:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Вид работ «{wt.name}» неактивен")
    if wt.is_shop:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Вид работ «{wt.name}» помечен как цеховой: факт создаётся автоматически "
            "из журнала изготовления арматуры (ручной ввод закрыт)",
        )
    return wt


def _apply_children(db: Session, fact: WorkFact, payload: FactIn, user: User) -> dict:
    """Техника, исполнители, материалы, арматурные позиции."""
    for m in list(fact.machinery or []):
        db.delete(m)
    for w in list(fact.workers or []):
        db.delete(w)
    for m in list(fact.materials or []):
        db.delete(m)
    for r in list(fact.rebar_items or []):
        db.delete(r)
    db.flush()

    touched: set[int] = set()
    for m in payload.machinery:
        db.add(FactMachinery(fact_id=fact.id, machinery_id=m.machinery_id,
                             hours_work=m.hours_work, hours_idle=m.hours_idle,
                             idle_reason=m.idle_reason, driver_id=m.driver_id, note=m.note))
    seen: set[int] = set()
    for w in payload.workers:
        if w.worker_id in seen:
            continue
        seen.add(w.worker_id)
        db.add(FactWorker(fact_id=fact.id, worker_id=w.worker_id, hours=w.hours,
                          attendance=w.attendance, note=w.note))
    for m in payload.materials:
        db.add(FactMaterial(fact_id=fact.id, material_id=m.material_id,
                            material_type_id=m.material_type_id, quantity=m.quantity,
                            unit_id=m.unit_id, note=m.note))
    total_rebar_kg = 0.0
    for ri in payload.rebar_items:
        pos = db.get(RebarPosition, ri.position_id) if ri.position_id else None
        if pos:
            weight = position_weight(pos, ri.count, ri.length, ri.weight_per_meter)
            touched.add(pos.id)
        elif ri.weight is not None:
            weight = float(ri.weight)
        elif ri.count and ri.length and ri.weight_per_meter:
            weight = round(ri.count * ri.length * ri.weight_per_meter, 3)
        else:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                "Арматурная позиция: укажите позицию свода или вес")
        total_rebar_kg += weight
        db.add(FactRebarItem(fact_id=fact.id, position_id=pos.id if pos else None,
                             count=ri.count, length=ri.length if ri.length is not None
                             else (pos.length if pos else None),
                             weight_per_meter=position_weight_per_meter(pos, ri.weight_per_meter)
                                  if pos else ri.weight_per_meter,
                             weight=round(weight, 3)))
    db.flush()
    if touched:
        recalc_position_totals(db, touched)
    return {"rebar_kg": round(total_rebar_kg, 1), "positions": len(touched)}


def _create_fact(db: Session, payload: FactIn, user: User, request: Request | None = None,
                 *, source: str = "manual") -> WorkFact:
    wt = _validate_work_type(db, payload.work_type_id)
    fact_date = payload.fact_date or _date.today()

    if payload.client_uid:
        dup = db.scalar(select(WorkFact).where(WorkFact.client_uid == payload.client_uid))
        if dup:
            if is_foreman(user) and dup.foreman_id != user.id:
                raise HTTPException(403, "Чужой факт недоступен")
            return dup          # дедупликация офлайн-очереди

    rep = frozen_report(db, user.id, fact_date, payload.shift)
    if rep and user.effective_role != ADMIN:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Отчёт за {fact_date:%d.%m.%Y} отправлен — факты заморожены (409)")

    from ..models import Site

    site = db.scalar(select(Site).order_by(Site.id))
    site_id = site.id if site else 1
    location = resolve_location(db, site_id, payload.location_id)
    scope = album_constructions.resolve(db, payload.construction_id, payload.album_id)
    section_id, album_id, zone_id = payload.section_id, payload.album_id, payload.zone_id
    if scope:
        from ..services.work_location import resolve_place
        section_id, album_id, zone_id = resolve_place(db, site_id, section_id, album_id, zone_id)
    elif location is not None and section_id is None and zone_id is None:
        section_id, zone_id = location.section_id, location.zone_id
    fact = WorkFact(
        construction_id=scope.id if scope else None,
        site_id=site.id if site else 1,
        project_id=payload.project_id,
        work_type_id=wt.id,
        foreman_id=user.id,
        fact_date=fact_date,
        shift=payload.shift,
        section_id=section_id, album_id=album_id, zone_id=zone_id,
        location_id=location.id if location else None,
        volume=payload.volume,
        planned_volume=payload.planned_volume,
        percent=payload.percent,
        status=payload.status,
        is_hidden=wt.is_hidden if payload.is_hidden is None else payload.is_hidden,
        weather=payload.weather,
        temperature=payload.temperature,
        deviation_reason=payload.deviation_reason,
        description=payload.description,
        client_uid=payload.client_uid,
        source=source,
        is_auto=False,
    )
    db.add(fact)
    db.flush()
    kids = _apply_children(db, fact, payload, user)
    if not fact.volume and kids.get("rebar_kg"):
        # объём арматурной позиции — сумма веса деталей (кг), считает сервер
        fact.volume = kids["rebar_kg"]
    if wt.is_concrete:
        recalc_poured(db, commit=False)     # прогресс бетонирования в своде
    db.commit()
    db.refresh(fact)
    write_audit(db, action="fact_create", user=user, request=request, entity="work_fact",
                entity_id=fact.id, detail={"work_type": wt.name, "date": str(fact_date),
                                          "volume": fact.volume})
    return fact


# --------------------------------------------------------------------------- #
# «Мои работы на сегодня» (5.1)
# --------------------------------------------------------------------------- #
@router.get("/facts/today")
def my_today(db: DbDep, user=Depends(current_user), on_date: str | None = None,
             shift: str | None = None):
    """Работы прораба на сегодня: внесённые факты за смену."""
    d = parse_date(on_date) or _date.today()
    today = _date.today()
    if user.effective_role in OFFICE_ROLES:
        return {"date": d.isoformat(), "is_office_view": True,
                "message": "Офис видит сводку на дашборде и в журнале фактов",
                "facts": [], "weather": None}

    facts = list(db.scalars(select(WorkFact).where(
        WorkFact.fact_date == d, WorkFact.foreman_id == user.id)
        .order_by(WorkFact.id)).all())
    if shift:
        facts = [f for f in facts if f.shift == shift]
    report = db.scalar(select(ShiftReport).where(
        ShiftReport.foreman_id == user.id, ShiftReport.report_date == d,
        ShiftReport.shift == (shift or "day")))
    return {
        "date": d.isoformat(),
        "is_today": d == today,
        "shift": shift or "day",
        "facts": [fact_brief(f) for f in facts],
        "report": {"id": report.id, "status": report.status} if report else None,
        "frozen": bool(report and report.status in EDITABLE_FACT_STATUS_AFTER_SUBMIT),
        "weather": report.weather if report else None,
        "totals": {
            "facts": len(facts),
            "volume_by_unit": _volume_by_unit(facts),
            "hours": round(sum(float(w.hours or 0) for f in facts for w in (f.workers or [])), 1),
        },
    }


def _volume_by_unit(facts: list[WorkFact]) -> dict[str, float]:
    out: dict[str, float] = {}
    for f in facts:
        unit = (f.work_type.unit.name if f.work_type and f.work_type.unit else "—")
        out[unit] = round(out.get(unit, 0.0) + float(f.volume or 0), 2)
    return out


# --------------------------------------------------------------------------- #
# журнал фактов (5.5) и карточка факта (5.6)
# --------------------------------------------------------------------------- #
@router.get("/facts")
def list_facts(db: DbDep, user=Depends(current_user),
               date_from: str | None = None, date_to: str | None = None,
               foreman_id: int | None = None, section_id: int | None = None,
               album_id: int | None = None, work_type_id: int | None = None,
               status_: str | None = Query(default=None, alias="status"),
               hidden: bool | None = None, with_deviation: bool | None = None,
               search: str | None = None, mine: bool = False,
               limit: int = Query(default=200, le=2000), offset: int = 0):
    q = select(WorkFact)
    d1 = parse_date(date_from) or (_date.today() - timedelta(days=30))
    d2 = parse_date(date_to) or _date.today()
    q = q.where(WorkFact.fact_date.between(d1, d2))
    if mine or is_foreman(user):
        q = q.where(WorkFact.foreman_id == user.id)
    elif foreman_id:
        q = q.where(WorkFact.foreman_id == foreman_id)
    if section_id:
        q = q.where(WorkFact.section_id == section_id)
    if album_id:
        q = q.where(WorkFact.album_id == album_id)
    if work_type_id:
        q = q.where(WorkFact.work_type_id == work_type_id)
    if status_:
        q = q.where(WorkFact.status == status_)
    if hidden is not None:
        q = q.where(WorkFact.is_hidden.is_(hidden))
    if with_deviation:
        q = q.where(WorkFact.deviation_reason.is_not(None))
    from ..services.excel_history import dated_work
    history = []
    if user.effective_role in OFFICE_ROLES and not (mine or foreman_id or status_ or with_deviation or hidden is True):
        history = [r for r in dated_work(db, d1, d2, album_id=album_id, section_id=section_id)
                   if not work_type_id or r["work_type_id"] == work_type_id]
    q = q.order_by(WorkFact.fact_date.desc(), WorkFact.id.desc())
    total = db.scalar(select(func.count()).select_from(q.order_by(None).subquery())) or 0
    if not search:
        q = q.limit(offset + limit) if history else q.limit(limit).offset(offset)
    rows = [fact_brief(f) | {"description": f.description} for f in db.scalars(q)]
    if history or search:
        rows.extend(history)
        if search:
            term = search.strip().casefold()
            rows = [r for r in rows if term in " ".join(str(r.get(k) or "") for k in (
                "work_type", "work_place_path", "foreman", "construction_name", "description")).casefold()]
            total = len(rows)
        else:
            total += len(history)
        rows.sort(key=lambda r: r["fact_date"], reverse=True)
        rows = rows[offset:offset + limit]
    volumes = {}
    for r in rows:
        unit = r["unit"] or "—"
        volumes[unit] = volumes.get(unit, 0) + r["volume"]
    return {"items": rows, "total": total, "limit": limit, "offset": offset,
            "period": {"from": d1.isoformat(), "to": d2.isoformat()},
            "totals": {"volume_by_unit": {k: round(v, 2) for k, v in volumes.items()},
                       "hidden": sum(bool(r.get("is_hidden")) for r in rows),
                       "deviations": sum(bool(r.get("deviation_reason")) for r in rows)},
            "can_edit": is_foreman(user)}


@router.get("/facts/{fid}")
def fact_detail(fid: int, db: DbDep, user=Depends(current_user)):
    f = get_or_404(db, WorkFact, fid, "Факт")
    if is_foreman(user) and f.foreman_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Чужой факт доступен только офису")
    d = fact_full(f)
    d["frozen"] = bool(frozen_report(db, f.foreman_id, f.fact_date, f.shift))
    d["can_edit"] = (user.effective_role == ADMIN or (is_foreman(user) and f.foreman_id == user.id
                                            and not d["frozen"] and not f.is_auto))
    return d


@router.post("/facts", status_code=status.HTTP_201_CREATED)
def create_fact(payload: FactIn, request: Request, db: DbDep, user=Depends(current_user)):
    if user.effective_role in (ENGINEER, MANAGER):
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Офис не создаёт факты за прораба")
    fact = _create_fact(db, payload, user, request)
    return fact_full(fact)


def _children_snapshot(fact: WorkFact, provided: dict) -> SimpleNamespace:
    """Для частичной правки: незаполненные дочерние списки берём из текущего факта.

    `provided` — списки МОДЕЛЕЙ Pydantic (не словари) из payload.
    """
    snap = {
        "machinery": [FactMachineryIn(machinery_id=m.machinery_id, hours_work=m.hours_work,
                                      hours_idle=m.hours_idle, idle_reason=m.idle_reason,
                                      driver_id=m.driver_id, note=m.note)
                      for m in (fact.machinery or [])],
        "workers": [FactWorkerIn(worker_id=w.worker_id, hours=w.hours, attendance=w.attendance,
                                 note=w.note) for w in (fact.workers or [])],
        "materials": [FactMaterialIn(material_id=m.material_id,
                                     material_type_id=m.material_type_id, quantity=m.quantity,
                                     unit_id=m.unit_id, note=m.note)
                      for m in (fact.materials or [])],
        "rebar_items": [FactRebarIn(position_id=r.position_id, count=r.count, length=r.length,
                                    weight_per_meter=r.weight_per_meter, weight=r.weight)
                        for r in (fact.rebar_items or [])],
    }
    for key in snap:
        if provided.get(key) is not None:
            snap[key] = provided[key]
    return SimpleNamespace(**snap)


@router.patch("/facts/{fid}")
def update_fact(fid: int, payload: FactPatch, request: Request, db: DbDep,
                user=Depends(current_user)):
    """Частичная правка факта: меняются только переданные поля."""
    fact = get_or_404(db, WorkFact, fid, "Факт")
    ensure_fact_editable(db, user, fact)
    data = payload.model_dump(exclude_unset=True)

    if "location_id" in data:
        location = resolve_location(db, fact.site_id, data["location_id"])
        fact.location_id = location.id if location else None
    scope_id = data.get("construction_id", fact.construction_id)
    scope = album_constructions.resolve(db, scope_id, data.get("album_id", fact.album_id))
    if fact.report_id and (scope or fact.construction_id) and any(
        data[key] != getattr(fact, key) for key in ("section_id", "album_id", "zone_id", "construction_id")
        if key in data
    ):
        raise HTTPException(409, "Меняйте конструкцию и место в исходном сменном отчёте")
    if scope:
        from ..services.work_location import resolve_place
        section_id, album_id, zone_id = resolve_place(db, fact.site_id, data.get("section_id", fact.section_id),
                                                      scope.album_id, data.get("zone_id", fact.zone_id))
        data.update(section_id=section_id, album_id=album_id, zone_id=zone_id)
    fact.construction_id = scope_id
    if data.get("work_type_id"):
        wt = _validate_work_type(db, data["work_type_id"])
        fact.work_type_id = wt.id
        if data.get("is_hidden") is None:
            fact.is_hidden = wt.is_hidden
    for k in ("fact_date", "shift", "section_id", "album_id", "zone_id", "project_id",
              "volume", "planned_volume", "percent", "status", "is_hidden", "weather",
              "temperature", "deviation_reason", "description"):
        if k in data:
            setattr(fact, k, data[k])
    child_keys = ("machinery", "workers", "materials", "rebar_items")
    provided = {k: getattr(payload, k) for k in child_keys if k in data}
    if provided:
        kids = _apply_children(db, fact, _children_snapshot(fact, provided), user)
        if not fact.volume and kids.get("rebar_kg"):
            fact.volume = kids["rebar_kg"]
    wt_now = db.get(WorkType, fact.work_type_id)
    if wt_now is not None and wt_now.is_concrete:
        recalc_poured(db, commit=False)
    db.commit()
    db.refresh(fact)
    write_audit(db, action="fact_update", user=user, request=request, entity="work_fact",
                entity_id=fact.id, detail={"volume": fact.volume, "status": fact.status})
    return fact_full(fact)


@router.delete("/facts/{fid}")
def delete_fact(fid: int, request: Request, db: DbDep, user=Depends(current_user)):
    fact = get_or_404(db, WorkFact, fid, "Факт")
    ensure_fact_editable(db, user, fact)
    positions = {r.position_id for r in (fact.rebar_items or []) if r.position_id}
    was_concrete = bool(fact.work_type and fact.work_type.is_concrete)
    db.delete(fact)
    db.flush()
    if was_concrete:
        recalc_poured(db, commit=False)
    db.commit()
    if positions:
        recalc_position_totals(db, positions)
    write_audit(db, action="fact_delete", user=user, request=request, entity="work_fact",
                entity_id=fid)
    return {"ok": True, "deleted": fid}


# --------------------------------------------------------------------------- #
# офлайн-синхронизация (PWA)
# --------------------------------------------------------------------------- #
@router.post("/facts/sync")
def sync_facts(payload: SyncIn, request: Request, db: DbDep, user=Depends(current_user)):
    """Пакет из офлайн-очереди: дедупликация по client_uid, отчёт по каждой записи."""
    if user.effective_role in (ENGINEER, MANAGER):
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Офис не создаёт факты за прораба — в том числе пакетом")
    results = []
    created = duplicates = errors = 0
    for item in payload.facts:
        try:
            existed = item.client_uid and db.scalar(
                select(WorkFact).where(WorkFact.client_uid == item.client_uid))
            fact = existed or _create_fact(db, item, user, request, source="offline")
            results.append({"client_uid": item.client_uid, "id": fact.id,
                            "status": "duplicate" if existed else "created"})
            created += 0 if existed else 1
            duplicates += 1 if existed else 0
        except HTTPException as e:
            db.rollback()
            errors += 1
            results.append({"client_uid": item.client_uid, "status": "error",
                            "code": e.status_code, "message": e.detail})
        except Exception as e:  # noqa: BLE001
            db.rollback()
            errors += 1
            results.append({"client_uid": item.client_uid, "status": "error",
                            "code": 500, "message": str(e)})
    shop_results = []
    if payload.shop_records:
        from ..routers.shop import create_shop_entry_internal

        for rec in payload.shop_records:
            try:
                r = create_shop_entry_internal(db, rec, user)
                shop_results.append({"client_uid": rec.get("client_uid"), "id": r["id"],
                                     "status": "created"})
            except HTTPException as e:
                db.rollback()
                shop_results.append({"client_uid": rec.get("client_uid"), "status": "error",
                                     "code": e.status_code, "message": e.detail})
    write_audit(db, action="facts_sync", user=user, request=request, entity="work_fact",
                detail={"created": created, "duplicates": duplicates, "errors": errors})
    return {"ok": errors == 0, "created": created, "duplicates": duplicates, "errors": errors,
            "results": results, "shop": shop_results}


# --------------------------------------------------------------------------- #
# старый API сменных заданий (отдельно от учёта выполнения)
# --------------------------------------------------------------------------- #
@router.get("/plans")
def list_plans(db: DbDep, user=Depends(current_user), date_from: str | None = None,
               date_to: str | None = None, foreman_id: int | None = None):
    d1 = parse_date(date_from) or (_date.today() - timedelta(days=7))
    d2 = parse_date(date_to) or (_date.today() + timedelta(days=14))
    q = select(WorkPlan).where(WorkPlan.plan_date.between(d1, d2))
    if is_foreman(user):
        q = q.where(WorkPlan.foreman_id == user.id)
    elif foreman_id:
        q = q.where(WorkPlan.foreman_id == foreman_id)
    items = list(db.scalars(q.order_by(WorkPlan.plan_date, WorkPlan.id)).all())
    return {"items": [{
        "id": p.id, "plan_date": p.plan_date.isoformat(),
        "work_type": p.work_type.name if p.work_type else None,
        "work_type_id": p.work_type_id,
        "unit": p.work_type.unit.name if p.work_type and p.work_type.unit else None,
        "planned_volume": p.planned_volume, "status": p.status,
        "foreman": p.foreman.full_name if p.foreman else None, "foreman_id": p.foreman_id,
        "section": p.section.name if p.section else None,
        "album": p.album.code if p.album else None,
        "location_id": p.location_id,
        "location_label": location_label(p.location) if p.location else "",
        "construction_id": p.construction_id,
        "note": p.note,
    } for p in items]}


@router.post("/plans", status_code=status.HTTP_201_CREATED)
def create_plan(request: Request, db: DbDep, admin=Depends(require_roles(*EDIT_REF_ROLES)),
                data: dict = Body(..., embed=True)):
    payload = data.get("data", data)
    from ..models import Site

    site = db.scalar(select(Site).order_by(Site.id))
    site_id = site.id if site else 1
    wt = get_or_404(db, WorkType, payload.get("work_type_id"), "Вид работ")
    location = resolve_location(db, site_id, payload.get("location_id"))
    construction_id = payload.get("construction_id")
    if construction_id is not None and db.get(AlbumConstruction, construction_id) is None:
        raise HTTPException(422, "Конструкция не найдена")
    p = WorkPlan(
        site_id=site_id,
        location_id=location.id if location else None,
        construction_id=construction_id,
        project_id=payload.get("project_id"),
        work_type_id=wt.id,
        foreman_id=payload.get("foreman_id"),
        plan_date=parse_date(payload.get("plan_date")) or _date.today(),
        planned_volume=float(payload.get("planned_volume") or 0),
        section_id=payload.get("section_id"), album_id=payload.get("album_id"),
        zone_id=payload.get("zone_id"), status=payload.get("status", "planned"),
        note=payload.get("note"),
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    write_audit(db, action="plan_create", user=admin, request=request, entity="work_plan",
                entity_id=p.id, detail={"date": str(p.plan_date), "volume": p.planned_volume})
    return {"id": p.id, "plan_date": p.plan_date.isoformat(), "status": p.status}


@router.patch("/plans/{pid}")
def update_plan(pid: int, request: Request, db: DbDep,
                admin=Depends(require_roles(*EDIT_REF_ROLES)),
                data: dict = Body(..., embed=True)):
    p = get_or_404(db, WorkPlan, pid, "План")
    payload = data.get("data", data)
    for k in ("planned_volume", "status", "note", "foreman_id", "section_id", "album_id"):
        if k in payload:
            setattr(p, k, payload[k])
    if "location_id" in payload:
        location = resolve_location(db, p.site_id, payload["location_id"])
        p.location_id = location.id if location else None
    if "construction_id" in payload:
        if payload["construction_id"] is not None and db.get(AlbumConstruction, payload["construction_id"]) is None:
            raise HTTPException(422, "Конструкция не найдена")
        p.construction_id = payload["construction_id"]
    if "plan_date" in payload:
        p.plan_date = parse_date(payload["plan_date"]) or p.plan_date
    db.commit()
    write_audit(db, action="plan_update", user=admin, request=request, entity="work_plan",
                entity_id=pid, detail=payload)
    return {"id": p.id, "status": p.status}


@router.delete("/plans/{pid}")
def delete_plan(pid: int, request: Request, db: DbDep,
                admin=Depends(require_roles(*EDIT_REF_ROLES))):
    p = get_or_404(db, WorkPlan, pid, "План")
    db.delete(p)
    db.commit()
    write_audit(db, action="plan_delete", user=admin, request=request, entity="work_plan", entity_id=pid)
    return {"ok": True, "deleted": pid}
