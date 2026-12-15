"""Сменный выпуск цеха и его автоматическая работа в отчёте."""
from __future__ import annotations

from datetime import date as _date

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..load_rebar import SHOP_EXECUTOR, SHOP_WORK_TYPE
from ..models import (
    ShiftMaterialItem,
    ShiftReport,
    ShiftRollcall,
    ShiftWorkItem,
    ShopRecord,
    Site,
    User,
    WorkFact,
    WorkType,
)
from ..security import ADMIN
from .work_location import place_path


SHIFTS = ("day", "night")
SHIFT_NAME = {"day": "Дневная", "night": "Ночная"}
CLOSED = ("submitted", "verified")


def shop_fact_uid(foreman_id: int, day: _date, shift: str | None = None) -> str:
    prefix = f"shop:{foreman_id}:{day.isoformat()}"
    return f"{prefix}:{shift}" if shift else prefix


def _report_for(db, foreman_id, day, shift=None, *, closed=False):
    q = select(ShiftReport).where(ShiftReport.foreman_id == foreman_id, ShiftReport.report_date == day)
    if shift is not None:
        q = q.where(ShiftReport.shift == shift)
    if closed:
        q = q.where(ShiftReport.status.in_(CLOSED))
    return db.scalar(q.order_by(ShiftReport.id).limit(1))


def _legacy_fact(db, foreman_id, day):
    return db.scalar(select(WorkFact).where(WorkFact.client_uid == shop_fact_uid(foreman_id, day)))


def _legacy_lock(db, foreman_id, day):
    # Previously both shifts contributed to a single fact. Keep that historical
    # report intact until all closed reports for the date are returned.
    if _legacy_fact(db, foreman_id, day):
        return _report_for(db, foreman_id, day, closed=True)
    return None


def shift_frozen(db, foreman_id, day, shift):
    return _legacy_lock(db, foreman_id, day) or _report_for(db, foreman_id, day, shift, closed=True)


def assert_shift_editable(db, user, foreman_id, day, shift):
    legacy = _legacy_lock(db, foreman_id, day)
    rep = legacy or (_report_for(db, foreman_id, day, shift, closed=True)
                     if user.effective_role != ADMIN else None)
    if rep:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Смена {day:%d.%m.%Y} закрыта: отчёт #{rep.id} отправлен. "
                            "Правки возможны после возврата отчёта офисом.")


def shift_records_query(foreman_id, day, shift):
    return (ShopRecord.created_by_id == foreman_id, ShopRecord.record_date == day,
            func.coalesce(ShopRecord.shift, "day") == shift)


def shift_weight(db: Session, foreman_id: int, day: _date, shift: str) -> tuple[float, int]:
    row = db.execute(
        select(func.coalesce(func.sum(ShopRecord.weight), 0.0), func.count(ShopRecord.id))
        .where(*shift_records_query(foreman_id, day, shift))
    ).one()
    return round(float(row[0] or 0), 3), int(row[1] or 0)


def is_shop_work(item: ShiftWorkItem) -> bool:
    return bool(item.is_auto and item.work_type and item.work_type.name == SHOP_WORK_TYPE)


def report_work_allocations(report: ShiftReport) -> dict[int, list[tuple]]:
    """Return (worker ID, worker, hours) by work row, including automatic shop time."""
    allocations = {item.id: [(w.worker_id, w.worker, w.hours) for w in item.workers]
                   for item in report.work_items}
    if report.foreman.role != "reinforcement":
        return allocations
    shop = next((item for item in report.work_items
                 if item.is_auto and item.work_type and item.work_type.is_shop), None)
    if shop is None:
        return allocations
    other_hours = {}
    for item_id, workers in allocations.items():
        if item_id != shop.id:
            for worker_id, _, hours in workers:
                other_hours[worker_id] = other_hours.get(worker_id, 0) + (hours or 0)
    allocations[shop.id] = []
    for rc in report.rollcall:
        remainder = round(rc.effective_hours - other_hours.get(rc.worker_id, 0), 8)
        if rc.present and remainder > 0:
            allocations[shop.id].append((rc.worker_id, rc.worker, remainder))
    return allocations


