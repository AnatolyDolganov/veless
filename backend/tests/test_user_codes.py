from concurrent.futures import ThreadPoolExecutor, TimeoutError
from threading import Event
from datetime import date
from io import BytesIO

from openpyxl import load_workbook

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from app.database import Base, get_db
from app.models import AccessRole, Organization, ShiftReport, Site, User, UserCodeSequence
from app.routers import refs, reports, users
from app.security import create_token, hash_password


@pytest.fixture
def system(tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path}/test.db', connect_args={'check_same_thread': False, 'timeout': 20})

    @event.listens_for(engine, 'connect')
    def foreign_keys(connection, _):
        connection.execute('PRAGMA foreign_keys=ON')

    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            AccessRole(code='admin', title='Admin', permissions=[], page_modes={}, revision=1),
            AccessRole(code='foreman', title='Прораб', permissions=[], page_modes={}, revision=1),
            User(id=1, username='admin', full_name='Admin', password_hash=hash_password('secret1'), role='admin'),
            Organization(id=1, name='Организация', code_prefix='ВСМ'),
            Organization(id=2, name='Другая организация', code_prefix='ВСМ'),
            Organization(id=3, name='Без сокращения'),
            Organization(id=4, name='Цех', code_prefix='ЦЕХ'),
        ])
        db.commit()
    app = FastAPI()
    app.include_router(users.router, prefix='/api')
    app.include_router(refs.router, prefix='/api')
    app.include_router(reports.router, prefix='/api')
    def local_db():
        with Session(engine, autoflush=False) as db:
            yield db
    app.dependency_overrides[get_db] = local_db
    headers = {'Authorization': 'Bearer ' + create_token(1, 'admin', 'admin', 0)}
    with TestClient(app, headers=headers) as client:
        yield engine, client
    engine.dispose()


def payload(name, position='Мастер', org=1, **kwargs):
    return {'username': name, 'password': 'TestPass123!', 'full_name': name, 'role': 'foreman',
            'organization_id': org, 'position': position, **kwargs}


def test_generated_codes_by_series_and_collision(system):
    engine, api = system
    first = api.post('/api/users', json=payload('first', is_shop_foreman=True)).json()
    assert first['code'] == 'ВСМ-015' and first['is_shop_foreman']
    assert api.post('/api/users', json=payload('second')).json()['code'] == 'ВСМ-025'
    assert api.post('/api/users', json=payload('other_org', org=2)).json()['code'] == 'ВСМ-035'
    leader = api.post('/api/users', json=payload('leader', 'Руководитель проекта')).json()
    assert leader['code'] == 'ВСМ-011'
    override = api.post('/api/users', json=payload('override', 'Геодезист', code_series=6)).json()
    assert override['code'] == 'ВСМ-016'
    normal = api.post('/api/users', json=payload('notshop', org=4)).json()
    assert normal['code'] == 'ЦЕХ-015' and not normal['is_shop_foreman']
    assert api.post(f"/api/users/{first['id']}/auto-code").json()['code'] == first['code']
    assert api.patch(f"/api/users/{leader['id']}", json={'code': 'всм-015'}).status_code == 409
    assert api.patch(f"/api/users/{first['id']}", json={'code': 'OLD-01'}).status_code == 200
    assert api.post('/api/users', json=payload('next')).json()['code'] == 'ВСМ-045'
    with Session(engine) as db:
        assert db.get(UserCodeSequence, ('ВСМ', 5)).last_number == 4


def test_existing_codes_validation_and_exhaustion(system):
    engine, api = system
    with Session(engine) as db:
        db.add(User(username='historical', full_name='Old', password_hash='!', role='foreman',
                    code='всм-985', is_active=False, is_deleted=True))
        db.commit()
    assert api.post('/api/users', json=payload('last')).json()['code'] == 'ВСМ-995'
    result = api.post('/api/users', json=payload('overflow'))
    assert result.status_code == 409 and 'исчерпана' in result.text
    assert api.post('/api/users', json=payload('no_org', org=None)).status_code == 422
    assert api.post('/api/users', json=payload('no_prefix', org=3)).status_code == 422
    assert api.post('/api/users', json=payload('no_job', position=None)).status_code == 422
    assert api.post('/api/users', json=payload('manual', code='MANUAL')).status_code == 422
    assert api.post('/api/users', json=payload('invalid', code_series=8)).status_code == 422
    assert api.post('/api/users', json=payload('fallback', position=None, code_series=7)).json()['code'] == 'ВСМ-017'


