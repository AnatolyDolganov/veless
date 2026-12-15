import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { del, download, get, patch, post, request, upload } from '../api';
import RdAlbumApply from '../components/RdAlbumApply';
import { RdSketchImage } from '../components/RdSketches';
import './rdReview.css';

const BASE = '/api/rd';
const STATUS = {
  queued: 'В очереди', parsing: 'Разбор PDF', review: 'На проверке',
  committed: 'Опубликовано', failed: 'Не удалось разобрать',
};
const KIND = {
  spec_concrete: 'Бетон', spec_rebar: 'Арматура', spec_coupler: 'Муфты',
  spec_embedded: 'Закладные', spec_anchor: 'Анкерные блоки', spec_assembly: 'Каркасы',
  vrs: 'ВРС', vrs_opening: 'ВРС · обрамление', details: 'Ведомость деталей',
};
const SEVERITY = { error: 'Ошибка', warning: 'Предупреждение', info: 'Информация' };
const FIELDS = [
  ['pos', 'Марка'], ['name', 'Наименование'], ['group', 'Группа'],
  ['designation', 'Обозначение'], ['element_mark', 'Марка элемента'], ['parent_pos', 'Родительская позиция'],
  ['steel_class', 'Класс стали'], ['concrete_class', 'Класс бетона'], ['concrete_grade', 'Марка бетона'],
  ['diameter_mm', 'Диаметр, мм'], ['length_mm', 'Длина, мм'], ['qty', 'Количество'], ['unit', 'Ед.'],
  ['mass_unit_kg', 'Масса ед., кг'], ['mass_total_kg', 'Масса всего, кг'],
  ['volume_m3', 'Объём работ по РД (м³)'], ['plate_thickness_mm', 'Толщина плиты, мм'], ['note', 'Примечание'],
  ['uncertain', 'Неопределённо'], ['length_variable', 'Переменная длина'], ['length_is_total', 'Погонная длина'],
];
const MiB = 1024 * 1024;
const sheetLabel = (s) => s.sheet_no > 0 ? `Лист ${s.sheet_no}` : `PDF ${s.page_index + 1}`;
const label = (value) => value === null || value === undefined || value === '' ? '—' : String(value);

async function uploadPdf(file, onProgress) {
  if (file.size <= 50 * MiB) return upload(`${BASE}/documents`, file, { compare: true });
  const { upload_id } = await post(`${BASE}/uploads`, { filename: file.name, size: file.size });
  const path = `${BASE}/uploads/${upload_id}`;
  try {
    let response = { received: 0 };
    while (response.received < file.size) {
      const offset = response.received;
      const body = new FormData();
      body.append('file', file.slice(offset, offset + 8 * MiB), file.name);
      response = await request(path, { method: 'PUT', params: { offset, compare: true }, body });
      onProgress(Math.round(100 * response.received / file.size));
    }
    return response;
  } catch (error) {
    await del(path).catch(() => {});
    throw error;
  }
}

function ComparisonReport({ comparison }) {
  if (!comparison) return null;
  const { status, report, failure } = comparison;
  if (status === 'failed') return <p role="alert">{failure}</p>;
  if (status !== 'ready') return <p role="status">Повторный разбор: {status === 'queued' ? 'в очереди' : 'сравнение с сохранёнными данными'}.</p>;
  const labels = { added: 'Добавлено', removed: 'Удалено', changed: 'Изменено' };
  function fields(rows) {
    return rows.map((row) => Object.entries(row).filter(([, value]) => value != null && value !== '' && value !== false)
      .map(([key, value]) => `${Object.fromEntries(FIELDS)[key] || key}: ${typeof value === 'object' ? JSON.stringify(value) : value}`)
      .join(' · ')).join('; ');
  }
  return <section className="rd-panel rd-issues" aria-label="Результат повторного разбора">
    <h3>Результат повторного разбора</h3>
    <p>Сравнение с сохранённой ревизией. Принятые данные не заменены.</p>
    <details open>
      <summary>Различия: {report.changes.length}</summary>
      {!report.changes.length && <p>Различий нет.</p>}
      {report.changes.map((row, index) => <div key={index}>
        <strong>{labels[row.change]} · Лист {row.sheet_no} · {KIND[row.kind]}{row.mark ? ` · ${row.mark}` : ''}</strong>
        {row.before.length > 0 && <p>Было: {fields(row.before)}</p>}
        {row.after.length > 0 && <p>Новый разбор: {fields(row.after)}</p>}
      </div>)}
    </details>
    <details open>
      <summary>Ошибки нового разбора: {report.errors.length}</summary>
      {report.errors.map((row, index) => <p key={index}>
        <strong>{row.code}</strong>{row.sheet_no > 0 ? ` · Лист ${row.sheet_no}` : ''}{row.pos ? ` · ${row.pos}` : ''}: {row.message}
      </p>)}
    </details>
  </section>;
}