def report_shop_records(db: Session, report: ShiftReport) -> list[dict]:
    """Детали выпуска смены; у закрытого отчёта старого формата сохранён весь день."""
    if not any(is_shop_work(item) for item in report.work_items):
        return []
    filters = shift_records_query(report.foreman_id, report.report_date, report.shift)
    if report.shift == "day" and _legacy_fact(db, report.foreman_id, report.report_date):
        filters = filters[:2]
    records = db.scalars(select(ShopRecord).where(*filters).order_by(ShopRecord.id)).all()
    result = []
    for record in records:
        album = record.position.album if record.position else None
        result.append({
            "id": record.id, "position_id": record.position_id,
            "album_id": album.id if album else None, "album_name": album.name if album else None,
            "album_code": album.code if album else record.album_code,
            "work_place_path": place_path(album.section, album) if album else "",
            "construct": record.construct, "element": record.element,
            "position_no": record.position_no, "diameter": record.diameter,
            "grade": record.grade, "count": record.count, "length": record.length,
            "weight_per_meter": record.weight_per_meter, "weight": record.weight,
            "shift": record.shift,
        })
    return result


def group_shop_records(records: list[dict]) -> list[dict]:
    groups = {}
    for record in records:
        key = record["album_id"] if record["album_id"] is not None else record["album_code"]
        group = groups.setdefault(key, {
            "album_id": record["album_id"], "album_code": record["album_code"],
            "album_name": record["album_name"], "records": [],
        })
        group["records"].append(record)
    for group in groups.values():
        group["weight"] = round(sum(r["weight"] for r in group["records"]), 3)
    return sorted(groups.values(), key=lambda group: (group["album_code"] or "", group["album_id"] or 0))


def sync_auto_fact(db: Session, foreman_id: int, day: _date, shift: str) -> WorkFact | None:
    """Refresh the selected shift in the caller's transaction."""
    legacy = _legacy_fact(db, foreman_id, day)
    if legacy:
        if _report_for(db, foreman_id, day, closed=True):
            return None
        day_fact = _sync_shift(db, foreman_id, day, "day", legacy=legacy)
        night_fact = _sync_shift(db, foreman_id, day, "night")
        return night_fact if shift == "night" else day_fact
    return _sync_shift(db, foreman_id, day, shift)


def _sync_shift(db, foreman_id, day, shift, *, legacy=None):
    wt = db.scalar(select(WorkType).where(WorkType.name == SHOP_WORK_TYPE))
    if not wt:
        return None
    total, count = shift_weight(db, foreman_id, day, shift)
    uid = shop_fact_uid(foreman_id, day, shift)
    fact = legacy or db.scalar(select(WorkFact).where(WorkFact.client_uid == uid))
    if total <= 0:
        if fact:
            item = db.scalar(select(ShiftWorkItem).where(ShiftWorkItem.fact_id == fact.id))
            if item:
                for model in (ShiftRollcall, ShiftMaterialItem):
                    db.execute(update(model).where(model.work_item_id == item.id).values(work_item_id=None))
                db.delete(item)
                db.flush()
            db.delete(fact)
            db.flush()
        return None

    description = (f"{SHOP_EXECUTOR}: {SHIFT_NAME[shift].lower()} смена "
                   f"{day:%d.%m.%Y} ({count} записей журнала)")
    if fact is None:
        site = db.scalar(select(Site).order_by(Site.id))
        fact = WorkFact(
            site_id=site.id if site else 1, work_type_id=wt.id, foreman_id=foreman_id,
            fact_date=day, shift=shift, volume=total, status="accepted",
            is_auto=True, source="auto", client_uid=uid, description=description,
        )
        db.add(fact)
        db.flush()
    else:
        fact.client_uid, fact.shift, fact.volume = uid, shift, total
        if fact.status not in ("submitted", "verified"):
            fact.status = "accepted"
        fact.description = description

    report = _report_for(db, foreman_id, day, shift)
    if report:
        item = db.scalar(select(ShiftWorkItem).where(ShiftWorkItem.report_id == report.id,
                                                     ShiftWorkItem.work_type_id == wt.id,
                                                     ShiftWorkItem.is_auto.is_(True)))
        if item is None:
            item = ShiftWorkItem(report_id=report.id, work_type_id=wt.id, fact_id=fact.id,
                                 volume=total, status="accepted", is_auto=True,
                                 sort_order=900, description=description)
            db.add(item)
        else:
            item.volume, item.fact_id, item.description = total, fact.id, description
        fact.report_id = report.id
    db.flush()
    return fact


def reconcile_legacy_shop_day(db: Session, foreman_id: int, day: _date) -> None:
    if _legacy_fact(db, foreman_id, day):
        sync_auto_fact(db, foreman_id, day, "day")


def reconcile_legacy_shop_facts(db: Session) -> None:
    day_facts = db.scalars(select(WorkFact).where(
        WorkFact.is_auto.is_(True), WorkFact.client_uid.like("shop:%"),
        ~WorkFact.client_uid.like("%:day"), ~WorkFact.client_uid.like("%:night"),
    )).all()
    for fact in day_facts:
        sync_auto_fact(db, fact.foreman_id, fact.fact_date, "day")
