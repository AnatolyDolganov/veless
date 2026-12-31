/* Пользователи: создание, отключение, удаление и сброс пароля. */
import { Translate } from '../i18n';
import React, { useEffect, useState } from 'react';
import { del, dt, get, patch, post, errText } from '../api';
import { useApp, useLoad } from '../store';
import {
  Badge, Btn, Card, Check, Field, Input, Kpi, Loading, Modal, Notice, PageHeader, Select, Table,
} from '../components/ui';

const LANGS = [['ru', 'Русский'], ['sr', 'Српски'], ['kk', 'Қазақша'], ['uz', "O'zbekcha"],
  ['tg', 'Тоҷикӣ'], ['ky', 'Кыргызча']];

/* Подбор сотрудника из справочника персонала (для привязки учётки к ФИО) */
function useWorkerSearch(scope) {
  const [q, setQ] = useState('');
  const [found, setFound] = useState([]);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let live = true;
    if (q.trim().length < 2) { setFound([]); setBusy(false); return () => { live = false; }; }
    setBusy(true);
    const timer = setTimeout(() => {
      const query = scope === 'itr'
        ? get('/api/refs/itr', { search: q.trim(), active: true, limit: 25 })
        : get('/api/workers/search', { q: q.trim(), limit: 25 });
      query.then((r) => { if (live) setFound(r.items || []); })
        .catch(() => { if (live) setFound([]); })
        .finally(() => { if (live) setBusy(false); });
    }, 250);
    return () => { live = false; clearTimeout(timer); };
  }, [q, scope]);
  return { q, setQ, found, busy };
}

