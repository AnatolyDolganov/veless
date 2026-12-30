"""Справочники модели проекта: места работ, типы конструкций, правила РД.

Чтение — всем аутентифицированным, изменения — `EDIT_REF_ROLES` (инженер/админ).
"""
from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..audit import write_audit
from ..database import get_db
from ..deps import get_or_404
from ..models import (
    AlbumConstruction,
    AlbumMaterialItem,
    AlbumWorkItem,
    ConstructionType,
    DrawingAlbum,
    RdWorkRule,
    Section,
    ShiftMaterialItem,
    ShiftReport,
    ShiftWorkItem,
    Site,
    WorkFact,
    WorkLocation,
    WorkPlan,
    WorkType,
    WorkTypeConstructionType,
    Zone,
)
from ..security import EDIT_REF_ROLES, current_user, require_roles

router = APIRouter(tags=["project-model"])
DbDep = Annotated[Session, Depends(get_db)]
Editor = Depends(require_roles(*EDIT_REF_ROLES))

LOCATION_KINDS = ("zone", "level", "room", "area", "network_segment")
RULE_SOURCE_KINDS = (
    "spec_concrete", "spec_rebar", "spec_aux", "spec_network",
    "work_quantities", "spec_coupler", "spec_embedded", "spec_anchor",
)
RULE_SCOPE_MODES = ("auto", "none")


def _location_dict(loc: WorkLocation) -> dict:
    from ..services.work_location import location_label

    return {
        "id": loc.id, "site_id": loc.site_id, "section_id": loc.section_id,
        "zone_id": loc.zone_id, "parent_id": loc.parent_id, "kind": loc.kind,
        "name": loc.name, "code": loc.code, "elevation_label": loc.elevation_label,
        "elevation_m": loc.elevation_m, "axes": loc.axes, "site_part": loc.site_part,
        "system_label": loc.system_label, "point_from": loc.point_from,
        "point_to": loc.point_to, "pk_from_m": loc.pk_from_m, "pk_to_m": loc.pk_to_m,
        "sort_order": loc.sort_order, "is_active": loc.is_active,
        "label": location_label(loc),
    }


def _construction_type_dict(row: ConstructionType) -> dict:
    return {"id": row.id, "code": row.code, "name": row.name, "parent_id": row.parent_id,
            "sort_order": row.sort_order, "is_active": row.is_active}


def _rule_dict(row: RdWorkRule) -> dict:
    return {
        "id": row.id, "name": row.name, "is_active": row.is_active,
        "priority": row.priority, "source_kind": row.source_kind,
        "name_pattern": row.name_pattern, "concrete_class": row.concrete_class,
        "construction_type_id": row.construction_type_id,
        "construction_type": ({"id": row.construction_type.id, "code": row.construction_type.code,
                               "name": row.construction_type.name}
                              if row.construction_type else None),
        "work_type_id": row.work_type_id,
        "work_type_name": row.work_type.name if row.work_type else None,
        "quantity_factor": row.quantity_factor, "scope_mode": row.scope_mode,
        "auto_apply": row.auto_apply,
    }


# --------------------------------------------------------------------------- #
# места выполнения работ
# --------------------------------------------------------------------------- #
def _clean_location_payload(db: Session, data: dict, obj: WorkLocation | None = None) -> dict:
    data = dict(data)
    for key in ("name", "code", "elevation_label", "axes", "site_part", "system_label",
                "point_from", "point_to", "kind"):
        if key in data and isinstance(data[key], str):
            data[key] = data[key].strip() or None
    kind = data.get("kind", obj.kind if obj else "area") or "area"
    if kind not in LOCATION_KINDS:
        raise HTTPException(422, f"Недопустимый вид места: {kind}")
    name = data.get("name", obj.name if obj else None)
    if not name:
        raise HTTPException(422, "Укажите название места")
    site_id = data.get("site_id", obj.site_id if obj else None)
    if site_id is None or db.get(Site, site_id) is None:
        raise HTTPException(422, "Укажите объект (site_id)")
    for key, field in (("section_id", "Секция"), ("zone_id", "Зона"), ("parent_id", "Родительское место")):
        value = data.get(key, getattr(obj, key) if obj else None)
        if value is None:
            continue
        if key == "parent_id":
            parent = db.get(WorkLocation, value)
            if parent is None or parent.site_id != site_id:
                raise HTTPException(422, "Родительское место не относится к выбранному объекту")
            if obj is not None and (value == obj.id or parent.parent_id == obj.id):
                raise HTTPException(422, "Недопустимая иерархия мест")
        elif key == "section_id":
            section = db.get(Section, value)
            if section is None or section.site_id != site_id:
                raise HTTPException(422, "Секция не относится к выбранному объекту")
        elif key == "zone_id":
            zone = db.get(Zone, value)
            if zone is None or zone.site_id != site_id:
                raise HTTPException(422, "Зона не относится к выбранному объекту")
    pk_from = data.get("pk_from_m", obj.pk_from_m if obj else None)
    pk_to = data.get("pk_to_m", obj.pk_to_m if obj else None)
    if pk_from is not None and pk_to is not None and float(pk_to) <= float(pk_from):
        raise HTTPException(422, "Конечный пикет должен быть больше начального")
    data["kind"] = kind
    data["name"] = name
    return data


