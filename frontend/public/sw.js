/* Service Worker PWA «ВелесстройМонтаж».
 *
 * Стратегии кэширования:
 *   • навигация (/, /login, /timesheet, …) — network-first: онлайн всегда свежий
 *     index.html нового билда, офлайн — запасная копия app-shell из кэша;
 *   • app-shell (/assets/*, /manifest.webmanifest, /icons/*) — cache-first (хеши
 *     ассетов меняются при сборке, поэтому кэш безопасен);
 *   • GET /api/* — network-first с запасной копией в кэше (офлайн-чтение справочников,
 *     списка фактов, отчётов);
 *   • изменяющие запросы (POST/PATCH/DELETE) не кэшируются — они уходят в офлайн-очередь
 *     IndexedDB на стороне приложения (src/offline/queue.js) и повторяются при связи.
 */
// veles-v18: единая страница «Древо объекта» + ведомость объёмов работ альбома РД
const VERSION = 'veles-v21';
const SHELL_CACHE = `${VERSION}-shell`;
const API_CACHE = `${VERSION}-api`;
const SHELL = ['/', '/index.html', '/manifest.webmanifest', '/icons/icon-192.png', '/icons/icon-512.png', '/logo.svg', '/logo-mark.svg'];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(SHELL_CACHE)
      .then((cache) => cache.addAll(SHELL).catch(() => undefined))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => !k.startsWith(VERSION)).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Печатные формы содержат персональные данные и отдаются с Cache-Control: no-store.
  if (/^\/api\/(?:v1\/)?reports\/\d+\/(?:print|rollcall\.pdf)$/.test(url.pathname)) return;

  // Role settings and dynamic pages are always fetched for the current session.
  if (/^\/api\/(?:v1\/)?(?:access\/|admin\/|pages\/)/.test(url.pathname)) return;
  if (url.pathname.startsWith('/api/') && url.searchParams.has('token')) return;

  // Weather and branding manage their own last known values.
  if (/^\/api\/(?:v1\/)?(?:weather|branding)$/.test(url.pathname)) return;

  if (url.pathname.startsWith('/api/')) {
    // A daily headcount for another date must never be shown as the selected date.
    const exactQuery = /^\/api\/(?:v1\/)?(?:headcount\/daily-dashboard|daily-report|rebar\/shop\/(?:my-day|positions-search))$/.test(url.pathname);
    event.respondWith(networkFirst(req, API_CACHE, exactQuery));
    return;
  }
  if (req.mode === 'navigate') {
    event.respondWith(shellNetworkFirst(req));
    return;
  }
  event.respondWith(cacheFirst(req, SHELL_CACHE));
});

/* Навигация: сначала сеть (свежий index.html после деплоя), при офлайне —
 * закэшированный app-shell; приложение само покажет баннер «нет связи». */
async function shellNetworkFirst(req) {
  const cache = await caches.open(SHELL_CACHE);
  try {
    const res = await fetch(req);
    if (res.ok) cache.put('/index.html', res.clone());
    return res;
  } catch (e) {
    const hit = await cache.match('/index.html');
    if (hit) return hit;
    return new Response('offline', { status: 503, statusText: 'Offline' });
  }
}

async function cacheFirst(req, cacheName) {
  const cache = await caches.open(cacheName);
  const hit = await cache.match(req, { ignoreSearch: true });
  if (hit) return hit;
  try {
    const res = await fetch(req);
    if (res.ok && res.type === 'basic') cache.put(req, res.clone());
    return res;
  } catch (e) {
    const fallback = await cache.match('/index.html');
    if (fallback) return fallback;
    return new Response('offline', { status: 503, statusText: 'Offline' });
  }
}

const OFFLINE_HEADER = 'X-Veles-Offline';

async function networkFirst(req, cacheName, exactQuery = false) {
  const cache = await caches.open(cacheName);
  try {
    const res = await fetch(req);
    if (res.ok && !/\bno-store\b/i.test(res.headers.get('Cache-Control') || '')) {
      // A previously authenticated session must never supply another session's response.
      const copy = res.clone();
      const headers = new Headers(copy.headers);
      headers.append('Vary', 'Authorization');
      const { status, statusText } = copy;
      await cache.put(req, new Response(copy.body, { headers, status, statusText })).catch(() => {});
    }
    return res;
  } catch (e) {
    const hit = await cache.match(req, { ignoreSearch: !exactQuery });
    // Помечаем ответ заголовком: приложение показывает «нет связи» и пишет в офлайн-очередь.
    if (hit) return withOfflineFlag(hit);
    return new Response(JSON.stringify({ detail: 'Нет связи с сервером', offline: true }), {
      status: 503,
      headers: { 'Content-Type': 'application/json; charset=utf-8', 'X-Veles-Offline': '1' },
    });
  }
}

function withOfflineFlag(res) {
  try {
    const headers = new Headers(res.headers);
    headers.set(OFFLINE_HEADER, '1');
    return new Response(res.body, { status: res.status, statusText: res.statusText, headers });
  } catch (e) {
    return res;
  }
}

// Фоновая синхронизация офлайн-очереди (если браузер поддерживает Background Sync).
self.addEventListener('sync', (event) => {
  if (event.tag === 'veles-facts-sync') {
    event.waitUntil(notifyPages('sync'));
  }
});

self.addEventListener('message', (event) => {
  if (event.data && event.data.type === 'SKIP_WAITING') self.skipWaiting();
  if (event.data && event.data.type === 'SYNC_NOW') notifyPages('sync');
});

async function notifyPages(kind) {
  const clients = await self.clients.matchAll({ type: 'window' });
  clients.forEach((c) => c.postMessage({ type: 'SW_SYNC', kind }));
}
