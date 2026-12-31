"""Тесты двухфакторной аутентификации (TOTP + резервные коды)."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

import pyotp
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import totp as totp_util
from app.database import Base, get_db
from app.models import AccessRole, User
from app.routers import auth, users
from app.security import create_token, hash_password


@pytest.fixture
def system():
    """Фикстура: in-memory SQLite, админ, тестовый пользователь."""
    from app import rate_limit
    rate_limit._hits.clear()  # сброс in-memory лимитов между тестами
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
                 role='foreman'),
        ])
        db.commit()
    app = FastAPI()
    app.include_router(auth.router, prefix='/api/auth')
    app.include_router(users.router, prefix='/api')

    def local_db():
        with Session(engine, autoflush=False) as db:
            yield db

    app.dependency_overrides[get_db] = local_db
    with TestClient(app) as client:
        yield engine, client


def test_login_without_2fa(system):
    """Обычный вход без 2FA даёт access_token."""
    engine, api = system
    response = api.post('/api/auth/login', json={'username': 'admin', 'password': 'secret1'})
    assert response.status_code == 200
    data = response.json()
    assert 'access_token' in data
    assert 'user' in data
    assert data['user']['username'] == 'admin'
    assert data['user']['role'] == 'admin'
    assert data['user']['two_factor_enabled'] is False


def test_login_wrong_password(system):
    """Неверный пароль — 401."""
    engine, api = system
    response = api.post('/api/auth/login', json={'username': 'admin', 'password': 'wrong'})
    assert response.status_code == 401


def test_login_nonexistent_user(system):
    """Несуществующий пользователь — 401."""
    engine, api = system
    response = api.post('/api/auth/login', json={'username': 'nonexistent', 'password': 'any'})
    assert response.status_code == 401


def test_2fa_challenge_when_enabled(system):
    """Вход с включённой 2FA даёт requires_2fa + challenge_token."""
    engine, api = system
    with Session(engine) as db:
        user = db.get(User, 2)
        user.totp_enabled = True
        user.totp_secret = 'JBSWY3DPEHPK3PXP'
        db.commit()
    response = api.post('/api/auth/login', json={'username': 'testuser', 'password': 'secret2'})
    assert response.status_code == 200
    data = response.json()
    assert data['requires_2fa'] is True
    assert 'challenge_token' in data
    assert 'expires_in' in data
    assert 'access_token' not in data
    # Проверим, что challenge_token действительно является JWT с scope=2fa
    from app.security import decode_token
    payload = decode_token(data['challenge_token'])
    assert payload['scope'] == '2fa'


def test_2fa_challenge_when_required_role_without_setup(system, monkeypatch):
    """Роль admin в require_2fa_roles, но 2FA не включена → requires_2fa_setup."""
    engine, api = system
    from app.config import settings
    monkeypatch.setattr(settings, "require_2fa_roles", "admin")
    with Session(engine) as db:
        user = db.get(User, 1)
        user.totp_enabled = False
        db.commit()
    response = api.post('/api/auth/login', json={'username': 'admin', 'password': 'secret1'})
    assert response.status_code == 200
    data = response.json()
    assert data['requires_2fa_setup'] is True
    assert 'challenge_token' in data
    assert 'access_token' not in data
    assert data['challenge_token'] != ''


def test_2fa_verify_success(system):
    """Верный TOTP код даёт access_token."""
    engine, api = system
    with Session(engine) as db:
        user = db.get(User, 2)
        user.totp_enabled = True
        user.totp_secret = 'JBSWY3DPEHPK3PXP'
        user.totp_last_step = None
        db.commit()
    # Получим challenge_token
    response = api.post('/api/auth/login', json={'username': 'testuser', 'password': 'secret2'})
    assert response.status_code == 200
    challenge_token = response.json()['challenge_token']

    # Сгенерируем валидный TOTP код (шаг +1 из-за valid_window=1)
    step = int(time.time() // 30) + 1
    code = pyotp.TOTP('JBSWY3DPEHPK3PXP').at(step * 30)

    response = api.post('/api/auth/2fa/verify', json={'challenge_token': challenge_token, 'code': code})
    assert response.status_code == 200
    data = response.json()
    assert 'access_token' in data
    assert 'user' in data
    assert data['user']['username'] == 'testuser'
    assert data['user']['two_factor_enabled'] is True
    # Проверим, что last_step обновился
    with Session(engine) as db:
        user = db.get(User, 2)
        assert user.totp_last_step == step


def test_2fa_verify_invalid_code(system):
    """Неверный код — 400."""
    engine, api = system
    with Session(engine) as db:
        user = db.get(User, 2)
        user.totp_enabled = True
        user.totp_secret = 'JBSWY3DPEHPK3PXP'
        db.commit()
    response = api.post('/api/auth/login', json={'username': 'testuser', 'password': 'secret2'})
    assert response.status_code == 200
    challenge_token = response.json()['challenge_token']

    response = api.post('/api/auth/2fa/verify', json={'challenge_token': challenge_token, 'code': '000000'})
    assert response.status_code == 400


def test_2fa_verify_replay_protection(system):
    """Повторное использование одного и того же кода TOTP — 400."""
    engine, api = system
    with Session(engine) as db:
        user = db.get(User, 2)
        user.totp_enabled = True
        user.totp_secret = 'JBSWY3DPEHPK3PXP'
        user.totp_last_step = None
        db.commit()
    # Получим challenge_token
    response = api.post('/api/auth/login', json={'username': 'testuser', 'password': 'secret2'})
    assert response.status_code == 200
    challenge_token = response.json()['challenge_token']

    # Сгенерируем валидный код и используем его дважды
    step = int(time.time() // 30) + 1
    code = pyotp.TOTP('JBSWY3DPEHPK3PXP').at(step * 30)

    response1 = api.post('/api/auth/2fa/verify', json={'challenge_token': challenge_token, 'code': code})
    assert response1.status_code == 200
    data1 = response1.json()
    token1 = data1['access_token']

    # Попытка повторного использования того же кода
    response2 = api.post('/api/auth/2fa/verify', json={'challenge_token': challenge_token, 'code': code})
    assert response2.status_code == 400
    # Проверим, что старый токен всё ещё валиден
    response3 = api.get('/api/auth/me', headers={'Authorization': f'Bearer {token1}'})
    assert response3.status_code == 200


def test_2fa_verify_recovery_code(system):
    """Верный резервный код даёт access_token."""
    engine, api = system
    with Session(engine) as db:
        user = db.get(User, 2)
        user.totp_enabled = True
        user.totp_secret = 'JBSWY3DPEHPK3PXP'
        user.totp_last_step = None
        # Генерируем резервные коды
        plain_codes, hashed_codes = totp_util.generate_recovery_codes()
        user.totp_recovery_codes = json.dumps(hashed_codes)
        db.commit()
    # Получим challenge_token
    response = api.post('/api/auth/login', json={'username': 'testuser', 'password': 'secret2'})
    assert response.status_code == 200
    challenge_token = response.json()['challenge_token']

    # Используем один из резервных кодов
    response = api.post('/api/auth/2fa/verify', json={'challenge_token': challenge_token, 'code': plain_codes[0]})
    assert response.status_code == 200
    data = response.json()
    assert 'access_token' in data
    assert data['user']['two_factor_enabled'] is True
    # Проверим, что резервный код был consumed
    with Session(engine) as db:
        user = db.get(User, 2)
        remaining = json.loads(user.totp_recovery_codes)
        assert len(remaining) == 9  # 10 - 1 использованный


def test_2fa_verify_recovery_code_replay(system):
    """Повторное использование того же резервного кода — 400."""
    engine, api = system
    with Session(engine) as db:
        user = db.get(User, 2)
        user.totp_enabled = True
        user.totp_secret = 'JBSWY3DPEHPK3PXP'
        user.totp_last_step = None
        plain_codes, hashed_codes = totp_util.generate_recovery_codes()
        user.totp_recovery_codes = json.dumps(hashed_codes)
        db.commit()
    response = api.post('/api/auth/login', json={'username': 'testuser', 'password': 'secret2'})
    assert response.status_code == 200
    challenge_token = response.json()['challenge_token']

    # Используем один резервный код дважды
    response1 = api.post('/api/auth/2fa/verify', json={'challenge_token': challenge_token, 'code': plain_codes[0]})
    assert response1.status_code == 200

    response2 = api.post('/api/auth/2fa/verify', json={'challenge_token': challenge_token, 'code': plain_codes[0]})
    assert response2.status_code == 400


def test_2fa_setup_before_enable(system):
    """Запрос setup 2FA до enable возвращает секрет и QR."""
    engine, api = system
    # Получим токен админа для авторизации
    response = api.post('/api/auth/login', json={'username': 'admin', 'password': 'secret1'})
    assert response.status_code == 200
    data = response.json()
    assert 'access_token' in data
    token = data['access_token']

    response = api.post('/api/auth/2fa/setup', headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 200
    data = response.json()
    assert 'secret' in data
    assert 'otpauth_uri' in data
    assert 'qr_code' in data
    assert data['qr_code'].startswith('data:image/png;base64,')


def test_2fa_setup_already_enabled(system):
    """2FA уже включена — 400."""
    engine, api = system
    with Session(engine) as db:
        user = db.get(User, 2)
        user.totp_enabled = True
        db.commit()
    token = create_token(2, 'testuser', 'foreman', 0)

    response = api.post('/api/auth/2fa/setup', headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 400


def test_2fa_enable_success(system):
    """Включение 2FA с верным кодом даёт recovery_codes."""
    engine, api = system
    # Получим токен админа
    response = api.post('/api/auth/login', json={'username': 'admin', 'password': 'secret1'})
    assert response.status_code == 200
    data = response.json()
    assert 'access_token' in data
    token = data['access_token']

    # Запрос setup
    response = api.post('/api/auth/2fa/setup', headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 200
    data = response.json()
    secret = data['secret']

    # Сгенерируем валидный код
    step = int(time.time() // 30) + 1
    code = pyotp.TOTP(secret).at(step * 30)

    response = api.post('/api/auth/2fa/enable', json={'code': code}, headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 200
    data = response.json()
    assert data['ok'] is True
    assert 'recovery_codes' in data
    assert len(data['recovery_codes']) == 10
    assert data['two_factor_enabled'] is True

    # Проверим, что 2FA реально включена
    with Session(engine) as db:
        user = db.get(User, 1)
        assert bool(user.totp_enabled) is True
        assert user.totp_secret is not None
        assert user.totp_recovery_codes is not None


def test_2fa_enable_with_challenge(system, monkeypatch):
    """Принудительная настройка 2FA: challenge (scope 2fa_setup) → setup+enable → session сразу."""
    engine, api = system
    from app.config import settings
    monkeypatch.setattr(settings, "require_2fa_roles", "foreman")

    response = api.post('/api/auth/login', json={'username': 'testuser', 'password': 'secret2'})
    assert response.status_code == 200
    data = response.json()
    assert data.get('requires_2fa_setup') is True
    challenge_token = data['challenge_token']

    response = api.post('/api/auth/2fa/setup', json={'challenge_token': challenge_token})
    assert response.status_code == 200
    secret = response.json()['secret']

    step = int(time.time() // 30) + 1
    code = pyotp.TOTP(secret).at(step * 30)

    response = api.post('/api/auth/2fa/enable', json={'code': code, 'challenge_token': challenge_token})
    assert response.status_code == 200
    data = response.json()
    assert data['ok'] is True
    assert len(data['recovery_codes']) == 10
    assert 'session' in data
    session_token = data['session']['access_token']
    assert data['session']['user']['two_factor_enabled'] is True

    # Старый challenge_token погашен (отзыв токенов)
    response = api.post('/api/auth/2fa/verify', json={'challenge_token': challenge_token, 'code': code})
    assert response.status_code == 401

    # Выданная сессия работает на обычном API
    response = api.get('/api/auth/me', headers={'Authorization': f'Bearer {session_token}'})
    assert response.status_code == 200
    assert response.json()['two_factor_enabled'] is True


def test_2fa_enable_invalid_code(system):
    """Неверный код при enable — 400, 2FA остаётся выключенной."""
    engine, api = system
    response = api.post('/api/auth/login', json={'username': 'admin', 'password': 'secret1'})
    assert response.status_code == 200
    data = response.json()
    assert 'access_token' in data
    token = data['access_token']

    response = api.post('/api/auth/2fa/setup', headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 200
    secret = response.json()['secret']

    step = int(time.time() // 30) + 1
    code = pyotp.TOTP(secret).at(step * 30)

    # Используем неверный код
    response = api.post('/api/auth/2fa/enable', json={'code': '000000'}, headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 400

    # Проверим, что 2FA не включена
    with Session(engine) as db:
        user = db.get(User, 1)
        assert user.totp_enabled is False


def test_2fa_disable_success(system):
    """Отключение 2FA с верным паролем и кодом."""
    engine, api = system
    with Session(engine) as db:
        user = db.get(User, 2)
        user.totp_enabled = True
        user.totp_secret = 'JBSWY3DPEHPK3PXP'
        db.commit()
    token = create_token(2, 'testuser', 'foreman', 0)

    # Сгенерируем валидный код
    step = int(time.time() // 30) + 1
    code = pyotp.TOTP('JBSWY3DPEHPK3PXP').at(step * 30)

    response = api.post('/api/auth/2fa/disable', json={'password': 'secret2', 'code': code},
                        headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 200
    data = response.json()
    assert data['ok'] is True
    assert data['two_factor_enabled'] is False

    # Проверим, что 2FA действительно отключена
    with Session(engine) as db:
        user = db.get(User, 2)
        assert user.totp_enabled is False
        assert user.totp_secret is None
        assert user.totp_recovery_codes is None


def test_2fa_disable_wrong_password(system):
    """Неверный пароль при disable — 400, 2FA остаётся включённой."""
    engine, api = system
    with Session(engine) as db:
        user = db.get(User, 2)
        user.totp_enabled = True
        user.totp_secret = 'JBSWY3DPEHPK3PXP'
        db.commit()
    token = create_token(2, 'testuser', 'foreman', 0)

    step = int(time.time() // 30) + 1
    code = pyotp.TOTP('JBSWY3DPEHPK3PXP').at(step * 30)

    response = api.post('/api/auth/2fa/disable', json={'password': 'wrong', 'code': code},
                        headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 400

    # Проверим, что 2FA остаётся включённой
    with Session(engine) as db:
        user = db.get(User, 2)
        assert user.totp_enabled is True


def test_2fa_disable_wrong_code(system):
    """Неверный код при disable — 400, 2FA остаётся включённой."""
    engine, api = system
    with Session(engine) as db:
        user = db.get(User, 2)
        user.totp_enabled = True
        user.totp_secret = 'JBSWY3DPEHPK3PXP'
        db.commit()
    token = create_token(2, 'testuser', 'foreman', 0)

    step = int(time.time() // 30) + 1
    code = pyotp.TOTP('JBSWY3DPEHPK3PXP').at(step * 30)

    response = api.post('/api/auth/2fa/disable', json={'password': 'secret2', 'code': '000000'},
                        headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 400

    # Проверим, что 2FA остаётся включённой
    with Session(engine) as db:
        user = db.get(User, 2)
        assert user.totp_enabled is True


def test_2fa_challenge_repeated_wrong_code(system):
    """Повторный verify с тем же challenge и неверным кодом не выдаёт токен (400)."""
    engine, api = system
    with Session(engine) as db:
        user = db.get(User, 2)
        user.totp_enabled = True
        user.totp_secret = 'JBSWY3DPEHPK3PXP'
        db.commit()
    response = api.post('/api/auth/login', json={'username': 'testuser', 'password': 'secret2'})
    assert response.status_code == 200
    challenge_token = response.json()['challenge_token']

    for _ in range(3):
        response = api.post('/api/auth/2fa/verify', json={'challenge_token': challenge_token, 'code': '000000'})
        assert response.status_code == 400
        assert 'access_token' not in response.json()


def test_reset_2fa_admin(system):
    """Админ сбрасывает 2FA у пользователя."""
    engine, api = system
    # Получим токен админа
    response = api.post('/api/auth/login', json={'username': 'admin', 'password': 'secret1'})
    assert response.status_code == 200
    data = response.json()
    assert 'access_token' in data
    admin_token = data['access_token']

    # Включим 2FA у testuser
    token = create_token(2, 'testuser', 'foreman', 0)
    response = api.post('/api/auth/2fa/setup', headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 200
    secret = response.json()['secret']
    step = int(time.time() // 30) + 1
    code = pyotp.TOTP(secret).at(step * 30)
    response = api.post('/api/auth/2fa/enable', json={'code': code}, headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 200

    # Сбросим 2FA через admin endpoint
    response = api.post('/api/users/2/reset-2fa', headers={'Authorization': f'Bearer {admin_token}'})
    assert response.status_code == 200
    data = response.json()
    assert data['ok'] is True
    assert data['user']['two_factor_enabled'] is False
    assert 'totp_secret' not in data['user']
    assert 'totp_recovery_codes' not in data['user']
    with Session(engine) as db:
        u = db.get(User, 2)
        assert not u.totp_enabled
        assert u.totp_secret is None
        assert u.totp_recovery_codes is None

    # Проверим, что старый токен testuser больше не работает
    response = api.get('/api/auth/me', headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 401


def test_reset_2fa_user_not_admin(system):
    """Обычный пользователь не может сбросить 2FA у другого."""
    engine, api = system
    user_token = create_token(2, 'testuser', 'foreman', 0)
    response = api.post('/api/users/1/reset-2fa', headers={'Authorization': f'Bearer {user_token}'})
    assert response.status_code == 403


def test_challenge_token_invalid_scope(system, monkeypatch):
    """Challenge_token с неверным scope (2fa_setup вместо 2fa) — 401."""
    engine, api = system
    from app.config import settings
    monkeypatch.setattr(settings, "require_2fa_roles", "admin")
    # Создадим challenge_token с scope=2fa_setup
    with Session(engine) as db:
        user = db.get(User, 2)
        user.totp_enabled = False
        db.commit()
    response = api.post('/api/auth/login', json={'username': 'admin', 'password': 'secret1'})
    assert response.status_code == 200
    challenge_token = response.json()['challenge_token']

    # Попытка использовать этот token для verify (scope=2fa)
    response = api.post('/api/auth/2fa/verify', json={'challenge_token': challenge_token, 'code': '000000'})
    assert response.status_code == 401


def test_challenge_token_expired(system):
    """Challenge_token с истёкшим сроком — 401."""
    engine, api = system
    with Session(engine) as db:
        user = db.get(User, 2)
        user.totp_enabled = True
        user.totp_secret = 'JBSWY3DPEHPK3PXP'
        db.commit()
    response = api.post('/api/auth/login', json={'username': 'testuser', 'password': 'secret2'})
    assert response.status_code == 200
    challenge_token = response.json()['challenge_token']

    # Обманём сервер, что токен уже истёк
    from app.security import decode_token
    payload = decode_token(challenge_token)
    payload['exp'] = int(time.time()) - 1
    from jwt import encode
    expired_token = encode(payload, 'veles-dev-secret-change-me', algorithm='HS256')

    response = api.post('/api/auth/2fa/verify', json={'challenge_token': expired_token, 'code': '000000'})
    assert response.status_code == 401
