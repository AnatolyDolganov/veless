"""Место выполнения работ (модуль 3.3, этап 2): секции 1–4 и подобъекты,
альбомы РД с текущим и прежним шифром, объёмы бетона из вкладки «Свод».

Страница /work-places (CRUD инженера), страница /concrete.
"""
from __future__ import annotations

from typing import Annotated
from decimal import Decimal
from pathlib import PurePosixPath
import re
from typing import Literal

from pydantic import BaseModel, Field

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, Request, UploadFile, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit import write_audit
from ..database import get_db, SessionLocal
from ..deps import find_work_site, get_or_404
from ..models import (
    AlbumConstruction,
    AlbumConstructionMember,
    AlbumMaterialItem,
    AlbumProgressLayout,
    AlbumRdPublication,
    AlbumWorkItem,
    AccessRole,
    AiBridgeProposal,
    ConcreteStructure,
    DrawingAlbum,
    ExcelHistoryRow,
    Material,
    RebarPosition,
    Section,
    Site,
    ShiftWorkItem,
    ShiftMaterialItem,
    Unit,
    WorkFact,
    WorkLocation,
    WorkType,
    Zone,
)
from ..schemas import AlbumIn, AlbumReferenceIn, AlbumWorkCreate, AlbumWorkItemIn, SectionIn
from ..security import EDIT_REF_ROLES, current_user, require_roles
from ..page_access import can_open_role_page
from ..page_mode_upgrade import normalize_page_modes
from ..services import album_import, album_constructions, album_progress, rd_album_import
from ..services.album_pdf_plan import forget_rows, row_ids
from ..services.catalog_identity import material_identity
from ..services.site_catalog import is_available, lock_catalog, new_reference, normalize
from ..services.excel_history import add_balances, rollup_history, tree_history
from ..services.concrete import balance_poured, concrete_view
from ..services.rebar import normalize_album_code, rebar_view
from ..services.work_location import section_for

router = APIRouter(tags=["work-places"])
DbDep = Annotated[Session, Depends(get_db)]


def _clean_former_codes(raw: list[str] | None, code: str | None = None) -> list[str]:
    """Прежние шифры альбома: нормализация + защита от дублей и самоповтора."""
    out: list[str] = []
    for x in (raw or []):
        n = normalize_album_code(x)
        if n and n != code and n not in out:
            out.append(n)
    return out


def album_dict(a: DrawingAlbum, db: Session | None = None) -> dict:
    d = {
        "id": a.id, "site_id": a.site_id, "code": a.code, "name": a.name, "kind": a.kind,
        "former_codes": a.former_codes or [], "section_id": a.section_id,
        "section": a.section.name if a.section else None,
        "issued_at": a.issued_at.isoformat() if a.issued_at else None,
        "sort_order": a.sort_order, "is_active": a.is_active,
    }
    if db is not None:
        stats = _album_stats_map(db, [a.id])[a.id]
        d.update({k: stats[k] for k in ("concrete_volume", "rebar_positions", "rebar_planned")})
    return d


def section_concrete_volumes(db):
    volumes = {}
    for row in concrete_view(db)[0]:
        section = section_for(row)
        if section:
            volumes[section.id] = volumes.get(section.id, 0) + (row.volume or 0)
    return volumes


def section_dict(s: Section, db: Session | None = None, volumes=None) -> dict:
    d = {
        "id": s.id, "site_id": s.site_id, "name": s.name, "code": s.code,
        "is_subobject": s.is_subobject, "sort_order": s.sort_order, "is_active": s.is_active,
        "zone_id": s.zone_id, "zone": s.zone.name if s.zone else None,
    }
    if db is not None:
        d["albums"] = db.scalar(select(func.count(DrawingAlbum.id))
                                .where(DrawingAlbum.section_id == s.id)) or 0
        if volumes is None:
            volumes = section_concrete_volumes(db)
        d["concrete_volume"] = round(volumes.get(s.id, 0), 2)
    return d


@router.get("/work-places")
def work_places(db: DbDep, user=Depends(current_user), site_id: int | None = None,
                with_stats: bool = True):
    """Места выполнения работ: секции/подобъекты и альбомы РД."""
    site = find_work_site(db, site_id)
    if not site:
        return {"site": None, "sections": [], "albums": []}
    sections = list(db.scalars(select(Section).where(Section.site_id == site.id)
                              .order_by(Section.sort_order, Section.id)).all())
    albums = list(db.scalars(select(DrawingAlbum).where(DrawingAlbum.site_id == site.id)
                            .order_by(DrawingAlbum.code)).all())
    stats = _album_stats_map(db, [a.id for a in albums]) if with_stats else {}
    volumes = section_concrete_volumes(db) if with_stats else {}
    return {
        "site": {"id": site.id, "name": site.name},
        "sections": [section_dict(s, db if with_stats else None, volumes) for s in sections],
        "albums": [album_dict(a) | {k: v for k, v in stats.get(a.id, {}).items()
                                  if k in ("concrete_volume", "rebar_positions", "rebar_planned")} for a in albums],
        "can_edit": user.effective_role in EDIT_REF_ROLES,
    }


@router.get("/work-places/albums")
def albums(db: DbDep, user=Depends(current_user), section_id: int | None = None,
           search: str | None = None, active: bool | None = True):
    q = select(DrawingAlbum)
    if section_id:
        q = q.where(DrawingAlbum.section_id == section_id)
    if active is not None:
        q = q.where(DrawingAlbum.is_active.is_(active))
    items = list(db.scalars(q.order_by(DrawingAlbum.code)).all())
    if search:
        s = search.strip().casefold()
        code_q = normalize_album_code(search)      # «кж 15.10» ищет альбом «КЖ-15.10»
        items = [a for a in items
                 if s in (a.code or "").casefold() or s in (a.name or "").casefold()
                 or (code_q and (code_q == a.code
                                 or code_q in [normalize_album_code(f)
                                               for f in (a.former_codes or [])]))
                 or any(s in (f or "").casefold() for f in (a.former_codes or []))]
    return {"items": [album_dict(a) for a in items], "count": len(items)}


@router.post("/work-places/sections", status_code=status.HTTP_201_CREATED)
def create_section(payload: SectionIn, request: Request, db: DbDep,
                   admin=Depends(require_roles(*EDIT_REF_ROLES))):
    site = db.scalar(select(Site).order_by(Site.id))
    if not site:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Не определён объект")
    name = payload.name.strip()
    if db.scalar(select(Section).where(Section.site_id == site.id, Section.name == name)):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Секция «{name}» уже существует")
    if payload.zone_id:
        get_or_404(db, Zone, payload.zone_id, "Зона")
    s = Section(site_id=site.id, name=name, code=payload.code, zone_id=payload.zone_id,
                is_subobject=payload.is_subobject, sort_order=payload.sort_order,
                is_active=payload.is_active)
    db.add(s)
    db.commit()
    db.refresh(s)
    write_audit(db, action="section_create", user=admin, request=request, entity="section",
                entity_id=s.id, detail={"name": name})
    return section_dict(s, db)


@router.patch("/work-places/sections/{sid}")
def update_section(sid: int, payload: SectionIn, request: Request, db: DbDep,
                   admin=Depends(require_roles(*EDIT_REF_ROLES))):
    s = get_or_404(db, Section, sid, "Секция")
    name = payload.name.strip()
    dup = db.scalar(select(Section).where(Section.site_id == s.site_id, Section.name == name,
                                          Section.id != sid))
    if dup:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Секция «{name}» уже существует")
    before = {"name": s.name, "code": s.code, "zone_id": s.zone_id,
              "is_subobject": s.is_subobject, "is_active": s.is_active}
    s.name, s.code, s.zone_id = name, payload.code, payload.zone_id
    s.is_subobject, s.sort_order, s.is_active = payload.is_subobject, payload.sort_order, payload.is_active
    db.commit()
    write_audit(db, action="section_update", user=admin, request=request, entity="section",
                entity_id=sid, detail={"before": before, "after": {"name": s.name}})
    return section_dict(s, db)


@router.delete("/work-places/sections/{sid}")
def delete_section(sid: int, request: Request, db: DbDep,
                   admin=Depends(require_roles(*EDIT_REF_ROLES))):
    s = get_or_404(db, Section, sid, "Секция")
    used = {
        "work_facts": db.scalar(select(func.count(WorkFact.id)).where(WorkFact.section_id == sid)) or 0,
        "albums": db.scalar(select(func.count(DrawingAlbum.id)).where(DrawingAlbum.section_id == sid)) or 0,
        "concrete": db.scalar(select(func.count(ConcreteStructure.id))
                             .where(ConcreteStructure.section_id == sid)) or 0,
        "rebar": db.scalar(select(func.count(RebarPosition.id)).where(RebarPosition.section_id == sid)) or 0,
    }
    if any(used.values()):
        s.is_active = False
        db.commit()
        write_audit(db, action="section_deactivate", user=admin, request=request,
                    entity="section", entity_id=sid, detail=used)
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Секция используется ({used}) — выполнена деактивация")
    db.delete(s)
    db.commit()
    write_audit(db, action="section_delete", user=admin, request=request, entity="section", entity_id=sid)
    return {"ok": True, "deleted": sid}


