import { RecordPages, useMobileScreen, useMobileWorkflow } from './mobileWorkflow';
/* Каркас приложения: боковое меню по ролям, верхняя панель (связь, очередь,
 * уведомления, тема, режим, язык), нижняя навигация для телефона. */
import React, { useCallback, useEffect, useState } from 'react';
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom';
import { get, post, isOffline, onOfflineChange, dt } from '../api';
import { useApp } from '../store';
import { canOpenPage } from '../pageAccess';
import { mobileNavigation } from '../mobileNavigation';
import { useI18n } from '../i18n';
import { Btn, Modal, Badge, cx } from './ui';
import { flushQueue, listQueue, removeItem, retryItem, clearQueue } from '../offline/queue';

const ICON = {
  daily: '📝', today: '🗓', facts: '🧾', shop: '🏭', headcount: '👷', reports: '📚',
  dash: '📊', progress: '📈', structure: '🗂', places: '📍', concrete: '🧱', rebar: '🔩',
  center: '🖨', refs: '📖', import: '⬆️', users: '👤', audit: '🛡', phase: '🚧', profile: '⚙️',
  bell: '🔔', timesheet: '🕒',
};

function navFor(role, code, isShopForeman) {
  const work = [];
  const office = [];
  const modules = [];
  const admin = [];
  modules.push({ to: '/structure', t: 'nav.structure', ico: ICON.structure });
  if (role === 'foreman') {
    work.push({ to: '/daily-report', t: 'nav.daily', ico: ICON.daily });
    // Вкладка «Работы сегодня» (/today) скрыта из меню прораба по требованию.
    work.push({ to: '/facts', t: 'nav.facts', ico: ICON.facts });
    if (isShopForeman ?? String(code || '').startsWith('ЦЕХ')) work.push({ to: '/shop/my-day', t: 'nav.shopday', ico: ICON.shop });
    work.push({ to: '/reports', t: 'nav.reports', ico: ICON.reports });
  } else {
    office.push({ to: '/dashboard', t: 'nav.dashboard', ico: ICON.dash });
    office.push({ to: '/reports', t: 'nav.reports', ico: ICON.reports });
    office.push({ to: '/progress', t: 'nav.progress', ico: ICON.progress });
    office.push({ to: '/headcount', t: 'nav.headcount', ico: ICON.headcount });
    office.push({ to: '/daily-headcount', t: 'nav.dailyHeadcount', ico: ICON.headcount });
    office.push({ to: '/timesheet', t: 'nav.timesheet', ico: ICON.timesheet });
    office.push({ to: '/facts', t: 'nav.facts', ico: ICON.facts });
    modules.push({ to: '/concrete', t: 'nav.concrete', ico: ICON.concrete });
    modules.push({ to: '/rebar', t: 'nav.rebar', ico: ICON.rebar });
    modules.push({ to: '/reports-center', t: 'nav.reportscenter', ico: ICON.center });
    admin.push({ to: '/refs', t: 'nav.refs', ico: ICON.refs });
    admin.push({ to: '/import', t: 'nav.import', ico: ICON.import });
    modules.push({ to: '/rd', t: 'nav.rdReview', ico: ICON.structure });
    if (role === 'admin') {
      admin.push({ to: '/users', t: 'nav.users', ico: ICON.users });
      admin.push({ to: '/audit', t: 'nav.audit', ico: ICON.audit });
      admin.push({ to: '/admin/access', t: 'nav.access', ico: ICON.audit });
      admin.push({ to: '/admin/pages', t: 'nav.pageBuilder', ico: ICON.refs });
      admin.push({ to: '/admin/branding', t: 'nav.branding', ico: ICON.profile });
      admin.push({ to: '/admin/rd-ai-parser', t: 'nav.rdAiParser', ico: ICON.profile });
    }
    admin.push({ to: '/phase2', t: 'nav.phase2', ico: ICON.phase });
  }
  return [
    { title: 'nav.work', items: work },
    { title: 'nav.office', items: office },
    { title: 'nav.modules', items: modules },
    { title: 'nav.admin', items: admin },
  ].filter((g) => g.items.length);
}

import AssistantCard from './AssistantCard.jsx';

export function NavGroup({ groups }) {
  const { t } = useI18n();
  return (
    <nav className="nav">
      {groups.map((g) => (
        <div key={g.title}>
          <div className="nav-group">{t(g.title)}</div>
          {g.items.map((it) => (
            <NavLink key={it.to} to={it.to} className={({ isActive }) => cx(isActive && 'active')}>
              <span className="ico" aria-hidden="true">{it.ico}</span>{it.label || t(it.t)}
            </NavLink>
          ))}
        </div>
      ))}
    </nav>
  );
}

