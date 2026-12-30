"""Traceable quantity contributions (quantity_sources) and Excel plan migration.

Every plan position (`album_work_items` / `album_material_items`) keeps its
project volume and may collect contributions from several documents. PDF and
Excel contributions are recorded here instead of creating duplicate virtual
rows. Overlapping Excel rows stay visible for reconciliation with
`is_overlap=True` and are excluded from the plan sum.
"""
from __future__ import annotations

from decimal import Decimal
from hashlib import sha256

from sqlalchemy import select

from ..models import (
    AlbumMaterialItem,
    AlbumRdPublication,
    AlbumWorkItem,
    DrawingAlbum,
    ExcelHistoryRow,
    QuantitySource,
    Unit,
    WorkbookCatalogLink,
    WorkType,
)

PRIORITY = {"pdf": 3, "rule": 2, "excel": 1, "manual": 0}


def _digest(*parts) -> str:
    return "qs:" + sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _unit_id(db, name):
    row = db.scalar(select(Unit).where(Unit.name == name))
    if row is None:
        row = Unit(name=name)
        db.add(row)
        db.flush()
    return row.id


def upsert_source(db, dedupe_key, *, model_kind, item_id, **fields):
    existing = db.scalar(select(QuantitySource).where(QuantitySource.dedupe_key == dedupe_key))
    target = {"work_item_id": None, "material_item_id": None}
    if model_kind == "works":
        target["work_item_id"] = item_id
    else:
        target["material_item_id"] = item_id
    if existing is None:
        existing = QuantitySource(dedupe_key=dedupe_key, **target, **fields)
        db.add(existing)
    else:
        for key, value in {**target, **fields}.items():
            setattr(existing, key, value)
    db.flush()
    return existing


def sync_pdf_sources(db, album, kind, item, source_parts, record_id):
    """Replace PDF contributions of one plan position with the confirmed RD rows."""
    grouped = {}
    for part in source_parts or []:
        row_id = part.get("source_row_id")
        if not row_id:
            continue
        key = _digest("pdf", album.id, kind, item.id, part.get("table_id"), row_id, part.get("rule_id"))
        if key not in grouped:
            grouped[key] = {**part, "amount": float(part.get("amount") or 0)}
        else:
            grouped[key]["amount"] = round(grouped[key]["amount"] + float(part.get("amount") or 0), 6)
    keep = set(grouped)
    for key, part in grouped.items():
        upsert_source(
            db, key, model_kind=kind, item_id=item.id,
            origin="pdf", album_id=album.id, rd_revision_id=str(record_id) if record_id is not None else None,
            sheet_no=part.get("sheet_no"), table_id=part.get("table_id"), source_row_id=str(part.get("source_row_id")),
            excel_row_id=None, rule_id=part.get("rule_id"),
            amount=float(part.get("amount") or 0), is_overlap=False,
        )
    if kind == "works":
        old_query = select(QuantitySource).where(QuantitySource.work_item_id == item.id)
    else:
        old_query = select(QuantitySource).where(QuantitySource.material_item_id == item.id)
    for source in list(db.scalars(old_query)):
        if source.origin == "pdf" and (source.dedupe_key or "") not in keep:
            db.delete(source)
    # An Excel contribution to the same position becomes an overlap once PDF wins.
    if kind == "works":
        excel_rows = select(QuantitySource).where(
            QuantitySource.work_item_id == item.id, QuantitySource.origin == "excel")
    else:
        excel_rows = select(QuantitySource).where(
            QuantitySource.material_item_id == item.id, QuantitySource.origin == "excel")
    for source in db.scalars(excel_rows):
        source.is_overlap = True
    db.flush()


def _pdf_overlap_for_row(db, album, row, link):
    """Find an active PDF plan position intersected by an Excel plan row."""
    from .album_pdf_plan import intersects, row_ids, scope_key

    publication = db.get(AlbumRdPublication, album.id)
    if not publication:
        return None
    ids = row_ids(publication)
    family = "concrete" if row.stream.startswith("concrete") else "rebar"
    details = row.details or {}
    scope = scope_key(details.get("position" if family == "concrete" else "element"))
    steel = None
    material_name = None
    if family == "rebar":
        grade = details.get("grade")
        diameter = details.get("diameter")
        if grade and diameter:
            from .catalog_identity import steel_class
            steel = (steel_class(grade), diameter)
    else:
        grade = details.get("grade")
        material_name = f"Бетон {grade}" if grade else None
    for item in db.scalars(select(AlbumWorkItem).where(AlbumWorkItem.id.in_(ids.get("works", set())))):
        if intersects(details, family, scope, material=material_name, steel=steel,
                      material_id=None, excel_material_id=link.material_id if link else None):
            return ("works", item)
    for item in db.scalars(select(AlbumMaterialItem).where(AlbumMaterialItem.id.in_(ids.get("materials", set())))):
        kind = item.material.material_type
        if family == "rebar":
            if not kind or not kind.is_rebar:
                continue
            steel_item = (kind.grade, kind.diameter)
        if intersects(details, family, scope, material=item.material.name, steel=steel,
                      material_id=item.material_id,
                      excel_material_id=link.material_id if link else None):
            return ("materials", item)
    return None