@router.post("/work-places/albums", status_code=status.HTTP_201_CREATED)
def create_album(payload: AlbumIn, request: Request, db: DbDep,
                 admin=Depends(require_roles(*EDIT_REF_ROLES))):
    site = db.scalar(select(Site).order_by(Site.id))
    if not site:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Не определён объект")
    code = normalize_album_code(payload.code)
    if not code:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Пустой шифр альбома")
    if db.scalar(select(DrawingAlbum).where(DrawingAlbum.site_id == site.id, DrawingAlbum.code == code)):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Альбом с шифром «{code}» уже есть")
    # шифр не должен конфликтовать с «прежними» других альбомов
    for a in db.scalars(select(DrawingAlbum)).all():
        if code in [normalize_album_code(x) for x in (a.former_codes or [])]:
            raise HTTPException(status.HTTP_409_CONFLICT,
                                f"Шифр «{code}» числится прежним у альбома {a.code}")
    if payload.section_id:
        get_or_404(db, Section, payload.section_id, "Секция")
    a = DrawingAlbum(site_id=site.id, code=code, name=payload.name, section_id=payload.section_id,
                     former_codes=_clean_former_codes(payload.former_codes, code),
                     kind=payload.kind or code.split("-")[0],
                     issued_at=payload.issued_at, sort_order=payload.sort_order,
                     is_active=payload.is_active)
    db.add(a)
    db.commit()
    db.refresh(a)
    write_audit(db, action="album_create", user=admin, request=request, entity="album",
                entity_id=a.id, detail={"code": code})
    return album_dict(a, db)


@router.patch("/work-places/albums/{aid}")
def update_album(aid: int, payload: AlbumIn, request: Request, db: DbDep,
                 admin=Depends(require_roles(*EDIT_REF_ROLES))):
    a = get_or_404(db, DrawingAlbum, aid, "Альбом РД")
    code = normalize_album_code(payload.code)
    before = {"code": a.code, "name": a.name, "former_codes": a.former_codes,
              "section_id": a.section_id}
    dup = db.scalar(select(DrawingAlbum).where(DrawingAlbum.code == code, DrawingAlbum.id != aid))
    if dup:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Шифр «{code}» уже используется")
    a.code = code
    a.name = payload.name
    a.section_id = payload.section_id
    a.former_codes = _clean_former_codes(payload.former_codes, code)
    a.kind = payload.kind or a.kind
    a.issued_at = payload.issued_at
    a.sort_order = payload.sort_order
    a.is_active = payload.is_active
    db.commit()
    # позиции свода и журнал наследуют актуальный шифр
    db.query(RebarPosition).filter(RebarPosition.album_id == aid).update({"album_code": code})
    db.commit()
    write_audit(db, action="album_update", user=admin, request=request, entity="album",
                entity_id=aid, detail={"before": before, "after": {"code": code,
                                                                   "former_codes": a.former_codes}})
    return album_dict(a, db)


@router.delete("/work-places/albums/{aid}")
def delete_album(aid: int, request: Request, db: DbDep,
                 admin=Depends(require_roles(*EDIT_REF_ROLES))):
    a = get_or_404(db, DrawingAlbum, aid, "Альбом РД")
    used = {
        "work_facts": db.scalar(select(func.count(WorkFact.id)).where(WorkFact.album_id == aid)) or 0,
        "rebar": db.scalar(select(func.count(RebarPosition.id)).where(RebarPosition.album_id == aid)) or 0,
        "concrete": db.scalar(select(func.count(ConcreteStructure.id))
                             .where(ConcreteStructure.album_id == aid)) or 0,
    }
    used["shift_works"] = db.scalar(select(func.count(ShiftWorkItem.id)).where(ShiftWorkItem.album_id == aid))
    used["shift_materials_scoped"] = db.scalar(select(func.count(ShiftMaterialItem.id)).join(
        AlbumConstruction, ShiftMaterialItem.construction_id == AlbumConstruction.id
    ).where(AlbumConstruction.album_id == aid))
    history_count = db.scalar(select(func.count()).select_from(ExcelHistoryRow)
                              .where(ExcelHistoryRow.album_id == aid)) or 0
    if history_count:
        used["excel_history"] = history_count
    if any(used.values()):
        a.is_active = False
        db.commit()
        write_audit(db, action="album_deactivate", user=admin, request=request,
                    entity="album", entity_id=aid, detail=used)
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Альбом используется ({used}) — выполнена деактивация")
    # каскад: позиции ведомости объёмов принадлежат альбому
    db.query(AlbumWorkItem).filter(AlbumWorkItem.album_id == aid).delete()
    db.delete(a)
    db.commit()
    write_audit(db, action="album_delete", user=admin, request=request, entity="album", entity_id=aid)
    return {"ok": True, "deleted": aid}


# --------------------------------------------------------------------------- #
# Древо объекта: зоны → секции → альбомы РД (листики) + ведомость объёмов
# --------------------------------------------------------------------------- #
def _album_stats_map(db: Session, album_ids: list[int]) -> dict[int, dict]:
    """Сводка по альбомам одним набором групповых запросов (для дерева)."""
    if not album_ids:
        return {}
    ids = tuple(album_ids)
    concrete, concrete_done, rebar_pos, rebar_w, rebar_done = {}, {}, {}, {}, {}
    for row in concrete_view(db)[0]:
        if row.album_id in ids:
            if row.volume is not None:
                concrete[row.album_id] = concrete.get(row.album_id, 0) + row.volume
                concrete_done[row.album_id] = concrete_done.get(row.album_id, 0) + balance_poured(row)
    for row in rebar_view(db):
        if row.album_id in ids and row.planned_weight is not None:
            rebar_pos[row.album_id] = rebar_pos.get(row.album_id, 0) + 1
            rebar_w[row.album_id] = rebar_w.get(row.album_id, 0) + (row.planned_weight or 0)
            rebar_done[row.album_id] = rebar_done.get(row.album_id, 0) + (row.installed_weight or 0)
    boq_lines = dict(db.execute(
        select(AlbumWorkItem.album_id, func.count(AlbumWorkItem.id))
        .where(AlbumWorkItem.album_id.in_(ids), AlbumWorkItem.is_active.is_(True))
        .group_by(AlbumWorkItem.album_id)).all())
    planned = dict(db.execute(
        select(AlbumWorkItem.album_id, func.coalesce(func.sum(AlbumWorkItem.planned_volume), 0.0))
        .where(AlbumWorkItem.album_id.in_(ids), AlbumWorkItem.is_active.is_(True))
        .group_by(AlbumWorkItem.album_id)).all())
    fact_vol = dict(db.execute(
        select(WorkFact.album_id, func.coalesce(func.sum(WorkFact.volume), 0.0))
        .where(WorkFact.album_id.in_(ids)).group_by(WorkFact.album_id)).all())
    out: dict[int, dict] = {}
    for aid in album_ids:
        out[aid] = {
            "concrete_volume": round(float(concrete.get(aid, 0) or 0), 2),
            "rebar_positions": int(rebar_pos.get(aid, 0) or 0),
            "rebar_planned": round(float(rebar_w.get(aid, 0) or 0), 1),
            "concrete_done_on_plan": round(concrete_done.get(aid, 0), 3),
            "rebar_done_on_plan": round(rebar_done.get(aid, 0), 3),
            "boq_lines": int(boq_lines.get(aid, 0) or 0),
            "planned_total": round(float(planned.get(aid, 0) or 0), 2),
            "fact_volume": round(float(fact_vol.get(aid, 0) or 0), 2),
        }
    return out


def ensure_structure_access(db, user):
    role_code = getattr(user, "role", user.effective_role)
    role = db.get(AccessRole, role_code)
    rules = normalize_page_modes(role.page_modes) if role else {}
    if not can_open_role_page(role_code, rules, "/structure"):
        raise HTTPException(403, "Древо объекта недоступно для этой роли")


