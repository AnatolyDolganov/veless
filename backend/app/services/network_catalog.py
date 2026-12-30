"""Канонический справочник работ для наружных сетей (категория «Наружные сети»)."""
from __future__ import annotations

from sqlalchemy import select

from ..models import Unit, WorkType, WorkTypeCategory
from ..rd.network import (
    EXTERNAL_WORK_SPECS,
    NETWORK_CATEGORY_CODE,
    NETWORK_CATEGORY_NAME,
    NETWORK_CATEGORY_SORT,
)
from .site_catalog import link_to_site


def ensure_network_category(db) -> WorkTypeCategory:
    category = db.scalar(select(WorkTypeCategory).where(WorkTypeCategory.code == NETWORK_CATEGORY_CODE))
    if category is None:
        category = db.scalar(select(WorkTypeCategory).where(WorkTypeCategory.name == NETWORK_CATEGORY_NAME))
    if category is None:
        category = WorkTypeCategory(name=NETWORK_CATEGORY_NAME, code=NETWORK_CATEGORY_CODE,
                                    sort_order=NETWORK_CATEGORY_SORT, requires_construction=False,
                                    is_active=True)
        db.add(category)
        db.flush()
    else:
        category.code = NETWORK_CATEGORY_CODE
        category.is_active = True
    return category


def ensure_network_catalog(db, site_id: int | None = None) -> tuple[WorkTypeCategory, dict[str, WorkType]]:
    """Идемпотентно заводит категорию и 10 технологических видов работ. Возвращает {code: WorkType}."""
    category = ensure_network_category(db)
    units = {u.name: u for u in db.scalars(select(Unit))}
    existing_by_name = {}
    for wt in db.scalars(select(WorkType).where(
            WorkType.name.in_([name for _, name, _ in EXTERNAL_WORK_SPECS]))):
        existing_by_name[wt.name] = wt
    out: dict[str, WorkType] = {}
    for code, name, unit_name in EXTERNAL_WORK_SPECS:
        unit = units.get(unit_name)
        if unit is None:
            unit = Unit(name=unit_name, code=unit_name[:16], is_active=True)
            db.add(unit)
            db.flush()
            units[unit_name] = unit
        wt = existing_by_name.get(name)
        if wt is None:
            wt = WorkType(name=name, unit_id=unit.id, category_id=category.id,
                          is_active=True, is_shop=False, is_rebar=False, is_concrete=False)
            db.add(wt)
            db.flush()
        else:
            wt.category_id = category.id
            wt.is_active = True
            if wt.unit_id is None:
                wt.unit_id = unit.id
        out[code] = wt
        if site_id is not None:
            link_to_site(db, "works", site_id, wt.id)
    db.flush()
    return category, out


def network_work_type_ids(db) -> set[int]:
    names = [name for _, name, _ in EXTERNAL_WORK_SPECS]
    return set(db.scalars(select(WorkType.id).where(WorkType.name.in_(names))))
