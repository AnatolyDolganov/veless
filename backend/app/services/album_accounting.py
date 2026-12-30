"""Group design quantities and execution on the album card by shared reference, construction and unit."""
from collections import defaultdict
from types import SimpleNamespace

from sqlalchemy import func, or_, select
from ..models import (AlbumRdPublication, AlbumConstruction, AlbumWorkItem, ConstructionType, DrawingAlbum,
                      Material, Section, WorkFact, WorkLocation, WorkType, WorkTypeCategory)
from .album_constructions import brief
from .album_pdf_plan import row_ids
from .album_progress import display_unit
from .album_specialty_plan import unit_factor
from .work_location import zone_branch, location_label
from .excel_history import workbook_entries
from .material_accounting import material_usage
from .rebar import rebar_install_details


def complete_album(db, album_id, works, materials=None, *, normalize_detail_weights=False):
    nodes = {n.id: brief(n) for n in db.scalars(select(AlbumConstruction).where(AlbumConstruction.album_id == album_id))}
    refs = {m.id: m for m in db.scalars(select(Material))} if materials is not None else {}
    work_types = {w.id: w for w in db.scalars(select(WorkType))}
    plans = {"works": defaultdict(float), "materials": defaultdict(float)}
    actual = {"works": defaultdict(float), "materials": defaultdict(float)}
    streams = ("rebar_install", "concrete_fact", "rebar_shop")
    if db.get(AlbumRdPublication, album_id) is None:
        streams += ("rebar_plan", "concrete_plan")
    for _, r in workbook_entries(db, streams, album_id=album_id):
        if not r.catalog:
            continue
        unit = "м3" if r.stream.startswith("concrete") else "кг"
        for kind, ref in (("works", r.catalog.work_type_id), ("materials", r.catalog.material_id)):
            if not ref or (kind == "materials" and materials is None):
                continue
            key = ref, r.catalog.construction_id, display_unit(unit) if kind == "works" else unit
            if r.stream.endswith("_plan") and r.details["plan"] is not None:
                plans[kind][key] += r.amount
            elif kind == "works" and r.record_date:
                actual[kind][key] += r.amount
    weights = {}
    rd_units = {}
    if normalize_detail_weights:
        # The parent fact may carry kg or a historic value in tonnes.
        # Use the recorded details, with the same deduplication as the mounting register.
        details = rebar_install_details().c
        weights = dict(db.execute(select(details.fact_id, func.sum(details.weight))
                                  .join(WorkFact, WorkFact.id == details.fact_id)
                                  .where(WorkFact.album_id == album_id)
                                  .group_by(details.fact_id)).all())
        rd_units = {(r["work_type_id"], r["construction_id"]): r["unit"]
                    for r in works if r["is_active"]}
        for ref, construction, unit in plans["works"]:
            rd_units[ref, construction] = unit
    for f in db.scalars(select(WorkFact).where(WorkFact.album_id == album_id)):
        if f.work_type:
            unit = display_unit(f.work_type.unit.name) if f.work_type.unit else None
            amount = f.volume
            if f.id in weights:
                target = rd_units.get((f.work_type_id, f.construction_id), unit)
                factor = unit_factor(SimpleNamespace(name=target), "rebar")
                unit, amount = (target, weights[f.id] / factor) if factor else ("кг", weights[f.id])
            actual["works"][f.work_type_id, f.construction_id, unit] += amount
    if materials is not None:
        for m in material_usage(db, album_id=album_id):
            actual["materials"][m["material_id"] or m["name"] or m["kind"], m["construction_id"], m["unit"]] += m["quantity"]
    for kind, rows, ref_col, plan_col, done_col in (
        ("works", works, "work_type_id", "planned_volume", "fact_volume"),
        ("materials", materials, "material_id", "planned_quantity", "used_quantity"),
    ):
        if rows is None:
            continue
        existing = {(r[ref_col], r["construction_id"], display_unit(r["unit"]) if kind == "works"
                     else r["unit"]): r for r in rows}
        initial_keys = set(existing)
        for key in dict.fromkeys([*plans[kind], *actual[kind]]):
            ref, cid, unit = key
            row = existing.get(key)
            if row is None:
                obj = (work_types if kind == "works" else refs).get(ref)
                name = obj.name if obj else str(ref)
                row = {ref_col: ref if obj else None, "id": f"{kind}:{ref}:{cid}:{unit}", "read_only": True,
                       "code": obj.code if obj else None, "work_type_code": obj.code if obj else None,
                       "album_id": album_id, "construction_id": cid, "construction": nodes.get(cid),
                       "unit": unit, "work_type" if kind == "works" else "name": name,
                       plan_col: None, "is_active": True}
                if kind == "works":
                    row["origin"] = "excel"
                rows.append(row)
            if kind == "works" and row.get("origin") == "excel":
                row["read_only"] = True
            if key in plans[kind]:
                if kind == "works" and key in initial_keys:
                    # Real AlbumWorkItem (PDF/manual or already migrated Excel): its
                    # planned_volume is authoritative and overlapping Excel is not summed.
                    if row.get("origin") == "excel":
                        row["note"] = row.get("note") or "Проект по подтверждённой книге"
                else:
                    row[plan_col] = round(plans[kind][key], 3)
                    row["note"] = "Проект по подтверждённой книге"
                    row["read_only"] = True
            row[done_col] = round(actual[kind][key], 3)
            if kind == "works":
                row["percent"] = round(100 * row[done_col] / row[plan_col], 1) if row[plan_col] else None


