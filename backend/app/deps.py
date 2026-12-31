"""Общие зависимости и сериализация ответов."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import (
    Contract,
    DrawingAlbum,
    Machinery,
    Material,
    MaterialType,
    Organization,
    Position,
    Project,
    RebarPosition,
    Section,
    ShiftReport,
    Site,
    Speciality,
    Unit,
    User,
    Worker,
    WorkFact,
    WorkType,
    Zone,
)
from .services.rebar import position_weight_per_meter
from .services.shop_role import is_shop_foreman
from .services.staff_codes import split_code_letter
from .services.work_location import location_label, place_path, section_for


def get_or_404(db: Session, model, pk: Any, what: str | None = None):
    obj = db.get(model, pk)
    if obj is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            (what or model.__tablename__) + f" #{pk} не найден")
    return obj


def find_work_site(db: Session, site_id: int | None = None) -> Site | None:
    """Resolve the configured site used by the project tree."""
    if site_id is not None:
        return db.get(Site, site_id)
    return db.scalar(select(Site).order_by(Site.id).limit(1))


def _v(v: Any) -> Any:
    if isinstance(v, (datetime,)):
        return v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return v


def brief_user(u: User | None) -> dict | None:
    if not u:
        return None
    code_base, code_letter = split_code_letter(u.code)
    return {
        "id": u.id, "username": u.username, "full_name": u.full_name, "role": u.role, "base_role": u.effective_role,
        "position": u.position, "code": u.code, "code_base": code_base, "code_letter": code_letter,
        "is_shop_foreman": is_shop_foreman(u), "language": u.language,
        "ui_mode": "simple" if u.effective_role == "foreman" else u.ui_mode,
        "theme": u.theme, "is_active": u.is_active,
        "organization": u.organization.name if u.organization else None,
        "section": u.section.name if getattr(u, "section", None) else None,
    }


def full_user(u: User) -> dict:
    d = brief_user(u) or {}
    d.update({
        "organization_id": u.organization_id,
        "worker_id": u.worker_id,
        "section_id": u.section_id,
        "phone": u.phone,
        "email": u.email,
        "must_change_password": bool(getattr(u, "must_change_password", False)),
        "two_factor_enabled": bool(getattr(u, "totp_enabled", False)),
        "created_at": _v(u.created_at),
        "last_login_at": _v(u.last_login_at),
        "worker": brief_worker(u.worker) if u.worker else None,
    })
    return d


def brief_worker(w: Worker | None) -> dict | None:
    if not w:
        return None
    return {
        "id": w.id, "full_name": w.full_name,
        "position": w.position.name if w.position else None,
        "speciality": w.speciality.name if w.speciality else None,
        "organization": w.organization.name if w.organization else None,
        "personnel_number": w.personnel_number,
        "is_active": w.is_active,
    }


def full_worker(w: Worker) -> dict:
    d = brief_worker(w) or {}
    d.update({
        "position_id": w.position_id, "speciality_id": w.speciality_id,
        "organization_id": w.organization_id, "phone": w.phone, "source": w.source,
        "version": getattr(w, "version", None),  # оптимистичная блокировка (этап B)
    })
    return d


def brief_album(a: DrawingAlbum | None) -> dict | None:
    if not a:
        return None
    return {"id": a.id, "code": a.code, "name": a.name, "kind": a.kind,
            "former_codes": a.former_codes or [], "section": a.section.name if a.section else None}


def brief_section(s: Section | None) -> dict | None:
    if not s:
        return None
    return {"id": s.id, "name": s.name, "code": s.code, "is_subobject": s.is_subobject}


def work_place(section: Section | None, album: DrawingAlbum | None) -> str:
    """«Секция 1, альбом КЖ-15.1» — человекочитаемое место выполнения работ."""
    parts = []
    if section:
        name = (section.name or "").strip()
        if name.casefold().startswith(("секция", "подобъект", "участок", "блок", "зона")):
            parts.append(name)                     # не дублируем слово «секция»
        else:
            parts.append(f"секция {name}")
    if album:
        parts.append(f"альбом {album.code}")
    return ", ".join(parts)


def fact_brief(f: WorkFact) -> dict:
    return {
        "id": f.id,
        "fact_date": _v(f.fact_date),
        "shift": f.shift,
        "work_type": f.work_type.name if f.work_type else None,
        "work_type_id": f.work_type_id,
        "unit": f.work_type.unit.name if f.work_type and f.work_type.unit else None,
        "volume": f.volume,
        "planned_volume": f.planned_volume,
        "percent": f.percent,
        "status": f.status,
        "is_hidden": f.is_hidden,
        "is_auto": f.is_auto,
        "section": f.section.name if f.section else None,
        "album": f.album.code if f.album else None,
        "construction_id": f.construction_id,
        "construction_name": f.construction.name if f.construction else None,
        "construction_designation": f.construction.designation if f.construction else None,
        "work_place": work_place(f.section, f.album),
        "work_place_path": place_path(f.section, f.album, f.zone),
        "location_id": f.location_id,
        "location_label": location_label(f.location) if f.location_id else "",
        "zone": f.zone.name if f.zone else None,
        "foreman": f.foreman.full_name if f.foreman else None,
        "foreman_id": f.foreman_id,
        "deviation_reason": f.deviation_reason,
        "weather": f.weather,
        "temperature": f.temperature,
        "source": f.source,
        "client_uid": f.client_uid,
        "report_id": f.report_id,
        "created_at": _v(f.created_at),
    }


def fact_full(f: WorkFact) -> dict:
    d = fact_brief(f)
    d["description"] = f.description
    d["project"] = f.project.name if f.project else None
    d["machinery"] = [
        {"id": m.id, "machinery_id": m.machinery_id,
         "type": m.machinery.machinery_type.name if m.machinery and m.machinery.machinery_type else None,
         "plate_number": m.machinery.plate_number if m.machinery else None,
         "model": m.machinery.model if m.machinery else None,
         "hours_work": m.hours_work, "hours_idle": m.hours_idle,
         "idle_reason": m.idle_reason,
         "driver": m.driver.full_name if m.driver else None, "driver_id": m.driver_id}
        for m in (f.machinery or [])
    ]
    d["workers"] = [
        {"id": w.id, "worker_id": w.worker_id, "full_name": w.worker.full_name if w.worker else None,
         "speciality": w.worker.speciality.name if w.worker and w.worker.speciality else None,
         "hours": w.hours, "attendance": w.attendance, "note": w.note}
        for w in (f.workers or [])
    ]
    d["materials"] = [
        {"id": m.id, "material_id": m.material_id,
         "material": m.material.name if m.material else None,
         "material_type": m.material_type.name if m.material_type else None,
         "material_type_id": m.material_type_id,
         "quantity": m.quantity, "unit": m.unit.name if m.unit else None, "unit_id": m.unit_id}
        for m in (f.materials or [])
    ]
    d["rebar_items"] = [rebar_item_brief(r) for r in (f.rebar_items or [])]
    d["photos"] = [
        {"id": p.id, "filename": p.filename, "size_bytes": p.size_bytes, "caption": p.caption,
         "archived": p.archived}
        for p in (f.photos or [])
    ]
    return d


def rebar_item_brief(r) -> dict:
    p = r.position
    return {
        "id": r.id,
        "position_id": r.position_id,
        "count": r.count,
        "length": r.length if r.length is not None else (p.length if p else None),
        "weight_per_meter": position_weight_per_meter(p, r.weight_per_meter) if p else r.weight_per_meter,
        "weight": r.weight,
        "album_code": p.album_code if p else None,
        "construct": p.construct if p else None,
        "element": p.element if p else None,
        "position_no": p.position_no if p else None,
        "diameter": p.diameter if p else None,
        "grade": p.grade if p else None,
        "label": (f"Ф{p.diameter:g} {p.grade} = {round(r.weight or 0, 1)} кг "
                  f"(поз. {p.position_no}, {p.album_code}, {int(r.count or 0)} шт)") if p and p.diameter is not None else
                 f"{round(r.weight or 0, 1)} кг",
    }


def position_brief(p: RebarPosition) -> dict:
    section = section_for(p)
    return {
        "id": p.id, "album_code": p.album.code if p.album else p.album_code, "album_id": p.album_id,
        "album_name": p.album.name if p.album else None,
        "section": section.name if section else None, "section_id": section.id if section else None,
        "work_place_path": place_path(section, p.album),
        "construct": p.construct, "element": p.element, "position_no": p.position_no,
        "diameter": p.diameter, "grade": p.grade, "length": p.length,
        "total_count": p.total_count, "weight_per_meter": position_weight_per_meter(p),
        "planned_weight": p.planned_weight,
        "manufactured_weight": p.manufactured_weight,
        "installed_weight": p.installed_weight,
        "remaining_weight": p.remaining_weight,
        "material_type": p.material_type.name if p.material_type else None,
        "readiness": round((p.installed_weight / p.planned_weight * 100) if p.planned_weight else 0, 1),
    }


def machinery_brief(m: Machinery) -> dict:
    return {
        "id": m.id, "plate_number": m.plate_number, "model": m.model,
        "type": m.machinery_type.name if m.machinery_type else None,
        "type_id": m.machinery_type_id,
        "organization": m.organization.name if m.organization else None,
        "inventory_number": m.inventory_number, "is_active": m.is_active,
    }


def report_brief(r: ShiftReport) -> dict:
    return {
        "id": r.id, "report_date": _v(r.report_date), "shift": r.shift, "status": r.status,
        "section_id": r.section_id, "section": r.section.name if r.section else None,
        "album_id": r.album_id, "album": r.album.code if r.album else None,
        "foreman": r.foreman.full_name if r.foreman else None,
        "foreman_id": r.foreman_id,
        "foreman_code": (r.foreman.code if r.foreman else None),
        "foreman_code_letter": split_code_letter(r.foreman.code)[1] if r.foreman else None,
        "weather": r.weather,
        "temperature_min": r.temperature_min, "temperature_max": r.temperature_max,
        "works": len(r.work_items or []),
        "brigade": sum(1 for x in (r.rollcall or []) if x.present),
        "brigade_total": len(r.rollcall or []),
        "hours": round(sum(x.effective_hours for x in (r.rollcall or []) if x.present), 1),
        "machinery": len(r.machinery_items or []),
        "rollcall_at": _v(r.rollcall_at) if r.rollcall_at else None,
        "submitted_at": _v(r.submitted_at) if r.submitted_at else None,
        "verified_at": _v(r.verified_at) if r.verified_at else None,
        "verified_by": r.verified_by.full_name if r.verified_by else None,
        "returned_at": _v(r.returned_at) if r.returned_at else None,
        "return_reason": r.return_reason,
        "return_count": r.return_count,
        "signed": bool(r.signature),
        "deadline": report_deadline(r),
        "site": r.site.name if r.site else None,
    }


def report_deadline(r: ShiftReport) -> str:
    from .config import settings

    hh, mm = (settings.day_shift_deadline if r.shift == "night" else settings.night_shift_deadline).split(":")
    return f"{r.report_date:%d.%m.%Y} {int(hh):02d}:{int(mm):02d}"


def ref_dict(obj, fields: list[str]) -> dict:
    """Универсальная сериализация справочника по списку полей."""
    out: dict[str, Any] = {"id": obj.id}
    for f in fields:
        v = getattr(obj, f, None)
        if hasattr(v, "name") and not isinstance(v, str):     # связь со справочником
            v = v.name
        out[f] = _v(v)
    return out


def parse_date(v: Any) -> date | None:
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(str(v)[:10], fmt).date()
        except ValueError:
            continue
    return None
