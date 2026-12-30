"""The object tree defines valid work locations and their labels."""
from fastapi import HTTPException
from sqlalchemy import case, func, select

from ..models import DrawingAlbum, Section, WorkLocation, Zone

PLACE_FIELDS = ("section_id", "album_id", "zone_id")


def place_ids(row):
    return tuple(getattr(row, key) for key in PLACE_FIELDS)


def place_input(payload):
    return tuple(getattr(payload, key, None) for key in PLACE_FIELDS)


def resolve_place(db, site_id, section_id=None, album_id=None, zone_id=None):
    def node(model, node_id):
        obj = db.get(model, node_id) if node_id is not None else None
        if node_id is not None and (not obj or not obj.is_active or obj.site_id != site_id):
            raise HTTPException(422, "Место работ отсутствует в активном древе объекта")
        return obj

    album = node(DrawingAlbum, album_id)
    if album:
        if section_id is not None and section_id != album.section_id:
            raise HTTPException(422, "Альбом РД не относится к выбранной секции")
        section_id = album.section_id
        if section_id is None and zone_id is not None:
            raise HTTPException(422, "Альбом РД не относится к выбранной зоне")
    section = node(Section, section_id)
    if section:
        if zone_id is not None and zone_id != section.zone_id:
            raise HTTPException(422, "Секция не относится к выбранной зоне")
        zone_id = section.zone_id
    node(Zone, zone_id)
    return section_id, album_id, zone_id


def set_place(row, ids):
    for key, value in zip(PLACE_FIELDS, ids):
        setattr(row, key, value)


def place_path(section, album, zone=None, *, max_parts: int | None = None):
    """Show the branch; optionally limit it to the last nodes."""
    zone = zone or (section.zone if section else None) or (
        album.section.zone if album and album.section else None)
    section = section or (album.section if album else None)
    parts = []
    seen = set()
    while zone and zone.id not in seen:
        seen.add(zone.id)
        parts.append(zone.name)
        zone = zone.parent
    parts.reverse()
    if section:
        parts.append(section.name)
    if album:
        parts.append(album.code)
    return " → ".join(parts[-max_parts:] if max_parts is not None else parts)


def zone_branch(db, zone_id):
    """IDs in the selected zone subtree, including the selected zone."""
    zone = db.get(Zone, zone_id)
    if not zone:
        return []
    children = {}
    for zid, parent in db.execute(select(Zone.id, Zone.parent_id).where(Zone.site_id == zone.site_id)):
        children.setdefault(parent, []).append(zid)
    result, pending = set(), [zone_id]
    while pending:
        zid = pending.pop()
        if zid not in result:
            result.add(zid)
            pending.extend(children.get(zid, []))
    return sorted(result)


def section_for(row):
    """For imported positions, the album's current tree branch is authoritative."""
    return row.album.section if row.album else row.section


def scoped(query, db, model, *, section_id=None, album_id=None, zone_id=None,
           use_album_parent=False):
    """Apply a branch to models with section and album references."""
    section = model.section_id
    parent = select(DrawingAlbum.section_id).where(
        DrawingAlbum.id == model.album_id).correlate(model).scalar_subquery()
    if use_album_parent:
        section = case((model.album_id.is_not(None), parent), else_=section)
    if album_id:
        query = query.where(model.album_id == int(album_id))
    if section_id:
        query = query.where(section == int(section_id))
    if zone_id:
        if not use_album_parent:
            section = func.coalesce(section, parent)
        section_zone = select(Section.zone_id).where(Section.id == section).correlate(model).scalar_subquery()
        direct_zone = getattr(model, "zone_id", None)
        zone = func.coalesce(direct_zone, section_zone) if direct_zone is not None else section_zone
        query = query.where(zone.in_(zone_branch(db, int(zone_id))))
    return query