def _find_work_item(db, album_id, work_type_id, construction_id, unit_id):
    query = select(AlbumWorkItem).where(
        AlbumWorkItem.album_id == album_id, AlbumWorkItem.work_type_id == work_type_id)
    if construction_id is None:
        query = query.where(AlbumWorkItem.construction_id.is_(None))
    else:
        query = query.where(AlbumWorkItem.construction_id == construction_id)
    items = list(db.scalars(query))
    for item in items:
        item_unit = item.unit_id or (item.work_type.unit_id if item.work_type else None)
        if unit_id is None or item_unit == unit_id:
            return item
    return None


def _recompute_excel_item(item, sources):
    if item.origin != "excel":
        return
    total = sum(s.amount for s in sources if s.work_item_id == item.id and not s.is_overlap and s.origin == "excel")
    item.planned_volume = float(round(Decimal(str(total)), 6))


def migrate_excel_plans(db, album_id=None):
    """Idempotently mirror confirmed Excel plan rows into quantity_sources/AlbumWorkItem."""
    db.flush()
    query = select(ExcelHistoryRow).where(
        ExcelHistoryRow.stream.in_(("concrete_plan", "rebar_plan")),
        ExcelHistoryRow.is_excluded.is_not(True),
    )
    if album_id is not None:
        query = query.where(ExcelHistoryRow.album_id == album_id)
    rows = [r for r in db.scalars(query.order_by(ExcelHistoryRow.album_id, ExcelHistoryRow.id))
            if not r.is_excluded and (r.details or {}).get("plan") is not None]
    created = overlaps = migrated = 0
    affected_items = set()
    seen_source_ids = set()
    for row in rows:
        link = row.catalog
        if link is None or not link.work_type_id:
            continue
        album = db.get(DrawingAlbum, row.album_id)
        if album is None:
            continue
        family = "concrete" if row.stream.startswith("concrete") else "rebar"
        unit_name = "м3" if family == "concrete" else "кг"
        work_type = db.get(WorkType, link.work_type_id)
        unit_id = work_type.unit_id if work_type and work_type.unit and work_type.unit.name == unit_name else None
        if unit_id is None:
            unit_id = _unit_id(db, unit_name)
        item = _find_work_item(db, album.id, link.work_type_id, link.construction_id, unit_id)
        overlap_target = None
        if item is None:
            same_key_q = select(AlbumWorkItem).where(
                AlbumWorkItem.album_id == album.id,
                AlbumWorkItem.work_type_id == link.work_type_id)
            if link.construction_id is None:
                same_key_q = same_key_q.where(AlbumWorkItem.construction_id.is_(None))
            else:
                same_key_q = same_key_q.where(AlbumWorkItem.construction_id == link.construction_id)
            same_key = db.scalar(same_key_q)
            if same_key is not None:
                # Same (album, work_type, construction) unique key in a different unit:
                # record the Excel contribution as overlap instead of inserting a duplicate.
                overlap_target = ("works", same_key)
            else:
                overlap_target = _pdf_overlap_for_row(db, album, row, link)
        is_overlap = False
        if item is not None:
            pdf_ids = set()
            publication = db.get(AlbumRdPublication, album.id)
            if publication:
                from .album_pdf_plan import row_ids
                pdf_ids = row_ids(publication).get("works", set())
            if item.id in pdf_ids or item.origin == "pdf":
                is_overlap = True
            elif publication and item.origin == "manual":
                is_overlap = True
        elif overlap_target is not None:
            is_overlap = True
        if item is None and not is_overlap:
            from ..models import AlbumConstruction
            construction = db.get(AlbumConstruction, link.construction_id) if link.construction_id else None
            item = AlbumWorkItem(
                album_id=album.id, work_type_id=link.work_type_id,
                construction_id=link.construction_id, unit_id=unit_id,
                planned_volume=0.0, origin="excel",
                location_id=construction.location_id if construction else None,
                is_active=True, note=(row.details or {}).get("work"),
            )
            db.add(item)
            db.flush()
            created += 1
        if item is not None:
            key = _digest("excel", album.id, row.id)
            source = upsert_source(
                db, key, model_kind="works", item_id=item.id,
                origin="excel", album_id=album.id, rd_revision_id=None,
                sheet_no=None, table_id=None, source_row_id=None,
                excel_row_id=row.id, rule_id=None,
                amount=float(row.amount or 0), is_overlap=is_overlap,
            )
            seen_source_ids.add(source.id)
            if is_overlap:
                overlaps += 1
            migrated += 1
            affected_items.add(item.id)
        elif overlap_target is not None:
            kind, target = overlap_target
            key = _digest("excel", album.id, row.id, "overlap")
            source = upsert_source(
                db, key, model_kind=kind, item_id=target.id,
                origin="excel", album_id=album.id, rd_revision_id=None,
                sheet_no=None, table_id=None, source_row_id=None,
                excel_row_id=row.id, rule_id=None,
                amount=float(row.amount or 0), is_overlap=True,
            )
            seen_source_ids.add(source.id)
            if kind == "works":
                affected_items.add(target.id)
            overlaps += 1
            migrated += 1

    # Remove Excel contributions whose source rows were excluded or unlinked.
    stale_q = select(QuantitySource).where(
        QuantitySource.origin == "excel", QuantitySource.excel_row_id.is_not(None))
    if album_id is not None:
        stale_q = stale_q.where(QuantitySource.album_id == int(album_id))
    for source in list(db.scalars(stale_q)):
        if source.id not in seen_source_ids:
            if source.work_item_id:
                affected_items.add(source.work_item_id)
            db.delete(source)
    db.flush()
    # Recompute all auto-mirrored Excel items as well (a source may have moved
    # to a different work_type item after an Excel correction).
    excel_items_q = select(AlbumWorkItem).where(AlbumWorkItem.origin == "excel")
    if album_id is not None:
        excel_items_q = excel_items_q.where(AlbumWorkItem.album_id == int(album_id))
    affected_items.update(i.id for i in db.scalars(excel_items_q))
    from .album_pdf_plan import row_ids
    pub_rows = {}
    for item_id in affected_items:
        item = db.get(AlbumWorkItem, item_id)
        if item is None:
            continue
        sources = list(db.scalars(select(QuantitySource).where(QuantitySource.work_item_id == item.id)))
        _recompute_excel_item(item, sources)
        if item.origin == "excel" and item.planned_volume == 0:
            has_pdf_source = any(s.origin == "pdf" for s in sources)
            has_active_excel = any(s.origin == "excel" and not s.is_overlap for s in sources)
            if item.album_id not in pub_rows:
                publication = db.get(AlbumRdPublication, item.album_id)
                pub_rows[item.album_id] = set(row_ids(publication)["works"]) if publication else set()
            if not has_pdf_source and not has_active_excel and item.id not in pub_rows[item.album_id]:
                db.delete(item)
    db.flush()
    return {"migrated": migrated, "overlaps": overlaps, "created_items": created}


def item_sources(db, kind, item_id):
    model = AlbumWorkItem if kind == "works" else AlbumMaterialItem
    item = db.get(model, item_id)
    if item is None:
        return None
    column = QuantitySource.work_item_id if kind == "works" else QuantitySource.material_item_id
    albums = {a.id: a for a in db.scalars(select(DrawingAlbum))}
    out = []
    for source in db.scalars(select(QuantitySource).where(column == item_id).order_by(QuantitySource.id)):
        album = albums.get(source.album_id)
        out.append({
            "id": source.id, "amount": source.amount, "origin": source.origin,
            "is_overlap": bool(source.is_overlap), "album_id": source.album_id,
            "album_code": album.code if album else None,
            "rd_revision_id": source.rd_revision_id, "sheet_no": source.sheet_no,
            "table_id": source.table_id, "source_row_id": source.source_row_id,
            "excel_row_id": source.excel_row_id, "rule_id": source.rule_id,
        })
    return out


def get_item_sources(db, item):
    """Источники для позиции работы или материала."""
    kind = "works" if isinstance(item, AlbumWorkItem) else "materials"
    return item_sources(db, kind, item.id)