function QueuePanel({ open, onClose, onChanged }) {
  const { t } = useI18n();
  const [items, setItems] = useState([]);
  const [busy, setBusy] = useState(false);
  const refresh = useCallback(async () => setItems(await listQueue()), []);
  useEffect(() => { if (open) refresh(); }, [open, refresh]);

  const sync = async () => {
    setBusy(true);
    const r = await flushQueue();
    setBusy(false);
    await refresh();
    onChanged && onChanged();
    if (r.offline) alert(t('queue.offline'));
    else alert(`${t('queue.sent', { count: r.sent })}${r.failed ? `, ${t('queue.failed', { count: r.failed })}` : ''}`);
  };

  return (
    <Modal steps open={open} onClose={onClose} title={t('common.queue')} narrow
      footer={(
        <>
          <Btn kind="ghost" onClick={async () => { await clearQueue(); refresh(); onChanged && onChanged(); }}>
            {t('common.clear')}
          </Btn>
          <Btn kind="primary" busy={busy} onClick={sync}>{t('common.syncnow')}</Btn>
        </>
      )}>
      {!items.length && <div className="empty">{t('queue.empty')}</div>}
      <RecordPages items={items} render={(it) => (
        <div className="queue-item" key={it.id}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div className="small" style={{ fontWeight: 600 }}>{it.title}</div>
            <div className="tiny muted">{dt(it.created)} · {it.method} {it.path}</div>
            {it.error && <div className="tiny" style={{ color: 'var(--err)' }}>{t('common.error')}: {it.error}</div>}
          </div>
          {it.error && <Btn sm onClick={async () => { await retryItem(it.id); refresh(); }}>{t('common.retry')}</Btn>}
          <Btn sm kind="ghost" onClick={async () => { await removeItem(it.id); refresh(); onChanged && onChanged(); }}>✕</Btn>
        </div>
      )} />
    </Modal>
  );
}

function NotificationsPanel({ open, onClose }) {
  const { t } = useI18n();
  const [items, setItems] = useState([]);
  const [unread, setUnread] = useState(0);
  const load = useCallback(async () => {
    try {
      const d = await get('/api/auth/notifications', { limit: 50 });
      setItems(d.items || []);
      setUnread(d.unread || 0);
    } catch { /* нет связи */ }
  }, []);
  useEffect(() => { if (open) load(); }, [open, load]);
  const nav = useNavigate();
  return (
    <Modal steps open={open} onClose={onClose} title={`${t('nav.notifications')}${unread ? ` (${unread})` : ''}`}
      footer={(
        <Btn kind="ghost" onClick={async () => { await post('/api/auth/notifications/read-all', {}); load(); }}>
          {t('notifications.readAll')}
        </Btn>
      )}>
      {!items.length && <div className="empty">{t('notifications.empty')}</div>}
      <RecordPages items={items} render={(n) => (
        <div key={n.id} className="queue-item" style={{ alignItems: 'flex-start' }}>
          <div style={{ flex: 1 }}>
            <div className="small" style={{ fontWeight: n.is_read ? 400 : 650 }}>{n.title}</div>
            {n.body && <div className="tiny muted">{n.body}</div>}
            <div className="tiny muted">{dt(n.created_at)}</div>
          </div>
          {n.link && <Btn sm onClick={() => { onClose(); nav(n.link); }}>{t('common.open')}</Btn>}
        </div>
      )} />
    </Modal>
  );
}

