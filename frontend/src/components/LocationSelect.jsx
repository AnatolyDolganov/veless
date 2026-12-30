import React, { useMemo, useState } from 'react';
import { get } from '../api';
import { useLoad } from '../store';
import { Badge, Btn, Input } from './ui';

export const LOCATION_KIND_LABELS = {
  zone: 'зона', level: 'отметка', room: 'помещение', area: 'участок', network_segment: 'участок сети',
};

const RECENT_KEY = 'veles_recent_locations_v1';

export function loadRecentLocations() {
  try {
    const raw = JSON.parse(localStorage.getItem(RECENT_KEY) || '[]');
    return Array.isArray(raw) ? raw : [];
  } catch { return []; }
}

function saveRecentLocation(item) {
  try {
    const prev = loadRecentLocations().filter((x) => x.id !== item.id);
    localStorage.setItem(RECENT_KEY, JSON.stringify([{ id: item.id, label: item.label }, ...prev].slice(0, 5)));
  } catch { /* приватный режим */ }
}

export function flattenLocationTree(treeItems) {
  const out = [];
  const walk = (nodes, depth) => (nodes || []).forEach((n) => {
    out.push({ ...n, depth, searchText: `${n.label || ''} ${n.name || ''} ${n.code || ''} ${n.elevation_label || ''} ${n.point_from || ''} ${n.point_to || ''} ${n.system_label || ''}`.toLowerCase() });
    walk(n.children, depth + 1);
  });
  walk(treeItems, 0);
  return out;
}

/**
 * Выбор места выполнения работ из дерева work_locations.
 * onChange(locationId|null, locationObj|null).
 */
export default function LocationSelect({ value, onChange, siteId, placeholder = 'Место работы (помещение, отметка, участок сети)…', disabled }) {
  const tree = useLoad(() => get('/api/work-locations/tree', { site_id: siteId || undefined }), [siteId]);
  const flat = useMemo(() => flattenLocationTree(tree.data?.items || []), [tree.data]);
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const [recent, setRecent] = useState(loadRecentLocations);

  const selected = flat.find((l) => l.id === Number(value)) || null;
  const needle = query.trim().toLowerCase();
  const matches = (needle
    ? flat.filter((l) => l.searchText.includes(needle))
    : flat
  ).slice(0, 15);

  const pick = (loc) => {
    setQuery('');
    setOpen(false);
    if (loc) {
      saveRecentLocation(loc);
      setRecent(loadRecentLocations());
      onChange(loc.id, loc);
    } else {
      onChange(null, null);
    }
  };

  return (
    <div className="location-select" style={{ position: 'relative' }}>
      {value && (
        <div className="row" style={{ marginBottom: 4, alignItems: 'center' }}>
          <span className="small">{selected ? selected.label : `Место #${value}`}</span>
          {!disabled && <Btn sm kind="ghost" type="button" onClick={() => pick(null)}>✕</Btn>}
        </div>
      )}
      <Input value={query} disabled={disabled} placeholder={placeholder}
        onFocus={() => setOpen(true)}
        onBlur={() => setTimeout(() => setOpen(false), 180)}
        onChange={(e) => { setQuery(e.target.value); setOpen(true); }} />
      {!disabled && recent.length > 0 && !needle && (
        <div className="btn-row" style={{ marginTop: 4, flexWrap: 'wrap' }}>
          {recent.map((r) => (
            <Btn key={r.id} sm kind={Number(value) === r.id ? 'primary' : 'ghost'} type="button"
              onClick={() => { onChange(r.id, r); }}>
              {r.label}
            </Btn>
          ))}
        </div>
      )}
      {open && !disabled && (
        <div className="card flat" style={{ position: 'absolute', zIndex: 40, left: 0, right: 0, maxHeight: 280, overflowY: 'auto', marginTop: 2 }}>
          {tree.loading && <div className="tiny muted">Загрузка мест…</div>}
          {!tree.loading && !matches.length && <div className="tiny muted" style={{ padding: 6 }}>Совпадений не найдено</div>}
          {matches.map((loc) => (
            <button key={loc.id} type="button" className="queue-item"
              style={{ width: '100%', textAlign: 'left', cursor: 'pointer', paddingLeft: 8 + loc.depth * 12, border: 0, background: 'none' }}
              onMouseDown={(e) => { e.preventDefault(); pick(loc); }}>
              <span className="small">{loc.label || loc.name}</span>{' '}
              <Badge kind="info">{LOCATION_KIND_LABELS[loc.kind] || loc.kind}</Badge>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
