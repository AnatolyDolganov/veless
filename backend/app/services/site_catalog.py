"""Shared nomenclature and the subset available on each construction site."""
from sqlalchemy import or_, select, text

from ..models import (
    AlbumMaterialItem, AlbumWorkItem, DrawingAlbum, Material, SiteCatalogMaterial,
    SiteCatalogWork, WorkType,
)

ENTRIES = {
    "works": (WorkType, SiteCatalogWork, SiteCatalogWork.work_type_id,
              AlbumWorkItem, AlbumWorkItem.work_type_id),
    "materials": (Material, SiteCatalogMaterial, SiteCatalogMaterial.material_id,
                  AlbumMaterialItem, AlbumMaterialItem.material_id),
}


def lock_catalog(db):
    # Reference names are shared across sites; serialize preview application and approval.
    if db.bind.dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    elif db.bind.dialect.name == "postgresql":
        db.execute(text("LOCK TABLE work_types, materials, drawing_albums, album_work_items, "
                        "album_material_items, album_constructions, album_construction_members, site_catalog_works, site_catalog_materials "
                        "IN SHARE ROW EXCLUSIVE MODE"))


def normalize(value):
    return " ".join(str(value or "").split()).casefold()


def album_entries(kind, site_id):
    _, _, _, plan, plan_ref = ENTRIES[kind]
    q = (select(plan_ref, plan.album_id, plan.construction_id).join(DrawingAlbum, DrawingAlbum.id == plan.album_id)
         .where(DrawingAlbum.site_id == site_id, DrawingAlbum.is_active.is_(True)))
    from ..models import ExcelHistoryRow, WorkbookCatalogLink
    saved = q.where(plan.is_active.is_(True)) if kind == "works" else q
    field = WorkbookCatalogLink.work_type_id if kind == "works" else WorkbookCatalogLink.material_id
    history = (select(field, ExcelHistoryRow.album_id, WorkbookCatalogLink.construction_id)
               .join(ExcelHistoryRow, ExcelHistoryRow.id == WorkbookCatalogLink.row_id)
               .join(DrawingAlbum, DrawingAlbum.id == ExcelHistoryRow.album_id)
               .where(DrawingAlbum.site_id == site_id, ExcelHistoryRow.is_excluded.is_not(True), DrawingAlbum.is_active.is_(True), field.is_not(None)))
    return select(*saved.union(history).subquery().c)


def catalog(db, site_id):
    out = {}
    for kind, (ref, link, link_ref, _, _) in ENTRIES.items():
        albums, scopes = {}, {}
        for ref_id, album_id, scope_id in db.execute(album_entries(kind, site_id)):
            albums.setdefault(ref_id, set()).add(album_id)
            scopes.setdefault(ref_id, []).append({"album_id": album_id, "construction_id": scope_id})
        extras = set(db.scalars(select(link_ref).where(link.site_id == site_id)))
        linked = set(albums) | extras
        q = select(ref).where(ref.is_active.is_(True),
                              or_(ref.catalog_only.is_not(True), ref.id.in_(linked)))
        if kind == "works":
            q = q.where(ref.is_shop.is_(False))
        out[kind] = [
            {"id": row.id, "name": row.name, "code": row.code, "unit_id": row.unit_id,
             "unit": row.unit.name if row.unit else None, "album_ids": sorted(albums.get(row.id, ())),
             "scopes": scopes.get(row.id, []),
             "on_site": row.id in linked,
             **({"is_rebar": row.is_rebar, "is_hidden": row.is_hidden,
                 "category": row.category, "category_id": row.category_id,
                 "requires_construction": bool(row.category_ref.requires_construction) if getattr(row, "category_ref", None) else False} if kind == "works" else {})}
            for row in db.scalars(q.order_by(ref.name, ref.id))
        ]
    return out


def is_available(db, kind, obj, site_id):
    if not obj.catalog_only:
        return True
    _, link, link_ref, _, _ = ENTRIES[kind]
    entries = album_entries(kind, site_id)
    album_entries_field = list(entries.selected_columns)[0]
    return bool(db.get(link, (site_id, obj.id)) or
                db.execute(entries.where(
                    album_entries_field == obj.id).limit(1)).first())


def link_to_site(db, kind, site_id, ref_id):
    _, model, _, _, _ = ENTRIES[kind]
    if not db.get(model, (site_id, ref_id)):
        db.add(model(site_id=site_id, **{ENTRIES[kind][2].key: ref_id}))


def new_reference(db, kind, name, unit_id, code=None):
    ref = ENTRIES[kind][0](name=name, unit_id=unit_id, code=code, catalog_only=True)
    db.add(ref)
    db.flush()
    return ref
