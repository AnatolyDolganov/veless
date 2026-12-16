from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import (
    AlbumConstruction, AlbumRdPublication, AlbumWorkItem, DrawingAlbum,
    Site, Unit, User, WorkFact, WorkPlan, WorkType,
)
from app.services.album_accounting import rd_work_rows
from app.services.report_center import run_report


def test_rd_progress_matches_exact_scope_and_keeps_unmatched_actuals():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        day = date(2025, 1, 1)
        db.add_all([
            Site(id=1, name="Объект"),
            User(id=1, username="foreman", full_name="Прораб", password_hash="unused", role="foreman"),
            Unit(id=1, name="м3"), Unit(id=2, name="м³"), Unit(id=3, name="шт"),
            WorkType(id=1, name="Бетон", unit_id=1), WorkType(id=2, name="Опалубка", unit_id=3),
            DrawingAlbum(id=1, code="РД-1", site_id=1), DrawingAlbum(id=2, code="РД-2", site_id=1),
            AlbumConstruction(id=1, album_id=1, designation="К1", designation_key="к1", name="Колонна"),
            AlbumConstruction(id=2, album_id=1, designation="К2", designation_key="к2", name="Колонна"),
            AlbumWorkItem(id=10, album_id=1, work_type_id=1, unit_id=2, construction_id=1, planned_volume=20),
            AlbumWorkItem(album_id=1, work_type_id=2, planned_volume=5),
            AlbumWorkItem(album_id=2, work_type_id=1, planned_volume=3),
            WorkPlan(site_id=1, foreman_id=1, work_type_id=1, album_id=1, plan_date=day, planned_volume=999),
            WorkFact(site_id=1, foreman_id=1, work_type_id=1, album_id=1, construction_id=1,
                     fact_date=day, volume=6, planned_volume=100),
            WorkFact(site_id=1, foreman_id=1, work_type_id=1, album_id=1, construction_id=1,
                     fact_date=date(2025, 2, 1), volume=4),
            WorkFact(site_id=1, foreman_id=1, work_type_id=1, album_id=1, construction_id=2,
                     fact_date=day, volume=13),
        ])
        db.commit()

        rows = rd_work_rows(db, album_id=1)
        assert [(r["construction"], r["unit"], r["rd_volume"], r["actual"], r["remaining"], r["percent"])
                for r in rows] == [("К1", "м³", 20, 10, 10, 50),
                                  ("К2", "м³", None, 13, None, None),
                                  (None, "шт", 5, 0, 5, 0)]

        # The published report uses cumulative actuals and old templates cannot
        # restore the obsolete plan columns.
        report = run_report(db, "plan_fact", {"album_id": 1, "date_from": "2026-01-01"},
                            columns=["Дата", "План", "Факт"])
        assert report[0]["Выполнено всего"] == 10
        assert "План" not in report[0]
        grouped = run_report(db, "plan_fact", {"album_id": 1}, groupings=["Альбом РД"])
        assert [(r["Ед."], r["Выполнено всего"]) for r in grouped] == [("м³", 10), ("шт", 0), ("м³", 13)]

        # Once a revision is published, only its selected work rows supply RD quantities.
        db.add(AlbumRdPublication(album_id=1, cipher_norm="рд-1", file_sha256="0" * 64,
                                  revision="01", options={"pdf_plan_rows": [{"kind": "works", "id": 10}]},
                                  managed=[]))
        db.commit()
        published = rd_work_rows(db, album_id=1)
        assert [(r["work_type"], r["rd_volume"], r["actual"]) for r in published] == [
            ("Бетон", 20, 10), ("Бетон", None, 13),
        ]


def test_rd_progress_uses_detail_weight_in_the_design_unit():
    from app.models import FactRebarItem, ShiftReport, ShiftWorkItem, ShiftWorkRebarItem

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        day = date(2026, 1, 2)
        db.add_all([
            Site(id=1, name="Объект"),
            User(id=1, username="foreman", full_name="Прораб", password_hash="unused", role="foreman"),
            Unit(id=1, name="т"),
            WorkType(id=1, name="Монтаж арматуры", unit_id=1, is_rebar=True),
            DrawingAlbum(id=1, code="РД-1", site_id=1),
            AlbumWorkItem(album_id=1, work_type_id=1, planned_volume=2),
            ShiftReport(id=1, site_id=1, foreman_id=1, report_date=day),
            WorkFact(id=1, site_id=1, foreman_id=1, work_type_id=1, album_id=1,
                     fact_date=day, volume=250, report_id=1),
            ShiftWorkItem(id=1, fact_id=1, report_id=1, work_type_id=1, album_id=1, volume=250),
            ShiftWorkRebarItem(work_item_id=1, count=5, weight=250),
            FactRebarItem(fact_id=1, count=5, weight=250),
            WorkFact(id=2, site_id=1, foreman_id=1, work_type_id=1, album_id=1,
                     fact_date=day, volume=0.5),
        ])
        db.commit()

        row, = rd_work_rows(db, album_id=1)
        assert (row["unit"], row["actual"], row["remaining"], row["percent"]) == ("т", 0.75, 1.25, 37.5)


def test_rd_schedule_keeps_the_album_filter_from_the_constructor(monkeypatch):
    from app.models import ReportSchedule
    from app.services import scheduler

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            Site(id=1, name="Объект"), WorkType(id=1, name="Работа"),
            DrawingAlbum(id=1, code="РД-1", site_id=1), DrawingAlbum(id=2, code="РД-2", site_id=1),
            AlbumWorkItem(album_id=1, work_type_id=1, planned_volume=10),
            AlbumWorkItem(album_id=2, work_type_id=1, planned_volume=20),
        ])
        schedule = ReportSchedule(name="Выполнение по альбому", report_code="plan_fact", formats=["csv"],
                                  config={"filters": {"album_id": 1}, "columns": ["Дата", "План", "Факт"]})
        db.add(schedule)
        db.commit()
        exports = {}

        def capture(_db, _schedule, _title, files, _recipients, *, rows_count):
            exports.update(files)
            return f"{rows_count} строк"

        monkeypatch.setattr(scheduler, "_deliver", capture)
        result = scheduler.run_schedule_once(db, schedule)
        assert result["ok"] and result["rows"] == 1
        csv = next(iter(exports.values())).decode("utf-8-sig")
        assert "РД-1" in csv and "РД-2" not in csv and "Объём работ по РД" in csv
