"""Bind historical quantities to the same catalogs used for manual entry."""
from collections import defaultdict
import re

from sqlalchemy import select

from ..models import (AlbumConstruction, DrawingAlbum, ExcelHistoryRow, Material, RebarPosition,
                      Unit, WorkType, WorkbookCatalogLink)
from .catalog_identity import material_identity, steel_class
from .rebar import ensure_rebar_material
from .site_catalog import normalize


# The two customer books use e.g. «Колонна Км1» and «Км1» for the same designation.
# Strip only a recognized noun followed by a single explicit alphanumeric mark.
_MARK = re.compile(r"(?:колонна|стена|балка|плита|ригель|диафрагма|пилон)\s+([а-яёa-z]+[-–]?\d+[а-яёa-z\d.-]*)", re.I)


def construction_mark(label):
    match = _MARK.fullmatch(label.strip())
    return match.group(1) if match else label


def bind_rows(db):
    """Called inside the import transaction; also upgrades previously confirmed editions."""
    db.flush()
    rows = list(db.scalars(select(ExcelHistoryRow).where(~ExcelHistoryRow.catalog.has())
                           .order_by(ExcelHistoryRow.batch_id, ExcelHistoryRow.row_no)))
    if not rows:
        from .quantity_sources import migrate_excel_plans
        migrate_excel_plans(db)
        return
    albums = {a.id: a for a in db.scalars(select(DrawingAlbum))}
    nodes = {(n.album_id, n.designation_key): n for n in db.scalars(select(AlbumConstruction))}
    materials = {}
    for m in db.scalars(select(Material).order_by(Material.id)):
        materials.setdefault(material_identity(m.name), m)
    works = {normalize(w.name): w for w in db.scalars(select(WorkType))}
    units = {u.name: u for u in db.scalars(select(Unit))}
    positions = defaultdict(list)
    def poskey(aid, construct, element, pos, diameter, grade, length):
        return (aid, normalize(construct), normalize(element), normalize(pos), diameter,
                steel_class(grade), length)
    for p in db.scalars(select(RebarPosition).where(RebarPosition.source != "rd_pdf")):
        positions[poskey(p.album_id, p.construct, p.element, p.position_no, p.diameter, p.grade, p.length)].append(p)

    def add(obj):
        db.add(obj)
        db.flush([obj])
        return obj

    plans = {(r.batch_id, r.row_no): r for r in db.scalars(select(ExcelHistoryRow).where(
        ExcelHistoryRow.batch_id.in_({row.batch_id for row in rows}),
        ExcelHistoryRow.stream.in_(("concrete_plan", "rebar_plan"))))}
    types = {}
    for r in rows:
        plan = plans.get((r.batch_id, r.details.get("plan_row")))
        v = (plan if plan and plan.album_id == r.album_id else r).details
        steel = r.stream.startswith("rebar")
        mark = v["element" if steel else "position"]
        aid = r.album_id
        node = None
        designation = construction_mark(mark) if mark else ""
        if designation and len(designation) <= 64 and v.get("construct") and len(v["construct"]) <= 255:
            key = (aid, normalize(designation))
            if key not in nodes and (aid, normalize(mark)) in nodes:
                key = (aid, normalize(mark))
            if key not in nodes:
                nodes[key] = add(AlbumConstruction(album_id=aid, designation=designation, designation_key=key[1],
                                                   name=v["construct"]))
            node = nodes[key]

        grade = v.get("grade")
        mt = position = None
        if steel:
            key = (v["diameter"], grade)
            if key not in types:
                types[key] = ensure_rebar_material(db, *key, v.get("weight_per_meter")) if len(grade or "") <= 16 else None
            mt = types[key]
            k = poskey(aid, v["construct"], mark, v["position"], *key, v["length"])
            candidates = positions[k]
            if not candidates and all(len(v[f] or "") <= limit for f, limit in
                                      (("construct",255), ("element",255), ("position",32), ("grade",16))):
                candidates.append(add(RebarPosition(album_id=aid, album_code=albums[aid].code,
                    construct=v["construct"], element=mark, position_no=v["position"], diameter=key[0],
                    grade=grade, length=v["length"], weight_per_meter=v.get("weight_per_meter") or
                    (mt.weight_per_meter if mt else None), material_type_id=mt.id if mt else None,
                    source="workbook")))
            if len(candidates) == 1:
                position = candidates[0]
                if position.source == "workbook" and v.get("weight_per_meter"):
                    position.weight_per_meter = v["weight_per_meter"]
        unit_name = "кг" if steel else "м3"
        if unit_name not in units:
            units[unit_name] = add(Unit(name=unit_name))
        unit = units[unit_name]
        name = (mt.name if mt else "") if steel else (f"Бетон {grade}" if grade else "Бетон")
        material = None
        if name and len(name) <= 255:
            key = material_identity(name)
            if key not in materials:
                materials[key] = add(Material(name=name, unit_id=unit.id, material_type_id=mt.id if mt else None,
                                              catalog_only=True))
            if materials[key].unit_id == unit.id:
                material = materials[key]
        name = ("Изготовление арматурных деталей" if r.stream == "rebar_shop" else "Монтаж арматуры") if steel else v["work"]
        work = None
        if name and len(name) <= 255:
            key = normalize(name)
            if key not in works:
                works[key] = add(WorkType(name=name, unit_id=unit.id, is_shop=r.stream == "rebar_shop",
                                          is_rebar=steel and r.stream != "rebar_shop", is_concrete=not steel,
                                          catalog_only=True))
            if works[key].unit_id == unit.id:
                work = works[key]
        db.add(WorkbookCatalogLink(row_id=r.id, construction_id=node.id if node else None,
                material_id=material.id if material else None, work_type_id=work.id if work else None,
                position_id=position.id if position else None))
    db.flush()
    from .quantity_sources import migrate_excel_plans
    migrate_excel_plans(db)