@router.get("/object-tree")
def object_tree(db: DbDep, user=Depends(current_user), site_id: int | None = None,
                with_stats: bool = True, include_inactive: bool = False, include_rd_pdf: bool = False):
    """Единое древо объекта: зоны (ветки) → секции (уровень) → альбомы РД (листики).

    Альбом — конечный листик ветки; у листика краткая сводка (бетон/арматура/
    число позиций ведомости). Секции и альбомы без привязки попадают в `unattached`.
    """
    if include_rd_pdf:
        ensure_structure_access(db, user)
    site = find_work_site(db, site_id)
    can_edit = user.effective_role in EDIT_REF_ROLES
    if not site:
        return {"site": None, "tree": [], "unattached": [], "can_edit": can_edit}

    zq = select(Zone).where(Zone.site_id == site.id)
    sq = select(Section).where(Section.site_id == site.id)
    aq = select(DrawingAlbum).where(DrawingAlbum.site_id == site.id)
    if not include_inactive:
        zq = zq.where(Zone.is_active.is_(True))
        sq = sq.where(Section.is_active.is_(True))
        aq = aq.where(DrawingAlbum.is_active.is_(True))
    zones = list(db.scalars(zq.order_by(Zone.sort_order, Zone.id)).all())
    sections = list(db.scalars(sq.order_by(Section.sort_order, Section.id)).all())
    albums = list(db.scalars(aq.order_by(DrawingAlbum.sort_order, DrawingAlbum.code)).all())

    pdf_albums = dict(db.execute(select(AlbumRdPublication.album_id, AlbumRdPublication.revision).where(
        AlbumRdPublication.album_id.in_([a.id for a in albums]))).all()) if include_rd_pdf else {}

    stats = _album_stats_map(db, [a.id for a in albums]) if with_stats else {}
    history = tree_history(db, site.id, albums, pdf_stats=stats) if with_stats else {}
    section_concrete = section_concrete_volumes(db) if with_stats else {}
    # факты/объём по зонам (для веток)
    zone_stats: dict[int, dict] = {}
    if with_stats:
        for zid, c, v in db.execute(
                select(WorkFact.zone_id, func.count(WorkFact.id),
                       func.coalesce(func.sum(WorkFact.volume), 0.0))
                .group_by(WorkFact.zone_id)).all():
            if zid:
                zone_stats[zid] = {"facts": int(c), "volume": round(float(v or 0), 2)}

    zones_by_parent: dict[int | None, list[Zone]] = {}
    for z in zones:
        zones_by_parent.setdefault(z.parent_id, []).append(z)
    sections_by_zone: dict[int, list[Section]] = {}
    orphan_sections: list[Section] = []
    zone_ids = {z.id for z in zones}
    for s in sections:
        if s.zone_id is not None and s.zone_id in zone_ids:
            sections_by_zone.setdefault(s.zone_id, []).append(s)
        else:
            orphan_sections.append(s)
    albums_by_section: dict[int, list[DrawingAlbum]] = {}
    orphan_albums: list[DrawingAlbum] = []
    section_ids = {s.id for s in sections}
    for a in albums:
        if a.section_id is not None and a.section_id in section_ids:
            albums_by_section.setdefault(a.section_id, []).append(a)
        else:
            orphan_albums.append(a)

    def album_node(a: DrawingAlbum) -> dict:
        n = {"type": "album", "id": a.id, "code": a.code, "name": a.name, "kind": a.kind,
             "section_id": a.section_id, "former_codes": a.former_codes or [],
             "issued_at": a.issued_at.isoformat() if a.issued_at else None,
             "is_active": a.is_active, "children": []}
        if include_rd_pdf:
            n["has_rd_pdf"] = a.id in pdf_albums
            n["rd_pdf_revision"] = pdf_albums.get(a.id)
        if with_stats:
            n.update(stats.get(a.id, {}))
            if a.id in history and history[a.id]["has_history"]:
                n["excel_history"] = history[a.id]
        return n

    def section_node(s: Section) -> dict:
        kids = [album_node(a) for a in albums_by_section.get(s.id, [])]
        n = {"type": "section", "id": s.id, "name": s.name, "code": s.code,
             "is_subobject": s.is_subobject, "zone_id": s.zone_id,
             "sort_order": s.sort_order, "is_active": s.is_active, "children": kids}
        if with_stats:
            material_stats = [history[a["id"]] for a in kids if a["id"] in history]
            if combined := rollup_history(material_stats):
                n["excel_history"] = combined
            n["albums_count"] = len(kids)
            n["concrete_volume"] = round(section_concrete.get(s.id, 0), 2)
        return n

    def zone_node(z: Zone) -> dict:
        child_zones = [zone_node(c) for c in zones_by_parent.get(z.id, [])]
        child_sections = [section_node(s) for s in sections_by_zone.get(z.id, [])]
        n = {"type": "zone", "id": z.id, "name": z.name, "code": z.code, "kind": z.kind,
             "parent_id": z.parent_id, "sort_order": z.sort_order, "is_active": z.is_active,
             "children": child_zones + child_sections}
        if with_stats:
            st = zone_stats.get(z.id)
            if st is None:
                # агрегат от потомков-зон
                agg_f = sum(c.get("facts", 0) for c in child_zones)
                agg_v = round(sum(c.get("volume", 0) for c in child_zones), 2)
                st = {"facts": agg_f, "volume": agg_v}
            n.update(st)
            combined = rollup_history([c["excel_history"] for c in n["children"] if c.get("excel_history")])
            if combined:
                n["excel_history"] = combined
        return n

    roots = [zone_node(z) for z in zones
             if z.parent_id is None or z.parent_id not in zone_ids]
    unattached = ([section_node(s) for s in orphan_sections]
                  + [album_node(a) for a in orphan_albums])
    return {
        "site": {"id": site.id, "name": site.name, "code": site.code},
        "tree": roots, "unattached": unattached, "can_edit": can_edit,
        "counts": {"zones": len(zones), "sections": len(sections), "albums": len(albums)},
    }


@router.get("/work-places/albums/{aid}/rd-pdf")
def album_rd_pdf(aid: int, db: DbDep, user=Depends(current_user)):
    """Download the PDF whose approved revision was applied to this album."""
    from ..rd import repository as rd

    ensure_structure_access(db, user)
    album = get_or_404(db, DrawingAlbum, aid, "Альбом")
    publication = db.get(AlbumRdPublication, album.id)
    if not publication or not re.fullmatch(r"[a-f0-9]{64}", publication.file_sha256 or ""):
        raise HTTPException(404, "Актуальный PDF альбома не найден")
    path = rd.pdf_path(publication.file_sha256)
    if not path.is_file():
        raise HTTPException(404, "Файл PDF не найден на сервере")
    filename = re.sub(r"[\\/\x00-\x1f\x7f]", "_", album.code) + ".pdf"
    return FileResponse(path, media_type="application/pdf", filename=filename,
                        headers={"Cache-Control": "private, no-store"})


def _boq_item_dict(it: AlbumWorkItem, db: Session) -> dict:
    unit = it.unit or (it.work_type.unit if it.work_type else None)
    from ..services.work_location import location_label as _loc_label
    from ..models import WorkLocation as _WorkLocation
    loc = db.get(_WorkLocation, it.location_id) if it.location_id else None
    ctype = it.construction.construction_type if it.construction and it.construction.construction_type else None
    fact = round(float(db.scalar(
        select(func.coalesce(func.sum(WorkFact.volume), 0.0))
        .where(WorkFact.album_id == it.album_id,
               WorkFact.work_type_id == it.work_type_id,
               WorkFact.construction_id == it.construction_id)) or 0), 2)
    planned = float(it.planned_volume or 0)
    return {
        "id": it.id, "album_id": it.album_id, "work_type_id": it.work_type_id,
        "construction_id": it.construction_id, "construction": album_constructions.brief(it.construction),
        "work_type": it.work_type.name if it.work_type else None,
        "work_type_code": it.work_type.code if it.work_type else None,
        "unit_id": it.unit_id, "unit": unit.name if unit else None,
        "planned_volume": planned, "fact_volume": fact,
        "percent": round(fact / planned * 100, 1) if planned else None,
        "note": it.note, "sort_order": it.sort_order, "is_active": it.is_active,
        "origin": getattr(it, "origin", None) or "manual",
        "location_id": it.location_id,
        "location_label": _loc_label(loc) if loc else None,
        "construction_type_id": ctype.id if ctype else None,
        "construction_type": ctype.name if ctype else None,
        "family_key": it.construction.family_key if it.construction else None,
    }


def _album_boq(db: Session, album_id: int) -> list[dict]:
    items = list(db.scalars(
        select(AlbumWorkItem).where(AlbumWorkItem.album_id == album_id)
        .order_by(AlbumWorkItem.sort_order, AlbumWorkItem.id)).all())
    return [_boq_item_dict(it, db) for it in items]


