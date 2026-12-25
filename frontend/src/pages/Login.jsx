/* Страница входа: 6 языков, демо-доступы, работа без связи. */
import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useApp } from '../store';
import { LANGS, useI18n } from '../i18n';
import { Btn, Field, Input, Notice, cx } from '../components/ui';
import { isOffline, nf } from '../api';


export default function Login() {
  const app = useApp();
  const { t, lang, setLang } = useI18n();
  const nav = useNavigate();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const offline = isOffline();
  const health = app.ping;
  const counts = (app.meta && app.meta.counts) || null;

  const submit = async (e) => {
    e && e.preventDefault();
    setBusy(true); setError(null);
    try {
      await app.login(username.trim(), password);
      nav('/', { replace: true });
    } catch (err) {
      setError(err?.status === 401 ? 'login.invalid' : err?.status === 403 ? 'login.disabled'
        : err?.status === 429 ? 'login.rate' : err?.status === 0 ? 'login.offline' : 'common.error');
    } finally { setBusy(false); }
  };

  return (
    <div className="login-wrap">
      <div className="login-hero">
        <div className="brand" style={{ marginBottom: 14, flexDirection: 'column', alignItems: 'flex-start', gap: 8 }}>
          <img className="brand-logo big" src="/logo.svg" alt={t('app.name')} />
          <div className="tiny" style={{ color: '#cfe0f2' }}>{t('app.subtitle')}</div>
        </div>
        <h1 style={{ fontSize: 22 }}>{app.branding?.custom ? app.branding.title : t('app.object')}</h1>
        {counts && (
          <div className="pill-list detailed" style={{ marginTop: 12 }}>
            <span className="chip">{t('login.workers')}: {nf(counts.workers, 0)}</span>
            <span className="chip">{t('login.work_types')}: {nf(counts.work_types, 0)}</span>
            <span className="chip">{t('login.rebar_positions')}: {nf(counts.rebar_positions, 0)}</span>
            <span className="chip">{t('login.shop_records')}: {nf(counts.shop_records, 0)}</span>
          </div>
        )}
        <div className="lang-line" style={{ marginTop: 16 }}>
          {LANGS.map((l) => (
            <button key={l.code} type="button" disabled={busy} className={cx(lang === l.code && 'active')}
              onClick={() => setLang(l.code)} title={l.title}>{l.title}</button>
          ))}
        </div>
      </div>

      <form className="login-form" onSubmit={submit}>
        <h2 style={{ marginBottom: 4 }}>{t('login.title')}</h2>
        <div className="muted small" style={{ marginBottom: 14 }}>
          {health ? t('app.subtitle') : '…'}
        </div>

        {offline && <Notice kind="warn">{t('login.offline')}</Notice>}
        {error && <Notice kind="err">{t(error)}</Notice>}

        <Field label={t('login.username')}>
          <Input value={username} onChange={(e) => setUsername(e.target.value)} autoFocus
            autoComplete="username" required />
        </Field>
        <Field label={t('login.password')}>
          <Input type="password" value={password} onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password" required />
        </Field>
        <Btn kind="primary" block busy={busy} onClick={submit}>{t('login.submit')}</Btn>

      </form>
    </div>
  );
}
