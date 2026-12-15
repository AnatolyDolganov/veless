"""Legacy closed reports keep their recorded day aggregate until returned."""
from datetime import date

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base
from app.load_rebar import SHOP_WORK_TYPE
from app.models import ShiftReport, ShiftWorkItem, ShopRecord, Site, User, WorkFact, WorkType
from app.services.shop_autofact import reconcile_legacy_shop_facts, report_shop_records, shift_frozen, shop_fact_uid


def test_reconcile_legacy_shop_report_after_return():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    day = date(2026, 12, 15)
    with Session(engine, autoflush=False) as db:
        db.add_all([Site(id=1, name="Site"), WorkType(id=1, name=SHOP_WORK_TYPE, is_shop=True),
                    User(id=1, username="shop", full_name="Shop", password_hash="unused", role="foreman")])
        day_report = ShiftReport(id=1, site_id=1, foreman_id=1, report_date=day,
                                 shift="day", status="verified")
        night_report = ShiftReport(id=2, site_id=1, foreman_id=1, report_date=day, shift="night")
        db.add_all([day_report, night_report])
        legacy = WorkFact(id=1, site_id=1, work_type_id=1, foreman_id=1, fact_date=day, shift="day",
                          volume=7, report_id=1, source="auto", is_auto=True, client_uid=shop_fact_uid(1, day))
        db.add(legacy)
        db.add(ShiftWorkItem(id=1, report_id=1, work_type_id=1, fact_id=1, is_auto=True, volume=7))
        db.add_all([ShopRecord(id=1, record_date=day, created_by_id=1, weight=3),
                    ShopRecord(id=2, record_date=day, created_by_id=1, weight=4, shift="night")])
        db.commit()

        reconcile_legacy_shop_facts(db)
        assert [record["id"] for record in report_shop_records(db, day_report)] == [1, 2]
        assert shift_frozen(db, 1, day, "night") == day_report
        assert db.scalars(select(WorkFact)).all() == [legacy]

        day_report.status = "returned"
        db.flush()
        reconcile_legacy_shop_facts(db)
        db.commit()
        assert [(fact.shift, fact.volume) for fact in db.scalars(select(WorkFact).order_by(WorkFact.shift))] == [
            ("day", 3), ("night", 4),
        ]
        assert [record["id"] for record in report_shop_records(db, day_report)] == [1]
        assert [record["id"] for record in report_shop_records(db, night_report)] == [2]
        assert day_report.work_items[0].id == 1
        assert not shift_frozen(db, 1, day, "night")
    engine.dispose()