function UserForm({ user, roles, orgs, sections, onCancel, onSaved }) {
  const isNew = !user;
  const [form, setForm] = useState(() => ({
    username: (user && user.username) || '', password: '', full_name: (user && user.full_name) || '',
    role: user?.role || (roles.some((r) => r.id === 'foreman') ? 'foreman' : ''), position: (user && user.position) || '',
    organization_id: (user && user.organization_id) || '', section_id: (user && user.section_id) || '',
    worker_id: (user && user.worker_id) || '', language: (user && user.language) || 'ru',
    ui_mode: (user && user.ui_mode) || 'simple', code: user?.code_base ?? user?.code ?? '',
    code_letter: user?.code_letter || '',
    phone: (user && user.phone) || '', email: (user && user.email) || '',
    is_shop_foreman: user ? !!user.is_shop_foreman : null, code_series: '',
  }));
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [staffScope, setStaffScope] = useState('itr');
  const ws = useWorkerSearch(staffScope);
  const foremanMode = code => roles.find(r => r.id === code)?.work_mode === 'foreman';
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }));

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setError('');
    const body = { ...form, ui_mode: foremanMode(form.role) ? 'simple' : form.ui_mode };
    ['organization_id', 'section_id', 'worker_id'].forEach((k) => {
      body[k] = body[k] === '' || body[k] == null ? null : Number(body[k]);
    });
    ['position', 'code', 'code_letter', 'phone', 'email'].forEach((k) => { body[k] = (body[k] || '').trim() || null; });
    body.code_series = body.code_series ? Number(body.code_series) : null;
    if (isNew) {
      if (!body.password || body.password.length < 6) {
        setError('Пароль обязателен и не короче 6 символов'); setBusy(false); return;
      }
    } else {
      delete body.username; delete body.password; delete body.code_series;
    }
    try {
      if (isNew) await post('/api/users', body);
      else await patch(`/api/users/${user.id}`, body);
      onSaved();
    } catch (err) { setError(errText(err)); } finally { setBusy(false); }
  };

  return (
    <form onSubmit={submit}>
      {error && <Notice kind="err">{error}</Notice>}
      <div className="grid cols-2">
        {isNew && (
          <Field label="Логин" required>
            <Input value={form.username} onChange={(e) => set('username', e.target.value)}
              placeholder="ivanov_ii" />
          </Field>
        )}
        {isNew && (
          <Field label="Пароль" required>
            <Input value={form.password} onChange={(e) => set('password', e.target.value)}
              placeholder="не короче 6 символов" />
          </Field>
        )}
        <Field label="ФИО" required className="span-2">
          <Input value={form.full_name} onChange={(e) => set('full_name', e.target.value)}
            placeholder="Иванов Иван Иванович" />
        </Field>
        <Field label="Роль" required>
          <Select required value={form.role} onChange={(e) => {
            const role = e.target.value;
            setForm((f) => ({ ...f, role, ui_mode: foremanMode(role) ? 'simple' : f.ui_mode }));
          }}>
            <option value="" disabled>Выберите роль</option>
            {roles.map((r) => <option key={r.id} value={r.id}>{r.title}</option>)}
          </Select>
        </Field>
        <Field label="Должность">
          <Input value={form.position} onChange={(e) => { const position = e.target.value;
            setForm((f) => ({ ...f, position, ...(isNew ? { code_series: '' } : {}) })); }}
            placeholder="Прораб / Инженер ПТО…" />
        </Field>
        <Field label="Организация" required={isNew}>
          <Select required={isNew} value={form.organization_id} onChange={(e) => set('organization_id', e.target.value)}>
            <option value="">—</option>
            {orgs.map((o) => <option key={o.id} value={o.id}>{o.title || o.name}</option>)}
          </Select>
        </Field>
        <Field label="Участок">
          <Select value={form.section_id} onChange={(e) => set('section_id', e.target.value)}>
            <option value="">—</option>
            {sections.map((s) => <option key={s.id} value={s.id}>{s.title || s.name}</option>)}
          </Select>
        </Field>
        <Field label="Сотрудник справочника" className="span-2">
          <Select value={staffScope} onChange={(e) => { setStaffScope(e.target.value); ws.setQ(''); }}>
            <option value="itr">Сотрудники ИТР</option>
            <option value="all">Весь персонал</option>
          </Select>
          <Input value={ws.q} onChange={(e) => ws.setQ(e.target.value)}
            placeholder="Начните вводить ФИО" />
          {ws.busy && <div className="tiny muted">Поиск…</div>}
          {!!ws.found.length && (
            <div className="tiny" style={{ maxHeight: 130, overflow: 'auto', marginTop: 4 }}>
              {ws.found.map((w) => (
                <button type="button" key={w.id} className="chip" style={{ cursor: 'pointer', margin: '2px 4px 2px 0' }}
                  onClick={() => {
                    setForm((f) => ({ ...f, worker_id: w.id, full_name: w.full_name,
                      position: w.position || '', organization_id: w.organization_id || '', phone: w.phone || '',
                      ...(isNew ? { code_series: '' } : {}) }));
                    ws.setQ('');
                  }}>
                  {[w.full_name, w.organization, w.position].filter(Boolean).join(' · ')}
                </button>
              ))}
            </div>
          )}
          {form.worker_id ? <div className="tiny muted">Привязан сотрудник #{form.worker_id}{' '}
            <button type="button" onClick={() => set('worker_id', '')}>Отвязать</button></div> : null}
        </Field>
        {isNew ? <Field label="Серия шифра">
          <Select value={form.code_series} onChange={(e) => set('code_series', e.target.value)}>
            <option value="">Автоматически по должности</option>
            <option value="1">001 · Руководители</option>
            <option value="2">002 · Начальники</option>
            <option value="3">003 · Ведущие инженеры</option>
            <option value="4">004 · Инженеры</option>
            <option value="5">005 · Прорабы и мастера</option>
            <option value="6">006 · Техники и специалисты</option>
            <option value="7">007 · Остальные ИТР</option>
          </Select>
          <div className="tiny muted">Шифр присваивается при сохранении: например, ВСМ-015 (01 — номер, 5 — серия). Для нераспознанной должности используется серия 007; при необходимости выберите серию вручную.</div>
        </Field> : <Field label="Шифр пользователя">
          <Input value={form.code} onChange={(e) => set('code', e.target.value)} />
        </Field>}
        <Field label="Литера шифра">
          <Input value={form.code_letter} maxLength={1} onChange={(e) => set('code_letter', e.target.value)}
            placeholder="Например, к" />
          <div className="tiny muted">Необязательно; одна буква после номера шифра.</div>
        </Field>
        <Field label="Язык интерфейса">
          <Select value={form.language} onChange={(e) => set('language', e.target.value)}>
            {LANGS.map(([id, t]) => <option key={id} value={id}>{t}</option>)}
          </Select>
        </Field>
        <Field label="Режим интерфейса">
          <Select value={foremanMode(form.role) ? 'simple' : form.ui_mode}
            disabled={foremanMode(form.role)} onChange={(e) => set('ui_mode', e.target.value)}>
            <option value="simple">Простой</option>
            {!foremanMode(form.role) && <option value="detailed">Детальный</option>}
          </Select>
        </Field>
        <Field label="Телефон"><Input value={form.phone} onChange={(e) => set('phone', e.target.value)} /></Field>
        <Field label="E-mail"><Input value={form.email} onChange={(e) => set('email', e.target.value)} /></Field>
      </div>
      {foremanMode(form.role) && <Check label="Прораб арматурного цеха" checked={!!form.is_shop_foreman}
        onChange={(e) => set('is_shop_foreman', e.target.checked)} />}
      <div className="row end" style={{ gap: 8, marginTop: 14 }}>
        <Btn kind="ghost" type="button" onClick={onCancel}><Translate id="common.cancel" /></Btn>
        <Btn type="submit" loading={busy}>{isNew ? 'Создать' : 'Сохранить'}</Btn>
      </div>
    </form>
  );
}