def scoped_shop(query, db, *, section_id=None, album_id=None, zone_id=None):
    from ..models import RebarPosition, ShopRecord

    if not any((section_id, album_id, zone_id)):
        return query
    positions = scoped(select(RebarPosition.id), db, RebarPosition, section_id=section_id,
                       album_id=album_id, zone_id=zone_id, use_album_parent=True)
    return query.where(ShopRecord.position_id.in_(positions))


def location_label(loc) -> str:
    """Компактная подпись места без «None» и висячих стрелок."""
    if loc is None:
        return ""
    kind = getattr(loc, "kind", "") or ""
    elevation = (getattr(loc, "elevation_label", None) or "").strip()
    axes = (getattr(loc, "axes", None) or "").strip()
    name = (getattr(loc, "name", None) or "").strip()
    code = (getattr(loc, "code", None) or "").strip()
    extras: list[str] = []
    if kind == "room":
        base = f"Пом. {code or name}".strip()
        if elevation:
            extras.append(elevation)
    elif kind == "network_segment":
        system = (getattr(loc, "system_label", None) or "").strip()
        point_from = (getattr(loc, "point_from", None) or "").strip()
        point_to = (getattr(loc, "point_to", None) or "").strip()
        points = f"{point_from} → {point_to}" if point_from and point_to else (point_from or point_to)
        if system and points:
            base = f"{system}: {points}"
        elif system:
            base = system
        elif points:
            base = points
        else:
            base = name
        if elevation:
            extras.append(elevation)
    elif kind == "level":
        base = name or (f"Отм. {elevation}" if elevation else "")
        if elevation and elevation not in base:
            extras.append(elevation)
    else:
        base = name
        if elevation and elevation not in base:
            extras.append(elevation)
    if axes:
        extras.append(axes)
    parts = ([base] if base else []) + extras
    return " · ".join(p for p in parts if p)

def resolve_location(db, site_id: int, location_id: int | None) -> WorkLocation | None:
    """Проверить место работ выбранного объекта и вернуть его."""
    if location_id is None:
        return None
    loc = db.get(WorkLocation, location_id)
    if loc is None or not loc.is_active or loc.site_id != site_id:
        raise HTTPException(422, "Место работ отсутствует в активном дереве объекта")
    return loc


def effective_location(row, report=None):
    """Фактическое место строки с учётом наследования места шапки отчёта."""
    direct = getattr(row, "location", None) if getattr(row, "location_id", None) else None
    if direct is not None:
        return direct
    inherits = getattr(row, "inherits_place", None)
    if inherits is not False and report is not None:
        return getattr(report, "location", None) if getattr(report, "location_id", None) else None
    return None


def effective_location_id(row, report=None) -> int | None:
    if getattr(row, "location_id", None):
        return row.location_id
    inherits = getattr(row, "inherits_place", None)
    if inherits is not False and report is not None:
        return getattr(report, "location_id", None)
    return None


def effective_place_ids(row, report=None):
    """Прежние section_id/album_id/zone_id строки с учётом наследования."""
    if getattr(row, "inherits_place", None) is not False and report is not None:
        return place_ids(report)
    return place_ids(row)


def has_effective_place(row, report=None) -> bool:
    """Есть ли место: новое location_id либо прежние section/zone (совместимость)."""
    if effective_location_id(row, report):
        return True
    if getattr(row, "section_id", None) or getattr(row, "zone_id", None):
        return True
    inherits = getattr(row, "inherits_place", None)
    if inherits is not False and report is not None:
        if getattr(report, "section_id", None) or getattr(report, "zone_id", None):
            return True
    return False


def effective_location_label(row, report=None) -> str:
    loc = effective_location(row, report)
    if loc is not None:
        return location_label(loc)
    if getattr(row, "inherits_place", None) is not False and report is not None:
        return place_path(report.section, report.album, report.zone)
    return place_path(getattr(row, "section", None), getattr(row, "album", None),
                      getattr(row, "zone", None))
