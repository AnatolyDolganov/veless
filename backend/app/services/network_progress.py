"""Прогресс по наружным сетям для ежедневного рапорта: план, накоплено ранее, остаток."""
from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select

from ..models import (
    AlbumWorkItem, DrawingAlbum, ShiftWorkItem, WorkFact, WorkLocation,
)
from ..services.network_catalog import network_work_type_ids
from ..services.work_location import location_label


def _round3(value: float) -> float:
    return round(float(value or 0.0), 3)


def catalog_for_site(db, site_id: int, report_id: int | None = None) -> dict:
    wt_ids = network_work_type_ids(db)
    if not wt_ids:
        return {"network_plan_items": [], "network_locations": []}

    plans = list(db.scalars(
        select(AlbumWorkItem)
        .join(DrawingAlbum, DrawingAlbum.id == AlbumWorkItem.album_id)
        .where(DrawingAlbum.site_id == site_id, DrawingAlbum.is_active.is_(True),
               AlbumWorkItem.is_active.is_(True), AlbumWorkItem.work_type_id.in_(wt_ids))
        .order_by(AlbumWorkItem.album_id, AlbumWorkItem.id)
    ))
    if not plans:
        return {"network_plan_items": [], "network_locations": []}

    # Все места объекта для вычисления поддеревьев (место участка и место системы/альбома).
    all_locs = {loc.id: loc for loc in db.scalars(select(WorkLocation).where(WorkLocation.site_id == site_id))}
    children_map: dict[int, list[int]] = defaultdict(list)
    for loc in all_locs.values():
        if loc.parent_id:
            children_map[loc.parent_id].append(loc.id)

    subtree_cache: dict[int, set[int]] = {}

    def subtree(root_id: int | None) -> set[int]:
        if root_id is None:
            return set()
        if root_id in subtree_cache:
            return subtree_cache[root_id]
        seen, stack = set(), [root_id]
        while stack:
            nid = stack.pop()
            if nid not in seen and nid in all_locs:
                seen.add(nid)
                stack.extend(children_map.get(nid, ()))
        subtree_cache[root_id] = seen
        return seen

    # Факты по работам сетей. Исключаем отклонённые, скрытые и авто-факты цеха.
    facts = list(db.scalars(
        select(WorkFact).where(
            WorkFact.site_id == site_id,
            WorkFact.work_type_id.in_(wt_ids),
            WorkFact.status != "rejected",
            WorkFact.is_hidden.is_(False),
            WorkFact.is_auto.is_(False),
        )
    ))
    if report_id is not None:
        linked_fact_ids = set(db.scalars(
            select(ShiftWorkItem.fact_id).where(ShiftWorkItem.report_id == report_id,
                                                ShiftWorkItem.fact_id.is_not(None))
        ))
        facts = [f for f in facts if f.report_id != report_id and f.id not in linked_fact_ids]

    facts_by_wt: dict[int, list[WorkFact]] = defaultdict(list)
    for f in facts:
        facts_by_wt[f.work_type_id].append(f)

    locs_out: dict[int, dict] = {}
    plan_rows = []
    for item in plans:
        loc = all_locs.get(item.location_id) if item.location_id else None
        if loc is None and item.construction is not None and item.construction.location_id:
            loc = all_locs.get(item.construction.location_id)
        loc_id = loc.id if loc else None
        allowed_locs = subtree(loc_id)

        done = 0.0
        for f in facts_by_wt.get(item.work_type_id, ()):
            same_construction = (item.construction_id is not None
                                 and f.construction_id == item.construction_id)
            in_subtree = bool(allowed_locs and f.location_id in allowed_locs)
            # Факт на конкретном участке засчитывается и в суммарный план системы, если
            # прораб указал место участка; факт строго на систему — только в систему.
            if same_construction or (loc_id is not None and in_subtree
                                     and (item.location_id is None or f.location_id == loc_id or loc.kind == "area")):
                done += float(f.volume or 0.0)

        planned = _round3(item.planned_volume)
        done_r = _round3(done)
        remaining_exact = _round3(planned - done)
        unit_obj = item.unit or (item.work_type.unit if item.work_type else None)
        unit_name = unit_obj.name if unit_obj else None
        scope_kind = "segment" if (loc and loc.kind == "network_segment") else "system"
        system_label = None
        if loc is not None:
            system_label = loc.system_label
        elif item.construction is not None and item.construction.location_id in all_locs:
            system_label = all_locs[item.construction.location_id].system_label

        label_base = location_label(loc) if loc else (item.construction.designation if item.construction else "")
        if scope_kind == "system" and system_label and not label_base.startswith(system_label):
            label_base = f"{system_label}: {label_base}" if label_base else system_label

        plan_rows.append({
            "id": item.id,
            "album_id": item.album_id,
            "work_type_id": item.work_type_id,
            "work_name": item.work_type.name if item.work_type else None,
            "construction_id": item.construction_id,
            "location_id": loc_id,
            "planned_volume": planned,
            "done_before": done_r,
            "remaining": remaining_exact,
            "remaining_clamped": max(0.0, remaining_exact),
            "over": max(0.0, _round3(done - planned)),
            "unit": unit_name,
            "unit_id": unit_obj.id if unit_obj else item.unit_id,
            "label": label_base,
            "scope": scope_kind,
            "system_label": system_label,
            "note": item.note,
        })

        # Собираем цепочку предков этого места (система → корень альбома), чтобы фронт мог
        # строить поддерево и подставлять место в шапке или строке рапорта.
        node = loc
        visited = set()
        while node is not None and node.id not in visited:
            visited.add(node.id)
            if node.id not in locs_out:
                locs_out[node.id] = {
                    "id": node.id, "parent_id": node.parent_id, "name": node.name,
                    "kind": node.kind, "system_label": node.system_label,
                    "point_from": node.point_from, "point_to": node.point_to,
                    "album_id": item.album_id,
                    "label": location_label(node),
                }
            node = all_locs.get(node.parent_id) if node.parent_id else None

    network_locations = sorted(locs_out.values(), key=lambda r: (r["album_id"], r["parent_id"] or 0, r["id"]))
    return {"network_plan_items": plan_rows, "network_locations": network_locations}