function PagePreview({ sheet, marks, focus, hovered, onFocus, onHover }) {
  const [img, setImg] = useState('');
  const [error, setError] = useState('');
  const [zoom, setZoom] = useState(1);
  const view = useRef(null);
  const canvas = useRef(null);
  const lastFocus = useRef(null);
  useEffect(() => {
    let active = true;
    let url;
    const controller = new AbortController();
    setImg(''); setError(''); setZoom(1);
    request(`${BASE}/sheets/${sheet.id}/render`, { raw: true, signal: controller.signal }).then(({ blob }) => {
      if (active) { url = URL.createObjectURL(blob); setImg(url); }
    }).catch(() => { if (active) setError('Не удалось открыть изображение страницы.'); });
    return () => { active = false; controller.abort(); if (url) URL.revokeObjectURL(url); };
  }, [sheet.id]);

  useEffect(() => {
    if (!focus?.bbox || !canvas.current || !view.current) return;
    if (lastFocus.current !== focus) {
      lastFocus.current = focus;
      const width = focus.bbox[2] - focus.bbox[0];
      const desired = Math.max(3, Math.min(9, sheet.width_pt / Math.max(1, width) * .8));
      if (zoom < desired) { setZoom(desired); return; }
    }
    const [x0, y0, x1, y1] = focus.bbox;
    const viewport = view.current;
    const p = canvas.current;
    viewport.scrollTo({
      left: (x0 + x1) / 2 * p.clientWidth / sheet.width_pt - viewport.clientWidth / 2,
      top: (y0 + y1) / 2 * p.clientHeight / sheet.height_pt - viewport.clientHeight / 2,
      behavior: 'smooth',
    });
  }, [focus, zoom, img, sheet.height_pt, sheet.width_pt]);

  return <section className="rd-panel rd-preview" aria-label="Изображение PDF">
    <header className="rd-panel-header">
      <div><strong>Оригинал PDF</strong><small>{sheetLabel(sheet)} · {sheet.format_label || 'Формат PDF'}</small></div>
      <div className="rd-zoom">
        <button type="button" onClick={() => setZoom(Math.max(1, zoom / 1.5))} aria-label="Уменьшить">−</button>
        <button type="button" onClick={() => setZoom(1)} aria-label="Вся страница">{Math.round(zoom * 100)}%</button>
        <button type="button" onClick={() => setZoom(Math.min(12, zoom * 1.5))} aria-label="Увеличить">+</button>
      </div>
    </header>
    {error && <p className="rd-empty">{error}</p>}
    {!img && !error && <p className="rd-empty">Открываем страницу…</p>}
    <div className="rd-pdf-scroll" ref={view}>
      {img && <div className="rd-pdf-canvas" ref={canvas} style={{ width: `${zoom * 100}%` }}>
        <img src={img} alt={`Чертёж · ${sheetLabel(sheet)}`} width={sheet.width_pt} height={sheet.height_pt} />
        <svg className="rd-overlay" viewBox={`0 0 ${sheet.width_pt} ${sheet.height_pt}`}>
          {marks.map(({ id, prov: { bbox } }) => <rect key={id}
            x={bbox[0]} y={bbox[1]} width={bbox[2] - bbox[0]} height={bbox[3] - bbox[1]}
            className={id === hovered || focus?.id === id ? 'is-active' : ''}
            onMouseEnter={() => onHover(id)} onMouseLeave={() => onHover(null)}
            onClick={() => { onFocus({ id, bbox }); setZoom((z) => Math.max(z, 3)); }}
          />)}
          {focus?.bbox && <rect className="rd-focus-box" x={focus.bbox[0]} y={focus.bbox[1]}
            width={focus.bbox[2] - focus.bbox[0]} height={focus.bbox[3] - focus.bbox[1]} />}
        </svg>
      </div>}
    </div>
    <div className="rd-preview-footer">
      <button type="button" disabled={!focus?.bbox} onClick={() => setZoom(zoom < 3 ? 3 : 6)}>К источнику</button>
      <span>Выберите строку, чтобы увидеть её на чертеже.</span>
    </div>
  </section>;
}