def test_existing_codes_are_preserved_and_series_numbers_do_not_conflict(system):
    engine, api = system
    with Session(engine) as db:
        db.add_all([
            User(username='old', full_name='Старый', password_hash='!', role='foreman', code='всм-015'),
            User(username='other', full_name='Другой', password_hash='!', role='foreman', code='ВСМ-016'),
            User(username='legacy', full_name='Прежний', password_hash='!', role='foreman', code='ПС-014'),
        ])
        db.commit()
    assert api.post('/api/users', json=payload('new')).json()['code'] == 'ВСМ-025'
    assert api.post('/api/users', json=payload('engineer', 'Инженер')).json()['code'] == 'ВСМ-014'
    with Session(engine) as db:
        assert db.scalar(select(User).where(User.username == 'legacy')).code == 'ПС-014'
        assert db.scalar(select(User).where(User.username == 'old')).code == 'всм-015'


def test_organization_with_users_is_deactivated_instead_of_deleted(system):
    engine, api = system
    assert api.post('/api/users', json=payload('employee')).status_code == 201
    response = api.delete('/api/refs/organizations/1', params={'force': True})
    assert response.status_code == 409
    with Session(engine) as db:
        assert db.get(Organization, 1).is_active is False
        assert db.scalar(select(User).where(User.username == 'employee')).organization_id == 1


def test_legacy_account_without_code_can_be_numbered(system):
    engine, api = system
    with Session(engine) as db:
        legacy = User(username='legacy', full_name='Старый сотрудник', password_hash='!', role='foreman',
                      organization_id=1, position='Мастер', is_shop_foreman=True)
        db.add(legacy)
        db.commit()
        uid = legacy.id
    response = api.post(f'/api/users/{uid}/auto-code')
    assert response.status_code == 200
    assert response.json()['code'] == 'ВСМ-015' and response.json()['is_shop_foreman']


def test_concurrent_creation_allocates_distinct_codes(system):
    engine, api = system
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda i: api.post('/api/users', json=payload(f'parallel{i}')), range(4)))
    assert all(r.status_code == 201 for r in responses), [r.text for r in responses]
    assert {r.json()['code'] for r in responses} == {'ВСМ-015', 'ВСМ-025', 'ВСМ-035', 'ВСМ-045'}
    with Session(engine) as db:
        assert len(list(db.scalars(select(User).where(User.username.like('parallel%'))))) == 4