function PasswordModal({ user, onClose, onDone }) {
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const submit = async (e) => {
    e.preventDefault();
    if (value.length < 6) { setError('Не короче 6 символов'); return; }
    setBusy(true); setError('');
    try {
      await post(`/api/users/${user.id}/reset-password`, { new_password: value });
      onDone();
    } catch (err) { setError(errText(err)); } finally { setBusy(false); }
  };
  return (
    <Modal open={!!user} onClose={onClose} narrow title={`Новый пароль · ${user ? user.full_name : ''}`}
      footer={<div className="row end" style={{ gap: 8 }}>
        <Btn kind="ghost" onClick={onClose}><Translate id="common.cancel" /></Btn>
        <Btn loading={busy} onClick={submit}>Сбросить пароль</Btn>
      </div>}>
      <form onSubmit={submit}>
        {error && <Notice kind="err">{error}</Notice>}
        <Field label="Пароль" required>
          <Input value={value} onChange={(e) => setValue(e.target.value)} placeholder="не короче 6 символов" />
        </Field>
        <div className="tiny muted">Пользователь сменит пароль при следующем входе
          (раздел «Профиль» → «Сменить пароль»).</div>
      </form>
    </Modal>
  );
}

function DeleteUserModal({ user, onClose, onDone }) {
  const [deleteReports, setDeleteReports] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const submit = async () => {
    setBusy(true); setError('');
    try {
      await del(`/api/users/${user.id}`, { params: { delete_reports: deleteReports } });
      onDone();
    } catch (err) { setError(errText(err)); } finally { setBusy(false); }
  };
  return <Modal open title={`Удаление пользователя · ${user.full_name}`} onClose={busy ? undefined : onClose}
    footer={<div className="row end" style={{ gap: 8 }}>
      <Btn kind="ghost" disabled={busy} onClick={onClose}><Translate id="common.cancel" /></Btn>
      <Btn kind="danger" busy={busy} onClick={submit}>Удалить аккаунт</Btn>
    </div>}>
    {error && <Notice kind="err">{error}</Notice>}
    <p>Аккаунт будет удалён, доступ к нему прекратится. Имя автора останется в истории.</p>
    <fieldset disabled={busy}>
      <legend>Сменные отчёты пользователя</legend>
      <label><input type="radio" name="deleteReports" checked={!deleteReports} onChange={() => setDeleteReports(false)} /> Сохранить отчёты</label><br />
      <label><input type="radio" name="deleteReports" checked={deleteReports} onChange={() => setDeleteReports(true)} /> Удалить отчёты и связанные с ними факты</label>
    </fieldset>
    <p className="small muted">Отдельные факты и архив фотографий сохраняются. Удаление отменить нельзя.</p>
  </Modal>;
}