def _usage_of_location(db: Session, loc_id: int) -> dict[str, int]:
    models = [
        ("album_constructions", AlbumConstruction.location_id),
        ("album_work_items", AlbumWorkItem.location_id),
        ("album_material_items", AlbumMaterialItem.location_id),
        ("work_facts", WorkFact.location_id),
        ("work_plans", WorkPlan.location_id),
        ("shift_reports", ShiftReport.location_id),
        ("shift_work_items", ShiftWorkItem.location_id),
        ("shift_material_items", ShiftMaterialItem.location_id),
    ]
    out = {}
    for name, col in models:
        out[name] = db.scalar(select(func.count()).select_from(col.table).where(col == loc_id)) or 0
    return out


@router.get("/work-locations")
def list_work_locations(db: DbDep, user=Depends(current_user), site_id: int | None = None,
                        kind: str | None = None, parent_id: int | None = None,
                        active: bool | None = None, search: str | None = None):
    q = select(WorkLocation)
    if site_id is not None:
        q = q.where(WorkLocation.site_id == site_id)
    if kind:
        q = q.where(WorkLocation.kind == kind)
    if parent_id is not None:
        q = q.where(WorkLocation.parent_id == parent_id)
    if active is not None:
        q = q.where(WorkLocation.is_active.is_(active))
    q = q.order_by(WorkLocation.sort_order, WorkLocation.id)
    rows = list(db.scalars(q).all())
    if search:
        needle = search.strip().casefold()
        rows = [r for r in rows if needle in " ".join(filter(None, [
            r.name, r.code, r.elevation_label, r.system_label, r.point_from, r.point_to,
            r.axes, r.site_part])).casefold()]
    return {"items": [_location_dict(r) for r in rows], "total": len(rows)}


@router.get("/work-locations/tree")
def work_locations_tree(db: DbDep, user=Depends(current_user), site_id: int | None = None,
                        search: str | None = None):
    q = select(WorkLocation).where(WorkLocation.is_active.is_(True))
    if site_id is not None:
        q = q.where(WorkLocation.site_id == site_id)
    rows = list(db.scalars(q.order_by(WorkLocation.sort_order, WorkLocation.id)).all())
    keep_ids = {r.id for r in rows}
    if search:
        needle = search.strip().casefold()
        matched = {r.id for r in rows if needle in " ".join(filter(None, [
            r.name, r.code, r.elevation_label, r.system_label, r.point_from, r.point_to,
            r.axes, r.site_part])).casefold()}
        by_id = {r.id: r for r in rows}
        keep_ids = set()
        for row_id in matched:
            current = by_id.get(row_id)
            while current is not None and current.id not in keep_ids:
                keep_ids.add(current.id)
                current = by_id.get(current.parent_id) if current.parent_id else None
    nodes: dict[int, dict] = {}
    for row in rows:
        if row.id not in keep_ids:
            continue
        nodes[row.id] = {**_location_dict(row), "children": []}
    roots: list[dict] = []
    for row in rows:
        if row.id not in nodes:
            continue
        parent = nodes.get(row.parent_id) if row.parent_id else None
        if parent is not None:
            parent["children"].append(nodes[row.id])
        else:
            roots.append(nodes[row.id])
    return {"items": roots, "total": len(nodes)}