function EditRow({ row, onSave, onCancel, busy }) {
  const [form, setForm] = useState(row || {});
  function submit(event) {
    event.preventDefault();
    const changes = {};
    for (const [key] of FIELDS) {
      if (form[key] !== row?.[key]) {
        changes[key] = form[key] === '' ? null : typeof form[key] === 'string' &&
          ['qty', 'mass_unit_kg', 'mass_total_kg', 'volume_m3'].includes(key) ? form[key].replace(',', '.') : form[key];
      }
    }
    if (Object.keys(changes).length) onSave(changes);
    else onCancel();
  }
  return <form className="rd-editor" onSubmit={submit}>
    <strong>{row ? `Правка позиции ${row.pos}` : 'Добавить позицию вручную'}</strong>
    <div className="rd-fields">{FIELDS.map(([key, title]) => {
      const change = (v) => setForm((current) => ({ ...current, [key]: v }));
      return <label key={key}>{title}
        {['uncertain', 'length_is_total', 'length_variable'].includes(key)
          ? <input type="checkbox" checked={!!form[key]} onChange={(e) => change(e.target.checked)} />
          : key === 'group' ? <select value={form[key] || ''} onChange={(e) => change(e.target.value)}>
            {['', 'Детали', 'Сборочные единицы', 'Изделия арматурные', 'Монолитные конструкции'].map((g) =>
              <option key={g} value={g}>{g || 'Без группы'}</option>)}</select>
            : <input value={form[key] ?? ''} required={key === 'pos' || key === 'name'} onChange={(e) => change(e.target.value)} />}
      </label>;
    })}</div>
    <div className="rd-actions"><button type="submit" className="rd-primary" disabled={busy}>Сохранить</button>
      <button type="button" onClick={onCancel}>Отмена</button></div>
  </form>;
}

function EditSchedule({ kind, row, busy, onSave, onCancel, onError }) {
  const isVrs = kind === 'vrs';
  const [form, setForm] = useState(() => ({
    ...(row || {}), variant_idx: row ? row.variant_idx + 1 : 1,
    params: row ? Object.entries(row.params || {}).map(([k, v]) => `${k}=${v}`).join('\n') : '',
  }));
  const set = (key, value) => setForm((prior) => ({ ...prior, [key]: value }));
  const field = (key, title, required = false, type = 'text', min) => <label>{title}
    <input value={form[key] ?? ''} required={required} type={type} min={min}
      onChange={(e) => set(key, e.target.value)} />
  </label>;
  return <form className="rd-editor" onSubmit={(e) => {
    e.preventDefault();
    if (isVrs) {
      onSave({
        element_mark: form.element_mark.trim(), steel_class: form.steel_class.trim(),
        diameter_mm: form.subtotal_label ? null : form.diameter_mm,
        subtotal_label: form.subtotal_label || null, mass_kg: String(form.mass_kg).replace(',', '.'),
      });
    } else {
      const params = {};
      for (const line of form.params.split('\n').filter((s) => s.trim())) {
        const m = /^([^=]+)=(.+)$/.exec(line);
        if (!m || !m[1].trim() || !m[2].trim()) { onError('Укажите каждый параметр в виде A=1185.'); return; }
        params[m[1].trim()] = m[2].trim();
      }
      onSave({ pos: form.pos.trim(), variant_idx: Number(form.variant_idx) - 1, params, variable: !!form.variable });
    }
  }}>
    <strong>{row ? 'Правка строки' : 'Добавить строку вручную'}</strong>
    <div className="rd-fields">
      {isVrs ? <>
        {field('element_mark', 'Марка элемента', true)}{field('steel_class', 'Класс стали', true)}
        <label>Тип строки<select value={form.subtotal_label || ''} onChange={(e) => set('subtotal_label', e.target.value)}>
          <option value="">Диаметр</option><option>Итого</option><option>Всего</option>
        </select></label>
        {!form.subtotal_label && field('diameter_mm', 'Диаметр, мм', true, 'number', 1)}
        {field('mass_kg', 'Масса, кг', true)}
      </> : <>
        {field('pos', 'Марка', true)}{field('variant_idx', 'Вариант', true, 'number', 1)}
        <label>Параметры<textarea rows={4} value={form.params} onChange={(e) => set('params', e.target.value)} /></label>
        <label>Переменные<input type="checkbox" checked={!!form.variable} onChange={(e) => set('variable', e.target.checked)} /></label>
      </>}
    </div>
    <div className="rd-actions"><button type="submit" className="rd-primary" disabled={busy}>Сохранить</button>
      <button type="button" onClick={onCancel}>Отмена</button></div>
  </form>;
}

