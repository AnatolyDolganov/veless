/* Клиент API: токен в localStorage, единая обработка ошибок, скачивание файлов,
 * маркер «нет связи» для офлайн-очереди. */

const TOKEN_KEY = 'veles_token';
const USER_KEY = 'veles_user';
const FETCH_TIMEOUT_MS = 15000;  // таймаут запросов — без него висят на медленных сетях

export class ApiError extends Error {
  constructor(status, detail, body) {
    super(typeof detail === 'string' ? detail : JSON.stringify(detail));
    this.status = status;
    this.detail = detail;
    this.body = body;
  }
}

export const auth = {
  get token() { return localStorage.getItem(TOKEN_KEY); },
  get user() {
    try { return JSON.parse(localStorage.getItem(USER_KEY) || 'null'); } catch { return null; }
  },
  save(token, user) {
    localStorage.setItem(TOKEN_KEY, token);
    if (user) localStorage.setItem(USER_KEY, JSON.stringify(user));
  },
  setUser(user) { localStorage.setItem(USER_KEY, JSON.stringify(user)); },
  clear() { localStorage.removeItem(TOKEN_KEY); localStorage.removeItem(USER_KEY); },
};

let offlineFlag = false;
const offlineListeners = new Set();

export function isOffline() { return offlineFlag || (typeof navigator !== 'undefined' && navigator.onLine === false); }
export function onOfflineChange(fn) { offlineListeners.add(fn); return () => offlineListeners.delete(fn); }

/* Реальные браузеры сообщают о потере/появлении связи событиями window. */
if (typeof window !== 'undefined') {
  window.addEventListener('online', () => setOffline(false));
  window.addEventListener('offline', () => setOffline(true));
}

/* Service Worker помечает ответы из кэша (нет связи) заголовком X-Veles-Offline. */
export const OFFLINE_HEADER = 'x-veles-offline';
function setOffline(v) {
  if (offlineFlag === v) return;
  offlineFlag = v;
  offlineListeners.forEach((fn) => { try { fn(v); } catch { /* noop */ } });
}

export async function request(path, { method = 'GET', body, params, raw = false, signal } = {}) {
  const url = new URL(path, window.location.origin);
  Object.entries(params || {}).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== '') url.searchParams.set(k, String(v));
  });
  const headers = {};
  const token = auth.token;
  if (token) headers.Authorization = `Bearer ${token}`;
  let payload;
  if (body instanceof FormData) payload = body;
  else if (body !== undefined) { headers['Content-Type'] = 'application/json'; payload = JSON.stringify(body); }

  // Таймаут: если внешний signal не передан — создаём свой с таймаутом
  let controller;
  let timeoutId;
  let usedSignal = signal;
  if (!usedSignal) {
    controller = new AbortController();
    usedSignal = controller.signal;
    timeoutId = setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
  }

  let res;
  try {
    res = await fetch(url.toString(), { method, headers, body: payload, signal: usedSignal });
    if (timeoutId) clearTimeout(timeoutId);
    setOffline(!!res.headers.get(OFFLINE_HEADER));
  } catch (e) {
    if (timeoutId) clearTimeout(timeoutId);
    if (e.name === 'AbortError') {
      setOffline(true);
      throw new ApiError(0, 'Время ожидания ответа истекло — проверьте соединение', null);
    }
    setOffline(true);
    throw new ApiError(0, 'Нет связи с сервером — данные сохранятся в офлайн-очереди', null);
  }

  if (res.status === 401 && !raw && path !== '/api/auth/login' && path !== '/api/auth/2fa/verify') {
    // A background request from a previous session must not log out a new login.
    if (token === auth.token) {
      auth.clear();
      if (!window.location.pathname.startsWith('/login')) window.location.href = '/login';
    }
    throw new ApiError(401, 'Требуется вход в систему', null);
  }
  if (raw) {
    if (!res.ok) throw new ApiError(res.status, 'Не удалось выгрузить файл', null);
    return { blob: await res.blob(), disposition: res.headers.get('content-disposition') || '' };
  }
  const text = await res.text();
  let data = null;
  if (text) { try { data = JSON.parse(text); } catch { data = { detail: text }; } }
  if (!res.ok) {
    const detail = (data && (data.detail || data.message)) || `Ошибка ${res.status}`;
    throw new ApiError(res.status, detail, data);
  }
  return data;
}

export const get = (p, params, opts) => request(p, { ...opts, params });
export const post = (p, body, opts) => request(p, { ...opts, method: 'POST', body });
export const patch = (p, body, opts) => request(p, { ...opts, method: 'PATCH', body });
export const put = (p, body, opts) => request(p, { ...opts, method: 'PUT', body });
export const del = (p, opts) => request(p, { ...opts, method: 'DELETE' });

export function upload(path, file, params) {
  const fd = new FormData();
  fd.append('file', file);
  return request(path, { method: 'POST', body: fd, params });
}

/* Скачивание выгрузки (Excel/CSV/PDF) с кириллическим именем файла. */
export async function download(path, params, fallbackName = 'выгрузка.xlsx') {
  const { blob, disposition } = await request(path, { params, raw: true });
  let name = fallbackName;
  const star = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  const plain = /filename="?([^";]+)"?/i.exec(disposition);
  if (star) name = decodeURIComponent(star[1]);
  else if (plain) name = plain[1];
  saveBlob(blob, name);
  return name;
}

export function saveBlob(blob, name) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}

/* Открываем вкладку сразу по нажатию, затем получаем форму с авторизацией. */
export async function openPrint(path) {
  const tab = window.open('', '_blank');
  if (!tab) throw new Error('Разрешите всплывающие окна для печати отчёта');
  tab.opener = null;
  try {
    const { blob } = await request(path, { raw: true });
    if (tab.closed) return;
    const html = await blob.text();
    if (tab.closed) return;
    tab.document.open();
    tab.document.write(html);
    tab.document.close();
    // Печатная форма содержит inline-обработчик, который блокируется CSP приложения.
    const button = tab.document.querySelector('.toolbar button');
    if (button) {
      button.removeAttribute('onclick');
      button.addEventListener('click', () => tab.print());
    }
  } catch (e) {
    tab.close();
    throw e;
  }
}

/* Форматирование чисел/дат в русской локали (как в формах заказчика). */
export const nf = (v, digits = 2) => {
  const n = Number(v || 0);
  return n.toLocaleString('ru-RU', { minimumFractionDigits: 0, maximumFractionDigits: digits });
};
export const nf1 = (v) => nf(v, 1);
export const pct = (v) => `${nf(v, 1)} %`;

export const dmy = (iso) => {
  if (!iso) return '—';
  const s = String(iso).slice(0, 10);
  const [y, m, d] = s.split('-');
  return d && m && y ? `${d}.${m}.${y}` : s;
};
export const dt = (iso) => {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' });
};
export const todayIso = () => new Date().toISOString().slice(0, 10);
export const shiftIso = (days) => new Date(Date.now() + days * 86400000).toISOString().slice(0, 10);

export function errText(e) {
  if (!e) return 'Неизвестная ошибка';
  if (typeof e === 'string') return e;
  if (e.detail && typeof e.detail === 'string') return e.detail;
  if (Array.isArray(e.detail)) {
    return e.detail.map((x) => `${(x.loc || []).slice(1).join('.')}: ${x.msg}`).join('; ');
  }
  return e.message || String(e);
}
