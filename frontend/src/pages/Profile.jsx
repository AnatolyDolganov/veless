import { ActionSteps, RecordPages } from '../components/mobileWorkflow';
/* Профиль и настройки: данные пользователя, интерфейс (язык/режим/тема),
 * смена пароля, уведомления, PWA (установка, офлайн-очередь), сведения о системе. */
import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { del, dt, get, nf, patch, post, errText } from '../api';
import { useApp, useLoad, useToast } from '../store';
import { LANGS, useI18n } from '../i18n';
import { flushQueue, listQueue, removeItem } from '../offline/queue';
import {
  Badge, Btn, Card, Check, Field, Input, Kpi, Loading, Notice, PageHeader, Select, Table,
} from '../components/ui';

export default function Profile() {
  const app = useApp();
  const { t, lang, setLang } = useI18n();
  const { toast } = useToast();
  const u = app.user || {};
  const [f, setF] = useState({
    full_name: u.full_name || '', phone: u.phone || '', email: u.email || '',
    language: lang, ui_mode: app.uiMode, theme: app.theme,
  });
  useEffect(() => {
    setF((current) => current.language === lang ? current : { ...current, language: lang });
  }, [lang]);
  const [pwd, setPwd] = useState({ current_password: '', new_password: '', repeat: '' });
  const [tfSetup, setTfSetup] = useState(null);
  const [tfCode, setTfCode] = useState('');
  const [tfRecovery, setTfRecovery] = useState(null);
  const [tfPwd, setTfPwd] = useState('');
  const [tfDisableCode, setTfDisableCode] = useState('');
  const [tfBusy, setTfBusy] = useState(false);
  const [tfError, setTfError] = useState(null);
  const [tfCopied, setTfCopied] = useState(false);
  const [queue, setQueue] = useState([]);
  const [installEvt, setInstallEvt] = useState(null);
  const [swState, setSwState] = useState('не зарегистрирован');
  const [remind, setRemind] = useState(true);
  const notifs = useLoad(() => get('/api/auth/notifications', { limit: 50 }), [], { skip: !app.hasActionRole });
  const prefs = useLoad(() => get('/api/assistant/prefs').catch(() => ({ assistant_reminders: true })), [], { skip: !app.hasActionRole });
  useEffect(() => {
    if (prefs.data && prefs.data.assistant_reminders !== undefined) {
      setRemind(!!prefs.data.assistant_reminders);
    }
    // eslint-disable-next-line
  }, [prefs.data]);

  useEffect(() => {
    const onPrompt = (e) => { e.preventDefault(); setInstallEvt(e); };
    window.addEventListener('beforeinstallprompt', onPrompt);
    if (navigator.serviceWorker && navigator.serviceWorker.controller) setSwState('активен (кэш оболочки)');
    else if ('serviceWorker' in navigator) setSwState('регистрируется…');
    listQueue().then(setQueue);
    return () => window.removeEventListener('beforeinstallprompt', onPrompt);
  }, [app.queue]);

  const set = (k, v) => { setF((p) => ({ ...p, [k]: v })); if (k === 'language') setLang(v); if (k === 'ui_mode') app.setUiMode(v); if (k === 'theme') app.setTheme(v); };

  const saveProfile = async () => {
    try {
      const updated = await patch('/api/auth/me', {
        full_name: f.full_name.trim(), phone: f.phone.trim() || null, email: f.email.trim() || null,
        language: f.language, ui_mode: f.ui_mode, theme: f.theme,
      });
      app.setUser(updated);
      toast(t('profile.saved'), 'ok');
    } catch (e) { toast(errText(e), 'err', 8000); }
  };

  const changePassword = async () => {
    if (pwd.new_password.length < 6) { toast(t('password.tooShort'), 'warn'); return; }
    if (pwd.new_password !== pwd.repeat) { toast(t('password.mismatch'), 'err'); return; }
    try {
      await post('/api/auth/change-password', {
        current_password: pwd.current_password, new_password: pwd.new_password,
      });
      setPwd({ current_password: '', new_password: '', repeat: '' });
      app.endSession();
      toast(t('password.changed'), 'ok');
    } catch (e) { toast(errText(e), 'err', 8000); }
  };

  const start2faSetup = async () => {
    setTfBusy(true); setTfError(null);
    try {
      const s = await post('/api/auth/2fa/setup', {});
      setTfSetup(s);
      setTfCode('');
      setTfRecovery(null);
      setTfCopied(false);
    } catch (e) { toast(errText(e), 'err', 8000); } finally { setTfBusy(false); }
  };

  const confirm2faEnable = async () => {
    if (!tfCode.trim()) { setTfError('Введите код из приложения'); return; }
    setTfBusy(true); setTfError(null);
    try {
      const r = await post('/api/auth/2fa/enable', { code: tfCode.trim() });
      setTfRecovery(r.recovery_codes || []);
      setTfSetup(null);
      setTfCode('');
      setTfCopied(false);
      app.setUser((prev) => ({ ...(prev || {}), two_factor_enabled: true }));
      try { await app.refreshMe(); } catch { /* локальное состояние уже обновлено */ }
    } catch (e) { setTfError(errText(e)); } finally { setTfBusy(false); }
  };

  const disable2fa = async () => {
    if (!tfPwd || !tfDisableCode.trim()) { setTfError('Укажите текущий пароль и код из приложения'); return; }
    setTfBusy(true); setTfError(null);
    try {
      await post('/api/auth/2fa/disable', { password: tfPwd, code: tfDisableCode.trim() });
      app.setUser((prev) => ({ ...(prev || {}), two_factor_enabled: false }));
      setTfPwd(''); setTfDisableCode('');
      toast('Двухфакторная аутентификация отключена', 'ok');
      try { await app.refreshMe(); } catch { /* локальное состояние уже обновлено */ }
    } catch (e) { toast(errText(e), 'err', 8000); } finally { setTfBusy(false); }
  };

  const copyRecovery = async () => {
    const text = (tfRecovery || []).join('\n');
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand('copy'); } finally { ta.remove(); }
      }
      setTfCopied(true);
    } catch { setTfCopied(false); }
  };

  const sync = async () => {
    const r = await flushQueue();
    setQueue(await listQueue());
    app.refreshQueue();
    toast(`${t('queue.sent', { count: r.sent })}${r.failed ? `, ${t('queue.failed', { count: r.failed })}` : ''}${r.offline ? ` (${t('common.offline')})` : ''}`,
      r.offline ? 'warn' : 'ok', 6000);
  };

  const health = app.ping || {};
  const meta = app.meta || {};

  return (
    <div>
      <PageHeader title={t('nav.profile')} subtitle={`${u.full_name || ''} · ${u.role_title || ''}`}
        right={<Btn kind="ghost" onClick={app.logout}>{t('nav.logout')}</Btn>} />
      <ActionSteps splitGrids>

      <div className="grid cols-4 workflow-metrics" data-workflow-group style={{ marginBottom: 12 }}>
        <Kpi label="Роль" value={u.role_title || u.role} sub={u.code ? `шифр: ${u.code}` : 'шифр не задан'} />
        <Kpi label="Организация" value={u.organization || '—'} sub={u.section ? `участок: ${u.section}` : ''} />
        <Kpi label={t('common.language')} value={(LANGS.find((l) => l.code === lang) || {}).title || lang} sub="6 языков: ru, sr, kk, uz, tg, ky" />
        <Kpi label={t('common.queue')} value={queue.length} kind={queue.length ? 'warn' : 'ok'}
          sub="записей ждёт отправки" />
      </div>

      {app.can.admin && <Card title={t('nav.admin')}><div className="btn-row">
        <Link className="btn" to="/admin/access">{t('nav.access')}</Link>
        <Link className="btn" to="/admin/pages">{t('nav.pageBuilder')}</Link>
        <Link className="btn" to="/admin/branding">{t('nav.branding')}</Link>
        <Link className="btn" to="/admin/rd-ai-parser">{t('nav.rdAiParser')}</Link>
      </div></Card>}
      <div className="grid cols-2">
        <Card title={t('profile.personalData')}>
          <Field label={t('profile.fullName')}><Input value={f.full_name} onChange={(e) => set('full_name', e.target.value)} /></Field>
          <div className="grid cols-2">
            <Field label={t('profile.phone')}><Input value={f.phone} onChange={(e) => set('phone', e.target.value)} /></Field>
            <Field label="E-mail"><Input type="email" value={f.email} onChange={(e) => set('email', e.target.value)} /></Field>
          </div>
          <div className="tiny muted" style={{ marginBottom: 10 }}>
            Логин: <b>{u.username}</b> · создан: {dt(u.created_at)} · последний вход: {dt(u.last_login_at)}
            {u.worker && <> · сотрудник: {u.worker.full_name} ({u.worker.speciality || u.worker.position || '—'})</>}
          </div>
          <Btn kind="primary" onClick={saveProfile}>{t('common.save')}</Btn>
        </Card>

        <Card title={t('profile.interface')}>
          <Field label={t('common.language')}>
            <Select value={f.language} onChange={(e) => set('language', e.target.value)}>
              {LANGS.map((l) => <option key={l.code} value={l.code}>{l.title} ({l.code})</option>)}
            </Select>
          </Field>
          {!app.can.foreman && <Field label={t('profile.mode')}>
            <Select value={f.ui_mode} onChange={(e) => set('ui_mode', e.target.value)}
              options={[{ id: 'simple', title: t('profile.simpleMode') }, { id: 'detailed', title: t('profile.detailedMode') }]} />
          </Field>}
          <Check label={t('common.theme')} checked={f.theme === 'dark'}
            onChange={(e) => set('theme', e.target.checked ? 'dark' : 'light')} />
          <div className="tiny muted" style={{ marginTop: 8 }}>
            {t('profile.settingsHint')}
          </div>
        </Card>
      </div>

      <div className="grid cols-2">
        <Card title={t('profile.passwordTitle')}>
          <Field label={t('password.current')}><Input type="password" value={pwd.current_password}
            onChange={(e) => setPwd((p) => ({ ...p, current_password: e.target.value }))} /></Field>
          <Field label={t('password.newMin')}><Input type="password" value={pwd.new_password}
            onChange={(e) => setPwd((p) => ({ ...p, new_password: e.target.value }))} /></Field>
          <Field label={t('password.repeat')}><Input type="password" value={pwd.repeat}
            onChange={(e) => setPwd((p) => ({ ...p, repeat: e.target.value }))} /></Field>
          <Btn kind="primary" onClick={changePassword}>{t('profile.passwordButton')}</Btn>
        </Card>

        <Card title={t('profile.appDevice')}>
          <div className="pill-list" style={{ marginBottom: 10 }}>
            <span className="chip">Сервис-воркер: {swState}</span>
            <span className="chip">Манифест: /manifest.webmanifest</span>
            <span className="chip">Офлайн-очередь: IndexedDB</span>
          </div>
          <div className="btn-row">
            {installEvt && (
              <Btn kind="primary" onClick={async () => {
                installEvt.prompt();
                await installEvt.userChoice;
                setInstallEvt(null);
              }}>{t('profile.install')}</Btn>
            )}
            <Btn onClick={sync}>{t('common.syncnow')}</Btn>
          </div>
          <div className="tiny muted" style={{ marginTop: 8 }}>
            Без связи доступны: просмотр последних данных, ввод фактов и переклички — они уходят
            в очередь устройства и отправляются автоматически при появлении сети.
          </div>
          {!!queue.length && (
            <div style={{ marginTop: 10 }}>
              <RecordPages items={queue} render={(q) => (
                <div className="queue-item" key={q.id}>
                  <div style={{ flex: 1 }}>
                    <div className="small">{q.title}</div>
                    <div className="tiny muted">{dt(q.created)} · {q.method} {q.path}</div>
                    {q.error && <div className="tiny" style={{ color: 'var(--err)' }}>{q.error}</div>}
                  </div>
                  <Btn sm kind="ghost" onClick={async () => { await removeItem(q.id); setQueue(await listQueue()); app.refreshQueue(); }}>✕</Btn>
                </div>
              )} />
            </div>
          )}
        </Card>
      </div>

      <Card title="Двухфакторная аутентификация (2FA)" right={(
        <Badge kind={u.two_factor_enabled ? 'ok' : 'info'}>
          {u.two_factor_enabled ? 'Включена' : 'Выключена'}
        </Badge>
      )}>
        <div className="small muted" style={{ marginBottom: 10 }}>
          Коды генерирует приложение-аутентификатор (Google Authenticator, Яндекс Ключ, Aegis и т.п.).
          При включённой 2FA для входа нужен код из приложения или резервный код.
        </div>
        {tfError && <Notice kind="err">{tfError}</Notice>}

        {tfRecovery ? (
          <>
            <Notice kind="warn">
              Сохраните эти резервные коды в надёжном месте — каждый работает один раз.
            </Notice>
            <div style={{
              fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
              display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '4px 16px',
              fontSize: 13, margin: '10px 0 12px',
            }}>
              {tfRecovery.map((c) => <div key={c}>{c}</div>)}
            </div>
            <div className="btn-row">
              <Btn onClick={copyRecovery}>{tfCopied ? 'Коды скопированы ✓' : 'Скопировать коды'}</Btn>
              <Btn kind="primary" onClick={() => { setTfRecovery(null); setTfCopied(false); }}>
                Готово, коды сохранены
              </Btn>
            </div>
          </>
        ) : tfSetup ? (
          <>
            <div className="small" style={{ marginBottom: 8 }}>
              Отсканируйте QR-код в приложении или введите ключ вручную, затем подтвердите кодом из приложения.
            </div>
            <div style={{ marginBottom: 10 }}>
              <img src={tfSetup.qr_code} alt="QR" style={{ maxWidth: 220 }} />
            </div>
            <div className="tiny muted" style={{ marginBottom: 4 }}>Ключ для ручного ввода:</div>
            <div style={{
              fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
              wordBreak: 'break-all', marginBottom: 12, fontSize: 13,
            }}>{tfSetup.secret}</div>
            <Field label="Код из приложения (6 цифр)">
              <Input value={tfCode} onChange={(e) => setTfCode(e.target.value)}
                autoComplete="one-time-code" placeholder="000000" />
            </Field>
            <div className="btn-row">
              <Btn kind="primary" busy={tfBusy} onClick={confirm2faEnable}>Подтвердить и включить</Btn>
              <Btn kind="ghost" disabled={tfBusy} onClick={() => { setTfSetup(null); setTfCode(''); setTfError(null); }}>Отмена</Btn>
            </div>
          </>
        ) : u.two_factor_enabled ? (
          <>
            <Field label="Текущий пароль">
              <Input type="password" value={tfPwd} onChange={(e) => setTfPwd(e.target.value)}
                autoComplete="current-password" />
            </Field>
            <Field label="Код из приложения или резервный код">
              <Input value={tfDisableCode} onChange={(e) => setTfDisableCode(e.target.value)}
                autoComplete="one-time-code" placeholder="000000 или XXXXX-XXXXX" />
            </Field>
            <Btn kind="danger" busy={tfBusy} onClick={disable2fa}>Отключить 2FA</Btn>
          </>
        ) : (
          <Btn kind="primary" busy={tfBusy} onClick={start2faSetup}>Включить 2FA</Btn>
        )}
      </Card>

      {app.hasActionRole && <Card title="Проактивные напоминания помощника">
        <Check checked={!!remind} onChange={(e) => {
          const v = e.target.checked;
          const prev = remind;
          setRemind(v);
          post('/api/assistant/prefs', { enabled: v })
            .catch((er) => { setRemind(prev); toast(errText(er), 'err'); });
        }} label="Напоминания: дедлайн переклички, возвраты офиса, несоответствия цеха, очередь проверки" />
        <div className="small muted" style={{ marginTop: 6 }}>
          Каналы: центр уведомлений и Telegram (если связан). Не более одного
          напоминания на повод; суточный лимит ограничен. Помощник не отправляет
          и не подписывает отчёты за вас.
        </div>
      </Card>}

      {app.hasActionRole && <Card title={t('nav.notifications')} right={(
        <Btn sm kind="ghost" onClick={async () => { await post('/api/auth/notifications/read-all', {}); notifs.reload(); }}>
          {t('notifications.readAll')}
        </Btn>
      )}>
        {notifs.loading ? <Loading /> : (
          <Table compact rows={(notifs.data && notifs.data.items) || []} empty={t('notifications.empty')} columns={[
            { key: 'is_read', title: '', render: (r) => (r.is_read ? <Badge>прочитано</Badge> : <Badge kind="err">новое</Badge>) },
            { key: 'title', title: 'Заголовок' },
            { key: 'body', title: 'Текст', render: (r) => r.body || '—' },
            { key: 'kind', title: 'Тип', cls: 'detailed', render: (r) => <Badge kind="info">{r.kind}</Badge> },
            { key: 'created_at', title: 'Когда', render: (r) => dt(r.created_at) },
            { key: 'act', title: '', render: (r) => (
              <span className="btn-row">
                {r.link && <Link className="btn sm" to={r.link}>{t('common.open')}</Link>}
                {!r.is_read && <Btn sm kind="ghost" onClick={async () => {
                  await post(`/api/auth/notifications/${r.id}/read`, {}); notifs.reload();
                }}>✓</Btn>}
                <Btn sm kind="ghost" onClick={async () => {
                  await del(`/api/auth/notifications/${r.id}`); notifs.reload();
                }}>✕</Btn>
              </span>
            ) },
          ]} />
        )}
      </Card>}

      <Card title="О системе" flat>
        <div className="pill-list">
          <span className="chip">{health.app || meta.app || 'ВелесстройМонтаж'} · v{health.version || meta.version || '—'}</span>
          <span className="chip">Объект: {meta.object || 'Аэровокзальный комплекс «Аэропорт Горно-Алтайск»'}</span>
          <span className="chip">Окружение: {health.environment || '—'}</span>
          <span className="chip">База: {health.database || '—'}</span>
          <span className="chip">Хранилище: {health.storage || '—'}</span>
          <span className="chip">Демо-данные: {health.demo_data ? 'включены' : 'выключены'}</span>
          <span className="chip">Фотофиксация: {meta.photos_enabled === false ? 'исключена' : String(meta.photos_enabled)}</span>
          {meta.deadlines && (
            <span className="chip">Дедлайны: день {meta.deadlines.day_shift} · ночь {meta.deadlines.night_shift}</span>
          )}
          {meta.reports_center && (
            <span className="chip">Центр отчётов: {meta.reports_center.required} обязательных из {meta.reports_center.total}</span>
          )}
        </div>
        {meta.counts && (
          <div className="pill-list detailed" style={{ marginTop: 8 }}>
            <span className="chip">Сотрудников: {nf(meta.counts.workers, 0)}</span>
            <span className="chip">Организаций: {nf(meta.counts.organizations, 0)}</span>
            <span className="chip">Видов работ: {nf(meta.counts.work_types, 0)}</span>
            <span className="chip">Техники: {nf(meta.counts.machinery, 0)}</span>
            <span className="chip">Секций: {nf(meta.counts.sections, 0)}</span>
            <span className="chip">Альбомов РД: {nf(meta.counts.albums, 0)}</span>
            <span className="chip">Позиций арматуры: {nf(meta.counts.rebar_positions, 0)}</span>
            <span className="chip">Записей цеха: {nf(meta.counts.shop_records, 0)}</span>
            <span className="chip">Конструкций бетона: {nf(meta.counts.concrete_structures, 0)}</span>
          </div>
        )}
        <Notice>
          Интерфейс: документация API — <a href="/api/docs" target="_blank" rel="noreferrer">/api/docs</a>,
          схема — <a href="/api/openapi.json" target="_blank" rel="noreferrer">/api/openapi.json</a>.
        </Notice>
      </Card>
      </ActionSteps>
    </div>
  );
}
