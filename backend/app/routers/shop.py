"""Цех: учёт изготовления арматурных изделий (вкладка «Цех» страницы /rebar).

  * журнал изготовления: KPI, динамика выпуска по дням (аналог листа
    «Прогресс цех»), прогресс по альбомам РД, реестр с фильтрами и итогами;
  * ежедневный ввод прорабом/мастером цеха (роль foreman) — свои записи за день;
    инженер/админ — офисный контроль любых записей;
  * ручной ввод (инженер/админ): позиция из свода + штуки (+ длина/вес 1 м при
    отклонении) — вес считает сервер;
  * выпуск прораба за смену формирует авто-факт работы
    «Изготовление арматурных деталей», который попадает в его ежедневный отчёт;
  * отправленный отчёт замораживает смену цеха (409) до возврата офисом;
  * импортные записи (source='import') заменяются перезагрузкой файла,
    введённые в системе (source='manual') сохраняются;
  * экспорт журнала в Excel с фирменной шапкой.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date as _date
from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit import write_audit
from ..database import get_db
from ..deps import get_or_404, parse_date, position_brief
from ..load_rebar import SHOP_WORK_TYPE, load_shop, verify_against_progress
from ..models import (
    DrawingAlbum,
    RebarPosition,
    Section,
    ShopRecord,
    User,
    WorkFact,
    WorkType,
)
from ..rd.normalize import HOMO
from ..schemas import SHIFT, ShopRecordIn
from ..security import (
    ADMIN,
    ENGINEER,
    FOREMAN,
    is_foreman,
    MANAGER,
    current_user,
    ensure_page_read_roles,
    ensure_roles,
    require_roles,
)
from ..services import exports
from ..services.rebar import match_position, position_weight_per_meter, recalc_position_totals
from ..services.shop_autofact import (
    SHIFTS,
    SHIFT_NAME,
    assert_shift_editable,
    shift_frozen,
    shift_records_query,
    shift_weight,
    shop_fact_uid,
    sync_auto_fact,
)
from ..services.rebar import rebar_view, workbook_shop
from ..services.xlsx import filename, fmt_date

from ..services.work_location import place_path, scoped_shop, zone_branch

router = APIRouter(prefix="/rebar/shop", tags=["shop"])
DbDep = Annotated[Session, Depends(get_db)]
OFFICE = (ENGINEER, MANAGER, ADMIN)


def record_dict(r: ShopRecord) -> dict:
    p = r.position
    return {
        "id": r.id,
        "record_date": r.record_date.isoformat(),
        "position_id": r.position_id,
        "album_code": r.position.album.code if r.position and r.position.album else r.album_code,
        "work_place_path": place_path(r.position.album.section, r.position.album)
        if r.position and r.position.album else "",
        "album": (p.album.name if p and p.album else None),
        "construct": r.construct, "element": r.element, "position_no": r.position_no,
        "diameter": r.diameter, "grade": r.grade,
        "material_type": r.material_type_id,
        "count": r.count, "length": r.length, "weight_per_meter": r.weight_per_meter,
        "weight": r.weight, "brigade": r.brigade, "shift": r.shift,
        "source": r.source, "linked": r.linked, "note": r.note,
        "created_by": r.created_by.full_name if r.created_by else None,
        "created_by_id": r.created_by_id,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "position": position_brief(p) if p else None,
        "client_uid": r.client_uid,
    }


def _default_period(date_from: str | None, date_to: str | None, days: int = 60):
    d2 = parse_date(date_to) or _date.today()
    d1 = parse_date(date_from) or (d2 - timedelta(days=days))
    return d1, d2


def _filters(db: Session, album_code: str | None, source: str | None, search: str | None,
             only_unlinked: bool, created_by: int | None, linked: bool | None):
    q = select(ShopRecord)
    if album_code:
        q = q.where(ShopRecord.album_code == album_code)
    if source:
        q = q.where(ShopRecord.source == source)
    if only_unlinked:
        q = q.where(ShopRecord.linked.is_(False))
    if linked is not None:
        q = q.where(ShopRecord.linked.is_(linked))
    if created_by:
        q = q.where(ShopRecord.created_by_id == created_by)
    return q


# --------------------------------------------------------------------------- #
# KPI, динамика, прогресс
# --------------------------------------------------------------------------- #
@router.get("/kpi")
def shop_kpi(db: DbDep, user=Depends(current_user), date_from: str | None = None,
             date_to: str | None = None):
    d1, d2 = _default_period(date_from, date_to, days=90)
    row = db.execute(
        select(func.coalesce(func.sum(ShopRecord.weight), 0.0), func.count(ShopRecord.id),
               func.coalesce(func.sum(ShopRecord.count), 0.0),
               func.count(func.distinct(ShopRecord.record_date)))
        .where(ShopRecord.record_date.between(d1, d2))
    ).one()
    total, records, pieces, days = float(row[0] or 0), int(row[1] or 0), float(row[2] or 0), int(row[3] or 0)
    manual = db.scalar(
        select(func.coalesce(func.sum(ShopRecord.weight), 0.0))
        .where(ShopRecord.record_date.between(d1, d2), ShopRecord.source == "manual")
    ) or 0
    unlinked = db.scalar(
        select(func.count(ShopRecord.id)).where(ShopRecord.record_date.between(d1, d2),
                                                ShopRecord.linked.is_(False))
    ) or 0
    historical = list(workbook_shop(db, d1, d2))
    if historical:
        total += sum(r.weight for r in historical)
        records += len(historical)
        pieces += sum(r.count for r in historical)
        native_days = db.scalars(select(ShopRecord.record_date).distinct().where(ShopRecord.record_date.between(d1, d2)))
        days = len(set(native_days) | {r.record_date for r in historical})
        unlinked += sum(not r.linked for r in historical)
    return {
        "period": {"from": d1.isoformat(), "to": d2.isoformat(), "days": days},
        "manufactured": round(total, 1),
        "pieces": round(pieces, 0),
        "records": records,
        "avg_per_day": round(total / days, 1) if days else 0.0,
        "avg_per_record": round(total / records, 1) if records else 0.0,
        "manual_weight": round(float(manual), 1),
        "unlinked_records": int(unlinked),
        "work_type": SHOP_WORK_TYPE,
    }


@router.get("/dynamics")
def shop_dynamics(db: DbDep, user=Depends(current_user), date_from: str | None = None,
                  date_to: str | None = None, fill_gaps: bool = True,
                  section_id: int | None = None, album_id: int | None = None, zone_id: int | None = None):
    """Динамика выпуска по дням (с нулями — аналог листа «Прогресс цех»)."""
    d1, d2 = _default_period(date_from, date_to)
    q = (
        select(ShopRecord.record_date, func.coalesce(func.sum(ShopRecord.weight), 0.0),
               func.count(ShopRecord.id), func.coalesce(func.sum(ShopRecord.count), 0.0))
        .where(ShopRecord.record_date.between(d1, d2))
        .group_by(ShopRecord.record_date).order_by(ShopRecord.record_date)
    )
    rows = db.execute(scoped_shop(q, db, section_id=section_id, album_id=album_id, zone_id=zone_id)).all()
    by_day = {d: (float(w or 0), int(c or 0), float(p or 0)) for d, w, c, p in rows}
    for r in workbook_shop(db, d1, d2, section_id=section_id, album_id=album_id, zone_id=zone_id):
        w, c, p = by_day.get(r.record_date, (0, 0, 0))
        by_day[r.record_date] = (w + r.weight, c + 1, p + r.count)
    out, cum = [], 0.0
    day = d1
    while day <= d2:
        w, c, p = by_day.get(day, (0.0, 0, 0.0))
        if fill_gaps or w:
            cum = round(cum + w, 1)
            out.append({
                "date": day.isoformat(), "weight": round(w, 1), "records": c,
                "pieces": round(p, 0), "cumulative": cum,
                "weekday": ["пн", "вт", "ср", "чт", "пт", "сб", "вс"][day.weekday()],
                "weekend": day.weekday() >= 5,
            })
        day += timedelta(days=1)
    return {
        "items": out,
        "period": {"from": d1.isoformat(), "to": d2.isoformat()},
        "totals": {"weight": round(sum(x["weight"] for x in out), 1),
                   "records": sum(x["records"] for x in out),
                   "days_with_production": sum(1 for x in out if x["weight"] > 0),
                   "max_day": max(out, key=lambda x: x["weight"])["date"] if out else None,
                   "avg_per_day": round(sum(x["weight"] for x in out) / len(out), 1) if out else 0.0},
    }


@router.get("/progress")
def shop_progress(db: DbDep, user=Depends(current_user), date_from: str | None = None,
                  date_to: str | None = None, section_id: int | None = None,
                  album_id: int | None = None, zone_id: int | None = None):
    """Прогресс по альбомам РД: план / изготовлено / смонтировано (свод + журнал за период)."""
    d1, d2 = _default_period(date_from, date_to, days=90)
    tree_albums = select(DrawingAlbum).order_by(DrawingAlbum.code)
    if album_id:
        tree_albums = tree_albums.where(DrawingAlbum.id == album_id)
    if section_id:
        tree_albums = tree_albums.where(DrawingAlbum.section_id == section_id)
    if zone_id:
        tree_albums = tree_albums.where(DrawingAlbum.section.has(Section.zone_id.in_(zone_branch(db, zone_id))))
    albums = list(db.scalars(tree_albums).all())
    balance = defaultdict(float)
    plan = {}
    for row in rebar_view(db):
        bucket = plan.setdefault(row.album_id, [0, 0, 0, 0])
        bucket[0] += row.planned_weight or 0
        bucket[1] += row.manufactured_weight
        bucket[2] += row.installed_weight
        bucket[3] += 1
        balance[row.album_id] += row.remaining_weight or 0
    period_rows = db.execute(
        select(RebarPosition.album_id, func.coalesce(func.sum(ShopRecord.weight), 0.0))
        .select_from(ShopRecord).outerjoin(RebarPosition, ShopRecord.position_id == RebarPosition.id)
        .where(ShopRecord.record_date.between(d1, d2))
        .group_by(RebarPosition.album_id)
    ).all()
    period = {code: float(w or 0) for code, w in period_rows}

    for r in workbook_shop(db, d1, d2, section_id=section_id, album_id=album_id, zone_id=zone_id):
        aid = r.position.album_id if r.position else None
        period[aid] = period.get(aid, 0) + r.weight
    items = []
    for a in albums:
        p, m, i, cnt = plan.get(a.id, (0.0, 0.0, 0.0, 0))
        items.append({
            "album_id": a.id, "code": a.code, "name": a.name,
            "former_codes": a.former_codes or [],
            "section": a.section.name if a.section else None,
            "work_place_path": place_path(a.section, a),
            "positions": cnt,
            "planned": round(p, 1),
            "manufactured": round(m, 1),
            "installed": round(i, 1),
            "remaining": round(balance[a.id], 1),
            "manufacture_percent": round(m / p * 100, 1) if p else 0.0,
            "install_percent": round(i / p * 100, 1) if p else 0.0,
            "period_weight": round(period.get(a.id, 0.0), 1),
        })
    totals = {
        "planned": round(sum(x["planned"] for x in items), 1),
        "manufactured": round(sum(x["manufactured"] for x in items), 1),
        "installed": round(sum(x["installed"] for x in items), 1),
        "period_weight": round(sum(x["period_weight"] for x in items), 1),
    }
    totals["remaining"] = round(sum(x["remaining"] for x in items), 1)
    totals["manufacture_percent"] = round(totals["manufactured"] / totals["planned"] * 100, 1) \
        if totals["planned"] else 0.0
    totals["install_percent"] = round(totals["installed"] / totals["planned"] * 100, 1) \
        if totals["planned"] else 0.0
    unassigned = round(period.get(None, 0.0), 1) if not any((section_id, album_id, zone_id)) else 0.0
    return {"items": items, "totals": totals, "period": {"from": d1.isoformat(), "to": d2.isoformat()},
            "unassigned_album_weight": unassigned}


@router.get("/progress.xlsx")
def shop_progress_xlsx(db: DbDep, user=Depends(current_user), date_from: str | None = None,
                       date_to: str | None = None, section_id: int | None = None,
                       album_id: int | None = None, zone_id: int | None = None):
    dyn = shop_dynamics(db, user, date_from, date_to, section_id=section_id,
                        album_id=album_id, zone_id=zone_id)["items"]
    prog = shop_progress(db, user, date_from, date_to, section_id, album_id, zone_id)["items"]
    data = exports.shop_dynamics(
        [{"date": x["date"], "records": x["records"], "weight": x["weight"], "avg": x["weight"],
          "note": "выходной" if x["weekend"] else ""} for x in dyn],
        [{"code": x["code"], "name": x["name"], "planned": x["planned"],
          "manufactured": x["manufactured"], "installed": x["installed"],
          "remaining": x["remaining"], "manufacture_percent": x["manufacture_percent"],
          "install_percent": x["install_percent"]} for x in prog],
    )
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":
                             f'attachment; filename="{filename("ceh_progress")}"'})


# --------------------------------------------------------------------------- #
# журнал
# --------------------------------------------------------------------------- #
def _text_matches(record, search):
    if not search:
        return True
    album = record.position.album if record.position else None
    return search.strip().casefold() in " ".join(str(v or "") for v in (
        record.album_code, album.code if album else None,
        " ".join(album.former_codes or []) if album else None,
        record.construct, record.element, record.position_no, record.grade, record.brigade,
        record.created_by.full_name if record.created_by else None,
    )).casefold()


def _shop_history(db, d1, d2, source, personal, code, only_unlinked, section_id, album_id, zone_id):
    if personal or source not in (None, "", "import", "Excel"):
        return []
    return [r for r in workbook_shop(db, d1, d2, section_id=section_id, album_id=album_id, zone_id=zone_id)
            if (not code or r.album_code == code) and (not only_unlinked or not r.linked)]


@router.get("/records")
def shop_records(db: DbDep, user=Depends(current_user), date_from: str | None = None,
                 date_to: str | None = None, album_code: str | None = None,
                 source: str | None = None, search: str | None = None,
                 only_unlinked: bool = False, created_by: int | None = None,
                 mine: bool = False, limit: int = Query(default=200, le=5000), offset: int = 0,
                 section_id: int | None = None, album_id: int | None = None, zone_id: int | None = None):
    d1, d2 = _default_period(date_from, date_to)
    q = _filters(db, album_code, source, None, only_unlinked,
                 user.id if mine else created_by, None)
    q = scoped_shop(q, db, section_id=section_id, album_id=album_id, zone_id=zone_id)
    q = q.where(ShopRecord.record_date.between(d1, d2))
    items = list(db.scalars(q))
    items.extend(_shop_history(db, d1, d2, source, mine or created_by, album_code, only_unlinked,
                               section_id, album_id, zone_id))
    items = sorted((r for r in items if _text_matches(r, search)), key=lambda r: (r.record_date, r.id), reverse=True)
    total = len(items)
    sums = sum(r.weight for r in items), sum(r.count for r in items)
    items = items[offset:offset + limit]
    return {
        "items": [record_dict(r) for r in items],
        "total": int(total), "limit": limit, "offset": offset,
        "period": {"from": d1.isoformat(), "to": d2.isoformat()},
        "selection_totals": {"weight": round(float(sums[0] or 0), 1),
                             "pieces": round(float(sums[1] or 0), 0),
                             "records": len(items)},
        "can_edit": user.effective_role in OFFICE or is_foreman(user),
        "is_office": user.effective_role in OFFICE,
    }


@router.get("/records/{rid}")
def shop_record_detail(rid: int, db: DbDep, user=Depends(current_user)):
    r = get_or_404(db, ShopRecord, rid, "Запись журнала цеха")
    if is_foreman(user) and r.created_by_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Прораб видит только свои записи цеха")
    d = record_dict(r)
    d["frozen"] = bool(r.created_by_id and shift_frozen(db, r.created_by_id, r.record_date, r.shift or "day"))
    d["can_edit"] = (user.effective_role == ADMIN or (user.effective_role in OFFICE and r.source == "manual")
                     or (is_foreman(user) and r.created_by_id == user.id
                         and r.source == "manual" and not d["frozen"]))
    return d


def create_shop_entry_internal(db: Session, payload: dict[str, Any], user: User) -> dict:
    """Создание записи журнала (используется и офлайн-синхронизацией PWA)."""
    data = ShopRecordIn(**payload)
    return _create(db, data, user, request=None)


def _resolve_position(db: Session, data: ShopRecordIn, *, current_id: int | None = None) -> RebarPosition | None:
    if data.position_id:
        pos = get_or_404(db, RebarPosition, data.position_id, "Позиция свода армирования")
        if pos.id != current_id and (not pos.is_active or (pos.album and not pos.album.is_active)):
            raise HTTPException(422, "Позиция отсутствует в действующем своде армирования")
        return pos
    return None


def _create(db: Session, data: ShopRecordIn, user: User, request: Request | None) -> dict:
    if not is_foreman(user):
        ensure_roles(user, OFFICE)
    day = data.record_date or _date.today()
    creator_id = user.id
    shift = data.shift or "day"
    assert_shift_editable(db, user, creator_id, day, shift)
    if is_foreman(user):
        # прораб/мастер цеха вносит только свой день
        if abs((_date.today() - day).days) > 3:
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                "Прораб вносит записи цеха за текущий день (±3 дня)")
    if data.client_uid:
        dup = db.scalar(select(ShopRecord).where(ShopRecord.client_uid == data.client_uid))
        if dup:
            if is_foreman(user) and dup.created_by_id != user.id:
                raise HTTPException(403, "Чужая запись цеха недоступна")
            return record_dict(dup)

    pos = _resolve_position(db, data)
    if pos is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "Ручная запись цеха создаётся по позиции из свода армирования")
    if data.count <= 0:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Количество должно быть больше нуля")

    length = data.length if data.length is not None else pos.length
    wpm = position_weight_per_meter(pos, data.weight_per_meter)
    weight = round(float(data.count) * float(length or 0) * float(wpm or 0), 3)
    if weight <= 0:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "Не удалось рассчитать вес: укажите длину и вес 1 м")

    note = data.note
    if length != pos.length or wpm != position_weight_per_meter(pos):
        note = (note or "") + " [отклонение от свода: длина/вес 1 м указаны вручную]".strip()

    rec = ShopRecord(
        record_date=day, position_id=pos.id, album_code=pos.album_code,
        construct=pos.construct, element=pos.element, position_no=pos.position_no,
        diameter=pos.diameter, grade=pos.grade, material_type_id=pos.material_type_id,
        count=data.count, length=length, weight_per_meter=wpm, weight=weight,
        brigade=data.brigade, shift=shift, source="manual", linked=True,
        note=(note or None), created_by_id=creator_id, client_uid=data.client_uid,
    )
    db.add(rec)
    db.flush()
    recalc_position_totals(db, {pos.id}, commit=False)
    sync_auto_fact(db, creator_id, day, shift)
    db.commit()
    db.refresh(rec)
    write_audit(db, action="shop_record_create", user=user, request=request,
                entity="shop_record", entity_id=rec.id,
                detail={"date": day.isoformat(), "count": rec.count, "weight": rec.weight})
    return record_dict(rec)


@router.post("/records", status_code=status.HTTP_201_CREATED)
def create_shop_record(payload: ShopRecordIn, request: Request, db: DbDep,
                       user=Depends(current_user)):
    return _create(db, payload, user, request)


@router.patch("/records/{rid}")
def update_shop_record(rid: int, payload: ShopRecordIn, request: Request, db: DbDep,
                       user=Depends(current_user)):
    rec = get_or_404(db, ShopRecord, rid, "Запись журнала цеха")
    if rec.source == "import" and user.effective_role != ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Импортная запись правится только администратором "
                            "(или заменяется перезагрузкой файла)")
    if is_foreman(user) and rec.created_by_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Нельзя править чужую запись цеха")
    creator = rec.created_by_id
    old_day, old_shift = rec.record_date, rec.shift or "day"
    day, shift = payload.record_date or old_day, payload.shift or old_shift
    if creator is not None:
        for edit_day, edit_shift in sorted({(old_day, old_shift), (day, shift)}):
            assert_shift_editable(db, user, creator, edit_day, edit_shift)
    if is_foreman(user) and day != old_day and abs((_date.today() - day).days) > 3:
        raise HTTPException(400, "Прораб вносит записи цеха за текущий день (±3 дня)")

    old_weight, old_pos = rec.weight, rec.position_id
    pos = _resolve_position(db, payload, current_id=rec.position_id) or rec.position
    if pos is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Позиция свода не указана")
    rec.position_id = pos.id
    rec.album_code = pos.album_code
    rec.construct, rec.element, rec.position_no = pos.construct, pos.element, pos.position_no
    rec.diameter, rec.grade = pos.diameter, pos.grade
    rec.material_type_id = pos.material_type_id
    rec.count = payload.count if payload.count else rec.count
    rec.length = payload.length if payload.length is not None else pos.length
    rec.weight_per_meter = position_weight_per_meter(pos, payload.weight_per_meter)
    rec.weight = round(float(rec.count) * float(rec.length or 0) * float(rec.weight_per_meter or 0), 3)
    if rec.weight <= 0 and rec.source == "manual":
        raise HTTPException(422, "Не удалось рассчитать вес: укажите длину и вес 1 м")
    if payload.brigade is not None:
        rec.brigade = payload.brigade
    if payload.shift is not None:
        rec.shift = payload.shift
    if payload.note is not None:
        rec.note = payload.note
    if rec.length != pos.length or rec.weight_per_meter != position_weight_per_meter(pos):
        marker = "[отклонение от свода: длина/вес 1 м указаны вручную]"
        rec.note = ((rec.note or "") + " " + marker).strip() if marker not in (rec.note or "") \
            else rec.note
    if payload.record_date is not None:
        rec.record_date = payload.record_date
    rec.linked = True
    recalc_position_totals(db, {p for p in (old_pos, pos.id) if p}, commit=False)
    if creator is not None:
        for affected_day, affected_shift in sorted({(old_day, old_shift), (day, shift)}):
            sync_auto_fact(db, creator, affected_day, affected_shift)
    db.commit()
    write_audit(db, action="shop_record_update", user=user, request=request,
                entity="shop_record", entity_id=rid,
                detail={"weight_before": old_weight, "weight_after": rec.weight})
    return record_dict(rec)


@router.delete("/records/{rid}")
def delete_shop_record(rid: int, request: Request, db: DbDep, user=Depends(current_user)):
    rec = get_or_404(db, ShopRecord, rid, "Запись журнала цеха")
    if rec.source == "import" and user.effective_role != ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Импортная запись удаляется только администратором")
    if is_foreman(user) and rec.created_by_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Нельзя удалить чужую запись цеха")
    pos_id, day, shift, creator = rec.position_id, rec.record_date, rec.shift or "day", rec.created_by_id
    if creator is not None:
        assert_shift_editable(db, user, creator, day, shift)
    db.delete(rec)
    if pos_id:
        recalc_position_totals(db, {pos_id}, commit=False)
    if creator is not None:
        sync_auto_fact(db, creator, day, shift)
    db.commit()
    write_audit(db, action="shop_record_delete", user=user, request=request,
                entity="shop_record", entity_id=rid)
    return {"ok": True, "deleted": rid}


@router.get("/my-day")
def my_day(db: DbDep, user=Depends(current_user), on_date: str | None = None, shift: SHIFT = "day"):
    """Ежедневный ввод прораба/мастера цеха: свои записи за день + авто-факт."""
    ensure_page_read_roles(user, (FOREMAN, ADMIN))
    day = parse_date(on_date) or _date.today()
    target_id = user.id
    if user.effective_role == ADMIN:
        foremen = list(db.scalars(select(User).where(User.effective_role == FOREMAN)).all())
        target_id = foremen[0].id if foremen else user.id
    total, count = shift_weight(db, target_id, day, shift)
    records = db.scalars(select(ShopRecord).where(*shift_records_query(target_id, day, shift))
                         .order_by(ShopRecord.id)).all()
    fact = db.scalar(select(WorkFact).where(WorkFact.client_uid == shop_fact_uid(target_id, day, shift)))
    frozen = shift_frozen(db, target_id, day, shift)
    return {
        "date": day.isoformat(), "shift": shift,
        "foreman_id": target_id,
        "records": [record_dict(r) for r in records],
        "totals": {"weight": total, "records": count},
        "auto_fact": ({
            "id": fact.id, "volume": fact.volume, "status": fact.status,
            "work_type": fact.work_type.name if fact.work_type else SHOP_WORK_TYPE,
            "report_id": fact.report_id,
        } if fact else None),
        "work_type": SHOP_WORK_TYPE,
        "frozen": bool(frozen),
        "frozen_report_id": frozen.id if frozen else None,
        "banner": (f"Смена закрыта: отчёт #{frozen.id} отправлен" if frozen
                   else f"{SHIFT_NAME[shift]} смена. Внесите выпуск цеха — работа «Изготовление арматурных деталей» "
                        "попадёт в ежедневный отчёт автоматически"),
    }


# --------------------------------------------------------------------------- #
# экспорт и перезагрузка
# --------------------------------------------------------------------------- #
@router.get("/export")
def shop_export(db: DbDep, user=Depends(current_user), date_from: str | None = None,
                date_to: str | None = None, album_code: str | None = None,
                source: str | None = None, only_unlinked: bool = False,
                created_by: int | None = None, mine: bool = False, search: str | None = None,
                section_id: int | None = None, album_id: int | None = None, zone_id: int | None = None):
    d1, d2 = _default_period(date_from, date_to, days=90)
    q = _filters(db, album_code, source, None, only_unlinked, user.id if mine else created_by, None)
    q = scoped_shop(q, db, section_id=section_id, album_id=album_id, zone_id=zone_id)
    items = list(db.scalars(q.where(ShopRecord.record_date.between(d1, d2))
                            .order_by(ShopRecord.record_date, ShopRecord.id)).all())
    items.extend(_shop_history(db, d1, d2, source, mine or created_by, album_code, only_unlinked,
                               section_id, album_id, zone_id))
    items.sort(key=lambda r: (r.record_date, r.id))
    items = [r for r in items if _text_matches(r, search)]
    rows = [{
        "record_date": r.record_date, "album_code": record_dict(r)["album_code"], "construct": r.construct,
        "element": r.element, "position_no": r.position_no, "diameter": r.diameter,
        "grade": r.grade, "count": r.count, "length": r.length, "weight": r.weight,
    } for r in items]
    data = exports.shop_journal(rows, meta={
        "count": len(rows),
        "weight": round(sum(float(r["weight"] or 0) for r in rows), 1),
        "subtitle": f"Период {fmt_date(d1)}–{fmt_date(d2)}; записей: {len(rows)}; "
                    f"вес: {round(sum(float(r['weight'] or 0) for r in rows), 1)} кг",
    })
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":
                             f'attachment; filename="{filename("ceh_zhurnal", d2)}"'})


@router.post("/reload")
def shop_reload(request: Request, db: DbDep, admin=Depends(require_roles(ADMIN)), verify: bool = True):
    """Перезагрузка журнала из новой выгрузки файла (заменяет source='import')."""
    stats = load_shop(db, verify=verify)
    # авто-факты прорабов пересчитываются по всем затронутым дням
    days = {r.record_date for r in db.scalars(select(ShopRecord).where(
        ShopRecord.source == "import")).all()}
    creators = {r.created_by_id for r in db.scalars(select(ShopRecord).where(
        ShopRecord.created_by_id.is_not(None))).all()}
    for c in creators:
        for d in days:
            for shift in SHIFTS:
                sync_auto_fact(db, c, d, shift)
    db.commit()
    write_audit(db, action="shop_reload", user=admin, request=request, entity="shop_record",
                detail=stats)
    return {"ok": True, "stats": stats}


@router.get("/verify")
def shop_verify(db: DbDep, admin=Depends(require_roles(ADMIN))):
    """Сверка журнала с листом «Прогресс цех»."""
    return verify_against_progress(db)


def _shop_positions(db: Session):
    return (p for p in rebar_view(db, position_catalog=True)
            if isinstance(p.id, int) and (p.album is None or p.album.is_active))


@router.get("/position-catalog")
def position_catalog(db: DbDep, user=Depends(current_user)):
    """Альбомы РД и конструкции с доступными для записи позициями свода."""
    if not is_foreman(user):
        ensure_roles(user, OFFICE)
    albums = {}
    for p in _shop_positions(db):
        if not p.album:
            continue
        album = albums.setdefault(p.album.id, {
            "id": p.album.id, "code": p.album.code, "name": p.album.name,
            "section_id": p.album.section_id, "work_place_path": place_path(p.album.section, None),
            "constructs": set(),
        })
        album["constructs"].add(p.construct or "")
    return {"albums": [
        {**album, "constructs": sorted(album["constructs"])}
        for album in sorted(albums.values(), key=lambda a: (a["code"], a["id"]))
    ]}


@router.get("/positions-search")
def positions_search(db: DbDep, user=Depends(current_user), q: str = "", album_code: str | None = None,
                     limit: int = 20, album_id: int | None = None, construct: str | None = None,
                     without_construct: bool = False, offset: int = Query(0, ge=0)):
    """Подбор позиции свода для ручного ввода цеха."""
    if not is_foreman(user):
        ensure_roles(user, OFFICE)
    s = q.strip().upper().translate(HOMO)
    scoped = construct is not None or without_construct
    matches = []
    for p in _shop_positions(db):
        if album_code and p.album_code != album_code:
            continue
        if album_id is not None and p.album_id != album_id:
            continue
        if construct is not None and (p.construct or "") != construct:
            continue
        if without_construct and p.construct:
            continue
        fields = (p.position_no, p.element, p.grade, p.diameter) if scoped else (
            p.album_code, p.construct, p.element, p.position_no, p.grade,
        )
        if s and s not in " ".join(str(v or "") for v in fields).upper().translate(HOMO):
            continue
        matches.append(p)
    matches.sort(key=lambda p: p.id)
    items = [position_brief(p) for p in matches[offset:offset + max(1, min(limit, 200))]]
    return {"items": items, "count": len(items), "total": len(matches)}
