// Smart ordering and search for the mobile shift-work picker.
export function rankWorkChoices(entries = [], {
  query = '', albumId, scopeId, recentIds = [], labelOf = (item) => item.name || '', limit = 6,
} = {}) {
  const needle = query.trim().toLocaleLowerCase();
  const inScope = (item) => !!scopeId && item.scopes?.some((s) => Number(s.construction_id) === Number(scopeId));
  const inAlbum = (item) => Number(albumId) > 0 && item.album_ids?.includes(Number(albumId));
  const recentRank = new Map(recentIds.map((id, index) => [Number(id), index]));

  const matches = entries.filter((item) => {
    if (!needle) return true;
    return [item.name, item.code, labelOf(item)].some((v) => String(v || '').toLocaleLowerCase().includes(needle));
  });

  const groupOf = (item) => {
    if (inScope(item)) return 0;
    if (inAlbum(item)) return 1;
    if (item.on_site) return 2;
    if (recentRank.has(Number(item.id))) return 3;
    return 4;
  };
  const sorted = [...matches].sort((a, b) => {
    const diff = groupOf(a) - groupOf(b);
    if (diff) return diff;
    if (groupOf(a) === 3 && recentRank.get(Number(a.id)) !== recentRank.get(Number(b.id))) {
      return recentRank.get(Number(a.id)) - recentRank.get(Number(b.id));
    }
    return String(labelOf(a)).localeCompare(String(labelOf(b)), 'ru', { numeric: true });
  });

  const visible = sorted.slice(0, Math.max(1, limit));
  return {
    total: sorted.length,
    items: visible,
    hiddenCount: Math.max(0, sorted.length - visible.length),
    prioritizedCount: sorted.filter((item) => groupOf(item) < 4 || recentRank.has(Number(item.id))).length,
  };
}

const RECENT_WORKS_KEY = 'veles_recent_work_types_v1';

export function loadLocalRecentWorkIds() {
  try {
    const parsed = JSON.parse(localStorage.getItem(RECENT_WORKS_KEY) || '[]');
    return Array.isArray(parsed) ? parsed.map(Number).filter(Number.isFinite).slice(0, 8) : [];
  } catch { return []; }
}

export function rememberLocalRecentWorkId(id) {
  const next = [Number(id), ...loadLocalRecentWorkIds().filter((x) => x !== Number(id))].slice(0, 8);
  try { localStorage.setItem(RECENT_WORKS_KEY, JSON.stringify(next)); } catch { /* private mode */ }
  return next;
}