def rd_work_rows(db, *, album_id=None, section_id=None, zone_id=None, construction_type_id=None, category_id=None, q=None):
    """Reconcile each album's design and cumulative actuals using its catalog identities."""
    query = select(DrawingAlbum)
    if album_id:
        query = query.where(DrawingAlbum.id == int(album_id))
    if section_id:
        query = query.where(DrawingAlbum.section_id == int(section_id))
    if zone_id:
        query = query.where(DrawingAlbum.section.has(Section.zone_id.in_(zone_branch(db, int(zone_id)))))
    work_types = {wt.id: wt for wt in db.scalars(select(WorkType))}
    categories = {c.id: c for c in db.scalars(select(WorkTypeCategory))}
    ctype_names = {ct.id: ct.name for ct in db.scalars(select(ConstructionType))}
    out = []
    for album in db.scalars(query.order_by(DrawingAlbum.code, DrawingAlbum.id)):
        publication = db.get(AlbumRdPublication, album.id)
        items = select(AlbumWorkItem).where(AlbumWorkItem.album_id == album.id)
        if publication:
            items = items.where(or_(AlbumWorkItem.id.in_(row_ids(publication)["works"]),
                                   AlbumWorkItem.origin == "excel"))
        item_list = list(db.scalars(items))
        loc_ids = {item.location_id for item in item_list if item.location_id}
        locs = {loc.id: loc for loc in db.scalars(select(WorkLocation).where(WorkLocation.id.in_(loc_ids)))} if loc_ids else {}
        works = []
        for item in item_list:
            unit = item.unit or item.work_type.unit
            work_type = item.work_type
            construction = item.construction
            category = work_type.category_ref if work_type else None
            works.append({
                "id": item.id, "work_type_id": item.work_type_id, "work_type": work_type.name if work_type else None,
                "unit": unit.name if unit else None, "construction_id": item.construction_id,
                "construction": brief(construction), "planned_volume": item.planned_volume,
                "fact_volume": 0, "is_active": item.is_active,
                "origin": getattr(item, "origin", None) or "pdf",
                "read_only": item.origin == "excel",
                "location_id": item.location_id,
                "location_label": location_label(locs.get(item.location_id)) if item.location_id and item.location_id in locs else None,
                "construction_type_id": construction.construction_type_id if construction else None,
                "construction_type": construction.construction_type.name if construction and construction.construction_type else None,
                "family_key": construction.family_key if construction else None,
                "work_type_category_id": category.id if category else (work_type.category_id if work_type else None),
                "work_type_category": category.name if category else None,
            })
        complete_album(db, album.id, works, normalize_detail_weights=True)
        for work in sorted(works, key=lambda r: (r["work_type"] or "", r["construction_id"] or 0, r["unit"] or "")):
            rd = work["planned_volume"] if work["is_active"] or work.get("read_only") else None
            actual = work["fact_volume"]
            if rd is None and not actual:
                continue
            wt = work_types.get(work["work_type_id"])
            cid_type = work.get("construction_type_id")
            if cid_type is None and work.get("construction_id"):
                node = db.get(AlbumConstruction, work["construction_id"])
                if node is not None:
                    cid_type = node.construction_type_id
            cat_id = work.get("work_type_category_id") or (wt.category_id if wt else None)
            cat_name = work.get("work_type_category") or (categories[cat_id].name if cat_id in categories else None)
            out.append({
                "album_id": album.id,
                "album": album.code,
                "section_id": album.section_id,
                "section": album.section.name if album.section else None,
                "work_item_id": work["id"] if isinstance(work["id"], int) else None,
                "work_type_id": work["work_type_id"],
                "construction_id": work.get("construction_id") or (work["construction"] or {}).get("id"),
                "construction": (work["construction"] or {}).get("designation"),
                "work_type": work["work_type"], "unit": display_unit(work["unit"]),
                "rd_volume": rd, "actual": actual,
                "remaining": round(rd - actual, 3) if rd is not None else None,
                "percent": round(actual / rd * 100, 1) if rd else None,
                "origin": work.get("origin", "pdf"),
                "location_id": work.get("location_id"),
                "location_label": work.get("location_label"),
                "construction_type_id": cid_type,
                "construction_type": work.get("construction_type") or ctype_names.get(cid_type),
                "family_key": work.get("family_key"),
                "work_type_category_id": cat_id,
                "work_type_category": cat_name,
            })
    if construction_type_id is not None and construction_type_id != "":
        ctype_int = int(construction_type_id)
        out = [row for row in out if row["construction_type_id"] == ctype_int]
    if category_id is not None and category_id != "":
        cat_int = int(category_id)
        out = [row for row in out if row["work_type_category_id"] == cat_int]
    if q:
        needle = str(q).strip().lower()
        if needle:
            out = [row for row in out if any(
                needle in str(val).lower()
                for val in (row["album"], row["work_type"], row["construction"], row["location_label"])
                if val
            )]
    return out
