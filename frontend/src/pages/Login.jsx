/* Страница входа: 6 языков, демо-доступы, работа без связи, двухфакторная аутентификация. */
import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useApp } from '../store';
import { LANGS, useI18n } from '../i18n';
import { Btn, Field, Input, Notice, cx } from '../components/ui';
import { isOffline, nf, post, errText } from '../api';


export default function Login() {
  const app = useApp();
  const { t, lang, setLang } = useI18n();
  const nav = useNavigate();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState(null);
  const [stepError, setStepError] = useState(null);
  const [busy, setBusy] = useState(false);
  /* Двухфакторный вход: challenge_token живёт только в памяти страницы. */
  const [step, setStep] = useState('credentials');
  const [challenge, setChallenge] = useState(null);
  const [setup, setSetup] = useState(null);
  const [code, setCode] = useState('');
  const [recoveryCodes, setRecoveryCodes] = useState([]);
  const [session, setSession] = useState(null);
  const [copied, setCopied] = useState(false);
  const offline = isOffline();
  const health = app.ping;
  const counts = (app.meta && app.meta.counts) || null;

  const backToCredentials = () => {
    setStep('credentials');
    setChallenge(null);
    setSetup(null);
    setCode('');
    setRecoveryCodes([]);
    setSession(null);
    setStepError(null);
    setCopied(false);
  };

  const submit = async (e) => {
    e && e.preventDefault();
    setBusy(true); setError(null); setStepError(null);
    try {
      const res = await app.login(username.trim(), password);
      if (res?.requires_2fa) {
        setChallenge(res.challenge_token);
        setCode('');
        setStep('totp');
        return;
      }
      if (res?.requires_2fa_setup) {
        setChallenge(res.challenge_token);
        try {
          const s = await post('/api/auth/2fa/setup', { challenge_token: res.challenge_token });
          setSetup(s);
          setCode('');
          setStep('setup');
        } catch (er) {
          setStepError(errText(er));
        }
        return;
      }
      nav('/', { replace: true });
    } catch (err) {
      setError(err?.status === 401 ? 'login.invalid' : err?.status === 403 ? 'login.disabled'
        : err?.status === 429 ? 'login.rate' : err?.status === 0 ? 'login.offline' : 'common.error');
    } finally { setBusy(false); }
  };

  const verify = async (e) => {
    e && e.preventDefault();
    if (busy || !code.trim()) return;
    setBusy(true); setStepError(null);
    try {
      const data = await post('/api/auth/2fa/verify', { challenge_token: challenge, code: code.trim() });
      app.completeLogin(data);
      nav('/', { replace: true });
    } catch (er) {
      setStepError((er && er.body && er.body.detail) || errText(er));
    } finally { setBusy(false); }
  };

  const enable = async (e) => {
    e && e.preventDefault();
    if (busy || !code.trim()) return;
    setBusy(true); setStepError(null);
    try {
      const data = await post('/api/auth/2fa/enable', { code: code.trim(), challenge_token: challenge });
      setRecoveryCodes(data?.recovery_codes || []);
      setSession(data?.session || null);
      setSetup(null);
      setCode('');
      setStep('recovery');
    } catch (er) {
      setStepError((er && er.body && er.body.detail) || errText(er));
    } finally { setBusy(false); }
  };

  const finishRecovery = () => {
    if (!session) { backToCredentials(); return; }
    app.completeLogin(session);
    nav('/', { replace: true });
  };

  const copyRecovery = async () => {
    const text = recoveryCodes.join('\n');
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
      setCopied(true);
    } catch { setCopied(false); }
  };

  const handleSubmit = (e) => {
    if (step === 'credentials') return submit(e);
    if (step === 'totp') return verify(e);
    if (step === 'setup') return enable(e);
    e && e.preventDefault();
    return undefined;
  };

  const stepTitle = step === 'totp' ? 'Подтверждение входа'
    : step === 'setup' ? 'Настройка двухфакторной аутентификации'
      : step === 'recovery' ? 'Резервные коды'
        : t('login.title');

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

      <form className="login-form" onSubmit={handleSubmit}>
        <h2 style={{ marginBottom: 4 }}>{stepTitle}</h2>
        <div className="muted small" style={{ marginBottom: 14 }}>
          {health ? t('app.subtitle') : '…'}
        </div>

        {offline && <Notice kind="warn">{t('login.offline')}</Notice>}
        {error && <Notice kind="err">{t(error)}</Notice>}
        {stepError && <Notice kind="err">{stepError}</Notice>}

        {step === 'credentials' && (
          <>
            <Field label={t('login.username')}>
              <Input value={username} onChange={(e) => setUsername(e.target.value)} autoFocus
                autoComplete="username" required />
            </Field>
            <Field label={t('login.password')}>
              <Input type="password" value={password} onChange={(e) => setPassword(e.target.value)}
                autoComplete="current-password" required />
            </Field>
            <Btn kind="primary" block busy={busy} onClick={submit}>{t('login.submit')}</Btn>
          </>
        )}

        {step === 'totp' && (
          <>
            <div className="small muted" style={{ marginBottom: 10 }}>
              Введите 6-значный код из приложения-аутентификатора или резервный код
              (вид XXXXX-XXXXX).
            </div>
            <Field label="Код подтверждения">
              <Input value={code} onChange={(e) => setCode(e.target.value)} autoFocus
                autoComplete="one-time-code" placeholder="000000 или XXXXX-XXXXX" required />
            </Field>
            <Btn kind="primary" block busy={busy} onClick={verify}>Подтвердить</Btn>
            <div style={{ marginTop: 10 }}>
              <Btn block kind="ghost" type="button" disabled={busy} onClick={backToCredentials}>← Назад</Btn>
            </div>
          </>
        )}

        {step === 'setup' && setup && (
          <>
            <Notice>
              Для вашей роли обязательна двухфакторная аутентификация — настройте её для входа.
            </Notice>
            <div className="small" style={{ marginBottom: 8 }}>
              Отсканируйте QR-код в приложении (Google Authenticator, Яндекс Ключ, Aegis и т.п.)
              или введите ключ вручную:
            </div>
            <div style={{ textAlign: 'center', marginBottom: 10 }}>
              <img src={setup.qr_code} alt="QR" style={{ maxWidth: 220 }} />
            </div>
            <div className="tiny muted" style={{ marginBottom: 4 }}>Ключ для ручного ввода:</div>
            <div style={{
              fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
              wordBreak: 'break-all', marginBottom: 12, fontSize: 13,
            }}>{setup.secret}</div>
            <Field label="Код из приложения (6 цифр)">
              <Input value={code} onChange={(e) => setCode(e.target.value)} autoFocus
                autoComplete="one-time-code" placeholder="000000" required />
            </Field>
            <Btn kind="primary" block busy={busy} onClick={enable}>Включить 2FA</Btn>
            <div style={{ marginTop: 10 }}>
              <Btn block kind="ghost" type="button" disabled={busy} onClick={backToCredentials}>← Назад</Btn>
            </div>
          </>
        )}

        {step === 'recovery' && (
          <>
            <Notice kind="warn">
              Сохраните эти коды в надёжном месте — каждый работает один раз.
            </Notice>
            <div style={{
              fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
              display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '4px 16px',
              fontSize: 13, margin: '10px 0 12px',
            }}>
              {recoveryCodes.map((c) => <div key={c}>{c}</div>)}
            </div>
            <Btn block type="button" onClick={copyRecovery}>
              {copied ? 'Коды скопированы ✓' : 'Скопировать коды'}
            </Btn>
            <div style={{ marginTop: 10 }}>
              <Btn kind="primary" block type="button" onClick={finishRecovery}>Продолжить в систему</Btn>
            </div>
          </>
        )}

      </form>
    </div>
  );
}