@router.get("/work-places/albums/{aid}")
def album_detail(aid: int, db: DbDep, user=Depends(current_user)):
    """Альбом РД: краткая информация + сопоставление объёмов по РД и факта."""
    a = get_or_404(db, DrawingAlbum, aid, "Альбом РД")
    d = album_dict(a)
    stats = _album_stats_map(db, [aid])
    d.update({key: value for key, value in stats[aid].items()
              if key in ("concrete_volume", "rebar_positions", "rebar_planned")})
    plans = _album_boq(db, aid)
    d["boq"] = plans
    publication = db.get(AlbumRdPublication, aid)
    pdf_ids = row_ids(publication)
    d["materials"] = _album_materials(db, aid)
    from ..services.album_accounting import complete_album
    if publication:
        d["boq"] = [row for row in plans if row["id"] in pdf_ids["works"] or row.get("origin") == "excel"]
        d["materials"] = [row for row in d["materials"] if row["id"] in pdf_ids["materials"]]
    complete_album(db, aid, d["boq"], d["materials"])
    d["constructions"] = album_constructions.choices(db, album_id=aid)
    workbook_constructions = []
    history = tree_history(db, a.site_id, [a], workbook_constructions, include_native=True, pdf_stats=stats).get(aid)
    if history:
        for key, amount in (("concrete_plan", d["concrete_volume"]), ("rebar_plan", d["rebar_planned"])):
            if not publication and amount and not history.get(key + "_missing"):
                history.setdefault(key, amount)
        if not publication:
            add_balances(history)
        d["excel_history"] = history
        d["excel_constructions"] = workbook_constructions
    d["progress"] = {
        "columns": album_progress.layout(db, aid),
        "sources": album_progress.column_catalog(),
        "pdf_revision": publication.revision if publication else None,
        "pdf_plan_needs_refresh": bool(publication and "pdf_plan_rows" not in publication.options),
        **(album_progress.pdf_progress(db, a, plans, pdf_ids["works"]) if publication else
           {"work_rows": album_progress.work_rows(db, aid, d["boq"])}),
    }
    d["can_edit"] = user.effective_role in EDIT_REF_ROLES
    if d["can_edit"] and a.is_active and not d["rebar_positions"]:
        d["rd_rebar_status"] = rd_album_import.rebar_status(db, a)
    return d


AlbumEditor = Annotated[object, Depends(require_roles(*EDIT_REF_ROLES))]
ALBUM_IMPORT = "/work-places/albums/{aid}/import"


def _album_materials(db, aid):
    return [{"id": row.id, "material_id": row.material_id, "name": row.material.name,
             "construction_id": row.construction_id, "construction": album_constructions.brief(row.construction),
             "code": row.material.code, "unit": row.unit.name,
             "planned_quantity": row.planned_quantity, "note": row.note}
            for row in db.scalars(select(AlbumMaterialItem).where(
                AlbumMaterialItem.album_id == aid).order_by(AlbumMaterialItem.material_id, AlbumMaterialItem.id))]


def _active_album(db, aid):
    album = get_or_404(db, DrawingAlbum, aid, "Альбом РД")
    if not album.is_active:
        raise HTTPException(409, "Альбом неактивен")
    return album


@router.put("/work-places/albums/{aid}/progress")
def update_album_progress(aid: int, payload: album_progress.ProgressLayout,
                          request: Request, db: DbDep, user: AlbumEditor):
    lock_catalog(db)
    _active_album(db, aid)
    row = db.get(AlbumProgressLayout, aid)
    if row is None:
        row = AlbumProgressLayout(album_id=aid)
        db.add(row)
    row.columns = payload.model_dump()["columns"]
    write_audit(db, action="album_progress_layout", user=user, request=request,
                entity="album", entity_id=aid, detail={"columns": row.columns}, commit=False)
    db.commit()
    return {"columns": row.columns}


RD_IMPORT = "/work-places/albums/{aid}/rd-import"


RD_SHEET_WORKS = "/work-places/rd/{revision_id}/sheets/{sheet_id}/works"


class RdSheetWorkIn(rd_album_import.ManualQuantity):
    album_id: int = Field(gt=0)
    work_type_id: int = Field(gt=0)
    construction_id: int | None = Field(default=None, gt=0)


@router.get(RD_SHEET_WORKS)
def rd_sheet_works(revision_id: int, sheet_id: int, db: DbDep, user: AlbumEditor, album_id: int | None = None):
    album, source = rd_album_import.sheet_work_context(db, revision_id, sheet_id, album_id)
    rows = []
    for item in db.scalars(select(AlbumWorkItem).where(AlbumWorkItem.album_id == album.id)):
        for entry in item.rd_sheet_sources or ():
            if rd_album_import.same_work_sheet(entry, source):
                unit = item.unit or item.work_type.unit
                rows.append({**entry, "id": item.id, "work_type": item.work_type.name,
                             "construction": album_constructions.brief(item.construction),
                             "unit": unit.name if unit else None, "active": item.is_active})
    choices = [work for work in db.scalars(select(WorkType).where(
        WorkType.is_active.is_(True), WorkType.is_hidden.is_not(True), WorkType.is_shop.is_not(True),
    ).order_by(WorkType.name, WorkType.id)) if work.unit and work.unit.is_active
               and is_available(db, "works", work, album.site_id)]
    return {"album": {"id": album.id, "code": album.code, "name": album.name},
            "works": [{"id": w.id, "name": w.name, "unit": w.unit.name} for w in choices],
            "constructions": [c for c in album_constructions.choices(db, album_id=album.id) if not c["is_group"]],
            "rows": rows}


@router.post(RD_SHEET_WORKS, status_code=201)
def add_rd_sheet_work(revision_id: int, sheet_id: int, body: RdSheetWorkIn,
                      request: Request, db: DbDep, user: AlbumEditor):
    from ..services.album_accounting import complete_album
    from ..services.album_progress import display_unit

    lock_catalog(db)
    album, source = rd_album_import.sheet_work_context(db, revision_id, sheet_id, body.album_id)
    album_constructions.resolve(db, body.construction_id, album.id)
    work = get_or_404(db, WorkType, body.work_type_id, "Вид работы")
    if (not work.is_active or work.is_hidden or work.is_shop or not work.unit or not work.unit.is_active
            or not is_available(db, "works", work, album.site_id)):
        raise HTTPException(422, "Выберите действующий вид работ с единицей измерения для этого объекта")
    if rd_album_import.units_match(work.unit, "count") and body.quantity != body.quantity.to_integral_value():
        raise HTTPException(422, "Количество в штуках должно быть целым")
    item = db.scalar(select(AlbumWorkItem).where(
        AlbumWorkItem.album_id == album.id, AlbumWorkItem.work_type_id == work.id,
        AlbumWorkItem.construction_id == body.construction_id,
    ))
    if item and (not item.is_active or item.unit_id not in (None, work.unit_id)):
        raise HTTPException(409, "Позиция уже есть в альбоме, но неактивна или использует другую единицу")
    entries = list(item.rd_sheet_sources or ()) if item else []
    if any(rd_album_import.same_work_sheet(entry, source) for entry in entries):
        raise HTTPException(409, "Этот вид работы уже добавлен по листу для выбранной конструкции")
    current = [_boq_item_dict(item, db)] if item else []
    complete_album(db, album.id, current)
    if any(row.get("read_only") and row["work_type_id"] == work.id
           and row["construction_id"] == body.construction_id
           and display_unit(row["unit"]) == display_unit(work.unit.name) for row in current):
        raise HTTPException(409, "Объём этой позиции задан утверждённой ведомостью Excel")
    if item is None:
        item = AlbumWorkItem(album_id=album.id, work_type_id=work.id, construction_id=body.construction_id,
                             unit_id=work.unit_id, planned_volume=0)
        db.add(item)
    total = Decimal(str(item.planned_volume)) + body.quantity
    if total > 1_000_000_000:
        raise HTTPException(422, "Суммарный объём превышает допустимое значение")
    entry = {**source, "quantity": str(body.quantity), "reason": body.reason}
    item.rd_sheet_sources = [*entries, entry]
    item.planned_volume = float(total)
    db.flush()
    write_audit(db, action="album_rd_sheet_work_add", user=user, request=request, entity="album_work_item",
                entity_id=item.id, detail={"album_id": album.id, **entry}, commit=False)
    db.commit()
    return _boq_item_dict(item, db)



RD_COMMENTS = "/work-places/albums/{aid}/rd-comments"


class RdCommentIn(BaseModel):
    note: str = Field(max_length=2000)


@router.get(RD_COMMENTS)
def list_rd_comments(aid: int, db: DbDep, user: AlbumEditor):
    album = get_or_404(db, DrawingAlbum, aid, "Альбом РД")
    return rd_album_import.album_issues(db, album)


