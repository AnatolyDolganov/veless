import io

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import AccessRole, Organization, Position, User, Worker
from app.routers import imports_excel, refs, users
from app.security import create_token, hash_password


@pytest.fixture
def system():
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)

    @event.listens_for(engine, 'connect')
    def foreign_keys(connection, _):
        connection.execute('PRAGMA foreign_keys=ON')

    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([AccessRole(code='admin', title='Admin', permissions=[], page_modes={}, revision=1),
                    User(id=1, username='admin', full_name='Admin', password_hash=hash_password('secret1'), role='admin'),
                    Organization(id=1, name='Организация А', code_prefix='ОРГА'),
                    Position(id=1, name='Старый инженер', kind='itr'),
                    Worker(id=1, full_name='Прежний ИТР', position_id=1, organization_id=1),
                    Worker(id=2, full_name='Рабочий')])
        db.commit()
    app = FastAPI()
    for router in (refs.router, imports_excel.router, users.router):
        app.include_router(router, prefix='/api')
    def local_db():
        with Session(engine, autoflush=False) as db:
            yield db
    app.dependency_overrides[get_db] = local_db
    with TestClient(app, headers={'Authorization': 'Bearer ' + create_token(1, 'admin', 'admin', 0)}) as client:
        yield client
    engine.dispose()


def excel(rows):
    wb = Workbook()
    for row in rows:
        wb.active.append(row)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def test_itr_import_and_user_link(system):
    api = system
    created = api.post('/api/refs/itr', json={'data': {'full_name': 'Без должности', 'organization_id': 1}})
    assert created.status_code == 201, created.text
    assert {w['full_name'] for w in api.get('/api/refs/itr').json()['items']} == {'Прежний ИТР', 'Без должности'}
    assert [w['full_name'] for w in api.get('/api/refs/workers?staff_kind=worker').json()['items']] == ['Рабочий']
    rows = [['ФИО', 'Организация', 'Должность', 'Телефон'],
            ['Иванов Иван', 'Организация А', 'Инженер', '123'],
            ['Иванов Иван', 'Организация Б', '', '456']]
    file = {'file': ('staff.xlsx', excel(rows), 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')}
    preview = api.post('/api/imports/preview?resource=itr', files=file).json()
    assert preview['ok'] and preview['duplicates']['in_file'] == 0
    body = {'resource': 'itr', 'mode': 'skip', 'mapping': preview['mapping'], 'rows': preview['rows']}
    result = api.post('/api/imports/apply', json=body).json()
    assert result['created'] == 2 and result['errors'] == []
    preview2 = api.post('/api/imports/preview?resource=itr', files=file).json()
    assert preview2['duplicates']['in_db'] == 2
    assert api.post('/api/imports/apply', json=body).json()['skipped'] == 2
    body['mode'] = 'update'
    body['rows'][0]['phone'] = '789'
    assert api.post('/api/imports/apply', json=body).json()['updated'] == 2
    people = api.get('/api/refs/itr', params={'search': 'Иванов'}).json()['items']
    assert len(people) == 2 and {w['organization'] for w in people} == {'Организация А', 'Организация Б'}
    person = next(w for w in people if w['organization'] == 'Организация А')
    assert person['phone'] == '789'
    user = api.post('/api/users', json={'username': 'ivanov', 'password': 'Secret123!', 'full_name': person['full_name'],
                    'role': 'admin', 'worker_id': person['id'], 'organization_id': person['organization_id'],
                    'position': person['position'], 'phone': person['phone']})
    assert user.status_code == 201, user.text
    assert user.json()['worker_id'] == person['id']
    body['mode'] = 'delete'
    result = api.post('/api/imports/apply', json=body).json()
    assert result['deleted'] == 1 and result['deactivated'] == 1 and not result['errors']
    assert api.get('/api/refs/itr', params={'active': False, 'search': 'Иванов'}).json()['items'][0]['id'] == person['id']


def test_itr_import_requires_organization(system):
    file = {'file': ('staff.xlsx', excel([['ФИО', 'Организация'], ['Иванов', '']]))}
    preview = system.post('/api/imports/preview?resource=itr', files=file).json()
    assert not preview['ok'] and preview['blocking_errors']
    response = system.post('/api/imports/apply', json={'resource': 'itr', 'mode': 'skip', 'mapping': {},
                                                       'rows': [{'full_name': 'Иванов'}]}).json()
    assert response['created'] == 0 and response['errors']


def test_existing_worker_can_become_itr_without_duplicate(system):
    api = system
    rows = [['ФИО', 'Организация', 'Должность'], ['Рабочий', ' организация а ', 'Инженер']]
    # Existing worker belongs to this organization; capitalization in Excel differs.
    assert api.patch('/api/refs/workers/2', json={'data': {'organization_id': 1}}).status_code == 200
    file = {'file': ('staff.xlsx', excel(rows))}
    preview = api.post('/api/imports/preview?resource=itr', files=file).json()
    assert preview['duplicates']['in_db'] == 1
    body = {'resource': 'itr', 'mode': 'skip', 'mapping': preview['mapping'], 'rows': preview['rows']}
    assert api.post('/api/imports/apply', json=body).json()['skipped'] == 1
    body['mode'] = 'update'
    result = api.post('/api/imports/apply', json=body).json()
    assert result['updated'] == 1 and result['created'] == 0
    itr = api.get('/api/refs/itr', params={'search': 'Рабочий'}).json()['items']
    assert len(itr) == 1 and itr[0]['id'] == 2 and itr[0]['organization_id'] == 1
    assert [o['name'] for o in api.get('/api/refs/organizations').json()['items']] == ['Организация А']


def test_worker_import_delete_preserves_linked_user(system):
    api = system
    response = api.post('/api/users', json={'username': 'workeruser', 'password': 'Secret123!',
                                            'full_name': 'Рабочий', 'role': 'admin', 'worker_id': 2,
                                            'organization_id': 1, 'position': 'Мастер'})
    assert response.status_code == 201
    result = api.post('/api/imports/apply', json={'resource': 'workers', 'mode': 'delete',
                                                  'mapping': {}, 'rows': [{'full_name': 'Рабочий'}]}).json()
    assert result['deactivated'] == 1 and not result['errors']
    assert api.get('/api/refs/workers', params={'active': False, 'search': 'Рабочий'}).json()['items'][0]['id'] == 2
