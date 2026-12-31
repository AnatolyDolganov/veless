/* Глобальное состояние: сессия, настройки (тема/режим/язык), уведомления-тосты,
 * счётчик офлайн-очереди. */
import React, {
  createContext, useCallback, useContext, useEffect, useMemo, useRef, useState,
} from 'react';
import { auth, get, patch, post } from './api';
import { BUILTIN_ROLE_CODES } from './pageAccess';
import { queueCount, onQueueChange } from './offline/queue';

const SessionCtx = createContext(null);
const ToastCtx = createContext(null);

export const OFFICE = ['engineer', 'manager', 'admin'];
export const EDITORS = ['engineer', 'admin'];
export const isOffice = (r) => OFFICE.includes(r);
export const isEditor = (r) => EDITORS.includes(r);

const LS = {
  lang: 'veles_lang', theme: 'veles_theme', ui: 'veles_ui_mode', branding: 'veles_branding',
};

export function AppProvider({ children }) {
  const [user, setUser] = useState(() => auth.user);
  const [token, setToken] = useState(() => auth.token);
  const [booting, setBooting] = useState(() => !!auth.token);
  const [accessState, setAccessState] = useState(null);
  const [accessRevision, setAccessRevision] = useState(0);
  const refreshAccess = useCallback(() => setAccessRevision((n) => n + 1), []);
  const access = accessState?.token === token ? accessState.access : null;
  const actionRole = access?.base_role ?? user?.base_role ?? user?.role;
  const hasActionRole = BUILTIN_ROLE_CODES.includes(actionRole);
  const [toasts, setToasts] = useState([]);
  const [queue, setQueue] = useState(0);
  const [ping, setPing] = useState(null);
  const timers = useRef({});
  const loginLanguage = useRef(null);

  /* --- тема / режим / язык: сервер — источник истины, localStorage — запасной --- */
  const [lang, setLangState] = useState(() => (auth.user && auth.user.language)
    || localStorage.getItem(LS.lang) || 'ru');
  const [theme, setThemeState] = useState(() => (auth.user && auth.user.theme)
    || localStorage.getItem(LS.theme) || 'light');
  const [savedUiMode, setUiModeState] = useState(() => (auth.user && auth.user.ui_mode)
    || localStorage.getItem(LS.ui) || 'detailed');
  const foreman = user?.role === 'foreman' || (access?.work_mode ?? user?.work_mode) === 'foreman';
  const uiMode = foreman ? 'simple' : savedUiMode;

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    document.body.classList.toggle('ui-simple', uiMode === 'simple');
    /* Плотность интерфейса: пользователь может переопределить CSS-шкалу
       --fs-scale (0.85…1.15) без правки стилей, например из консоли:
       localStorage.setItem('vs.density', '0.9') и перезагрузить страницу. */
    const density = parseFloat(localStorage.getItem('vs.density'));
    if (Number.isFinite(density) && density >= 0.8 && density <= 1.2) {
      document.documentElement.style.setProperty('--fs-scale', String(density));
    }
    localStorage.setItem(LS.theme, theme);
    localStorage.setItem(LS.ui, uiMode);
    localStorage.setItem(LS.lang, lang);
  }, [theme, uiMode, lang]);

  const saveSetting = useCallback(async (field, value) => {
    if (!auth.token) return;
    try {
      const u = await patch('/api/auth/me', { [field]: value });
      auth.setUser(u);
      setUser(u);
    } catch { /* офлайн или нет прав — остаётся локальное значение */ }
  }, []);

  const setLang = useCallback((v) => { if (!auth.token) loginLanguage.current = v; setLangState(v); saveSetting('language', v); }, [saveSetting]);
  const setTheme = useCallback((v) => { setThemeState(v); saveSetting('theme', v); }, [saveSetting]);
  const toggleTheme = useCallback(() => setTheme(theme === 'dark' ? 'light' : 'dark'), [theme, setTheme]);
  const setUiMode = useCallback((v) => {
    if (foreman) return;
    setUiModeState(v); saveSetting('ui_mode', v);
  }, [saveSetting, foreman]);

  /* --- тосты --- */
  const toast = useCallback((text, kind = 'info', ttl = 4200) => {
    const id = Date.now() + Math.random();
    setToasts((prev) => [...prev.slice(-3), { id, text, kind }]);
    timers.current[id] = setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
      delete timers.current[id];
    }, ttl);
    return id;
  }, []);
  const dropToast = useCallback((id) => setToasts((prev) => prev.filter((t) => t.id !== id)), []);

  /* --- офлайн-очередь --- */
  const refreshQueue = useCallback(async () => { setQueue(await queueCount()); }, []);
  useEffect(() => {
    refreshQueue();
    const off = onQueueChange(refreshQueue);
    window.addEventListener('veles:queue', refreshQueue);
    return () => { off(); window.removeEventListener('veles:queue', refreshQueue); };
  }, [refreshQueue]);

  /* --- сессия --- */
  const completeLogin = useCallback((data) => {
    const signedIn = { ...data.user, role_title: data.role_title, landing: data.landing };
    auth.save(data.access_token, signedIn);
    setToken(data.access_token);
    setUser(signedIn);
    if (data.user.language) setLangState(data.user.language);
    if (data.user.theme) setThemeState(data.user.theme);
    if (data.user.ui_mode) setUiModeState(data.user.ui_mode);
    setBooting(false);
    return data;
  }, []);

  const login = useCallback(async (username, password) => {
    const data = await post('/api/auth/login', { username, password, language: loginLanguage.current || undefined });
    loginLanguage.current = null;
    if (data && (data.requires_2fa || data.requires_2fa_setup)) return data;
    return completeLogin(data);
  }, [completeLogin]);

  const endSession = useCallback(() => {
    auth.clear();
    setToken(null);
    setUser(null);
  }, []);

  const logout = useCallback(async () => {
    try { await post('/api/auth/logout', {}); } catch { /* не важно */ }
    endSession();
  }, [endSession]);

  useEffect(() => {
    let alive = true;
    if (!auth.token) { setBooting(false); return undefined; }
    (async () => {
      try {
        const u = await get('/api/auth/me');
        if (!alive) return;
        auth.setUser(u);
        setUser(u);
        if (u.language) setLangState(u.language);
        if (u.theme) setThemeState(u.theme);
        if (u.ui_mode) setUiModeState(u.ui_mode);
      } catch {
        if (alive && !auth.token) setUser(null);
      } finally {
        if (alive) setBooting(false);
      }
    })();
    return () => { alive = false; };
  }, [token]);

  useEffect(() => {
    if (!token || !user || user.must_change_password) return undefined;
    let alive = true;
    let inFlight = false;
    const load = async () => {
      if (inFlight) return;
      inFlight = true;
      try {
        const next = await get('/api/access/context');
        if (alive) setAccessState({ token, access: next });
      } catch {
        if (alive) setAccessState((previous) =>
          previous?.token === token ? { token, access: previous.access && { ...previous.access, pages: [] } }
            : { token, access: null });
      } finally { inFlight = false; }
    };
    load();
    const timer = setInterval(load, 15000);
    window.addEventListener('focus', load);
    return () => { alive = false; clearInterval(timer); window.removeEventListener('focus', load); };
  }, [token, user?.id, user?.must_change_password, accessRevision]);

  const [branding, setBranding] = useState(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(LS.branding));
      return saved && typeof saved.title === 'string' && typeof saved.short_title === 'string'
        && Number.isInteger(saved.revision) && typeof saved.custom === 'boolean' ? saved : null;
    } catch { return null; }
  });
  const brandingRequest = useRef(0);
  const applyBranding = useCallback((value) => {
    brandingRequest.current += 1;
    setBranding(value);
    try { localStorage.setItem(LS.branding, JSON.stringify(value)); } catch { /* Storage can be unavailable. */ }
  }, []);
  useEffect(() => {
    let alive = true;
    const load = async () => {
      const request = ++brandingRequest.current;
      try {
        const value = await get('/api/branding');
        if (alive && request === brandingRequest.current) applyBranding(value);
      } catch { /* Keep the last known names when offline. */ }
    };
    load();
    const timer = setInterval(load, 60000);
    window.addEventListener('focus', load);
    window.addEventListener('online', load);
    return () => { alive = false; clearInterval(timer); window.removeEventListener('focus', load); window.removeEventListener('online', load); };
  }, [applyBranding]);

  const [meta, setMeta] = useState(null);

  /* /api/health — без авторизации: что за стенд, есть ли демо-данные */
  useEffect(() => {
    get('/api/health').then((p) => { if (p) setPing(p); }).catch(() => {});
  }, []);

  /* /api/meta — состав объекта после входа */
  useEffect(() => {
    if (!token || !hasActionRole) { setMeta(null); return; }
    get('/api/meta').then((m) => setMeta(m)).catch(() => {});
  }, [token, hasActionRole]);

  const accessLoading = !!(token && user && !user.must_change_password && accessState?.token !== token);
  const session = useMemo(() => ({
    user, token, booting: booting || accessLoading, ping, meta, branding, applyBranding, access, refreshAccess, hasActionRole, actionRole, role: (user && user.role) || null,
    login, completeLogin, logout, endSession, setUser, refreshMe: async () => {
      try { const u = await get('/api/auth/me'); auth.setUser(u); setUser(u); return u; } catch { return null; }
    },
    lang, setLang, theme, setTheme, toggleTheme, uiMode, setUiMode,
    queue, refreshQueue,
    can: {
      office: isOffice(actionRole),
      editRefs: isEditor(actionRole),
      admin: actionRole === 'admin',
      foreman,
    },
  }), [user, token, booting, accessLoading, access, refreshAccess, hasActionRole, actionRole, foreman, ping, meta, branding, applyBranding, login, completeLogin, logout, endSession, lang, setLang, theme, setTheme, toggleTheme,
    uiMode, setUiMode, queue, refreshQueue]);

  const toastApi = useMemo(() => ({ toast, drop: dropToast, items: toasts }), [toast, dropToast, toasts]);

  return (
    <SessionCtx.Provider value={session}>
      <ToastCtx.Provider value={toastApi}>{children}</ToastCtx.Provider>
    </SessionCtx.Provider>
  );
}

export const useApp = () => useContext(SessionCtx);
export const useToast = () => useContext(ToastCtx);

/* Хук загрузки данных: fn() → данные; повторный вызов reload(). */
export function useLoad(fn, deps = [], { skip = false } = {}) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(!skip);
  const [error, setError] = useState(null);
  const cb = useRef(fn);
  cb.current = fn;
  const run = useCallback(async () => {
    setLoading(true);
    try {
      const d = await cb.current();
      setData(d);
      setError(null);
    } catch (e) { setError(e); } finally { setLoading(false); }
  }, []);
  useEffect(() => { if (!skip) run(); /* eslint-disable-next-line */ }, deps);
  /* после отправки офлайн-очереди обновляем данные экрана автоматически */
  useEffect(() => {
    if (skip) return undefined;
    const onSynced = () => { run(); };
    window.addEventListener('veles:synced', onSynced);
    return () => window.removeEventListener('veles:synced', onSynced);
  }, [skip, run]);
  return { data, setData, loading, error, reload: run };
}