@router.get("/work-locations/{loc_id}")
def get_work_location(loc_id: int, db: DbDep, user=Depends(current_user)):
    return _location_dict(get_or_404(db, WorkLocation, loc_id, "Место работ"))


@router.post("/work-locations", status_code=status.HTTP_201_CREATED)
def create_work_location(request: Request, db: DbDep, admin=Depends(require_roles(*EDIT_REF_ROLES)),
                         data: dict = Body(..., embed=True)):
    payload = _clean_location_payload(db, data.get("data", data))
    obj = WorkLocation()
    for key, value in payload.items():
        if hasattr(obj, key):
            setattr(obj, key, value)
    db.add(obj)
    db.commit()
    db.refresh(obj)
    write_audit(db, action="work_location_create", user=admin, request=request,
                entity="work_location", entity_id=obj.id, detail=payload)
    return _location_dict(obj)


@router.patch("/work-locations/{loc_id}")
def update_work_location(loc_id: int, request: Request, db: DbDep,
                         admin=Depends(require_roles(*EDIT_REF_ROLES)),
                         data: dict = Body(..., embed=True)):
    obj = get_or_404(db, WorkLocation, loc_id, "Место работ")
    payload = _clean_location_payload(db, data.get("data", data), obj)
    for key, value in payload.items():
        if hasattr(obj, key):
            setattr(obj, key, value)
    db.commit()
    db.refresh(obj)
    write_audit(db, action="work_location_update", user=admin, request=request,
                entity="work_location", entity_id=obj.id, detail=payload)
    return _location_dict(obj)


@router.delete("/work-locations/{loc_id}")
def delete_work_location(loc_id: int, request: Request, db: DbDep,
                         admin=Depends(require_roles(*EDIT_REF_ROLES))):
    obj = get_or_404(db, WorkLocation, loc_id, "Место работ")
    used = {k: v for k, v in _usage_of_location(db, loc_id).items() if v}
    children = db.scalar(select(func.count()).select_from(WorkLocation)
                         .where(WorkLocation.parent_id == loc_id)) or 0
    if used or children:
        obj.is_active = False
        db.commit()
        write_audit(db, action="work_location_deactivate", user=admin, request=request,
                    entity="work_location", entity_id=loc_id,
                    detail={"used_by": used, "children": children})
        raise HTTPException(409, f"Место используется ({used or {'children': children}}) — "
                                 f"выполнена деактивация вместо удаления")
    db.delete(obj)
    db.commit()
    write_audit(db, action="work_location_delete", user=admin, request=request,
                entity="work_location", entity_id=loc_id)
    return {"ok": True, "deleted": loc_id}


# --------------------------------------------------------------------------- #
# типы конструкций
# --------------------------------------------------------------------------- #
@router.get("/construction-types")
def list_construction_types(db: DbDep, user=Depends(current_user), active: bool | None = None,
                            search: str | None = None):
    q = select(ConstructionType)
    if active is not None:
        q = q.where(ConstructionType.is_active.is_(active))
    rows = list(db.scalars(q.order_by(ConstructionType.sort_order, ConstructionType.id)).all())
    if search:
        needle = search.strip().casefold()
        rows = [r for r in rows if needle in f"{r.code} {r.name}".casefold()]
    return {"items": [_construction_type_dict(r) for r in rows], "total": len(rows)}


@router.get("/construction-types/{ct_id}")
def get_construction_type(ct_id: int, db: DbDep, user=Depends(current_user)):
    return _construction_type_dict(get_or_404(db, ConstructionType, ct_id, "Тип конструкции"))


def _clean_type_payload(db: Session, data: dict, obj: ConstructionType | None = None) -> dict:
    data = dict(data)
    for key in ("code", "name"):
        if key in data and isinstance(data[key], str):
            data[key] = data[key].strip()
    code = data.get("code", obj.code if obj else None)
    name = data.get("name", obj.name if obj else None)
    if not code or not name:
        raise HTTPException(422, "Укажите код и наименование типа конструкции")
    dup = db.scalar(select(ConstructionType.id).where(
        ConstructionType.code == code, ConstructionType.id != (obj.id if obj else 0)))
    if dup:
        raise HTTPException(409, f"Тип конструкции с кодом «{code}» уже существует")
    if data.get("parent_id") is not None:
        parent = db.get(ConstructionType, data["parent_id"])
        if parent is None or (obj is not None and data["parent_id"] == obj.id):
            raise HTTPException(422, "Родительский тип конструкции не найден")
    return data


