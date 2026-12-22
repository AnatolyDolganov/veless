"""Foremen always receive the simple UI, including legacy user records."""
from contextlib import closing
from pathlib import Path
import sqlite3
from _harness import Suite, run, uid


def body(s):
    with closing(s.client('admin')) as admin, closing(s.client('engineer')) as engineer:
        name = 'ui' + uid('p').replace('-', '')[:12]
        user = admin.post('/api/users', json={**s.user_fields(admin), 'username': name, 'password': 'Test12345',
            'full_name': 'Тест режима интерфейса', 'role': 'foreman', 'ui_mode': 'detailed'}).raise_for_status().json()
        user_id = user['id']
        s.eq('создание прораба с detailed принудительно simple', user['ui_mode'], 'simple')
        login = s.client(name, 'Test12345')
        try:
            s.eq('вход прораба', login.get('/api/auth/me').raise_for_status().json()['ui_mode'], 'simple')
            profile = login.patch('/api/auth/me', json={'language': 'kk', 'ui_mode': 'detailed'}).raise_for_status().json()
            s.eq('профиль не позволяет detailed', profile['ui_mode'], 'simple')
            s.eq('остальные поля профиля сохранены', profile['language'], 'kk')
            updated = admin.patch(f'/api/users/{user_id}', json={'ui_mode':'detailed'}).raise_for_status().json()
            s.eq('администратор не назначает detailed прорабу', updated['ui_mode'], 'simple')
            # Emulate a user created before this change without a production migration.
            database = Path(__file__).resolve().parents[2] / 'backend/data/test_veles.db'
            with sqlite3.connect(database) as db:
                db.execute('UPDATE users SET ui_mode = ? WHERE id = ?', ('detailed', user_id))
            s.eq('старое значение скрыто в профиле', login.get('/api/auth/me').raise_for_status().json()['ui_mode'], 'simple')
            s.eq('старое значение скрыто администратору', admin.get('/api/users', params={'search':name}).raise_for_status().json()['items'][0]['ui_mode'], 'simple')
            fresh_login = s.client()
            try:
                s.eq('старое значение скрыто при новом входе',
                     fresh_login.post('/api/auth/login', json={'username':name, 'password':'Test12345'}).raise_for_status().json()['user']['ui_mode'], 'simple')
            finally:
                fresh_login.close()
            fixed = login.patch('/api/auth/me', json={'theme':'dark'}).raise_for_status().json()
            with sqlite3.connect(database) as db:
                persisted = db.execute('SELECT ui_mode FROM users WHERE id = ?', (user_id,)).fetchone()[0]
            s.eq('профиль исправляет сохранённое значение', (fixed['ui_mode'], persisted), ('simple','simple'))
            changed = admin.patch(f'/api/users/{user_id}', json={'role':'engineer','ui_mode':'detailed'}).raise_for_status().json()
            s.eq('инженеру доступен подробный режим', (changed['role'], changed['ui_mode']), ('engineer','detailed'))
            changed = admin.patch(f'/api/users/{user_id}', json={'role':'foreman'}).raise_for_status().json()
            s.eq('смена роли на прораба сбрасывает режим', (changed['role'], changed['ui_mode']), ('foreman','simple'))
            response = engineer.patch('/api/auth/me', json={'ui_mode':'detailed'}).raise_for_status().json()
            s.eq('настройка инженера сохраняется', response['ui_mode'], 'detailed')
        finally:
            login.close()
            admin.post(f'/api/users/{user_id}/deactivate').raise_for_status()


if __name__ == '__main__':
    raise SystemExit(run(Suite('s36', 'Простой интерфейс прораба'), body))
