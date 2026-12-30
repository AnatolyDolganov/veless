"""Construction identities are scoped to an RD album and its current section/site."""
from fastapi import HTTPException
from sqlalchemy import select

from ..models import AlbumConstruction, AlbumConstructionMember, ConstructionType, DrawingAlbum
from .site_catalog import normalize


def brief(row):
    if row is None:
        return None
    return {"id": row.id, "album_id": row.album_id, "name": row.name,
            "designation": row.designation, "is_group": row.is_group}


def choices(db, *, album_id=None, site_id=None):
    q = select(AlbumConstruction, DrawingAlbum).join(DrawingAlbum, AlbumConstruction.album_id == DrawingAlbum.id)
    if album_id is not None:
        q = q.where(DrawingAlbum.id == album_id)
    if site_id is not None:
        q = q.where(DrawingAlbum.site_id == site_id, DrawingAlbum.is_active.is_(True))
    rows = list(db.execute(q.order_by(AlbumConstruction.designation, AlbumConstruction.id)))
    groups = [row.id for row, _ in rows if row.is_group]
    members = {}
    for group, member in db.execute(select(AlbumConstructionMember.group_id, AlbumConstructionMember.member_id)
                                    .where(AlbumConstructionMember.group_id.in_(groups))):
        members.setdefault(group, []).append(member)
    return [{**brief(row), "section_id": album.section_id, "site_id": album.site_id,
             "member_ids": sorted(members.get(row.id, [])),
             "construction_type_id": row.construction_type_id,
             "construction_type": ({"id": row.construction_type.id,
                                    "code": row.construction_type.code,
                                    "name": row.construction_type.name}
                                   if getattr(row, "construction_type", None) else None),
             "family_key": row.family_key, "location_id": row.location_id}
            for row, album in rows]


def resolve(db, construction_id, album_id, *, groups=False):
    if construction_id is None:
        return None
    row = db.get(AlbumConstruction, construction_id)
    if row is None or row.album_id != album_id:
        raise HTTPException(422, "Конструкция или группа должна принадлежать выбранному альбому РД")
    if row.is_group and not groups:
        raise HTTPException(422, "Для работы выберите отдельную конструкцию")
    return row


def material_scope(db, explicit_id, work, report):
    if not work or not work.construction_id:
        return resolve(db, explicit_id, work.album_id if work else report.album_id, groups=True)
    if explicit_id is None or explicit_id == work.construction_id:
        return work.construction
    group = resolve(db, explicit_id, work.album_id, groups=True)
    if not group.is_group or not db.get(AlbumConstructionMember, (group.id, work.construction_id)):
        raise HTTPException(422, "Выберите конструкцию работы или группу, в которую она входит")
    return group


def set_members(db, group, member_ids):
    ids = set(member_ids)
    rows = list(db.scalars(select(AlbumConstruction).where(
        AlbumConstruction.id.in_(ids), AlbumConstruction.album_id == group.album_id,
        AlbumConstruction.is_group.is_(False))))
    if len(ids) < 2 or len(rows) != len(ids):
        raise HTTPException(422, "Выберите минимум две конструкции из этого альбома")
    old = {link.member_id: link for link in db.scalars(select(AlbumConstructionMember)
           .where(AlbumConstructionMember.group_id == group.id))}
    # Keep historical material links valid when changing membership.
    from ..models import ShiftMaterialItem, ShiftWorkItem
    if set(old) - ids and db.scalar(select(ShiftMaterialItem.id).join(
        ShiftWorkItem, ShiftMaterialItem.work_item_id == ShiftWorkItem.id
    ).where(ShiftMaterialItem.construction_id == group.id,
            ShiftWorkItem.construction_id.in_(set(old) - ids)).limit(1)):
        raise HTTPException(409, "Исключаемая конструкция уже связана с расходом этой группы")
    for member_id in set(old) - ids:
        db.delete(old[member_id])
    for member_id in ids - set(old):
        db.add(AlbumConstructionMember(group_id=group.id, member_id=member_id))


def save(db, album, payload, row=None):
    name = payload.name.strip()
    designation = payload.designation.strip()
    key = normalize(designation)
    if not name or not key:
        raise HTTPException(422, "Укажите наименование и обозначение")
    if db.scalar(select(AlbumConstruction.id).where(
        AlbumConstruction.album_id == album.id, AlbumConstruction.designation_key == key,
        AlbumConstruction.id != (row.id if row else 0)
    )):
        raise HTTPException(409, "Обозначение уже используется в этом альбоме")
    if row is not None and row.is_group != payload.is_group:
        raise HTTPException(422, "Тип позиции изменить нельзя")
    if row is None:
        row = AlbumConstruction(album_id=album.id, is_group=payload.is_group)
        db.add(row)
    row.name, row.designation, row.designation_key = name, designation, key
    from .construction_taxonomy import classify_construction, clean_construction_name, family_key_of
    code = classify_construction(designation, name)
    row.family_key = family_key_of(designation)
    if row.construction_type_id is None:
        row.construction_type_id = db.scalar(
            select(ConstructionType.id).where(ConstructionType.code == code))
    if isinstance(getattr(payload, "construction_type_id", None), int):
        row.construction_type_id = payload.construction_type_id
    if isinstance(getattr(payload, "location_id", None), int):
        row.location_id = payload.location_id
    cleaned = clean_construction_name(name, designation, code)
    if cleaned:
        row.name = cleaned
    db.flush()
    if row.is_group:
        set_members(db, row, payload.member_ids)
    elif payload.member_ids:
        raise HTTPException(422, "Состав можно указать только для группы")
    return row