@router.patch(RD_COMMENTS + "/{issue_id}")
def edit_rd_comment(aid: int, issue_id: int, payload: RdCommentIn, db: DbDep, user: AlbumEditor):
    album = get_or_404(db, DrawingAlbum, aid, "Альбом РД")
    return rd_album_import.change_album_issue(db, album, issue_id, user.id, note=payload.note.strip())


@router.delete(RD_COMMENTS + "/{issue_id}")
def close_rd_comment(aid: int, issue_id: int, db: DbDep, user: AlbumEditor):
    album = get_or_404(db, DrawingAlbum, aid, "Альбом РД")
    return rd_album_import.change_album_issue(db, album, issue_id, user.id, close=True)


@router.get("/work-places/albums/{aid}/rd-sketches")
def album_rd_sketches(aid: int, db: DbDep, user: AlbumEditor):
    album = get_or_404(db, DrawingAlbum, aid, "Альбом РД")
    return rd_album_import.album_sketches(db, album)


@router.get(RD_IMPORT)
def album_rd_sources(aid: int, db: DbDep, user: AlbumEditor):
    album = _active_album(db, aid)
    from ..models import AlbumRdPublication
    publication = db.get(AlbumRdPublication, aid)
    return {
        "revisions": rd_album_import.list_revisions(db, album),
        "publication": {"revision": rd_album_import.publication_revision(publication), "cipher_norm": publication.cipher_norm,
                        "options": publication.options} if publication else None,
    }


class RdWorkIn(BaseModel):
    table_id: int = Field(gt=0)
    name: str = Field(min_length=1, max_length=255)
    counts_in_summary: bool = False
    manual_quantity: rd_album_import.ManualQuantity | None = None
    auxiliary_source_id: int | None = Field(default=None, gt=0)


@router.get("/work-places/rd/{revision_id}/import-album")
def rd_import_target(revision_id: int, db: DbDep, user: AlbumEditor):
    record = rd_album_import.revision_for_import(revision_id)
    album = rd_album_import.resolve_import_album(db, record)
    return {"id": album.id, "code": album.code}


@router.get(RD_IMPORT + "/{revision_id}/work-options")
def album_rd_work_options(aid: int, revision_id: int, db: DbDep, user: AlbumEditor):
    album = _active_album(db, aid)
    record, source = rd_album_import.source_snapshot(revision_id)
    return rd_album_import.work_options(db, album, record, source)


@router.post(RD_IMPORT + "/{revision_id}/work-types")
def album_rd_create_work(aid: int, revision_id: int, body: RdWorkIn, request: Request, db: DbDep, user: AlbumEditor):
    record, source = rd_album_import.source_snapshot(revision_id)
    lock_catalog(db)
    album = _active_album(db, aid)
    work, created = rd_album_import.create_work(db, album, record, source, body.table_id, body.name,
                                                counts_in_summary=body.counts_in_summary, manual_quantity=body.manual_quantity,
                                                auxiliary_source_id=body.auxiliary_source_id)
    result = {**rd_album_import.work_choice(work), "created": created}
    if created:
        write_audit(db, action="album_rd_work_type_create", user=user, request=request, entity="album",
                    entity_id=aid, detail={"revision_id": revision_id, "table_id": body.table_id, **result},
                    commit=False)
    db.commit()
    return result


@router.post(RD_IMPORT + "/{revision_id}/preview")
def album_rd_preview(aid: int, revision_id: int, options: rd_album_import.ImportOptions,
                     db: DbDep, user: AlbumEditor):
    album = _active_album(db, aid)
    record, source = rd_album_import.source_snapshot(revision_id)
    return rd_album_import.prepare(db, album, record, source, options)


def sanitize_bridge_options(suggested: dict, work_opts: dict, valid_location_ids: set[int]) -> dict:
    """Оставляет в предложении ИИ только реальные ID работ, локаций и источников из снимка альбома."""
    work_ids = {w["id"] for w in work_opts.get("works", []) if isinstance(w, dict) and isinstance(w.get("id"), int)}
    allowed_by_source = {}
    for item in work_opts.get("sources", []):
        if isinstance(item, dict) and isinstance(item.get("id"), int) and item["id"] > 0:
            allowed_by_source[item["id"]] = {wid for wid in item.get("work_ids", [])
                                             if isinstance(wid, int) and not isinstance(wid, bool)}

    def pick_work(value):
        return value if isinstance(value, int) and not isinstance(value, bool) and value in work_ids else None

    location = suggested.get("default_location_id")
    if not (isinstance(location, int) and not isinstance(location, bool) and location in valid_location_ids):
        location = None
    bindings = {}
    raw_bindings = suggested.get("work_bindings")
    if isinstance(raw_bindings, dict):
        for key, values in raw_bindings.items():
            if not isinstance(values, list):
                continue
            try:
                source_id = int(key)
            except (TypeError, ValueError):
                continue
            if source_id not in allowed_by_source or str(source_id) in bindings:
                continue
            clean = []
            for value in values:
                if isinstance(value, int) and not isinstance(value, bool) and value in allowed_by_source[source_id] and value not in clean:
                    clean.append(value)
            if clean:
                bindings[str(source_id)] = clean[:30]

    cleaned = {
        "concrete_work_id": pick_work(suggested.get("concrete_work_id")),
        "rebar_work_id": pick_work(suggested.get("rebar_work_id")),
        "default_location_id": location,
        "work_bindings": bindings,
    }
    validated = rd_album_import.ImportOptions.model_validate(cleaned)
    dumped = validated.model_dump(mode="json")
    return {key: dumped[key] for key in cleaned}


