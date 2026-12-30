"""Идемпотентные сиды и бэкфиллы модели проекта.

Запускается при старте приложения (`main._bootstrap`) и может вызываться
повторно: новые записи добавляются, существующие не дублируются, ручные
правки справочников (коды/флаги уже установлены) не перезаписываются.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (
    AlbumConstruction,
    ConstructionType,
    RdWorkRule,
    Unit,
    WorkType,
    WorkTypeCategory,
)
from .construction_taxonomy import (
    CONSTRUCTION_TYPES,
    classify_construction,
    clean_construction_name,
    family_key_of,
)

# code, name, sort_order, requires_construction
WORK_CATEGORY_SEEDS = [
    ("earth", "Земляные работы", 10, False),
    ("prep", "Подготовительные работы", 20, False),
    ("concrete", "Бетонные работы", 30, True),
    ("formwork", "Опалубочные работы", 40, False),
    ("rebar", "Армирование", 50, True),
    ("curing", "Уход за бетоном и распалубка", 60, False),
    ("insulation", "Изоляционные работы", 70, False),
    ("masonry", "Каменные работы", 80, False),
    ("installation", "Монтажные работы", 90, False),
    ("roofing", "Кровельные работы", 100, False),
    ("finishing", "Отделочные работы", 110, False),
    ("landscaping", "Благоустройство", 120, False),
    ("mep", "Инженерные сети", 130, False),
    ("ext_network", "Наружные сети", 135, False),
]


def ensure_work_categories(db: Session) -> dict:
    """Дополнить категории работ кодами, порядком и флагом конструкции."""
    created = 0
    prep_created = False
    by_code = {c: db.scalar(select(WorkTypeCategory).where(WorkTypeCategory.code == c))
               for c, _, _, _ in WORK_CATEGORY_SEEDS}
    for code, name, sort_order, requires in WORK_CATEGORY_SEEDS:
        category = db.scalar(select(WorkTypeCategory).where(WorkTypeCategory.name == name))
        if category is None:
            category = WorkTypeCategory(name=name, code=code, sort_order=sort_order,
                                        requires_construction=requires)
            db.add(category)
            db.flush()
            created += 1
            if code == "prep":
                prep_created = True
        elif category.code is None:
            # существующая (досидовая) категория: проставляем стартовые значения
            category.code = code
            category.sort_order = sort_order
            category.requires_construction = requires
    if prep_created:
        _move_preparation_work_types(db)
    _move_formwork_curing_work_types(db)
    return {"categories_created": created}


def _move_formwork_curing_work_types(db: Session) -> None:
    """Опалубка и уход/распалубка — отдельные категории, не «Бетонные работы»."""
    formwork = db.scalar(select(WorkTypeCategory).where(WorkTypeCategory.code == "formwork"))
    curing = db.scalar(select(WorkTypeCategory).where(WorkTypeCategory.code == "curing"))
    if formwork is None or curing is None:
        return
    for wt in db.scalars(select(WorkType).where(WorkType.category_id.is_not(None))):
        name = (wt.name or "").lower()
        current = wt.category_ref.code if wt.category_ref else None
        if current != "concrete":
            continue
        if "опалубк" in name:
            wt.category_id = formwork.id
        elif "уход за бетоном" in name or "распалубк" in name:
            wt.category_id = curing.id


def _move_preparation_work_types(db: Session) -> None:
    prep = db.scalar(select(WorkTypeCategory).where(WorkTypeCategory.code == "prep"))
    if prep is None:
        return
    for wt in db.scalars(select(WorkType).where(WorkType.name.ilike("%подготовк%"))):
        if wt.category_id is None or (wt.category_ref and wt.category_ref.code in ("concrete", "earth")):
            wt.category_id = prep.id


def ensure_construction_types(db: Session) -> dict:
    existing = {c: db.scalar(select(ConstructionType).where(ConstructionType.code == c))
                for c, _, _ in CONSTRUCTION_TYPES}
    created = 0
    for code, name, sort_order in CONSTRUCTION_TYPES:
        if existing.get(code) is None:
            db.add(ConstructionType(code=code, name=name, sort_order=sort_order))
            created += 1
    db.flush()
    return {"construction_types_created": created}


_CATEGORY_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("Изоляционные работы", ("гидроизоляц", "изоляц", "утепл")),
    ("Подготовительные работы", ("праймер", "щеб", "щебн", "подушк", "песчан", "подготовк")),
    ("Каменные работы", ("кладк",)),
    ("Кровельные работы", ("кровл",)),
    ("Инженерные сети", ("труб", "водопровод", "канализац")),
    ("Отделочные работы", ("штукатур", "стяжк", "оконн", "отделк", "покраск")),
    ("Монтажные работы", ("монтаж металл", "сварк")),
    ("Земляные работы", ("грунт", "землян")),
]


def backfill_work_type_categories(db: Session) -> dict:
    """Проставить категорию видам работ без категории по флагам и названию."""
    cats = {c.name: c for c in db.scalars(select(WorkTypeCategory))}
    updated = 0
    for wt in db.scalars(select(WorkType).where(WorkType.category_id.is_(None))):
        name = (wt.name or "").lower()
        target = None
        if wt.is_rebar or wt.is_shop:
            target = cats.get("Армирование")
        elif wt.is_concrete:
            target = cats.get("Подготовительные работы" if "подготовк" in name else "Бетонные работы")
        if target is None:
            for category_name, keywords in _CATEGORY_KEYWORDS:
                if any(k in name for k in keywords) and category_name in cats:
                    target = cats[category_name]
                    break
        if target is not None:
            wt.category_id = target.id
            updated += 1
    db.flush()
    return {"work_types_categorized": updated}


def _ensure_work_type(db: Session, name: str, unit_name: str, category_name: str) -> WorkType | None:
    wt = db.scalar(select(WorkType).where(WorkType.name == name))
    if wt is not None:
        return wt
    unit = db.scalar(select(Unit).where(Unit.name == unit_name))
    if unit is None:
        unit = Unit(name=unit_name, code=unit_name[:16], is_active=True)
        db.add(unit)
        db.flush()
    category = db.scalar(select(WorkTypeCategory).where(WorkTypeCategory.name == category_name))
    if category is None:
        return None
    wt = WorkType(name=name, unit_id=unit.id, category_id=category.id, is_active=True)
    db.add(wt)
    db.flush()
    return wt


def ensure_rd_work_rules(db: Session) -> dict:
    """Создать дефолтные правила переноса РД (не дублируя по имени)."""
    concrete_v25 = db.scalar(select(WorkType).where(
        WorkType.name == "Бетонирование конструкций В25"))
    concrete_v30 = db.scalar(select(WorkType).where(
        WorkType.name == "Бетонирование конструкций В30"))
    concrete_fallback = db.scalar(select(WorkType).where(
        WorkType.is_concrete.is_(True), WorkType.is_active.is_(True)).order_by(WorkType.id))
    concrete_v25 = concrete_v25 or concrete_fallback
    concrete_v30 = concrete_v30 or concrete_fallback
    prep_work = db.scalar(select(WorkType).where(
        WorkType.name == "Устройство бетонной подготовки В15"))
    if prep_work is None:
        prep_work = db.scalar(select(WorkType).where(
            WorkType.name == "Устройство бетонной подготовки"))
    if prep_work is None:
        prep_work = _ensure_work_type(db, "Устройство бетонной подготовки", "м3",
                                      "Подготовительные работы")
    if prep_work is not None:
        prep_work.is_concrete = True
        _move_preparation_work_types(db)
    rebar_work = db.scalar(select(WorkType).where(
        WorkType.is_rebar.is_(True), WorkType.is_active.is_(True)).order_by(WorkType.id))
    if rebar_work is None:
        rebar_work = db.scalar(select(WorkType).where(WorkType.name == "Монтаж арматуры"))
    if rebar_work is None:
        rebar_work = _ensure_work_type(db, "Монтаж (вязка) арматуры", "т", "Армирование")
    gravel_work = _ensure_work_type(db, "Устройство щебёночной подготовки", "м3",
                                    "Подготовительные работы")
    insulation_work = db.scalar(select(WorkType).where(
        WorkType.name == "Гидроизоляция обмазочная"))
    if insulation_work is None:
        insulation_work = _ensure_work_type(db, "Гидроизоляция обмазочная", "м2",
                                            "Изоляционные работы")
    primer_work = _ensure_work_type(db, "Обработка праймером", "м2", "Подготовительные работы")

    rules = [
        dict(name="Бетонная подготовка (spec_concrete)", priority=15,
             source_kind="spec_concrete", name_pattern="бетонная подготовка|подбетон",
             work_type=prep_work, scope_mode="none"),
        dict(name="Бетонная подготовка (spec_aux)", priority=10,
             source_kind="spec_aux", name_pattern="бетонная подготовка|подбетон",
             work_type=prep_work, scope_mode="none"),
        dict(name="Щебёночная подготовка (spec_aux)", priority=20,
             source_kind="spec_aux", name_pattern="щеб.*подушк|щеб.*подготов",
             work_type=gravel_work, scope_mode="none"),
        dict(name="Обмазочная гидроизоляция (spec_aux)", priority=30,
             source_kind="spec_aux", name_pattern="обмазочная гидроизоляция",
             work_type=insulation_work, scope_mode="none"),
        dict(name="Обработка праймером (spec_aux)", priority=35,
             source_kind="spec_aux", name_pattern="праймер",
             work_type=primer_work, scope_mode="none"),
        dict(name="Монтаж арматуры (spec_rebar)", priority=40,
             source_kind="spec_rebar", name_pattern=None,
             work_type=rebar_work, scope_mode="auto"),
        dict(name="Бетонирование конструкций В25", priority=50,
             source_kind="spec_concrete", concrete_class="B25",
             work_type=concrete_v25, scope_mode="auto",
             name_pattern=None),
        dict(name="Бетонирование конструкций В30", priority=51,
             source_kind="spec_concrete", concrete_class="B30",
             work_type=concrete_v30, scope_mode="auto",
             name_pattern=None),
    ]
    created = 0
    for rule in rules:
        if db.scalar(select(RdWorkRule.id).where(RdWorkRule.name == rule["name"])):
            continue
        if rule["work_type"] is None:
            continue
        db.add(RdWorkRule(
            name=rule["name"], source_kind=rule["source_kind"],
            name_pattern=rule.get("name_pattern"),
            concrete_class=rule.get("concrete_class"),
            work_type_id=rule["work_type"].id,
            priority=rule["priority"], scope_mode=rule["scope_mode"],
        ))
        created += 1
    db.flush()
    return {"rd_work_rules_created": created}


def backfill_album_constructions(db: Session) -> dict:
    """Классифицировать существующие конструкции и очистить наименования."""
    types = {c.code: c for c in db.scalars(select(ConstructionType))}
    updated = 0
    for row in db.scalars(select(AlbumConstruction).where(
            AlbumConstruction.construction_type_id.is_(None))):
        code = classify_construction(row.designation, row.name)
        ctype = types.get(code) or types.get("other")
        if ctype is not None:
            row.construction_type_id = ctype.id
        row.family_key = family_key_of(row.designation)
        cleaned = clean_construction_name(row.name, row.designation, code)
        if cleaned:
            row.name = cleaned
        updated += 1
    db.flush()
    return {"album_constructions_classified": updated}


def ensure_project_model(db: Session) -> dict:
    """Полный идемпотентный цикл сидов и бэкфиллов модели проекта."""
    result: dict = {}
    result.update(ensure_work_categories(db))
    result.update(ensure_construction_types(db))
    result.update(backfill_work_type_categories(db))
    result.update(ensure_rd_work_rules(db))
    result.update(backfill_album_constructions(db))
    from .network_catalog import ensure_network_catalog
    _, net_works = ensure_network_catalog(db)
    result["network_work_types"] = len(net_works)
    return result
