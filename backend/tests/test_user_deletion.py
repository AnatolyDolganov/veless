from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import (AccessRole, AuditLog, Photo, ShiftReport, ShiftWorkItem, Site,
                        TelegramLink, TelegramLinkCode, User, WorkFact, WorkType)
from app.routers import auth, reports, users
from app.security import create_token, hash_password


@pytest.fixture
def system():
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)

    @event.listens_for(engine, 'connect')
    def foreign_keys(connection, _):
        connection.execute('PRAGMA foreign_keys=ON')

    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            AccessRole(code='admin', title='Admin', permissions=[], page_modes={}, revision=1),
            User(id=1, username='admin', full_name='Admin', password_hash=hash_password('secret1'), role='admin'),
            User(id=2, username='testuser', full_name='Test Foreman', password_hash=hash_password('secret2'),
                 role='foreman', email='test@example.com', phone='123'),
            User(id=3, username='other', full_name='Other', password_hash='!', role='foreman'),
            Site(id=1, name='Test site'), WorkType(id=1, name='Test work'),
        ])
        db.flush()
        db.add_all([ShiftReport(id=1, site_id=1, foreman_id=2, report_date=date(2026, 1, 1)),
                    ShiftReport(id=2, site_id=1, foreman_id=2, report_date=date(2026, 1, 2)),
                    ShiftReport(id=3, site_id=1, foreman_id=3, report_date=date(2026, 1, 1)),
                    TelegramLink(user_id=2, telegram_id=100),
                    TelegramLinkCode(user_id=2, code_hash='x', expires_at=datetime.now(timezone.utc) + timedelta(hours=1))])
        db.flush()
        db.add_all([WorkFact(id=1, site_id=1, foreman_id=2, report_id=1, work_type_id=1,
                             fact_date=date(2026, 1, 1), volume=2),
                    WorkFact(id=2, site_id=1, foreman_id=2, work_type_id=1,
                             fact_date=date(2026, 1, 1), volume=3)])
        db.flush()
        db.add_all([ShiftWorkItem(report_id=1, fact_id=1, work_type_id=1, volume=2),
                    Photo(id=1, report_id=1, fact_id=1, filename='photo.jpg', storage_key='test/photo.jpg')])
        db.commit()
    app = FastAPI()
    for router in (users.router, reports.router, auth.router):
        app.include_router(router, prefix='/api' if router is not auth.router else '/api/auth')

    def local_db():
        with Session(engine, autoflush=False) as db:
            yield db

    app.dependency_overrides[get_db] = local_db
    token = lambda uid, name, role: {'Authorization': 'Bearer ' + create_token(uid, name, role, 0)}
    with TestClient(app) as client:
        yield engine, client, token(1, 'admin', 'admin'), token(2, 'testuser', 'foreman')
    engine.dispose()


@pytest.mark.parametrize('delete_reports', [False, True])
def test_delete_user_preserves_or_deletes_reports(system, delete_reports):
    engine, api, admin, foreman = system
    assert api.delete('/api/users/2?delete_reports=true', headers=foreman).status_code == 403
    assert api.delete('/api/users/1?delete_reports=false', headers=admin).status_code == 400
    assert api.delete('/api/users/2', headers=admin).status_code == 422
    response = api.delete(f'/api/users/2?delete_reports={str(delete_reports).lower()}', headers=admin)
    assert response.status_code == 200, response.text
    assert response.json()['reports_deleted'] == (2 if delete_reports else 0)
    assert api.get('/api/auth/me', headers=foreman).status_code == 401
    assert api.post('/api/auth/login', json={'username': 'testuser', 'password': 'secret2'}).status_code == 401
    assert api.post('/api/users/2/activate', headers=admin).status_code == 404
    assert api.patch('/api/users/2', headers=admin, json={'is_active': True}).status_code == 404
    assert api.delete('/api/users/2?delete_reports=false', headers=admin).status_code == 404
    assert 2 not in [u['id'] for u in api.get('/api/users', headers=admin).json()['items']]
    with Session(engine) as db:
        user = db.get(User, 2)
        assert user.is_deleted and not user.is_active and user.full_name == 'Test Foreman'
        assert user.username != 'testuser' and user.email is None and user.phone is None
        assert not db.scalars(select(TelegramLink)).all() and not db.scalars(select(TelegramLinkCode)).all()
        assert db.get(ShiftReport, 3) is not None and db.get(WorkFact, 2) is not None
        assert (db.get(ShiftReport, 1) is None) == delete_reports
        assert (db.get(ShiftReport, 2) is None) == delete_reports
        assert (db.get(WorkFact, 1) is None) == delete_reports
        photo = db.get(Photo, 1)
        assert (photo.report_id is None) == delete_reports
        assert (photo.fact_id is None) == delete_reports
        audit = db.scalar(select(AuditLog).where(AuditLog.action == 'user_delete'))
        assert audit.user_id == 1 and audit.detail['delete_reports'] == delete_reports
    if not delete_reports:
        response = api.get('/api/reports/1', headers=admin)
        assert response.status_code == 200, response.text
        assert 'Test Foreman' in response.text


def test_deletion_rolls_back_if_report_removal_fails(system, monkeypatch):
    engine, api, admin, _ = system
    original = reports._delete_report
    def fail_on_second(db, rid, request, user):
        if rid == 2:
            raise RuntimeError('test failure')
        original(db, rid, request, user)
    monkeypatch.setattr(reports, '_delete_report', fail_on_second)
    with pytest.raises(RuntimeError):
        api.delete('/api/users/2?delete_reports=true', headers=admin)
    with Session(engine) as db:
        assert not db.get(User, 2).is_deleted
        assert db.get(ShiftReport, 1) is not None and db.get(ShiftReport, 2) is not None
        assert db.get(WorkFact, 1) is not None
        assert db.scalar(select(AuditLog).where(AuditLog.action == 'report_delete')) is None


def test_demo_seed_does_not_recreate_deleted_account(system, monkeypatch):
    from app import seed

    engine, api, admin, _ = system
    assert api.delete('/api/users/2?delete_reports=false', headers=admin).status_code == 200
    monkeypatch.setattr(seed, 'USERS', [('testuser', 'Test Foreman', 'foreman', 'Foreman', None, None)])
    monkeypatch.setattr(seed.settings, 'demo_users', True)
    with Session(engine) as db:
        seed.seed_users(db)
        assert db.scalar(select(User).where(User.username == 'testuser')) is None
        assert db.get(User, 2).is_deleted and not db.get(User, 2).is_active


def test_previously_loaded_user_cannot_create_report_after_deletion(system):
    engine, api, admin, _ = system
    with Session(engine, autoflush=False) as db:
        stale_user = db.get(User, 2)
        assert api.delete('/api/users/2?delete_reports=true', headers=admin).status_code == 200
        with pytest.raises(HTTPException) as error:
            reports.get_or_create_report(db, stale_user, date(2026, 1, 3), 'day')
        assert error.value.status_code == 401
    with Session(engine) as db:
        assert db.scalars(select(ShiftReport).where(ShiftReport.foreman_id == 2)).all() == []