def _proposal_out(row: AiBridgeProposal) -> dict:
    payload = row.payload or {}
    return {
        "id": row.id,
        "status": row.status,
        "album_id": row.album_id,
        "revision_id": row.revision_id,
        "summary": row.summary or payload.get("summary") or "",
        "suggested_options": payload.get("suggested_options") or {},
        "notes": payload.get("notes") or [],
        "source_tag": row.source_tag,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _run_tree_ai_proposal(proposal_id: int, aid: int, revision_id: int, settings_data: dict) -> None:
    """Background job: asks the bridge for tree-import options and stores the draft or failure."""
    from ..rd import bridge_client

    bridge_settings = bridge_client.BridgeSettings.model_validate(settings_data)
    db = SessionLocal()
    try:
        row = db.get(AiBridgeProposal, proposal_id)
        if row is None:
            return
        try:
            album = _active_album(db, aid)
            record, source = rd_album_import.source_snapshot(revision_id)
            work_opts = rd_album_import.work_options(db, album, record, source)
            locations = list(db.scalars(select(WorkLocation).where(
                WorkLocation.site_id == album.site_id, WorkLocation.is_active.is_(True)
            ).order_by(WorkLocation.sort_order, WorkLocation.id)))
            location_items = [{"id": loc.id, "name": loc.name, "code": loc.code} for loc in locations]
            tables_context = [
                {"id": t["id"], "sheet_no": t["sheet_no"], "kind": t["kind"], "title": t.get("title") or ""}
                for t in record.get("tables", [])
            ]
            payload = jsonable_encoder({
                "album": {"id": album.id, "code": album.code, "name": getattr(album, "name", None)},
                "revision_id": revision_id,
                "tables": tables_context,
                "sources": work_opts["sources"],
                "works": work_opts["works"],
                "current_options": work_opts["options"],
                "locations": location_items,
            })
            answer = bridge_client.propose_tree_import(bridge_settings, payload)
            raw_notes = answer.get("notes") if isinstance(answer.get("notes"), list) else []
            stored_payload = {
                "summary": str(answer.get("summary") or "Предложение ИИ сформировано")[:4000],
                "suggested_options": sanitize_bridge_options(
                    answer.get("suggested_options") or {}, work_opts, {loc.id for loc in locations}
                ),
                "notes": [note[:1000] for note in raw_notes if isinstance(note, str)][:50],
            }
            row.status = "draft"
            row.payload = stored_payload
            row.summary = stored_payload["summary"]
        except Exception as exc:
            message = f"ИИ-агент не смог подготовить предложение: {exc}"
            row.status = "failed"
            row.summary = message[:1000]
            row.payload = {"summary": row.summary, "suggested_options": {}, "notes": []}
        db.commit()
    finally:
        db.close()


@router.post(RD_IMPORT + "/{revision_id}/ai-proposal", status_code=status.HTTP_202_ACCEPTED)
def album_rd_ai_proposal(aid: int, revision_id: int, request: Request, background: BackgroundTasks,
                         db: DbDep, user: AlbumEditor):
    from ..rd import bridge_client, repository as rd_repo

    album = _active_album(db, aid)
    path = rd_repo.root()
    rd_repo.initialize(path)
    with rd_repo.connection(path) as store:
        bridge_settings = bridge_client.BridgeSettings.model_validate(rd_repo.bridge_settings(store))
    if not bridge_settings.enabled or not bridge_settings.complete:
        raise HTTPException(503, "ИИ-мост отключён или не настроен администратором.")
    rd_album_import.source_snapshot(revision_id)  # проверяет существование и готовность ревизии (404/409)

    row = AiBridgeProposal(kind="tree_import", album_id=aid, revision_id=revision_id, status="pending",
                           payload={"summary": "ИИ-агент анализирует ведомости альбома...", "suggested_options": {}, "notes": []},
                           summary="ИИ-агент формирует предложение (обычно 2–10 минут). Можно продолжать работу.",
                           source_tag="ИИ-агент")
    db.add(row)
    db.flush()
    write_audit(db, action="ai_bridge_proposal", user=user, request=request, entity="album",
                entity_id=aid, detail={"proposal_id": row.id, "revision_id": revision_id}, commit=False)
    db.commit()
    db.refresh(row)
    background.add_task(_run_tree_ai_proposal, row.id, album.id, revision_id, bridge_settings.model_dump(mode="json"))
    return _proposal_out(row)


@router.get(RD_IMPORT + "/ai-proposals")
def album_rd_ai_proposals(aid: int, db: DbDep, user: AlbumEditor):
    _active_album(db, aid)
    rows = db.scalars(select(AiBridgeProposal).where(AiBridgeProposal.album_id == aid)
                      .order_by(AiBridgeProposal.id.desc()).limit(50))
    return [_proposal_out(row) for row in rows]


@router.post("/work-places/ai-proposals/{proposal_id}/dismiss")
def dismiss_ai_proposal(proposal_id: int, request: Request, db: DbDep, user: AlbumEditor):
    row = get_or_404(db, AiBridgeProposal, proposal_id, "Предложение ИИ")
    _active_album(db, row.album_id)
    row.status = "dismissed"
    write_audit(db, action="ai_bridge_proposal_dismiss", user=user, request=request, entity="album",
                entity_id=row.album_id, detail={"proposal_id": row.id}, commit=False)
    db.commit()
    db.refresh(row)
    return _proposal_out(row)


@router.post(RD_IMPORT + "/{revision_id}/apply")
def album_rd_apply(aid: int, revision_id: int, body: rd_album_import.ConfirmImport,
                   request: Request, db: DbDep, user: AlbumEditor):
    record, source = rd_album_import.source_snapshot(revision_id)
    lock_catalog(db)
    album = _active_album(db, aid)
    options = rd_album_import.ImportOptions.model_validate(body.model_dump(exclude={"token"}))
    preview = rd_album_import.prepare(db, album, record, source, options)
    if preview["already_applied"]:
        return {"already_applied": True, "counts": {}}
    if not preview["can_apply"] or preview["token"] != body.token:
        raise HTTPException(409, "Данные ведомости изменились. Сформируйте предпросмотр ещё раз")
    prior = db.get(AlbumRdPublication, aid)
    previous_manual = prior.options.get("manual_quantities", {}) if prior else {}
    previous_auxiliary = prior.options.get("auxiliary_work_rules", {}) if prior else {}
    rd_album_import.apply(db, album, record, options, preview)
    write_audit(db, action="album_rd_import", user=user, request=request, entity="album", entity_id=aid,
                detail={"cipher": record["cipher_norm"], "revision": record["revision"],
                        "file_sha256": record["file_sha256"], "counts": preview["counts"],
                        "manual_quantities_before": previous_manual,
                        "manual_quantities_after": rd_album_import.manual_json(
                            rd_album_import.normalized_manual(options, db.get(AlbumRdPublication, aid), record)),
                        "auxiliary_work_rules_before": previous_auxiliary,
                        "auxiliary_work_rules_after": db.get(AlbumRdPublication, aid).options["auxiliary_work_rules"],
                        "changes": [r for r in preview["rows"] if r["action"] != "skip"]}, commit=False)
    db.commit()
    return {"already_applied": False, "counts": preview["counts"]}


class ConstructionIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    designation: str = Field(min_length=1, max_length=64)
    is_group: bool = False
    member_ids: list[int] = Field(default_factory=list, max_length=1000)
    construction_type_id: int | None = None
    location_id: int | None = None


@router.get("/work-places/constructions")
def list_album_constructions(album_id: int, db: DbDep, user=Depends(current_user),
                             construction_type_id: int | None = None,
                             family_key: str | None = None):
    get_or_404(db, DrawingAlbum, album_id, "Альбом РД")
    items = album_constructions.choices(db, album_id=album_id)
    if construction_type_id is not None:
        items = [i for i in items if i.get("construction_type_id") == construction_type_id]
    if family_key:
        items = [i for i in items if (i.get("family_key") or "").casefold() == family_key.casefold()]
    return {"items": items}


class ConstructionTypePatch(BaseModel):
    construction_type_id: int | None = None
    location_id: int | None = None
    family_key: str | None = None


@router.patch("/work-places/constructions/{cid}")
def patch_construction(cid: int, payload: ConstructionTypePatch, request: Request, db: DbDep,
                       user=Depends(require_roles(*EDIT_REF_ROLES))):
    """Ручная переклассификация конструкции и уточнение места/семейства."""
    from ..models import ConstructionType
    row = get_or_404(db, AlbumConstruction, cid, "Конструкция")
    changes = payload.model_dump(exclude_unset=True)
    if "construction_type_id" in changes and changes["construction_type_id"] is not None:
        ctype = db.get(ConstructionType, changes["construction_type_id"])
        if ctype is None:
            raise HTTPException(422, "Тип конструкции не найден")
    if "location_id" in changes and changes["location_id"] is not None:
        loc = db.get(WorkLocation, changes["location_id"])
        if loc is None:
            raise HTTPException(422, "Место работ не найдено")
    for key, value in changes.items():
        if hasattr(row, key):
            setattr(row, key, value)
    db.commit()
    db.refresh(row)
    write_audit(db, action="album_construction_patch", user=user, request=request,
                entity="album", entity_id=row.album_id,
                detail={"construction_id": cid, **changes}, commit=False)
    db.commit()
    items = [i for i in album_constructions.choices(db, album_id=row.album_id) if i["id"] == cid]
    return items[0] if items else album_constructions.brief(row)


@router.patch("/constructions/{cid}", include_in_schema=False)
def patch_construction_short(cid: int, payload: ConstructionTypePatch, request: Request, db: DbDep,
                             user=Depends(require_roles(*EDIT_REF_ROLES))):
    return patch_construction(cid, payload, request, db, user)


@router.post("/work-places/albums/{aid}/constructions", status_code=201)
def create_construction(aid: int, payload: ConstructionIn, request: Request, db: DbDep, user: AlbumEditor):
    lock_catalog(db)
    row = album_constructions.save(db, _active_album(db, aid), payload)
    write_audit(db, action="album_construction_create", user=user, request=request,
                entity="album", entity_id=aid, detail={"construction_id": row.id, **payload.model_dump()},
                commit=False)
    db.commit()
    return album_constructions.brief(row)


@router.put("/work-places/albums/{aid}/constructions/{cid}")
def update_construction(aid: int, cid: int, payload: ConstructionIn, request: Request, db: DbDep,
                        user: AlbumEditor):
    lock_catalog(db)
    album = _active_album(db, aid)
    row = album_constructions.resolve(db, cid, aid, groups=True)
    album_constructions.save(db, album, payload, row)
    write_audit(db, action="album_construction_update", user=user, request=request,
                entity="album", entity_id=aid, detail={"construction_id": cid, **payload.model_dump()},
                commit=False)
    db.commit()
    return album_constructions.brief(row)


@router.delete("/work-places/albums/{aid}/constructions/{cid}")
def delete_construction(aid: int, cid: int, request: Request, db: DbDep, user: AlbumEditor):
    lock_catalog(db)
    _active_album(db, aid)
    row = album_constructions.resolve(db, cid, aid, groups=True)
    from ..models import WorkbookCatalogLink
    usage = [model.construction_id for model in (AlbumWorkItem, AlbumMaterialItem, WorkFact,
                                                  ShiftWorkItem, ShiftMaterialItem, WorkbookCatalogLink)]
    if any(db.scalar(select(column).where(column == cid).limit(1))
           for column in [*usage, AlbumConstructionMember.member_id]):
        raise HTTPException(409, "Конструкция уже входит в группу или используется в ведомости либо отчёте")
    db.delete(row)
    write_audit(db, action="album_construction_delete", user=user, request=request,
                entity="album", entity_id=aid, detail={"construction_id": cid}, commit=False)
    db.commit()
    return {"ok": True}


@router.get(ALBUM_IMPORT + "/template")
def album_import_template(aid: int, db: DbDep, user: AlbumEditor):
    _active_album(db, aid)
    return Response(album_import.template(),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="album-import.xlsx"'})


@router.post(ALBUM_IMPORT + "/preview")
def preview_album_import(aid: int, db: DbDep, user: AlbumEditor, file: UploadFile = File(...),
                         update: bool = False):
    preview = album_import.prepare(db, _active_album(db, aid), album_import.read_upload(file), update)
    return {**preview, "row_count": len(preview["rows"]), "issue_count": len(preview["issues"]),
            "rows": preview["rows"][:200], "issues": preview["issues"][:200]}


@router.post(ALBUM_IMPORT + "/apply")
def apply_album_import(aid: int, token: str, request: Request, db: DbDep, user: AlbumEditor,
                       file: UploadFile = File(...), update: bool = False):
    raw = album_import.read_upload(file)
    lock_catalog(db)
    album = _active_album(db, aid)
    preview = album_import.prepare(db, album, raw, update)
    if token != preview["token"]:
        raise HTTPException(409, "Файл или данные изменились. Повторите предпросмотр.")
    if preview["review_only"]:
        raise HTTPException(409, "Объёмы работ в альбоме взяты из РД. Эту книгу можно только сверить в предпросмотре.")
    if not preview["can_apply"]:
        raise HTTPException(422, "Исправьте ошибки в книге")
    album_import.apply(db, album, preview)
    write_audit(db, action="album_import", user=user, request=request, entity="album",
                entity_id=aid, detail={"filename": PurePosixPath(
                    (file.filename or "").replace(chr(92), "/")).name[:255],
                    **preview["counts"]}, commit=False)
    db.commit()
    return preview["counts"]


def _plan_reference(db, kind, model, ref_id, draft, scope_id, label):
    if (ref_id is None) == (draft is None):
        raise HTTPException(422, "Выберите позицию справочника или заполните поля новой позиции")
    if draft is None:
        return get_or_404(db, model, ref_id, label)
    if scope_id is None:
        raise HTTPException(422, "Укажите конструкцию или группу для новой позиции")
    name, code = draft.name.strip(), (draft.code or "").strip()
    unit = get_or_404(db, Unit, draft.unit_id, "Единица измерения")
    if not name or not unit.is_active:
        raise HTTPException(422, "Укажите наименование и активную единицу измерения")
    name_key = material_identity if kind == "materials" else normalize
    if any(name_key(n) == name_key(name) or (code and normalize(c) == normalize(code))
           for n, c in db.execute(select(model.name, model.code))):
        raise HTTPException(409, "Такое наименование или код уже есть. Выберите позицию из справочника.")
    return new_reference(db, kind, name, unit.id, code or None)


class MaterialPlanIn(BaseModel):
    item_id: int | None = None
    construction_id: int | None = None
    material_id: int | None = None
    reference: AlbumReferenceIn | None = None
    planned_quantity: float = Field(ge=0, allow_inf_nan=False)
    note: str | None = Field(default=None, max_length=2000)


class SpecialtyPlanIn(BaseModel):
    kind: Literal["concrete", "rebar", "detail"]
    construction_id: int | None = None
    construction: ConstructionIn | None = None
    name: str | None = Field(default=None, max_length=200)
    grade: str | None = Field(default=None, max_length=16)
    diameter: float | None = Field(default=None, gt=0, le=100, allow_inf_nan=False)
    quantity: float | None = Field(default=None, gt=0, allow_inf_nan=False)


@router.post("/work-places/albums/{aid}/specialty-plan", status_code=201)
def create_specialty_plan(aid: int, payload: SpecialtyPlanIn, request: Request,
                          db: DbDep, user: AlbumEditor):
    """Save a construction and its material plan in one transaction."""
    from ..models import WorkbookCatalogLink
    from ..services.rebar import ensure_rebar_material
    from ..services.album_specialty_plan import unit_factor
    lock_catalog(db)
    album = _active_album(db, aid)
    if (payload.construction_id is None) == (payload.construction is None):
        raise HTTPException(422, "Выберите существующую или добавьте новую конструкцию")
    if payload.construction and payload.construction.is_group:
        raise HTTPException(422, "Выберите отдельную конструкцию")
    node = (album_constructions.save(db, album, payload.construction) if payload.construction
            else album_constructions.resolve(db, payload.construction_id, aid))
    if payload.quantity is None:
        if not payload.construction:
            raise HTTPException(422, "Укажите проектное количество материала")
    else:
        grade = (payload.grade or "").strip().upper()
        detail = (payload.name or "").strip()
        kind = None
        specialty = "concrete" if payload.kind == "concrete" else "rebar"
        if specialty == "concrete":
            if not grade:
                raise HTTPException(422, "Укажите марку бетона")
            name, unit_name = f"Бетон {grade}", "м3"
        elif payload.kind == "rebar":
            if not grade or payload.diameter is None:
                raise HTTPException(422, "Укажите класс и диаметр арматуры")
            grade = grade.replace("A", "А")
            kind = ensure_rebar_material(db, payload.diameter, grade)
            name, unit_name = kind.name, "кг"
        else:
            if not detail:
                raise HTTPException(422, "Укажите наименование или обозначение детали")
            name, unit_name = f"Арматурная деталь {detail}", "кг"
        candidates = [m for m in db.scalars(select(Material).order_by(Material.id))
                      if material_identity(m.name) == material_identity(name)]
        obj = next((m for m in candidates if m.is_active and unit_factor(m.unit, specialty) == 1), None)
        if obj is None and candidates:
            raise HTTPException(409, "Материал уже есть в справочнике. Проверьте его активность и единицу измерения.")
        if obj is None:
            unit = db.scalar(select(Unit).where(Unit.name == unit_name))
            if unit is None:
                unit = Unit(name=unit_name)
                db.add(unit)
                db.flush()
            obj = new_reference(db, "materials", name, unit.id)
        if kind:
            if obj.material_type_id and obj.material_type_id != kind.id:
                raise HTTPException(409, "У материала в справочнике указан другой тип арматуры")
            obj.material_type_id = kind.id
        book_stream = "concrete_plan" if specialty == "concrete" else "rebar_plan"
        in_history = db.scalar(select(WorkbookCatalogLink.row_id).join(ExcelHistoryRow,
            ExcelHistoryRow.id == WorkbookCatalogLink.row_id).where(
            WorkbookCatalogLink.construction_id == node.id, WorkbookCatalogLink.material_id == obj.id,
            ExcelHistoryRow.is_excluded.is_not(True), ExcelHistoryRow.stream == book_stream).limit(1))
        in_plan = db.scalar(select(AlbumMaterialItem.id).where(AlbumMaterialItem.album_id == aid,
            AlbumMaterialItem.construction_id == node.id, AlbumMaterialItem.material_id == obj.id))
        if in_history or in_plan:
            raise HTTPException(409, "Материал уже есть в проекте этой конструкции. Проверьте позиции альбома РД.")
        db.add(AlbumMaterialItem(album_id=aid, construction_id=node.id, material_id=obj.id,
                                 unit_id=obj.unit_id, planned_quantity=payload.quantity))
    write_audit(db, action="album_specialty_plan_create", user=user, request=request, entity="album",
                entity_id=aid, detail={**payload.model_dump(), "construction_id": node.id}, commit=False)
    db.commit()
    return album_constructions.brief(node)


@router.put("/work-places/albums/{aid}/materials")
def put_album_material(aid: int, payload: MaterialPlanIn, request: Request, db: DbDep, user: AlbumEditor):
    lock_catalog(db)
    _active_album(db, aid)
    album_constructions.resolve(db, payload.construction_id, aid, groups=True)
    if payload.item_id is not None and payload.reference is not None:
        raise HTTPException(422, "Новую позицию добавляют отдельной строкой")
    obj = _plan_reference(db, "materials", Material, payload.material_id, payload.reference,
                          payload.construction_id, "Материал")
    if not obj.is_active or not obj.unit_id:
        raise HTTPException(422, "Выберите активный материал с единицей измерения")
    match = db.scalar(select(AlbumMaterialItem).where(AlbumMaterialItem.album_id == aid,
        AlbumMaterialItem.material_id == obj.id, AlbumMaterialItem.construction_id == payload.construction_id))
    item = match
    if payload.item_id is not None:
        item = db.get(AlbumMaterialItem, payload.item_id)
        if not item or item.album_id != aid or item.material_id != obj.id:
            raise HTTPException(404, "Позиция материала не найдена в альбоме")
        if match and match.id != item.id:
            raise HTTPException(409, "Материал уже внесён для этой конструкции или группы")
    if item and item.unit_id != obj.unit_id:
        raise HTTPException(409, "Единица изменилась в справочнике. Проверьте объём перед заменой позиции.")
    if item is None:
        item = AlbumMaterialItem(album_id=aid, material_id=obj.id, unit_id=obj.unit_id)
        db.add(item)
    item.construction_id = payload.construction_id
    item.planned_quantity = payload.planned_quantity
    item.note = payload.note
    write_audit(db, action="album_material_save", user=user, request=request, entity="album",
                entity_id=aid, detail={**payload.model_dump(), "material_id": obj.id}, commit=False)
    db.commit()
    return _album_materials(db, aid)


@router.delete("/work-places/albums/{aid}/materials/{mid}")
def delete_album_material(aid: int, mid: int, request: Request, db: DbDep, user: AlbumEditor,
                          construction_id: int | None = None):
    lock_catalog(db)
    _active_album(db, aid)
    item = db.scalar(select(AlbumMaterialItem).where(AlbumMaterialItem.album_id == aid,
        AlbumMaterialItem.material_id == mid, AlbumMaterialItem.construction_id == construction_id))
    if not item:
        raise HTTPException(404, "Материал отсутствует в альбоме")
    forget_rows(db.get(AlbumRdPublication, aid), "materials", {item.id})
    db.delete(item)
    write_audit(db, action="album_material_delete", user=user, request=request, entity="album",
                entity_id=aid, detail={"material_id": mid}, commit=False)
    db.commit()
    return {"ok": True}


@router.post("/work-places/albums/{aid}/boq", status_code=status.HTTP_201_CREATED)
def add_boq_item(aid: int, payload: AlbumWorkCreate, request: Request, db: DbDep,
                 admin=Depends(require_roles(*EDIT_REF_ROLES))):
    lock_catalog(db)
    _active_album(db, aid)
    album_constructions.resolve(db, payload.construction_id, aid)
    wt = _plan_reference(db, "works", WorkType, payload.work_type_id, payload.reference,
                         payload.construction_id, "Вид работы")
    if payload.reference is not None and (not payload.is_active or payload.unit_id not in (None, wt.unit_id)):
        raise HTTPException(422, "Новый вид работ требует активной строки с той же единицей измерения")
    dup = db.scalar(select(AlbumWorkItem).where(
        AlbumWorkItem.album_id == aid, AlbumWorkItem.work_type_id == wt.id,
        AlbumWorkItem.construction_id == payload.construction_id))
    if dup:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Вид работы «{wt.name}» уже есть для этой конструкции или без привязки")
    if payload.unit_id:
        get_or_404(db, Unit, payload.unit_id, "Единица измерения")
    it = AlbumWorkItem(album_id=aid, work_type_id=wt.id, construction_id=payload.construction_id,
                       unit_id=payload.unit_id or wt.unit_id,
                       planned_volume=payload.planned_volume, note=payload.note,
                       sort_order=payload.sort_order, is_active=payload.is_active,
                       location_id=payload.location_id)
    db.add(it)
    db.flush()
    write_audit(db, action="album_boq_create", user=admin, request=request,
                entity="album_work_item", entity_id=it.id,
                detail={"album_id": aid, "work_type_id": it.work_type_id,
                        "planned_volume": it.planned_volume,
                        "new_reference": payload.reference is not None}, commit=False)
    db.commit()
    return _boq_item_dict(it, db)


@router.patch("/work-places/album-work-items/{iid}")
def update_boq_item(iid: int, payload: AlbumWorkItemIn, request: Request, db: DbDep,
                    admin=Depends(require_roles(*EDIT_REF_ROLES))):
    lock_catalog(db)
    it = get_or_404(db, AlbumWorkItem, iid, "Позиция ведомости")
    _active_album(db, it.album_id)
    target = payload.construction_id if "construction_id" in payload.model_fields_set else it.construction_id
    album_constructions.resolve(db, target, it.album_id)
    if it.rd_sheet_sources and (
        payload.work_type_id != it.work_type_id or target != it.construction_id
        or (payload.unit_id or it.work_type.unit_id) != (it.unit_id or it.work_type.unit_id)
        or Decimal(str(payload.planned_volume)) < sum(Decimal(source["quantity"]) for source in it.rd_sheet_sources)
    ):
        raise HTTPException(409, "Позиция связана с листами РД: сохраните вид работы, конструкцию, единицу и объём по листам")
    if payload.work_type_id != it.work_type_id or target != it.construction_id:
        dup = db.scalar(select(AlbumWorkItem).where(
            AlbumWorkItem.album_id == it.album_id,
            AlbumWorkItem.work_type_id == payload.work_type_id,
            AlbumWorkItem.construction_id == target,
            AlbumWorkItem.id != iid))
        if dup:
            raise HTTPException(status.HTTP_409_CONFLICT,
                                "Такой вид работы уже есть в ведомости этого альбома")
    before = {"work_type_id": it.work_type_id, "planned_volume": it.planned_volume,
              "note": it.note}
    it.work_type_id = payload.work_type_id
    it.construction_id = target
    it.unit_id = payload.unit_id
    it.planned_volume = payload.planned_volume
    it.note = payload.note
    it.sort_order = payload.sort_order
    it.is_active = payload.is_active
    if "location_id" in payload.model_fields_set:
        it.location_id = payload.location_id
    db.commit()
    db.refresh(it)
    write_audit(db, action="album_boq_update", user=admin, request=request,
                entity="album_work_item", entity_id=iid,
                detail={"before": before,
                        "after": {"work_type_id": it.work_type_id,
                                  "planned_volume": it.planned_volume}})
    return _boq_item_dict(it, db)


def _delete_boq_items(db, aid, ids, request, user):
    from ..services.album_accounting import complete_album

    _active_album(db, aid)
    items = list(db.scalars(select(AlbumWorkItem).where(
        AlbumWorkItem.album_id == aid, AlbumWorkItem.id.in_(ids))))
    if len(items) != len(ids):
        raise HTTPException(409, "Ведомость изменилась. Обновите альбом и повторите попытку.")
    works = [_boq_item_dict(item, db) for item in items]
    complete_album(db, aid, works, [])
    if any(row.get("read_only") and row["id"] in ids for row in works):
        raise HTTPException(409, "Объём этой позиции взят из Excel. Исправьте исходную строку.")

    publication = db.get(AlbumRdPublication, aid)
    if publication:
        rd_album_import.remember_removed_works(publication, items)
        forget_rows(publication, "works", ids)
    for item in items:
        write_audit(db, action="album_boq_delete", user=user, request=request,
                    entity="album_work_item", entity_id=item.id,
                    detail={"album_id": aid, "work_type_id": item.work_type_id,
                            "construction_id": item.construction_id, "planned_volume": item.planned_volume},
                    commit=False)
        db.delete(item)
    db.commit()


class RemoveBoqItems(BaseModel):
    item_ids: set[Annotated[int, Field(gt=0)]] = Field(min_length=1, max_length=5000)


@router.post("/work-places/albums/{aid}/boq/remove")
def remove_album_boq_items(aid: int, payload: RemoveBoqItems, request: Request, db: DbDep, user: AlbumEditor):
    lock_catalog(db)
    _delete_boq_items(db, aid, payload.item_ids, request, user)
    return {"ok": True, "deleted": sorted(payload.item_ids)}


@router.delete("/work-places/album-work-items/{iid}")
def delete_boq_item(iid: int, request: Request, db: DbDep, user: AlbumEditor):
    lock_catalog(db)
    it = get_or_404(db, AlbumWorkItem, iid, "Позиция ведомости")
    _delete_boq_items(db, it.album_id, {iid}, request, user)
    return {"ok": True, "deleted": iid}


# Источники позиций (канонические пути из ТЗ + алиасы /work-places/...)
def _work_item_sources_payload(work_item_id: int, db):
    item = get_or_404(db, AlbumWorkItem, work_item_id, "Позиция работы")
    from ..services.quantity_sources import get_item_sources
    return get_item_sources(db, item)


def _material_item_sources_payload(material_item_id: int, db):
    item = get_or_404(db, AlbumMaterialItem, material_item_id, "Позиция материала")
    from ..services.quantity_sources import get_item_sources
    return get_item_sources(db, item)


@router.get("/work-items/{work_item_id}/sources")
@router.get("/work-places/work-items/{work_item_id}/sources")
def work_item_sources(work_item_id: int, db: DbDep, user=Depends(current_user)):
    """Источники плановой работы (quantity_sources)."""
    return _work_item_sources_payload(work_item_id, db)


@router.get("/material-items/{material_item_id}/sources")
@router.get("/work-places/material-items/{material_item_id}/sources")
def material_item_sources(material_item_id: int, db: DbDep, user=Depends(current_user)):
    """Источники планового материала (quantity_sources)."""
    return _material_item_sources_payload(material_item_id, db)
