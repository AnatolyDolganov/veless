import pytest

from app.services.staff_codes import position_series


@pytest.mark.parametrize(('name', 'series'), [
    ('Руководитель проекта', 1),
    ('Заместитель руководителя проекта по строительству', 1),
    ('Начальник ОТ ПБ и ООС', 2),
    ('Заместитель начальника склада', 2),
    ('Ведущий инженер отдела подготовки производства', 3),
    ('Инженер отдела подготовки производства', 4),
    ('Производитель Работ', 5), ('Мастер', 5), ('Прораб участка', 5),
    ('Ведущий специалист по кадрам', 6), ('Техник отдела подготовки производства', 6),
    ('Инспектор', 7), ('Диспетчер группы мобилизации и координации', 7),
    (None, 7),
])
def test_position_series(name, series):
    assert position_series(name) == series


def test_shop_assignment_keeps_legacy_and_supports_new_codes():
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session
    from app.database import Base
    from app.models import User
    from app.routers.assistant import scenario_for
    from app.services.shop_role import is_shop_foreman, shop_foreman_filter

    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            User(id=1, username='legacy', full_name='Legacy', password_hash='!', role='foreman', code='ЦЕХ-01'),
            User(id=2, username='new', full_name='New', password_hash='!', role='foreman', code='ВСМ-015', is_shop_foreman=True),
            User(id=3, username='no', full_name='No', password_hash='!', role='foreman', code='ЦЕХ-02', is_shop_foreman=False),
            User(id=4, username='none', full_name='None', password_hash='!', role='foreman'),
        ])
        db.commit()
        all_users = list(db.scalars(select(User).order_by(User.id)))
        assert [is_shop_foreman(u) for u in all_users] == [True, True, False, False]
        assert [scenario_for(u) for u in all_users] == ['shop', 'shop', 'foreman', 'foreman']
        assert list(db.scalars(select(User.id).where(shop_foreman_filter()).order_by(User.id))) == [1, 2]
    engine.dispose()


def test_foreman_base_role_gets_workshop_scenario_and_reminders():
    from datetime import datetime, timezone
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool
    from app.assistant_reminders import collect
    from app.database import Base, get_db
    from app.models import AccessRole, ShopRecord, User
    from app.routers import assistant
    from app.security import create_token

    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    now = datetime.now(timezone.utc)
    with Session(engine) as db:
        db.add_all([
            AccessRole(code='custom_shop', title='Цех', base_role='foreman', work_mode='foreman', permissions=[], page_modes={}),
            AccessRole(code='unbased', title='Без базы', work_mode='foreman', permissions=[], page_modes={}),
            User(id=1, username='custom', full_name='Цех', password_hash='!', role='custom_shop',
                 code='ВСМ-015', is_shop_foreman=True),
            User(id=2, username='regular', full_name='Прораб', password_hash='!', role='foreman',
                 code='ВСМ-025', is_shop_foreman=True),
            User(id=3, username='unbased', full_name='Без базы', password_hash='!', role='unbased',
                 code='ВСМ-035', is_shop_foreman=True),
            ShopRecord(record_date=now.date(), position_no='TEST', weight=1, linked=False),
        ])
        db.commit()
        assert {event.user_id for event in collect(db, now) if event.kind == 'shop_mismatch'} == {1, 2}
    app = FastAPI()
    app.include_router(assistant.router, prefix='/api')

    def local_db():
        with Session(engine, autoflush=False) as db:
            yield db

    app.dependency_overrides[get_db] = local_db
    with TestClient(app) as api:
        headers = lambda uid, role: {'Authorization': 'Bearer ' + create_token(uid, role, role, 0)}
        response = api.get('/api/assistant/briefing', headers=headers(1, 'custom_shop'))
        assert response.status_code == 200 and response.json()['scenario'] == 'shop'
        assert api.get('/api/assistant/briefing', headers=headers(3, 'unbased')).status_code == 403
    engine.dispose()
