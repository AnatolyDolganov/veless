from datetime import date

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.database import Base
from app.models import (
    AlbumConstruction,
    ConstructionType,
    RdWorkRule,
    Unit,
    WorkType,
    WorkTypeCategory,
)
from app.services.project_model_seed import ensure_project_model


def test_seed_and_backfills_are_idempotent():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            Unit(id=1, name="м3"),
            Unit(id=2, name="м2"),
            WorkTypeCategory(id=1, name="Бетонные работы"),
            WorkTypeCategory(id=2, name="Армирование"),
            WorkType(id=1, name="Устройство бетонной подготовки В15", unit_id=1, category_id=1,
                     is_concrete=True),
            WorkType(id=2, name="Бетонирование конструкций В25", unit_id=1, category_id=1,
                     is_concrete=True),
            WorkType(id=3, name="Устройство арматурного каркаса", unit_id=1, category_id=2,
                     is_rebar=True),
            WorkType(id=4, name="Монтаж опалубки", unit_id=2, category_id=1),
            AlbumConstruction(id=1, album_id=1, name="Колонна бетон B25", designation="Км1.1",
                              designation_key="км1.1"),
            AlbumConstruction(id=2, album_id=1, name="Балка Бм2.10", designation="Бм2.10",
                              designation_key="бм2.10"),
        ])
        db.commit()

        first = ensure_project_model(db)
        second = ensure_project_model(db)
        db.commit()

        assert first["construction_types_created"] == 12
        assert second["construction_types_created"] == 0
        assert second["rd_work_rules_created"] == 0
        assert second["album_constructions_classified"] == 0

        cats = {c.code: c for c in db.scalars(select(WorkTypeCategory))}
        assert cats["concrete"].requires_construction is True
        assert cats["rebar"].requires_construction is True
        assert cats["prep"].requires_construction is False
        for code, name, order, _ in [
            ("earth", "Земляные работы", 10, False), ("prep", "Подготовительные работы", 20, False),
            ("formwork", "Опалубочные работы", 40, False),
        ]:
            assert cats[code].name == name and cats[code].sort_order == order

        prep_work = db.get(WorkType, 1)
        assert prep_work.category_id == cats["prep"].id

        assert db.scalar(select(func.count()).select_from(ConstructionType)) == 12
        assert db.scalar(select(func.count()).select_from(RdWorkRule)) == 8

        column = db.get(AlbumConstruction, 1)
        assert column.construction_type_id == db.scalar(
            select(ConstructionType.id).where(ConstructionType.code == "column"))
        assert column.family_key == "Км1"
        assert column.name == "Колонна"
        beam = db.get(AlbumConstruction, 2)
        assert beam.family_key == "Бм2"
        assert beam.construction_type_id == db.scalar(
            select(ConstructionType.id).where(ConstructionType.code == "beam"))


def test_backfill_work_type_categories_by_keywords():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            Unit(id=1, name="м3"),
            WorkTypeCategory(id=1, name="Бетонные работы"),
            WorkType(id=1, name="Обработка праймером", unit_id=1),
            WorkType(id=2, name="Загадочная работа", unit_id=1),
        ])
        db.commit()
        ensure_project_model(db)
        db.commit()
        prime = db.get(WorkType, 1)
        assert prime.category_ref.code == "prep"
        assert db.get(WorkType, 2).category_id is None