export default function RdReview({ album, workTypes = [], onApplied }) {
  const [list, setList] = useState([]);
  const [showArchive, setShowArchive] = useState(false);
  const [revisionId, setRevisionId] = useState('');
  const [meta, setMeta] = useState(null);
  const [sheets, setSheets] = useState([]);
  const [sheetId, setSheetId] = useState(null);
  const [data, setData] = useState(null);
  const [tableId, setTableId] = useState(null);
  const [issues, setIssues] = useState([]);
  const [severity, setSeverity] = useState('');
  const [focus, setFocus] = useState(null);
  const [hovered, setHovered] = useState(null);
  const [editing, setEditing] = useState(null);
  const [resolving, setResolving] = useState(null);
  const [reason, setReason] = useState('');
  const [diff, setDiff] = useState(null);
  const [file, setFile] = useState(null);
  const [progress, setProgress] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [pollVersion, setPollVersion] = useState(0);
  const revision = revisionId ? `${BASE}/revisions/${revisionId}` : null;
  const sheet = sheets.find((s) => s.id === sheetId);
  const reviewing = meta?.status === 'review';
  const ready = reviewing || meta?.status === 'committed';
  const table = data?.tables.find((t) => t.id === tableId) || data?.tables[0];
  const restoreCandidate = reviewing && table && meta?.comparison?.status === 'ready'
    && meta.comparison.report?.restore_candidates?.find((candidate) => candidate.table_id === table.id);
  const sheetTables = data?.tables || [];
  const tables = sheetTables.map((t) => {
    const sameKind = sheetTables.filter((item) => item.kind === t.kind);
    const name = sameKind.length > 1 ? `${KIND[t.kind]} ${sameKind.indexOf(t) + 1}` : KIND[t.kind];
    const count = t.rows.length + t.vrs.filter((r) => !r.is_subtotal).length + t.details.length;
    return { id: t.id, title: t.title_raw, label: `${name} · ${count} поз.` };
  });

  function selectTable(id) {
    setTableId(id); setEditing(null); setFocus(null); setHovered(null);
  }

  const albumId = album?.id;
  const loadList = useCallback(async () => {
    if (albumId) {
      const { revisions } = await get(`/api/work-places/albums/${albumId}/rd-import`);
      setList(revisions);
    } else setList(await get(`${BASE}/documents`, { archived: showArchive }));
  }, [albumId, showArchive]);
  useEffect(() => { loadList().catch((e) => setError(e.message)); }, [loadList]);

  useEffect(() => {
    let active = true;
    let timer;
    if (!revision) return undefined;
    async function poll() {
      try {
        const info = await get(revision);
        if (!active) return;
        setMeta(info);
        if (['queued', 'parsing'].includes(info.status) || ['queued', 'parsing'].includes(info.comparison?.status)) timer = setTimeout(poll, 2000);
        else loadList().catch(() => {});
      } catch (e) { if (active) setError(e.message); }
    }
    poll();
    return () => { active = false; clearTimeout(timer); };
  }, [revision, loadList, pollVersion]);

  const loadReview = useCallback(async () => {
    const [pages, findings] = await Promise.all([get(`${revision}/sheets`), get(`${BASE}/issues`, { revision_id: revisionId })]);
    return { pages, findings };
  }, [revision, revisionId]);

  useEffect(() => {
    let active = true;
    if (ready) loadReview().then(({ pages, findings }) => {
      if (!active) return;
      setSheets(pages); setIssues(findings);
      setSheetId((prior) => prior ?? (pages.find((s) => s.sheet_no > 0) || pages[0])?.id);
    }).catch((e) => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [loadReview, ready]);

  useEffect(() => {
    let active = true;
    if (sheetId) get(`${BASE}/sheets/${sheetId}/items`).then((result) => {
      if (active) setData(result);
    }).catch((e) => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [sheetId]);

  function selectRevision(id) {
    setNotice('');
    setMeta(null); setSheets([]); setData(null); setIssues([]); setFocus(null);
    setSheetId(null); setTableId(null); setEditing(null); setResolving(null); setDiff(null); setRevisionId(id);
  }

  function selectSheet(id, resetFocus = true) {
    setError('');
    if (sheetId !== id) { setData(null); setTableId(null); setEditing(null); setHovered(null); setSheetId(id); }
    if (resetFocus) setFocus(null);
  }

  async function task(fn) {
    setBusy(true); setError('');
    try { await fn(); }
    catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }

  async function refresh() {
    const [info, { pages, findings }, items] = await Promise.all([
      get(revision), loadReview(), sheetId ? get(`${BASE}/sheets/${sheetId}/items`) : null,
    ]);
    setMeta(info); setSheets(pages); setIssues(findings); setData(items);
  }

  const schedule = table?.kind === 'details' ? 'details'
    : ['vrs', 'vrs_opening'].includes(table?.kind) ? 'vrs' : null;
  const markKey = (r) => schedule ? `${schedule}-${r.id}` : r.id;
  const scheduleFocus = (row) => ({ id: markKey(row), bbox: row.prov.bbox });
  const selectedSketch = table?.details.find((r) => r.has_image && focus?.id === markKey(r));
  const marks = table ? (schedule ? table[schedule] : table.rows)
    .filter((r) => r.prov.bbox).map((r) => ({ ...r, id: markKey(r) })) : [];
  async function saveChanges(changes) {
    await task(async () => {
      const row = editing.row;
      if (row) {
        const url = schedule ? `${BASE}/tables/${table.id}/${schedule}/${row.id}` : `${BASE}/items/${row.id}`;
        await patch(url, changes);
      } else await post(`${BASE}/tables/${table.id}/${schedule || 'items'}`, changes);
      setEditing(null); await refresh();
    });
  }
  const errors = meta?.issue_counts.error || 0;
  const unaccepted = sheets.filter((s) => !s.accepted);
  function openPendingSheet(id) {
    selectSheet(id);
    document.querySelector('.rd-workspace')?.scrollIntoView({ block: 'start' });
  }
  const activeIssues = issues.filter((f) => !severity || f.severity === severity);
  const totals = table?.rows.length ? table.rows.reduce((total, r) =>
    total + Number(table.kind === 'spec_concrete' ? r.volume_m3 : r.mass_total_kg), 0) : null;

  return <div className="rd-review">
    {!album && <div className="rd-heading">
      <div><span className="rd-eyebrow">РАБОЧАЯ ДОКУМЕНТАЦИЯ · КЖ</span><h1>Проверка РД</h1>
        <p>Загрузите векторный PDF и сверьте извлечённые позиции с чертежами.</p></div>
    </div>}
    <div className="rd-panel rd-import">
      {!showArchive && <form onSubmit={(e) => {
        e.preventDefault();
        task(async () => {
          const result = await uploadPdf(file, setProgress);
          const next = String(result.revision_id);
          if (next !== revisionId) selectRevision(next);
          else setPollVersion((value) => value + 1);
          await loadList();
          setFile(null); setProgress(null); e.target.reset();
        });
      }}>
        <label htmlFor="rd-file">Комплект PDF</label>
        <input id="rd-file" type="file" accept="application/pdf,.pdf" onChange={(e) => { setFile(e.target.files[0]); setProgress(null); }} />
        <button className="rd-primary" disabled={!file || busy} type="submit">
          {progress !== null && busy ? `Загрузка ${progress}%` : 'Загрузить PDF'}</button>
      </form>}
      <div className="rd-list">
        <label className="rd-list">{showArchive ? 'Архивные комплекты' : 'Ранее загруженные комплекты'}
          <select value={revisionId} onChange={(e) => selectRevision(e.target.value)} disabled={busy}>
            <option value="">Выберите комплект</option>
            {list.map((r) => <option key={r.id} value={r.id}>{r.filename} · {r.archived ? 'В архиве' : STATUS[r.status]}</option>)}
          </select>
        </label>
        {!album && <label><input type="checkbox" checked={showArchive} disabled={busy} onChange={(e) => {
          selectRevision(''); setList([]); setShowArchive(e.target.checked);
        }} /> Показать архив</label>}
      </div>
    </div>
    {error && <div className="rd-alert" role="alert">{error}</div>}
    {notice && <div className="rd-panel" role="status">{notice}</div>}
    {meta && <div className="rd-panel rd-status" aria-live="polite">
      <div><strong>{meta.cipher_norm || meta.filename}</strong>
        <small>{meta.revision && `Ревизия ${meta.revision} · `}{meta.archived ? 'В архиве' : STATUS[meta.status]}
          {meta.pages > 0 && ` · ${meta.pages_done}/${meta.pages} страниц`}</small></div>
      {meta.failure && <p>{meta.failure}</p>}
      {meta.status !== 'committed' && <button disabled={busy || !['review', 'failed'].includes(meta.status)
        || ['queued', 'parsing'].includes(meta.comparison?.status)} onClick={() => {
        if (!window.confirm(`Удалить ревизию «${meta.filename}»? Все позиции, правки и отметки проверки этой ревизии будут удалены. Файл можно будет загрузить заново.`)) return;
        task(async () => {
          const result = await del(revision);
          selectRevision('');
          await loadList();
          setNotice(result.files_removed ? 'Ревизия удалена.' : 'Ревизия удалена, но не удалось удалить её файлы с сервера. Обратитесь к администратору.');
        });
      }}>Удалить ревизию</button>}
      {meta.status === 'committed' && !meta.archived && <button
        disabled={busy || ['queued', 'parsing'].includes(meta.comparison?.status)} onClick={() => {
          if (!window.confirm(`Убрать ревизию «${meta.filename}» в архив? Уже перенесённые работы и материалы останутся в альбоме. Ревизию нельзя будет перенести заново, пока она в архиве.`)) return;
          task(async () => {
            await post(`${revision}/archive`);
            selectRevision('');
            await loadList();
            setNotice('Ревизия в архиве. Данные альбома сохранены.');
          });
        }}>Убрать в архив</button>}
      {!album && !!meta.archived && <button disabled={busy} onClick={() => task(async () => {
        await post(`${revision}/unarchive`);
        selectRevision('');
        await loadList();
        setNotice('Ревизия возвращена из архива.');
      })}>Вернуть из архива</button>}
      {ready && <div className="rd-actions">
        <span className={errors ? 'rd-pill rd-error' : 'rd-pill'}>Ошибки: {errors}</span>
        <button onClick={() => task(() => download(`${revision}/export.xlsx`))} disabled={busy}>XLSX</button>
        {reviewing && <button disabled={busy} onClick={() => task(async () => {
          await post(`${revision}/reparse`);
          setSheets([]); setData(null); setIssues([]); setSheetId(null); setTableId(null); setFocus(null);
          setEditing(null); setResolving(null); setDiff(null);
          setMeta((old) => ({ ...old, status: 'queued', pages_done: 0, failure: null }));
          setPollVersion((value) => value + 1);
        })}>Повторить разбор</button>}
        {reviewing && <button className="rd-primary" disabled={busy || meta.sheets_unaccepted > 0}
          title={meta.sheets_unaccepted ? 'Примите все листы' : undefined}
          onClick={() => task(async () => { await post(`${revision}/commit`); await refresh(); })}>{album ? 'Завершить проверку' : 'Опубликовать'}</button>}
        {!reviewing && !meta.archived && <button onClick={() => task(() => download(`${revision}/export.xlsx`, { order_only: true }))} disabled={busy || errors > 0}
          title={errors ? 'Закройте ошибки в комментариях альбома' : undefined}>XLSX для заказа</button>}
      </div>}
    </div>}
    {reviewing && meta.sheets_unaccepted > 0 && <section className="rd-panel rd-publish-check" aria-label="Готовность к публикации">
      <strong>Осталось принять листов: {meta.sheets_unaccepted}</strong>
      <p>Откройте и примите каждый оставшийся лист, включая титульные страницы и листы без таблиц.
        Ошибки разбора публикацию не блокируют.</p>
      {!!unaccepted.length && <div className="rd-actions">
        {unaccepted.map((s) => <button type="button" key={s.id} disabled={busy}
          title={s.title || undefined} onClick={() => openPendingSheet(s.id)}>{sheetLabel(s)}</button>)}
      </div>}
    </section>}
    {!album && meta?.status === 'committed' && !meta.archived && <section className="rd-panel rd-publish-check" aria-label="Перенос данных РД">
      <strong>Опубликованная ревизия готова к переносу в альбом</strong>
      <p>Чтобы перенести объёмы по бетону и арматуре, откройте нужный альбом → «Импорт РД (PDF)»,
        выберите эту ревизию, нажмите «Проверить перенос» и подтвердите сохранение.</p>
      <Link to="/structure">Открыть «Древо объекта»</Link>
    </section>}
    <ComparisonReport comparison={meta?.comparison} />
    {album && meta?.status === 'committed' && !meta.archived && <RdAlbumApply key={meta.id}
      album={album} revision={meta} workTypes={workTypes} onApplied={onApplied} />}
    {ready && <>
      <div className="rd-selects">
        <label>Лист<select value={sheetId || ''} disabled={busy} onChange={(e) => selectSheet(Number(e.target.value))}>
          {sheets.map((s) => <option key={s.id} value={s.id}>{sheetLabel(s)} · {s.title}{s.accepted ? ' ✓' : reviewing ? ' · не принят' : ''}</option>)}
        </select></label>
        {!!tables.length && <label>Таблица<select value={table?.id || ''} disabled={busy}
          onChange={(e) => selectTable(Number(e.target.value))}>
          {tables.map((t) => <option key={t.id} value={t.id}>{t.label} · {t.title}</option>)}</select></label>}
        {!!meta.related.length && <label>Сравнение<select value={diff?.base || ''} onChange={(e) => {
          const base = e.target.value;
          if (!base) setDiff(null);
          else task(async () => setDiff({ base, items: await get(`${revision}/diff`, { base_id: base }) }));
        }}><option value="">Выберите ревизию</option>
          {meta.related.map((r) => <option key={r.id} value={r.id}>РЕВ {r.revision} · {r.filename}</option>)}</select></label>}
      </div>
      {tables.length > 1 && <nav className="rd-actions" aria-label="Таблицы листа">
        {tables.map((t) => <button key={t.id} type="button" title={t.title} disabled={busy}
          className={t.id === table?.id ? 'rd-primary' : ''} aria-pressed={t.id === table?.id}
          onClick={() => selectTable(t.id)}>{t.label}</button>)}
      </nav>}
      {diff && <details className="rd-panel rd-diff" open>
        <summary>Изменения позиций: {diff.items.length}</summary>
        {diff.items.map((d) => {
          const describe = (items) => items.map((r) => [r.name, r.qty && `${r.qty} ${r.unit || ''}`,
            r.volume_m3 && `${r.volume_m3} м³`, r.mass_total_kg && `${r.mass_total_kg} кг`].filter(Boolean).join(' · ')).join('; ');
          return <div key={JSON.stringify(d.key)}><strong>Лист {d.key[0]} · {d.key[5]}{d.key[6] ? ` · Ø${d.key[6]}` : ''}</strong>
            <span>{describe(d.before) || '—'} → {describe(d.after) || '—'}</span></div>;
        })}
      </details>}
      {sheet && <div className="rd-workspace">
        <PagePreview sheet={sheet} marks={marks} focus={focus} hovered={hovered} onFocus={setFocus} onHover={setHovered} />
        <section className="rd-panel rd-data" aria-label="Извлечённые позиции">
          <header className="rd-panel-header"><div><strong>{KIND[table?.kind] || 'Данные листа'}</strong>
            <small>{table?.title_raw || sheet.title}</small></div>
            {reviewing && <button disabled={busy || !!sheet.accepted || !data} onClick={() => task(async () => {
              await post(`${BASE}/sheets/${sheet.id}/accept`); await refresh();
            })}>{sheet.accepted ? 'Лист принят ✓' : 'Принять лист'}</button>}
          </header>
          {!table && <p className="rd-empty">{data ? 'На этом листе нет таблиц.' : 'Загрузка позиций…'}</p>}
          {!!table?.rows.length && <div className="rd-table-scroll"><table className="rd-table">
            <thead><tr><th>Марка / группа</th><th>Наименование</th><th>Ø</th><th>Количество</th><th>{table.kind === 'spec_concrete' ? 'Объём работ по РД (м³)' : 'Масса всего, кг'}</th><th>Проверка</th></tr></thead>
            <tbody>{table.rows.map((r) => {
              const linked = issues.filter((f) => !f.resolved && f.sheet_no === sheet.sheet_no && f.pos === r.pos &&
                (!f.payload.bbox || String(f.payload.bbox) === String(r.prov.bbox)));
              const style = linked.some((i) => i.severity === 'error') ? 'rd-row-error'
                : linked.length || r.prov.confidence < .9 ? 'rd-row-warning' : '';
              return <tr key={r.id} className={`${style} ${focus?.id === r.id || hovered === r.id ? 'rd-selected' : ''}`}
                onClick={() => setFocus({ id: r.id, bbox: r.prov.bbox })}
                onMouseEnter={() => setHovered(r.id)} onMouseLeave={() => setHovered(null)}>
                <td><button className="rd-link" onClick={() => setFocus({ id: r.id, bbox: r.prov.bbox })}>{r.pos}</button><small>{r.element_mark || r.parent_pos || r.group}</small></td>
                <td>{r.name}{r.uncertain && <span className="rd-pill rd-warning">Неопределённо</span>}</td>
                <td>{label(r.diameter_mm)}</td><td>{r.qty ? `${r.qty} ${r.unit || ''}` : '—'}</td><td>{label(r.volume_m3 ?? r.mass_total_kg)}</td>
                <td>{r.verified ? <span title="Проверено">✓</span> : reviewing && <button disabled={busy} onClick={() =>
                  task(async () => { await post(`${BASE}/items/${r.id}/verify`); await refresh(); })}>Принять</button>}
                  {reviewing && <button disabled={busy} onClick={() => setEditing({ row: r })}>Правка</button>}</td>
              </tr>;
            })}</tbody>
          </table></div>}
          {!!table?.vrs.length && [false, true].map((subtotal) => {
            const rows = table.vrs.filter((r) => r.is_subtotal === subtotal);
            const caption = subtotal ? 'Итоги по чертежу' : 'Масса по диаметрам';
            return !!rows.length && <div key={caption} className="rd-table-scroll">
              <table className="rd-table" aria-label={caption}>
                <caption>{caption}</caption>
            <thead><tr><th>Марка</th><th>Класс</th><th>{subtotal ? 'Итог' : 'Ø'}</th><th>Масса, кг</th>{reviewing && <th>Проверка</th>}</tr></thead>
            <tbody>{rows.map((r) => <tr key={r.id}
              className={focus?.id === markKey(r) || hovered === markKey(r) ? 'rd-selected' : ''}
              onMouseEnter={() => setHovered(markKey(r))} onMouseLeave={() => setHovered(null)}
              onClick={() => setFocus(scheduleFocus(r))}>
              <td><button className="rd-link" onClick={() => setFocus(scheduleFocus(r))}>{r.element_mark}</button></td>
              <td>{r.subtotal_label === 'Всего' ? '—' : r.steel_class}</td><td>{r.diameter_mm ?? r.subtotal_label}</td><td>{r.mass_kg}</td>
              {reviewing && <td><button disabled={busy} onClick={() => setEditing({ row: r })}>Правка</button></td>}
            </tr>)}</tbody>
              </table></div>;
          })}
          {!!table?.details.length && <div className="rd-table-scroll"><table className="rd-table">
            <thead><tr><th>Марка</th><th>Вариант</th><th>Параметры</th>{reviewing && <th>Проверка</th>}</tr></thead>
            <tbody>{table.details.map((r) => <tr key={r.id}
              className={focus?.id === markKey(r) || hovered === markKey(r) ? 'rd-selected' : ''}
              onMouseEnter={() => setHovered(markKey(r))} onMouseLeave={() => setHovered(null)}
              onClick={() => setFocus(scheduleFocus(r))}>
              <td><button className="rd-link" onClick={() => setFocus(scheduleFocus(r))}>{r.pos}</button></td>
              <td>{r.variant_idx + 1}</td><td>{Object.entries(r.params).map(([k, v]) => `${k}=${v}`).join(' · ')}{r.variable && ' · Неопределённо'}</td>
              {reviewing && <td><button disabled={busy} onClick={() => setEditing({ row: r })}>Правка</button></td>}
            </tr>)}</tbody>
          </table>
            {selectedSketch && <RdSketchImage id={selectedSketch.id} pos={selectedSketch.pos} />}
          </div>}
          {table && !(table.rows.length || table.vrs.length || table.details.length) &&
            <p className="rd-empty">Нет извлечённых строк. Проверьте источник и замечания.</p>}
          {restoreCandidate && !table.rows.length && <div className="rd-table-footer">
            <span>Найдено позиций: {restoreCandidate.rows.length}. После заполнения лист потребуется принять заново.</span>
            <button disabled={busy} onClick={() => task(async () => {
              await post(`${BASE}/tables/${table.id}/restore-rebar`);
              await refresh();
            })}>Заполнить из повторного разбора</button>
          </div>}
          {table && <div className="rd-table-footer">
            {totals !== null && <span>{table.rows.length} поз. · {table.kind === 'spec_concrete'
              ? `${totals.toLocaleString('ru-RU')} м³` : 'по данным чертежа'}</span>}
            {reviewing && <button disabled={busy} onClick={() => setEditing({ row: null })}>{schedule ? 'Добавить строку' : 'Добавить позицию'}</button>}
          </div>}
          {editing && (schedule
            ? <EditSchedule key={editing.row?.id || 'new'} kind={schedule} row={editing.row} busy={busy}
                onCancel={() => setEditing(null)} onSave={saveChanges} onError={setError} />
            : <EditRow key={editing.row?.id || 'new'} row={editing.row} busy={busy}
                onCancel={() => setEditing(null)} onSave={saveChanges} />)}
        </section>
      </div>}
      <section className="rd-panel rd-issues" aria-label="Замечания">
        <header className="rd-panel-header"><div><strong>Замечания</strong><small>Открытые ошибки после публикации доступны в комментариях к альбому.</small></div>
          <label>Важность <select aria-label="Важность" value={severity} onChange={(e) => setSeverity(e.target.value)}>
            <option value="">Все</option>
            {Object.entries(SEVERITY).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select></label>
        </header>
        {!activeIssues.length && <p className="rd-empty">Замечаний нет.</p>}
        {activeIssues.map((f) => <article className="rd-issue" key={f.id}>
          <span className={`rd-pill rd-${f.resolved ? 'done' : f.severity}`}>{f.code} · {f.resolved ? 'Закрыто' : SEVERITY[f.severity]}</span>
          <div><strong>{f.message}</strong><small>{f.sheet_no > 0 ? `Лист ${f.sheet_no}` : 'Комплект'}{f.pos ? ` · ${f.pos}` : ''}</small>
            {f.resolution_note && <small>{f.resolution_note}</small>}</div>
          <div className="rd-actions">
            {sheets.some((s) => s.sheet_no === f.sheet_no || s.page_index === f.payload.page_index) &&
              <button onClick={() => {
                const target = sheets.find((s) => s.sheet_no === f.sheet_no || s.page_index === f.payload.page_index);
                selectSheet(target.id, false); setFocus({ bbox: f.payload.bbox });
                document.querySelector('.rd-workspace')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
              }}>К листу</button>}
            {reviewing && !f.resolved && <button disabled={busy} onClick={() => { setResolving(f.id); setReason(''); }}>Закрыть</button>}
          </div>
          {resolving === f.id && <form className="rd-resolution" onSubmit={(e) => {
            e.preventDefault();
            task(async () => { await post(`${BASE}/issues/${f.id}/resolve`, { note: reason }); setResolving(null); await refresh(); });
          }}>
            <input required maxLength={2000} aria-label="Обоснование" placeholder="Обоснование закрытия" value={reason} onChange={(e) => setReason(e.target.value)} />
            <button className="rd-primary" disabled={busy || !reason.trim()}>Подтвердить</button>
            <button type="button" onClick={() => setResolving(null)}>Отмена</button>
          </form>}
        </article>)}
      </section>
    </>}
  </div>;
}