@router.post("/construction-types", status_code=status.HTTP_201_CREATED)
def create_construction_type(request: Request, db: DbDep,
                             admin=Depends(require_roles(*EDIT_REF_ROLES)),
                             data: dict = Body(..., embed=True)):
    payload = _clean_type_payload(db, data.get("data", data))
    obj = ConstructionType()
    for key, value in payload.items():
        if hasattr(obj, key):
            setattr(obj, key, value)
    db.add(obj)
    db.commit()
    db.refresh(obj)
    write_audit(db, action="construction_type_create", user=admin, request=request,
                entity="construction_type", entity_id=obj.id, detail=payload)
    return _construction_type_dict(obj)


@router.patch("/construction-types/{ct_id}")
def update_construction_type(ct_id: int, request: Request, db: DbDep,
                             admin=Depends(require_roles(*EDIT_REF_ROLES)),
                             data: dict = Body(..., embed=True)):
    obj = get_or_404(db, ConstructionType, ct_id, "Тип конструкции")
    payload = _clean_type_payload(db, data.get("data", data), obj)
    for key, value in payload.items():
        if hasattr(obj, key):
            setattr(obj, key, value)
    db.commit()
    db.refresh(obj)
    write_audit(db, action="construction_type_update", user=admin, request=request,
                entity="construction_type", entity_id=obj.id, detail=payload)
    return _construction_type_dict(obj)


@router.delete("/construction-types/{ct_id}")
def delete_construction_type(ct_id: int, request: Request, db: DbDep,
                             admin=Depends(require_roles(*EDIT_REF_ROLES))):
    obj = get_or_404(db, ConstructionType, ct_id, "Тип конструкции")
    used = {
        "album_constructions": db.scalar(select(func.count()).select_from(AlbumConstruction)
                                         .where(AlbumConstruction.construction_type_id == ct_id)) or 0,
        "work_type_construction_types": db.scalar(
            select(func.count()).select_from(WorkTypeConstructionType)
            .where(WorkTypeConstructionType.construction_type_id == ct_id)) or 0,
        "rd_work_rules": db.scalar(select(func.count()).select_from(RdWorkRule)
                                   .where(RdWorkRule.construction_type_id == ct_id)) or 0,
    }
    used = {k: v for k, v in used.items() if v}
    if used:
        obj.is_active = False
        db.commit()
        write_audit(db, action="construction_type_deactivate", user=admin, request=request,
                    entity="construction_type", entity_id=ct_id, detail={"used_by": used})
        raise HTTPException(409, f"Тип конструкции используется ({used}) — "
                                 f"выполнена деактивация вместо удаления")
    db.delete(obj)
    db.commit()
    write_audit(db, action="construction_type_delete", user=admin, request=request,
                entity="construction_type", entity_id=ct_id)
    return {"ok": True, "deleted": ct_id}


# --------------------------------------------------------------------------- #
# правила переноса РД
# --------------------------------------------------------------------------- #
def _clean_rule_payload(db: Session, data: dict, obj: RdWorkRule | None = None) -> dict:
    data = dict(data)
    for key in ("name", "name_pattern", "concrete_class"):
        if key in data and isinstance(data[key], str):
            data[key] = data[key].strip() or (None if key != "name" else data[key])
    name = data.get("name", obj.name if obj else None)
    if not name:
        raise HTTPException(422, "Укажите наименование правила")
    source_kind = data.get("source_kind", obj.source_kind if obj else None)
    if source_kind not in RULE_SOURCE_KINDS:
        raise HTTPException(422, f"Недопустимый тип источника: {source_kind}")
    scope_mode = data.get("scope_mode", obj.scope_mode if obj else "auto")
    if scope_mode not in RULE_SCOPE_MODES:
        raise HTTPException(422, f"Недопустимый режим области: {scope_mode}")
    work_type_id = data.get("work_type_id", obj.work_type_id if obj else None)
    if work_type_id is None:
        raise HTTPException(422, "Укажите вид работ")
    work_type = db.get(WorkType, work_type_id)
    if work_type is None:
        raise HTTPException(422, "Вид работ не найден")
    factor = data.get("quantity_factor", obj.quantity_factor if obj else 1.0)
    try:
        factor = float(factor)
    except (TypeError, ValueError):
        raise HTTPException(422, "Множитель объёма должен быть числом")
    if factor <= 0:
        raise HTTPException(422, "Множитель объёма должен быть больше нуля")
    pattern = data.get("name_pattern", obj.name_pattern if obj else None)
    if pattern:
        try:
            re.compile(pattern, re.IGNORECASE)
        except re.error:
            raise HTTPException(422, "Некорректное регулярное выражение в шаблоне")
    if data.get("construction_type_id") is not None:
        if db.get(ConstructionType, data["construction_type_id"]) is None:
            raise HTTPException(422, "Тип конструкции не найден")
    data["name"] = name
    data["source_kind"] = source_kind
    data["scope_mode"] = scope_mode
    data["work_type_id"] = work_type_id
    data["quantity_factor"] = factor
    return data


