import React, { useEffect, useMemo, useState } from 'react';
import { get } from '../api';
import '../pages/rdReview.css';

// Готовые планы держим в памяти вкладки: панель на экране разбора PDF и на форме переноса
// не должны повторно запрашивать один и тот же распознанный альбом.
const readyCache = new Map();

function fmt(n, digits = 2) {
  if (n == null || Number.isNaN(Number(n))) return '—';
  return Number(n).toLocaleString('ru-RU', { maximumFractionDigits: digits });
}

function naturalCompare(a, b) {
  return String(a).localeCompare(String(b), 'ru', { numeric: true });
}

export default function NetworkPlanPanel({ revisionId, compact = false }) {
  const [state, setState] = useState(() => ({ loading: !readyCache.has(revisionId), building: false, plan: readyCache.get(revisionId) || null, error: '' }));
  const [selectedSys, setSelectedSys] = useState('');
  const [open, setOpen] = useState(!compact);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    if (!revisionId) return undefined;
    let active = true;
    let timer = null;
    const startedAt = Date.now();

    async function load(retry = false) {
      try {
        const res = await get(`/api/rd/revisions/${revisionId}/network-plan`, retry ? { retry: 1 } : undefined);
        if (!active) return;
        if (res.status === 'ready') {
          readyCache.set(revisionId, res.plan || null);
          setState({ loading: false, building: false, plan: res.plan || null, error: '' });
          return;
        }
        if (res.status === 'error') {
          setState({ loading: false, building: false, plan: null, error: res.detail || 'Не удалось разобрать наружные сети' });
          return;
        }
        // building: первый разбор занимает ~20–30 секунд
        setState((cur) => ({ ...cur, loading: false, building: true, error: '' }));
        if (Date.now() - startedAt < 240000) timer = setTimeout(() => load(false), 3000);
        else setState({ loading: false, building: false, plan: null, error: 'Разбор сетей занял слишком много времени. Попробуйте «Перечитать PDF».' });
      } catch (e) {
        if (!active) return;
        setState({ loading: false, building: false, plan: null, error: e?.message || 'Ошибка загрузки плана наружных сетей' });
      }
    }

    load(false);
    return () => { active = false; if (timer) clearTimeout(timer); };
  }, [revisionId, tick]);

  const plan = state.plan;
  const systems = plan?.systems || [];
  const segments = useMemo(() => {
    const all = plan?.segments || [];
    return selectedSys ? all.filter((s) => s.system === selectedSys) : all;
  }, [plan, selectedSys]);

  // Марки колодцев выбранной системы (из .СО), чтобы отфильтровать таблицу ведомости по системе.
  // Все хуки — строго до любых условных return.
  const allowedMarks = useMemo(() => {
    if (!selectedSys || !plan) return null;
    const sys = systems.find((s) => s.code === selectedSys);
    const set = new Set((sys?.well_marks_so || []).map(String));
    // Если у системы нет своего списка в .СО — берём марки из сегментов этой системы
    if (!set.size) {
      (plan.segments || []).filter((s) => s.system === selectedSys).forEach((s) => {
        [s.point_from, s.point_to].filter(Boolean).forEach((p) => { if (!/^УП|^КНС/i.test(String(p))) set.add(String(p)); });
      });
    }
    return set;
  }, [plan, systems, selectedSys]);
  const sysWorkTotals = useMemo(() => {
    if (!plan) return {};
    const out = {};
    for (const w of plan.work_items || []) {
      if (w.scope !== 'system') continue;
      out[w.system] = out[w.system] || [];
      out[w.system].push(w);
    }
    return out;
  }, [plan]);

  if (!revisionId) return null;
  if (!state.loading && !state.building && !state.error && (!plan || plan.kind !== 'external_network')) return null;

  const reviewCount = (plan?.segments || []).filter((s) => s.needs_review).length;
  const missingStart = (plan?.segments || []).filter((s) => !s.point_from || !s.point_to).length;
  const wellRecords = plan?.wells || [];
  const filteredWells = allowedMarks ? wellRecords.filter((w) => allowedMarks.has(String(w.mark))) : wellRecords;

  return <section className="rd-panel rd-publish-check" aria-label="Наружные сети — колодцы и расстояния" style={{ borderLeft: '4px solid #1d6fa5' }}>
    <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
      <div>
        <strong style={{ fontSize: '1.02rem' }}>Наружные сети: колодцы, маркировка и расстояния между точками</strong>
        {plan && <div className="small muted" style={{ marginTop: 3 }}>
          Систем: {systems.length} · Участков нарезки: {plan.segments?.length || 0}
          {reviewCount > 0 && ` · на сверку стыков: ${reviewCount}`}
          {missingStart > 0 && ` · без начальной точки: ${missingStart}`}
          {wellRecords.length > 0 && ` · колодцев в ведомости: ${wellRecords.length}`}
        </div>}
      </div>
      <div className="rd-actions" style={{ margin: 0 }}>
        {plan && <button type="button" onClick={() => setOpen((v) => !v)}>{open ? 'Свернуть таблицы' : 'Развернуть колодцы и расстояния'}</button>}
        {(plan || state.error) && <button type="button" onClick={() => { readyCache.delete(revisionId); setState({ loading: true, building: false, plan: null, error: '' }); setTick((t) => t + 1); }}>Перечитать PDF</button>}
      </div>
    </div>

    {(state.loading || state.building) && <p role="status" style={{ marginBottom: 0 }}>
      Читаем продольные профили и ведомость колодцев PDF — расстояния между колодцами, маркировку и количество колодцев.
      Первый разбор альбома занимает около 20–30 секунд, дальше открывается мгновенно…
    </p>}
    {state.error && <div className="rd-alert" role="alert">Не удалось показать план сетей: {state.error}</div>}

    {plan && open && <>
      <p className="small" style={{ marginBottom: 6 }}>
        Трубопровод разбит между соседними контрольными точками (колодцами, точками подключения и углами поворотов для напорных сетей).
        Песок, грунт и остальные суммарные объёмы по .СО идут на систему целиком и не делятся пропорционально длине.
      </p>

      <div className="rd-actions" aria-label="Фильтр по системе сети" style={{ flexWrap: 'wrap' }}>
        <button type="button" className={!selectedSys ? 'rd-primary' : ''} onClick={() => setSelectedSys('')}>Все системы ({(plan.segments || []).length})</button>
        {systems.map((s) => <button key={s.code} type="button" className={selectedSys === s.code ? 'rd-primary' : ''} onClick={() => setSelectedSys(s.code)}>
          {s.code} ({(plan.segments || []).filter((seg) => seg.system === s.code).length})
        </button>)}
      </div>

      <h4 style={{ margin: '10px 0 6px' }}>Расстояния между колодцами и контрольными точками</h4>
      <div className="rd-table-scroll" style={{ maxHeight: 360 }}>
        <table className="rd-table">
          <thead><tr><th>Система</th><th>От точки</th><th>До точки</th><th>Длина, м</th><th>Проверка</th></tr></thead>
          <tbody>
            {segments.map((s, idx) => <tr key={s.id || idx} style={(!s.point_from || !s.point_to) ? { background: '#fff1f0' } : undefined}>
              <td>{s.system}</td>
              <td><strong>{s.point_from || '— не читается —'}</strong></td>
              <td><strong>{s.point_to || '— не читается —'}</strong></td>
              <td>{fmt(s.length_m)}</td>
              <td>{!s.point_from || !s.point_to ? <span style={{ color: '#b42318' }}>Уточнить точку при переносе</span>
                : s.needs_review ? <span style={{ color: '#9a6700' }}>Сверить стык с профилем</span> : 'ОК'}</td>
            </tr>)}
          </tbody>
          <tfoot>
            <tr><td colSpan={2}><strong>Итого по выборке: {segments.length} участков</strong></td>
              <td></td><td><strong>{fmt(segments.reduce((acc, s) => acc + (Number(s.length_m) || 0), 0))} м</strong></td><td></td></tr>
          </tfoot>
        </table>
      </div>

      <h4 style={{ margin: '14px 0 6px' }}>Колодцы: маркировка, количество и диаметры{selectedSys ? ` (${selectedSys})` : ''}</h4>
      {systems.filter((s) => !selectedSys || s.code === selectedSys).map((s) => {
        const extraMarks = wellRecords.filter((w) => String(w.mark || '').startsWith(`${s.code}.`) || String(w.mark) === s.code).map((w) => w.mark);
        const marks = [...new Set([...(s.well_marks_so || []), ...extraMarks].map(String))].sort(naturalCompare);
        const wellTotal = s.wells_count_so != null ? `${fmt(s.wells_count_so, 0)} шт. по спецификации` : (marks.length ? `${marks.length} марк.` : null);
        return <div key={s.code} className="small" style={{ marginBottom: 8 }}>
          <strong>{s.code} — {s.title || 'сеть'}:</strong> {wellTotal ? <>колодцев <strong>{wellTotal}</strong></> : 'колодцы на профиле/точки подключения'}
          {marks.length > 0 && <div className="muted" style={{ marginTop: 3, lineHeight: 1.5 }}>
            Маркировка ({marks.length}): {marks.join(', ')}
          </div>}
        </div>;
      })}
      {!!filteredWells.length && <div className="rd-table-scroll" style={{ maxHeight: 260 }}>
        <table className="rd-table">
          <thead><tr><th>Марка колодца</th><th>Диаметр, мм</th><th>Подключаемая труба</th></tr></thead>
          <tbody>
            {[...filteredWells].sort((a, b) => naturalCompare(a.mark, b.mark)).map((w, i) => <tr key={`${w.mark}-${i}`}>
              <td><strong>{w.mark}</strong></td><td>{w.diameter_mm ?? '—'}</td><td>{w.pipe_label || '—'}</td>
            </tr>)}
          </tbody>
        </table>
      </div>}

      {!!Object.keys(sysWorkTotals).length && <>
        <h4 style={{ margin: '14px 0 6px' }}>Проектные объёмы работ по системам (на систему целиком)</h4>
        {Object.entries(sysWorkTotals).filter(([code]) => !selectedSys || code === selectedSys).map(([code, items]) => <div key={code} className="small" style={{ marginBottom: 8 }}>
          <strong>{code}:</strong>
          <ul style={{ margin: '4px 0 0 18px', padding: 0 }}>
            {items.map((w) => <li key={w.key}>{w.name} — <strong>{fmt(w.quantity)} {w.unit}</strong>{w.needs_confirmation ? ' (уточнить по альбому)' : ''}</li>)}
          </ul>
        </div>)}
      </>}
      {!!plan.warnings?.length && <ul className="rd-alert small" style={{ marginBottom: 0 }}>{plan.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul>}
    </>}
  </section>;
}