export default function Layout() {
  const app = useApp();
  const workflow = useMobileWorkflow();
  const mobileScreen = useMobileScreen();
  const { t, lang, setLang } = useI18n();
  const [offline, setOffline] = useState(isOffline());
  const [queueOpen, setQueueOpen] = useState(false);
  const [notifOpen, setNotifOpen] = useState(false);
  const [unread, setUnread] = useState(0);
  const loc = useLocation();
  const assistantAfterContent = loc.pathname === '/daily-headcount' || /^\/structure\/albums\/[^/]+(?:\/[^/]+)?\/?$/.test(loc.pathname);

  useEffect(() => onOfflineChange(setOffline), []);
  useEffect(() => {
    if (!app.hasActionRole) return undefined;
    let alive = true;
    const load = () => get('/api/auth/notifications', { unread_only: true, limit: 1 })
      .then((d) => { if (alive) setUnread(d.unread || 0); }).catch(() => {});
    load();
    const id = setInterval(load, 60000);
    return () => { alive = false; clearInterval(id); };
  }, [loc.pathname, app.hasActionRole]);

  const rules = app.access?.page_modes;
  const groups = navFor(app.can.foreman ? 'foreman' : app.actionRole, app.user?.code, app.user?.is_shop_foreman).map((group) => ({
    ...group, items: group.items.filter(({ to }) => to.startsWith('/admin/')
      || canOpenPage(app.role, rules, to)),
  })).filter((group) => group.items.length);
  const inMenu = new Set(groups.flatMap((group) => group.items.map(({ to }) => to)));
  const allGroups = [...navFor('foreman', 'ЦЕХ'), ...navFor('admin')];
  const added = Object.entries(app.access?.labels || {}).filter(([to]) =>
    !inMenu.has(to) && canOpenPage(app.role, rules, to));
  for (const [to] of added) {
    const source = allGroups.find(group => group.items.some(item => item.to === to));
    if (!source) continue;
    let group = groups.find(g => g.title === source.title);
    if (!group) { group = { title: source.title, items: [] }; groups.push(group); }
    group.items.push(source.items.find(item => item.to === to));
  }
  const dynamic = app.access?.pages || [];
  const more = { to: '/pages', t: 'nav.pages', ico: ICON.refs };
  const mobile = mobileNavigation(groups, { foreman: app.can.foreman, hasCustomPages: dynamic.length > 0 });
  if (dynamic.length) {
    groups.push({ title: 'nav.customPages', items: dynamic.map(({ slug, title }) =>
      ({ to: `/pages/${slug}`, label: title, ico: ICON.refs })) });
    mobile.push(more);
  }

  return (
    <div className={cx("app", workflow && "workflow-shell", workflow && mobile.length >= 5 && "workflow-shell-expanded")}>
      <aside className="sidebar">
        <div className="brand">
          <img className="brand-logo" src="/logo.svg" alt={t('app.name')} />
          <div className="tiny muted">{app.branding?.short_title || 'ОП Горно-Алтайск · Аэропорт'}</div>
        </div>
        <NavGroup groups={groups} />
        <div style={{ marginTop: 'auto', padding: 10 }}>
          <NavLink to="/profile" className={({ isActive }) => cx(isActive && 'active')}>
            <span aria-hidden="true" style={{ marginRight: 8 }}>{ICON.profile}</span>{t('nav.profile')}
          </NavLink>
          <button type="button" className="btn sm ghost block" style={{ marginTop: 8 }} onClick={app.logout}>
            {t('nav.logout')}
          </button>
        </div>
      </aside>

      <div className="main">
        <header className="topbar">
          <div className="obj">
            <b>{app.user ? app.user.full_name || app.user.username : ''}</b>
            {app.user?.position?.trim() && <small className="muted">{app.user.position}</small>}
          </div>
          <div className="spacer" />
          <span className={cx('offline-dot', offline && 'off')} title={offline ? t('common.offline') : t('common.online')} />
          {(app.hasActionRole || app.can.foreman) && <button type="button" className="btn sm ghost" onClick={() => setQueueOpen(true)}
            title={t('common.queue')}>
            ⇅ {app.queue > 0 && <Badge kind="warn">{app.queue}</Badge>}
          </button>}
          {app.hasActionRole && <button type="button" className="btn sm ghost" onClick={() => setNotifOpen(true)} title={t('nav.notifications')}>
            {ICON.bell}{unread > 0 && <Badge kind="err">{unread}</Badge>}
          </button>}
          <select value={lang} onChange={(e) => setLang(e.target.value)} className="sm"
            style={{ width: 'auto', padding: '4px 6px' }} aria-label={t('common.language')}>
            {['ru', 'sr', 'kk', 'uz', 'tg', 'ky'].map((c) => <option key={c} value={c}>{c.toUpperCase()}</option>)}
          </select>
          <button type="button" className="btn sm ghost" onClick={app.toggleTheme}
            title={t('common.theme')}>{app.theme === 'dark' ? '☀' : '☾'}</button>
          {!app.can.foreman && <button type="button" className="btn sm ghost"
            onClick={() => app.setUiMode(app.uiMode === 'simple' ? 'detailed' : 'simple')}
            title={app.uiMode === 'simple' ? t('common.detailed') : t('common.simple')}>
            {app.uiMode === 'simple' ? '▤' : '☰'}
          </button>}
        </header>

        {offline && (
          <div className="notice warn" style={{ margin: '10px 14px 0' }}>
            <b>{t('common.offline')}.</b>{workflow ? ` ${t('common.queue')}: ${app.queue}` : <> Факты и перекличка сохраняются на устройстве и уйдут на сервер
            автоматически ({app.queue} в очереди).</>}
          </div>
        )}

        <main className="content">
          {!mobileScreen && app.hasActionRole && !assistantAfterContent && <AssistantCard />}
          <Outlet />
          {!mobileScreen && app.hasActionRole && assistantAfterContent && <AssistantCard />}
        </main>
      </div>

      <nav className="bottomnav">
        {mobile.map((it) => (
          <NavLink key={it.to} to={it.to} className={({ isActive }) => cx(isActive && 'active')}>
            <span className="ico" aria-hidden="true">{it.ico}</span>{it.label || t(it.t)}
          </NavLink>
        ))}
        <NavLink to="/profile" className={({ isActive }) => cx(isActive && 'active')}>
          <span className="ico" aria-hidden="true">{ICON.profile}</span>{t('nav.profile')}
        </NavLink>
      </nav>

      <QueuePanel open={queueOpen} onClose={() => setQueueOpen(false)} onChanged={app.refreshQueue} />
      <NotificationsPanel open={notifOpen} onClose={() => setNotifOpen(false)} />
    </div>
  );
}
