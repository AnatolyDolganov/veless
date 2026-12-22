import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import AccessRole, Organization, User
from app.routers import refs
from app.security import create_token, hash_password


@pytest.fixture
def system():
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            AccessRole(code='admin', title='Администратор', permissions=[], page_modes={}),
            AccessRole(code='engineer', title='Инженер', permissions=[], page_modes={}),
            User(id=1, username='admin', full_name='Admin', role='admin', password_hash=hash_password('secret1')),
            User(id=2, username='engineer', full_name='Engineer', role='engineer', password_hash=hash_password('secret1')),
            Organization(id=1, name='Пример'),
        ])
        db.commit()
    app = FastAPI()
    app.include_router(refs.router, prefix='/api')
    def local_db():
        with Session(engine, autoflush=False) as db:
            yield db
    app.dependency_overrides[get_db] = local_db
    token = lambda uid, role: {'Authorization': 'Bearer ' + create_token(uid, role, role, 0)}
    with TestClient(app) as api:
        yield api, token(1, 'admin'), token(2, 'engineer')
    engine.dispose()


def test_prefix_is_managed_by_admin(system):
    api, admin, engineer = system
    result = api.patch('/api/refs/organizations/1', headers=admin, json={'data': {'code_prefix': ' всм '}})
    assert result.status_code == 200 and result.json()['code_prefix'] == 'ВСМ'
    assert api.patch('/api/refs/organizations/1', headers=engineer,
                     json={'data': {'code_prefix': 'ДР'}}).status_code == 403
    assert api.patch('/api/refs/organizations/1', headers=engineer,
                     json={'data': {'name': 'Новое имя'}}).status_code == 200
    assert api.patch('/api/refs/organizations/1', headers=admin,
                     json={'data': {'code_prefix': 'ВСМ-1'}}).status_code == 422
    rows = api.get('/api/refs/organizations', headers=admin).json()['items']
    assert rows[0]['code_prefix'] == 'ВСМ'