export default function Users() {
  const { user: me, can } = useApp();
  const [role, setRole] = useState('');
  const [active, setActive] = useState('');
  const [search, setSearch] = useState('');
  const [editing, setEditing] = useState(null);
  const [pw, setPw] = useState(null);
  const [deleting, setDeleting] = useState(null);

  const { data, loading, error, reload } = useLoad(() => get('/api/users', {
    role, active: active === '' ? null : active === '1', search,
  }), [role, active, search]);
  const refs = useLoad(() => get('/api/refs/organizations').then((o) => ({
    orgs: o.items || o, sections: [],
  })), [], { skip: !can.admin });

  const items = (data && data.items) || [];
  const roles = (data && data.roles) || [];
  const act = async (fn, msg) => { try { await fn(); reload(); } catch (e) { alert(errText(e)); } };

  return (
    <div>
      <PageHeader title="Пользователи"
        subtitle={data ? `Учётных записей: ${data.count}` : ''}
        right={can.admin && <Btn icon="+" onClick={() => setEditing({})}>Новый пользователь</Btn>} />

      <Notice kind="info">Администратор может отключить или удалить учётную запись.
        Шифр пользователя печатается в форме «Отчёт за смену»; логин и пароль выдаёт администратор.</Notice>

      {error && <Notice kind="err">{errText(error)}</Notice>}

      <div className="grid cols-4" style={{ marginBottom: 12 }}>
        <Kpi label="Всего" value={data ? data.count : '—'} />
        <Kpi label="Активных" value={items.filter((u) => u.is_active).length} sub="в выборке" />
        <Kpi label="Отключено" value={items.filter((u) => !u.is_active).length} sub="в выборке" />
        <Kpi label="Прорабов" value={items.filter((u) => u.base_role === 'foreman').length} sub="в выборке" />
      </div>

      <Card title="Отбор" flat>
        <div className="filters">
          <Field label="Роль">
            <Select value={role} placeholder="Все" onChange={(e) => setRole(e.target.value)}>
              {roles.map((r) => <option key={r.id} value={r.id}>{r.title}</option>)}
            </Select>
          </Field>
          <Field label="Статус">
            <Select value={active} placeholder="Все" onChange={(e) => setActive(e.target.value)}>
              <option value="1">Активные</option>
              <option value="0">Отключённые</option>
            </Select>
          </Field>
          <Field label="Поиск по ФИО / логину / шифру" className="grow">
            <Input value={search} onChange={(e) => setSearch(e.target.value)} />
          </Field>
        </div>
      </Card>

      {loading ? <Loading /> : (
        <Table rows={items} empty="Пользователей по фильтру нет" columns={[
          { key: 'full_name', title: 'ФИО', render: (r) => (
            <div>
              <b>{r.full_name}</b>
              <div className="tiny muted">{r.username}</div>
            </div>) },
          { key: 'role_title', title: 'Роль', render: (r) => <Badge kind={r.base_role === 'admin' ? 'acc' : 'info'}>{r.role_title}</Badge> },
          { key: 'code', title: 'Шифр', render: (r) => r.code || <span className="muted">нет</span> },
          { key: 'position', title: 'Должность', render: (r) => r.position || '—' },
          { key: 'organization', title: 'Организация', cls: 'detailed', render: (r) => (typeof r.organization === 'string' ? r.organization : r.organization?.title || r.organization?.name) || '—' },
          { key: 'section', title: 'Участок', cls: 'detailed', render: (r) => (r.section && (r.section.title || r.section.name)) || '—' },
          { key: 'language', title: 'Язык', render: (r) => (LANGS.find((l) => l[0] === r.language) || [null, r.language])[1] },
          { key: 'ui_mode', title: 'Режим', cls: 'detailed', render: (r) => (r.ui_mode === 'detailed' ? 'Детальный' : 'Простой') },
          { key: 'contacts', title: 'Контакты', cls: 'detailed', render: (r) => (
            <div className="tiny">
              {r.phone ? <div>{r.phone}</div> : null}
              {r.email ? <div className="muted">{r.email}</div> : null}
              {!r.phone && !r.email ? '—' : null}
            </div>) },
          { key: 'last_login_at', title: 'Последний вход', cls: 'detailed', render: (r) => (r.last_login_at ? dt(r.last_login_at) : <span className="muted">не входил</span>) },
          { key: 'is_active', title: 'Статус', render: (r) => (
            <span style={{ display: 'inline-flex', gap: 4, flexWrap: 'wrap' }}>
              {r.is_active ? <Badge kind="ok">активен</Badge> : <Badge kind="err">отключён</Badge>}
              {r.two_factor_enabled && <Badge kind="ok">2FA</Badge>}
            </span>) },
          can.admin && { key: 'a', title: 'Действия', render: (r) => (
            <div className="row" style={{ gap: 6, flexWrap: 'wrap' }}>
              <Btn sm kind="ghost" onClick={() => setEditing(r)}><Translate id="common.edit" /></Btn>
              <Btn sm kind="ghost" onClick={() => setPw(r)}>🔑 Пароль</Btn>
              {can.admin && r.two_factor_enabled && (
                <Btn sm kind="ghost" onClick={() => {
                  if (window.confirm(`Сбросить двухфакторную аутентификацию для «${r.full_name}»? Пользователь выйдет из системы.`)) {
                    act(() => post(`/api/users/${r.id}/reset-2fa`));
                  }
                }}>Сброс 2FA</Btn>
              )}
              {!r.code && (
                <Btn sm kind="ghost" onClick={() => act(() => post(`/api/users/${r.id}/auto-code`))}>Шифр</Btn>
              )}
              {r.is_active
                ? <Btn sm kind="ghost" disabled={me && me.id === r.id}
                    title={me && me.id === r.id ? 'Себя отключить нельзя' : ''}
                    onClick={() => act(() => post(`/api/users/${r.id}/deactivate`))}>Отключить</Btn>
                : <Btn sm kind="ghost" onClick={() => act(() => post(`/api/users/${r.id}/activate`))}>Включить</Btn>}
              <Btn sm kind="ghost" disabled={me && me.id === r.id}
                title={me && me.id === r.id ? 'Себя удалить нельзя' : ''}
                onClick={() => setDeleting(r)}><Translate id="common.delete" /></Btn>
            </div>) },
        ].filter(Boolean)} />
      )}

      <Modal open={!!editing} onClose={() => setEditing(null)}
        title={editing && editing.id ? `Пользователь · ${editing.full_name}` : 'Новый пользователь'}
        footer={null}>
        {editing && (
          <UserForm user={editing.id ? editing : null} roles={roles}
            orgs={(refs.data && refs.data.orgs) || []}
            sections={(refs.data && refs.data.sections) || []}
            onCancel={() => setEditing(null)}
            onSaved={() => { setEditing(null); reload(); }} />
        )}
      </Modal>

      <PasswordModal user={pw} onClose={() => setPw(null)} onDone={() => { setPw(null); reload(); }} />
      {deleting && <DeleteUserModal user={deleting} onClose={() => setDeleting(null)}
        onDone={() => { setDeleting(null); reload(); }} />}
    </div>
  );
}
