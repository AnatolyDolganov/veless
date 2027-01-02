/* Общий хаб справочных данных: грузим один раз на сессию, кэшируем в памяти.
 * Плюс хуки-обёртки, чтобы страницы не дублировали fetch-логику. */
import { useCallback, useEffect, useState } from 'react';
import { get } from './api';

let refsPromise = null;

/* Delta-кэш справочников (этапы C+D): в localStorage лежат {server_time, items};
 * повторная загрузка запрашивает только записи, изменённые после прошлого
 * обращения (GET /api/refs/<res>?since=<server_time>) и сливает их по id.
 * Полное обновление — после истечения TTL (6 ч), при loadRefs(true)
 * («Обновить») и при любом сбое дельты. Физически удалённые записи в дельте
 * не видны — их убирает полное обновление по TTL. */
const REF_CACHE_KEY = 'veles_refs_cache_v1';
const REF_CACHE_TTL_MS = 6 * 3600 * 1000;

function readRefCache() {
  try { return JSON.parse(localStorage.getItem(REF_CACHE_KEY) || '{}'); } catch { return {}; }
}

function writeRefCache(res, entry) {
  try {
    const all = readRefCache();
    all[res] = entry;
    localStorage.setItem(REF_CACHE_KEY, JSON.stringify(all));
  } catch { /* переполнение квоты — работаем без кэша */ }
}

async function loadRefList(res, limit, force = false) {
  const cached = !force ? readRefCache()[res] : null;
  if (cached && cached.server_time && Date.now() - (cached.cached_at || 0) < REF_CACHE_TTL_MS) {
    try {
      const d = await get(`/api/refs/${res}`, { limit, since: cached.server_time });
      const map = new Map((cached.items || []).map((x) => [x.id, x]));
      (d.items || []).forEach((x) => map.set(x.id, x));
      const items = [...map.values()];
      writeRefCache(res, { items, server_time: d.server_time || cached.server_time, cached_at: Date.now() });
      return items;
    } catch { /* сбой дельты — ниже полная загрузка */ }
  }
  const d = await get(`/api/refs/${res}`, { limit });
  writeRefCache(res, { items: d.items || [], server_time: d.server_time, cached_at: Date.now() });
  return d.items || [];
}

export async function loadRefs(force = false) {
  if (refsPromise && !force) return refsPromise;
  refsPromise = (async () => {
    const [sections, albums, workTypes, units, machinery, materials, materialTypes,
      specialities, positions, organizations, zones, sites, projects, contracts] = await Promise.all([
      get('/api/sections').then((d) => d.items || []),
      get('/api/work-places/albums').then((d) => d.items || []),
      loadRefList('work-types', 500, force),
      loadRefList('units', 200, force),
      loadRefList('machinery', 500, force),
      loadRefList('materials', 500, force),
      loadRefList('material-types', 500, force),
      loadRefList('specialities', 300, force),
      loadRefList('positions', 300, force),
      loadRefList('organizations', 300, force),
      get('/api/zones').then((d) => d.tree || []),
      get('/api/sites').then((d) => d.items || []),
      get('/api/projects').then((d) => d.items || []),
      get('/api/contracts').then((d) => d.items || []),
    ]);
    return {
      sections, albums, workTypes, units, machinery, materials, materialTypes,
      specialities, positions, organizations, zones, sites, projects, contracts,
      byId: (arr, id) => (arr || []).find((x) => x.id === Number(id)) || null,
    };
  })().catch((e) => { refsPromise = null; throw e; });
  return refsPromise;
}

export function useRefs(enabled = true) {
  const [refs, setRefs] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(enabled);
  useEffect(() => {
    if (!enabled) { setLoading(false); return undefined; }
    let alive = true;
    setLoading(true);
    loadRefs().then((d) => { if (alive) { setRefs(d); setError(null); setLoading(false); } })
      .catch((e) => { if (alive) { setError(e); setLoading(false); } });
    return () => { alive = false; };
  }, [enabled]);
  const reload = useCallback(() => loadRefs(true).then(setRefs), []);
  return { refs, loading, error, reload };
}

/* Поиск сотрудников для подбора бригады (с дебаунсом). */
export function useWorkerSearch(minChars = 2) {
  const [q, setQ] = useState('');
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    const term = q.trim();
    setItems([]);
    setLoading(term.length >= minChars);
    if (term.length < minChars) return undefined;
    let current = true;
    const timer = setTimeout(() => {
      get('/api/workers/search', { q: term, limit: 25 })
        .then((d) => { if (current) setItems(d.items || []); })
        .catch(() => { if (current) setItems([]); })
        .finally(() => { if (current) setLoading(false); });
    }, 260);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [q, minChars]);
  return { q, setQ, items, loading };
}

/* Плоский список зон из дерева (для селектов). */
export function flattenZones(tree, depth = 0, out = []) {
  (tree || []).forEach((z) => {
    out.push({ id: z.id, title: `${'— '.repeat(depth)}${z.name}${z.code ? ` (${z.code})` : ''}`,
      name: z.name, code: z.code, kind: z.kind, parent_id: z.parent_id, depth });
    if (z.children) flattenZones(z.children, depth + 1, out);
  });
  return out;
}
