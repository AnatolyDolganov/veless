"""Start-of-shift submission, roster and deadlines."""
import os
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import sys

os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("SECRET_KEY", "x" * 32)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend'))
from app.routers.reports import _rollcall_deadline_utc
from _harness import Suite, run, today, uid


def body(s):
    day = today() - timedelta(days=230)
    previous = day - timedelta(days=1)
    s.eq('дневной срок в UTC+7', _rollcall_deadline_utc(SimpleNamespace(report_date=day, shift='day')),
         datetime.combine(day, datetime.min.time()).replace(hour=2))
    s.eq('ночной срок в UTC+7', _rollcall_deadline_utc(SimpleNamespace(report_date=day, shift='night')),
         datetime.combine(day, datetime.min.time()).replace(hour=14))
    with closing(s.client('prorab')) as pro, closing(s.client('engineer')) as office, closing(s.client('shop_foreman')) as other:
        workers = pro.get('/api/workers/search', params={'q':'ов', 'limit':4}).raise_for_status().json()['items']
        ids = [x['id'] for x in workers]
        pro.post('/api/reports/rollcall', json={'day': previous.isoformat(), 'shift':'day', 'brigade':[
            {'worker_id':ids[0], 'present':True}, {'worker_id':ids[1], 'present':False, 'absence_reason':'болеет'}]}).raise_for_status()
        report = pro.get('/api/daily-report', params={'on_date':day.isoformat()}).raise_for_status().json()
        path = f"/api/reports/{report['id']}"
        response = pro.post(path + '/rollcall/copy-yesterday', json={'draft_only':True}).raise_for_status().json()
        s.eq('весь вчерашний состав скопирован', {x['worker_id'] for x in response['rollcall']}, set(ids[:2]))
        s.check('неявка включена и не перенесена вчерашняя причина', any(not x['present'] and x['absence_reason']=='неизвестно' for x in response['rollcall']))
        s.check('черновик не подан', response['rollcall_at'] is None)
        stats = office.get('/api/headcount', params={'on_date':day.isoformat(), 'shift':'day'}).raise_for_status().json()
        s.eq('черновик не входит в численность', stats['total_people'], 0)
        s.status('фронт обязателен при явке', pro.post(path + '/rollcall/confirm', json={'front':''}), 422)
        s.status('чужой прораб не подтверждает', other.post(path + '/rollcall/confirm', json={'front':'Монтаж'}), 403)
        confirmed = pro.post(path + '/rollcall/confirm', json={'front':'Монтаж опалубки'}).raise_for_status().json()
        s.check('подано с фронтом и временем', bool(confirmed['rollcall_at']) and confirmed['rollcall_front']=='Монтаж опалубки')
        revised = pro.post(path + '/rollcall/confirm', json={'front':'Монтаж опалубки'}).raise_for_status().json()
        s.check('уточнение не меняет время первой подачи', revised['rollcall_at'] == confirmed['rollcall_at'] and bool(revised['rollcall_updated_at']))
        s.eq('срок дневной', confirmed['rollcall_deadline'], '09:00')
        s.check('срок прошёл для прошлой даты', confirmed['rollcall_late'])
        stats = office.get('/api/headcount', params={'on_date':day.isoformat(), 'shift':'day'}).raise_for_status().json()
        summary = next(x for x in stats['by_foreman'] if x['report_id']==report['id'])
        s.eq('поданные численность и неявка', (summary['brigade_listed'],summary['brigade'],summary['absent']), (2,1,1))
        night = pro.get('/api/daily-report', params={'on_date':day.isoformat(),'shift':'night'}).raise_for_status().json()
        s.eq('срок ночной', night['rollcall_deadline'], '21:00')
        zero = pro.post(f"/api/reports/{night['id']}/rollcall/confirm", json={'front':''}).raise_for_status().json()
        s.check('нулевая численность подана', bool(zero['rollcall_at']) and zero['totals']['brigade_total']==0)
        legacy = pro.get('/api/daily-report', params={'on_date':(day-timedelta(days=3)).isoformat()}).raise_for_status().json()
        legacy = pro.post(f"/api/reports/{legacy['id']}/rollcall", json={'worker_id':ids[2]}).raise_for_status().json()
        s.check('старый API по-прежнему подаёт перекличку', bool(legacy['rollcall_at']))

        with closing(s.client('admin')) as admin, closing(s.client()) as reinforcement:
            settings = {'title': 'Прораб арматурного цеха', 'work_mode': 'foreman',
                        'page_modes': {'/daily-report': 'menu', '/shop/my-day': 'menu'}}
            role = admin.post('/api/admin/access/roles', json={
                **settings, 'code': 'reinforcement',
            }).raise_for_status().json()
            credentials = {'username': uid('rebar'), 'password': 'test-rebar-123'}
            admin.post('/api/users', json={**s.user_fields(admin), **credentials, 'full_name': 'Прораб цеха',
                                          'role': 'reinforcement'}).raise_for_status()
            s.login(reinforcement, **credentials)
            for shift in ('day', 'night'):
                own = reinforcement.get('/api/daily-report', params={
                    'on_date': day.isoformat(), 'shift': shift,
                }).raise_for_status().json()
                own_path = f"/api/reports/{own['id']}"
                added = reinforcement.post(own_path + '/rollcall', json={
                    'worker_id': ids[0], 'draft_only': True,
                }).raise_for_status().json()
                s.eq(f'{shift}: сотрудник добавлен в черновик', added['rollcall_at'], None)
                sent = reinforcement.post(own_path + '/rollcall/confirm', json={})
                s.status(f'{shift}: цех подаёт явку без фронта', sent, 200)
                if sent.is_success:
                    s.check(f'{shift}: явка подана', bool(sent.json()['rollcall_at'])
                            and sent.json()['totals']['brigade_present'] == 1)
                    text = sent.json().get('rollcall_message', '')
                    s.check(f'{shift}: текст переклички цеха содержит данные для копирования',
                            'Прораб: Прораб цеха' in text
                            and 'По табелю: 1 · На выходе: 1' in text
                            and 'Фронт работ: не указан' in text)

            # Старый текст не должен исчезать при подтверждении формы без поля фронта.
            own_path = f"/api/reports/{own['id']}"
            reinforcement.patch(own_path, json={'rollcall_front': 'Исторический фронт'}).raise_for_status()
            sent = reinforcement.post(own_path + '/rollcall/confirm', json={}).raise_for_status().json()
            s.eq('без поля прежний фронт сохранён', sent['rollcall_front'], 'Исторический фронт')
            s.check('уточнение содержит прежний фронт',
                    sent['rollcall_message'].startswith('Уточнение переклички')
                    and 'Фронт работ: Исторический фронт' in sent['rollcall_message'])
            s.check('повторная подача фиксирует уточнение', bool(sent['rollcall_updated_at']))
            s.eq('фронт доступен в отчёте офиса', office.get(own_path).raise_for_status().json()['rollcall_front'],
                 'Исторический фронт')
            s.status('админ подаёт перекличку цеха по роли владельца',
                     admin.post(own_path + '/rollcall/confirm', json={}), 200)

            # Базовая роль не должна скрывать назначенный код роли цеха.
            admin.put('/api/admin/access/roles/reinforcement', json={
                **settings, 'base_role': 'foreman', 'revision': role['revision'],
            }).raise_for_status()
            sent = reinforcement.post(own_path + '/rollcall/confirm', json={})
            s.status('правило сохраняется при базовой роли foreman', sent, 200)
            s.check('текст доступен при базовой роли foreman', bool(sent.json().get('rollcall_message')))
            absent = reinforcement.post(own_path + '/rollcall', json={
                'worker_id': ids[1], 'present': False, 'draft_only': True,
            }).raise_for_status().json()
            absent_id = next(row['id'] for row in absent['rollcall'] if row['worker_id'] == ids[1])
            reinforcement.patch(own_path + f'/rollcall/{absent_id}', json={'absence_reason': 'не вышел'}).raise_for_status()
            s.status('в цехе причина отсутствия по-прежнему обязательна',
                     reinforcement.post(own_path + '/rollcall/confirm', json={}), 422)

if __name__ == '__main__':
    raise SystemExit(run(Suite('s35', 'Подача численности в начале смены'), body))