def test_organization_prefix_change_serializes_with_code_assignment(system, monkeypatch):
    _, api = system
    allocated, release = Event(), Event()
    original = users.allocate_user_code

    def delayed(db, *args, **kwargs):
        code = original(db, *args, **kwargs)
        allocated.set()
        if not release.wait(5):
            raise RuntimeError('timed out waiting for prefix update')
        return code

    monkeypatch.setattr(users, 'allocate_user_code', delayed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        created = pool.submit(api.post, '/api/users', json=payload('race'))
        try:
            assert allocated.wait(5)
            updated = pool.submit(api.patch, '/api/refs/organizations/1', json={'data': {'code_prefix': 'НОВ'}})
            with pytest.raises(TimeoutError):
                updated.result(timeout=0.2)
        finally:
            release.set()
        assert created.result(timeout=10).json()['code'] == 'ВСМ-015'
        assert updated.result(timeout=10).json()['code_prefix'] == 'НОВ'
    assert api.post('/api/users', json=payload('after')).json()['code'] == 'НОВ-015'


def test_admin_assigns_and_changes_optional_letter(system):
    engine, api = system
    first = api.post('/api/users', json=payload('letteruser', code_letter='К'))
    assert first.status_code == 201, first.text
    user = first.json()
    assert (user['code'], user['code_base'], user['code_letter']) == ('ВСМ-015-к', 'ВСМ-015', 'к')
    assert api.post('/api/users', json=payload('next')).json()['code'] == 'ВСМ-025'
    changed = api.patch(f"/api/users/{user['id']}", json={'code_letter': 'М'})
    assert changed.status_code == 200 and changed.json()['code'] == 'ВСМ-015-м'
    assert api.patch(f"/api/users/{user['id']}", json={'code_letter': '12'}).status_code == 422
    assert api.patch(f"/api/users/{user['id']}", json={'code_letter': '1'}).status_code == 422
    assert api.patch(f"/api/users/{user['id']}", json={'code_letter': ''}).json()['code'] == 'ВСМ-015'
    assert api.patch(f"/api/users/{user['id']}", json={'code': 'ВСМ-015', 'code_letter': 'к'}).json()['code'] == 'ВСМ-015-к'
    duplicate = api.patch(f"/api/users/{user['id']}", json={'code': 'ВСМ-025', 'code_letter': 'м'})
    assert duplicate.status_code == 409
    foreman = {'Authorization': 'Bearer ' + create_token(user['id'], 'letteruser', 'foreman', 0)}
    assert api.patch(f"/api/users/{user['id']}", headers=foreman, json={'code_letter': 'м'}).status_code == 403
    with Session(engine) as db:
        assert db.get(User, user['id']).code == 'ВСМ-015-к'


def test_lettered_existing_code_reserves_the_number(system):
    engine, api = system
    with Session(engine) as db:
        db.add(User(username='oldletter', full_name='Old', password_hash='!', role='foreman', code='всм-015-К'))
        db.commit()
    created = api.post('/api/users', json=payload('newletter', code_letter='м'))
    assert created.status_code == 201 and created.json()['code'] == 'ВСМ-025-м'
    assert api.patch(f"/api/users/{created.json()['id']}", json={'code': 'ВСМ-015-м'}).status_code == 409


def test_reports_filter_and_sort_by_letter_before_pagination(system):
    engine, api = system
    with Session(engine) as db:
        db.add(Site(id=1, name='Тест'))
        db.add_all([
            User(id=10, username='f1', full_name='Первый', password_hash='!', role='foreman', code='ВСМ-125-м'),
            User(id=11, username='f2', full_name='Второй', password_hash='!', role='foreman', code='ВСМ-135-К'),
            User(id=12, username='f3', full_name='Третий', password_hash='!', role='foreman', code='ВСМ-145'),
            User(id=13, username='f4', full_name='Четвёртый', password_hash='!', role='foreman', code='ВСМ-155-к'),
        ])
        db.flush()
        for i in range(4):
            db.add(ShiftReport(id=i+1, site_id=1, foreman_id=10+i, report_date=date(2026, 12, i+1), shift='day'))
        db.commit()
    params = {'date_from': '2026-12-01', 'date_to': '2026-12-31'}
    result = api.get('/api/reports', params={**params, 'code_letter': 'К', 'limit': 1, 'offset': 1}).json()
    assert result['total'] == 2 and [r['foreman_code'] for r in result['items']] == ['ВСМ-135-К']
    assert result['items'][0]['foreman_code_letter'] == 'к'
    result = api.get('/api/reports', params={**params, 'sort_by': 'letter', 'limit': 2, 'offset': 1}).json()
    assert result['total'] == 4 and [r['foreman_code'] for r in result['items']] == ['ВСМ-135-К', 'ВСМ-125-м']
    assert api.get('/api/reports', params={**params, 'code_letter': 'к', 'search': 'Второй'}).json()['total'] == 1
    assert api.get('/api/reports', params={**params, 'code_letter': '12'}).status_code == 422
    foreman = {'Authorization': 'Bearer ' + create_token(10, 'f1', 'foreman', 0)}
    assert api.get('/api/reports', headers=foreman, params={**params, 'sort_by': 'letter'}).json()['total'] == 1
    workbook = api.get('/api/reports/1/shift.xlsx')
    assert workbook.status_code == 200, workbook.text
    wb = load_workbook(BytesIO(workbook.content), data_only=True)
    assert any(cell.value == 'ВСМ-125-м' for ws in wb for row in ws for cell in row)
