import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import AccessRole, AuditLog, DisplayBranding, Site, User
from app.routers import branding
from app.security import create_token


@pytest.fixture
def system():
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([AccessRole(code='admin', title='Admin', permissions=[], page_modes={}, revision=1),
                    User(id=1, username='admin', full_name='Admin', password_hash='!', role='admin'),
                    User(id=2, username='foreman', full_name='Foreman', password_hash='!', role='foreman'),
                    Site(id=1, name='Existing site')])
        db.commit()
    app = FastAPI()
    app.include_router(branding.router, prefix='/api')
    def local_db():
        with Session(engine, autoflush=False) as db:
            yield db
    app.dependency_overrides[get_db] = local_db
    token = lambda uid, name, role: {'Authorization': 'Bearer ' + create_token(uid, name, role, 0)}
    with TestClient(app) as client:
        yield engine, client, token(1, 'admin', 'admin'), token(2, 'foreman', 'foreman')
    engine.dispose()


def test_names_are_public_persistent_and_admin_only(system):
    engine, client, admin, foreman = system
    original = client.get('/api/branding').json()
    assert original == {'title': branding.DEFAULT_TITLE, 'short_title': branding.DEFAULT_SHORT_TITLE,
                        'revision': 0, 'custom': False}
    new = {'title': '  Новый объект  ', 'short_title': 'Новый · объект', 'revision': 0}
    assert client.put('/api/admin/branding', json=new).status_code == 401
    assert client.put('/api/admin/branding', json=new, headers=foreman).status_code == 403
    response = client.put('/api/admin/branding', json=new, headers=admin)
    assert response.status_code == 200
    assert response.json() == {'title': 'Новый объект', 'short_title': 'Новый · объект',
                               'revision': 1, 'custom': True}
    assert client.get('/api/branding').json() == response.json()
    assert client.put('/api/admin/branding', json=new, headers=admin).status_code == 409
    with Session(engine) as db:
        assert db.get(DisplayBranding, 1).title == 'Новый объект'
        assert db.get(Site, 1).name == 'Existing site'
        audit = db.scalar(select(AuditLog).where(AuditLog.action == 'branding_update'))
        assert audit.user_id == 1 and audit.detail['before'] == original
        assert audit.detail['after'] == response.json()


@pytest.mark.parametrize('field,value', [('title', '  '), ('short_title', 'x' * 256), ('title', 'bad\nname')])
def test_rejects_invalid_names(system, field, value):
    _, client, admin, _ = system
    data = {'title': 'Title', 'short_title': 'Short', 'revision': 0, field: value}
    assert client.put('/api/admin/branding', json=data, headers=admin).status_code == 422
    assert client.get('/api/branding').json()['revision'] == 0