@router.get("/rd-work-rules")
def list_rd_work_rules(db: DbDep, user=Depends(current_user), source_kind: str | None = None,
                       active: bool | None = None):
    q = select(RdWorkRule)
    if source_kind:
        q = q.where(RdWorkRule.source_kind == source_kind)
    if active is not None:
        q = q.where(RdWorkRule.is_active.is_(active))
    rows = list(db.scalars(q.order_by(RdWorkRule.priority, RdWorkRule.id)).all())
    return {"items": [_rule_dict(r) for r in rows], "total": len(rows)}


@router.get("/rd-work-rules/{rule_id}")
def get_rd_work_rule(rule_id: int, db: DbDep, user=Depends(current_user)):
    return _rule_dict(get_or_404(db, RdWorkRule, rule_id, "Правило РД"))


@router.post("/rd-work-rules", status_code=status.HTTP_201_CREATED)
def create_rd_work_rule(request: Request, db: DbDep,
                        admin=Depends(require_roles(*EDIT_REF_ROLES)),
                        data: dict = Body(..., embed=True)):
    payload = _clean_rule_payload(db, data.get("data", data))
    obj = RdWorkRule()
    for key, value in payload.items():
        if hasattr(obj, key):
            setattr(obj, key, value)
    db.add(obj)
    db.commit()
    db.refresh(obj)
    write_audit(db, action="rd_work_rule_create", user=admin, request=request,
                entity="rd_work_rule", entity_id=obj.id, detail=payload)
    return _rule_dict(obj)


@router.patch("/rd-work-rules/{rule_id}")
def update_rd_work_rule(rule_id: int, request: Request, db: DbDep,
                        admin=Depends(require_roles(*EDIT_REF_ROLES)),
                        data: dict = Body(..., embed=True)):
    obj = get_or_404(db, RdWorkRule, rule_id, "Правило РД")
    payload = _clean_rule_payload(db, data.get("data", data), obj)
    for key, value in payload.items():
        if hasattr(obj, key):
            setattr(obj, key, value)
    db.commit()
    db.refresh(obj)
    write_audit(db, action="rd_work_rule_update", user=admin, request=request,
                entity="rd_work_rule", entity_id=obj.id, detail=payload)
    return _rule_dict(obj)


@router.delete("/rd-work-rules/{rule_id}")
def delete_rd_work_rule(rule_id: int, request: Request, db: DbDep,
                        admin=Depends(require_roles(*EDIT_REF_ROLES))):
    from ..models import QuantitySource

    obj = get_or_404(db, RdWorkRule, rule_id, "Правило РД")
    used = db.scalar(select(func.count()).select_from(QuantitySource)
                     .where(QuantitySource.rule_id == rule_id)) or 0
    if used:
        obj.is_active = False
        db.commit()
        write_audit(db, action="rd_work_rule_deactivate", user=admin, request=request,
                    entity="rd_work_rule", entity_id=rule_id, detail={"used_by": {"quantity_sources": used}})
        raise HTTPException(409, f"Правило используется ({used}) — выполнена деактивация вместо удаления")
    db.delete(obj)
    db.commit()
    write_audit(db, action="rd_work_rule_delete", user=admin, request=request,
                entity="rd_work_rule", entity_id=rule_id)
    return {"ok": True, "deleted": rule_id}
