import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { del, download, get, patch, post, request } from '../api';
import RdAlbumApply from '../components/RdAlbumApply';
import NetworkPlanPanel from '../components/NetworkPlanPanel';
import { RdSketchImage } from '../components/RdSketches';
import { findingLocation, findingParagraphs, findingText } from './rdFindings';
import { concreteVolumeProduct, FIELDS, rowFields } from './rdRowFields';
import { uploadPdf } from './rdUpload';
import './rdReview.css';

const BASE = '/api/rd';
const STATUS = {
  queued: 'В очереди', parsing: 'Разбор PDF', review: 'На проверке',
  committed: 'Опубликовано', failed: 'Не удалось разобрать',
};
const KIND = {
  spec_concrete: 'Бетон', spec_rebar: 'Арматура', spec_coupler: 'Муфты',
  spec_embedded: 'Закладные', spec_anchor: 'Анкерные блоки', spec_assembly: 'Каркасы',
  spec_aux: 'Вспомогательные материалы',
  spec_metal: 'Металлопрокат', spec_network: 'Спецификация материалов', work_quantities: 'Объёмы работ',
  vrs: 'ВРС', vrs_opening: 'ВРС · обрамление', details: 'Ведомость деталей',
};
const hasOcrStamp = (s) => s.stamp?.prov?.source === 'ocr';
const hasOcrNumber = (s) => hasOcrStamp(s) && (s.sheet_no > 0 || !!s.stamp.sheet_label);
const sheetLabel = (s) => s.stamp?.sheet_label ? `Лист ${s.stamp.sheet_label}`
  : s.sheet_no > 0 ? `Лист ${s.sheet_no}` : `PDF ${s.page_index + 1}`;
const label = (value) => value === null || value === undefined || value === '' ? '—' : String(value);

function FindingsText({ findings, empty = 'Замечаний нет.' }) {
  if (!findings) return <p className="rd-empty" role="status">Загрузка замечаний…</p>;
  if (!findings.length) return <p className="rd-empty">{empty}</p>;
  return <div className="rd-findings-text">
    {findingParagraphs(findings).map(({ location, text }) => <p key={location}><strong>{location}.</strong> {text}</p>)}
  </div>;
}

function ComparisonReport({ comparison, onOpenNewReview, busy }) {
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
    {onOpenNewReview && report.changes.some((row) => row.kind.startsWith('spec_') && row.after.length > row.before.length) &&
      <button type="button" className="rd-primary" disabled={busy} onClick={onOpenNewReview}>
        Открыть найденные позиции в черновике
      </button>}
    {report.ocr_sheets?.map(({ page_index, sheet_no }) =>
      <p key={page_index}>OCR штампа: страница PDF {page_index + 1} — лист {sheet_no}.</p>)}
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
      <summary>Проверка нового разбора</summary>
      <FindingsText findings={report.errors ?? []} empty="Новый разбор не выявил ошибок." />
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
      {hasOcrNumber(sheet) && <button type="button"
        onClick={() => onFocus({ id: 'ocr-stamp', bbox: sheet.stamp.prov.bbox })}>Показать номер в штампе</button>}
      {sheet.stamp?.prov?.source === 'llm' && sheet.stamp.prov.bbox && <button type="button"
        onClick={() => onFocus({ id: 'ai-stamp', bbox: sheet.stamp.prov.bbox })}>Показать штамп</button>}
      <span>{hasOcrNumber(sheet) ? 'Номер листа распознан OCR. Сверьте его со штампом.'
        : hasOcrStamp(sheet) ? 'Сверьте штамп скана с оригиналом.'
          : sheet.stamp?.prov?.source === 'llm' ? 'Сверьте шифр, ревизию и номер листа с оригиналом.'
          : 'Выберите строку, чтобы увидеть её на чертеже.'}</span>
    </div>
  </section>;
}

export function EditRow({ kind, row, onSave, onCancel, busy }) {
  const [form, setForm] = useState(row || {});
  const [volumeChecked, setVolumeChecked] = useState(false);
  const { primary, additional, concreteSummary } = rowFields(kind, row);
  function submit(event) {
    event.preventDefault();
    const changes = {};
    for (const [key] of FIELDS) {
      if (form[key] !== row?.[key]) {
        changes[key] = form[key] === '' ? null : typeof form[key] === 'string' &&
          ['qty', 'mass_unit_kg', 'mass_total_kg', 'volume_m3'].includes(key) ? form[key].replace(',', '.') : form[key];
      }
    }
    if (volumeChecked) changes.uncertain = false;
    if (Object.keys(changes).length) onSave(changes);
    else onCancel();
  }
  const renderField = ([key, title]) => {
    const change = (v) => setForm((current) => ({ ...current, [key]: v }));
    const fieldTitle = kind === 'spec_concrete' && key === 'volume_m3' ? 'Исходный объём, м³'
      : key === 'assembly_count' && row?.assembly_count_required ? 'Количество одинаковых изделий по проекту' : title;
    return <label key={key}>{fieldTitle}
      {['uncertain', 'length_is_total', 'length_variable'].includes(key)
        ? <input type="checkbox" checked={!!form[key]} onChange={(e) => change(e.target.checked)} />
        : key === 'group' ? <select value={form[key] || ''} onChange={(e) => change(e.target.value)}>
          {['', 'Детали', 'Сборочные единицы', 'Изделия арматурные', 'Монолитные конструкции', 'Материалы'].map((g) =>
            <option key={g} value={g}>{g || 'Без группы'}</option>)}</select>
          : <input value={form[key] ?? ''} required={key === 'pos' || key === 'name'} onChange={(e) => change(e.target.value)} />}
    </label>;
  };
  return <form className="rd-editor" onSubmit={submit}>
    <strong>{row ? `Правка позиции ${row.pos}` : 'Добавить позицию вручную'} · {concreteSummary ? 'Бетон · свод материалов' : KIND[kind] || 'Спецификация'}</strong>
    <div className="rd-fields">{primary.map(renderField)}</div>
    {kind === 'spec_concrete' && <fieldset><legend>Подтверждение объёма</legend>
      <label>Исходный объём указан
        <select value={form.volume_basis || ''} onChange={(e) => setForm((current) => ({ ...current, volume_basis: e.target.value }))}>
          <option value="">Не определено</option><option value="per_unit">На одно изделие</option>
          <option value="total">На всю позицию</option>
        </select>
      </label>
      {form.volume_basis && <>
        <label>Источник подтверждения<input required maxLength={300} value={form.volume_basis_reason || ''}
          onChange={(e) => setForm((current) => ({ ...current, volume_basis_reason: e.target.value }))} /></label>
        <p>{form.volume_basis === 'per_unit' ? `${form.qty || '—'} шт. × ${form.volume_m3 || '—'} м³` : `${form.volume_m3 || '—'} м³ за позицию`}
          {' '}= {form.volume_basis === 'per_unit' ? concreteVolumeProduct(form.qty, form.volume_m3) ?? '—' : form.volume_m3 || '—'} м³</p>
        <label><input type="checkbox" checked={volumeChecked} required={!!form.uncertain}
          onChange={(e) => setVolumeChecked(e.target.checked)} /> Подтверждаю количество, объём и остальные замечания по позиции</label>
      </>}
      <small>При подтверждении позиция считается проверенной. Материал без класса бетона потребуется уточнить отдельно.</small>
    </fieldset>}
    {!!additional.length && <details open={row?.assembly_count_required || undefined}><summary>Другие сохранённые параметры</summary>
      <div className="rd-fields">{additional.map(renderField)}</div>
    </details>}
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
  const [volumeInventory, setVolumeInventory] = useState(null);
  const [showArchive, setShowArchive] = useState(false);
  const [revisionId, setRevisionId] = useState('');
  const [meta, setMeta] = useState(null);
  const [assignmentAlbum, setAssignmentAlbum] = useState(null);
  const [sheets, setSheets] = useState([]);
  const [sheetId, setSheetId] = useState(null);
  const [data, setData] = useState(null);
  const [tableId, setTableId] = useState(null);
  const [issues, setIssues] = useState(null);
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
  const comparing = ['queued', 'parsing'].includes(meta?.comparison?.status);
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
    if (!albumId) get(`${BASE}/concrete-volume-candidates`).then(setVolumeInventory).catch((e) => setError(e.message));
  }, [albumId]);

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
    setAssignmentAlbum(null);
    setMeta(null); setSheets([]); setData(null); setIssues(null); setFocus(null);
    setSheetId(null); setTableId(null); setEditing(null); setResolving(null); setDiff(null); setRevisionId(id);
  }

  function selectSheet(id) {
    setError('');
    if (sheetId !== id) { setData(null); setTableId(null); setEditing(null); setHovered(null); setSheetId(id); }
    setFocus(null);
  }

  async function task(fn) {
    setBusy(true); setError('');
    try { await fn(); }
    catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }

  const canOpenDraft = ready && !meta.archived && !(reviewing && meta.reparse_of != null);
  function openVolumeDraft() {
    return task(async () => {
      const { revision_id: draftId } = await post(`${revision}/volume-draft`);
      selectRevision(String(draftId));
      setNotice('Создан черновик с сохранёнными правками. Проверьте позиции и повторно примите листы.');
      await loadList();
      if (!albumId) setVolumeInventory(await get(`${BASE}/concrete-volume-candidates`));
    });
  }
  function openReparseDraft() {
    return task(async () => {
      const { revision_id: draftId } = await post(`${revision}/reparse-draft`);
      selectRevision(String(draftId));
      setNotice('Открыт отдельный черновик. Сверьте его с исходной ревизией и заново примите листы.');
      await loadList();
    });
  }

  async function refresh() {
    const [info, { pages, findings }, items] = await Promise.all([
      get(revision), loadReview(), sheetId ? get(`${BASE}/sheets/${sheetId}/items`) : null,
    ]);
    setMeta(info); setSheets(pages); setIssues(findings); setData(items);
    if (!albumId) setVolumeInventory(await get(`${BASE}/concrete-volume-candidates`));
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
  function deleteRow(row, kind = null) {
    const name = row.pos ?? row.element_mark;
    if (!window.confirm(`Удалить строку «${name}»? После удаления лист потребуется принять заново.`)) return;
    const url = kind ? `${BASE}/tables/${table.id}/${kind}/${row.id}` : `${BASE}/items/${row.id}`;
    task(async () => {
      await del(url);
      setEditing(null); setFocus(null); setHovered(null);
      await refresh();
      setNotice('Строка удалена. Примите лист заново.');
    });
  }

  const errors = meta?.issue_counts.error || 0;
  const unaccepted = sheets.filter((s) => !s.accepted);
  const pendingRows = (data?.tables || []).flatMap((t) => t.rows)
    .filter((r) => ['ocr', 'llm'].includes(r.prov?.source) && !r.verified);
  const aiParsed = sheets.some((s) => s.stamp?.prov?.source === 'llm');
  function openPendingSheet(id) {
    selectSheet(id);
    document.querySelector('.rd-workspace')?.scrollIntoView({ block: 'start' });
  }
  const openIssues = issues?.filter((f) => !f.resolved) || [];
  const hasReferenceVolume = table?.rows.some((r) => r.group === 'Материалы' && r.volume_m3 != null);
  const hasNoteColumn = ['spec_aux', 'spec_metal', 'spec_network', 'work_quantities'].includes(table?.kind);
  const totals = table?.rows.length ? table.rows.reduce((total, r) =>
    total + Number(table.kind === 'spec_concrete'
      ? (r.verified && !r.uncertain && (!r.volume_needs_basis || r.volume_basis) ? (r.volume_total_m3 ?? r.volume_m3) : 0)
      : r.mass_total_kg), 0) : null;

  return <div className="rd-review">
    {!album && <div className="rd-heading">
      <div><span className="rd-eyebrow">РАБОЧАЯ ДОКУМЕНТАЦИЯ</span><h1>Проверка РД</h1>
        <p>Загрузите PDF с векторными листами или сканами и сверьте позиции с чертежами.</p></div>
    </div>}
    <div className="rd-panel rd-import">
      {!showArchive && <form onSubmit={(e) => {
        e.preventDefault();
        task(async () => {
          const result = await uploadPdf(file, setProgress);
          const next = String(result.revision_id);
          if (next !== revisionId) selectRevision(next);
          else setPollVersion((value) => value + 1);
          setNotice(['review', 'committed'].includes(result.status)
            ? 'Этот PDF уже загружен. Открыта сохранённая ревизия; новый разбор появится в разделе сравнения.'
            : '');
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
            {list.map((r) => <option key={r.id} value={r.id}>{r.filename}{r.reparse_of != null && ` · Повторный разбор №${r.id}`} · {r.archived ? 'В архиве' : STATUS[r.status]}</option>)}
          </select>
        </label>
        {!album && <label><input type="checkbox" checked={showArchive} disabled={busy} onChange={(e) => {
          selectRevision(''); setList([]); setShowArchive(e.target.checked);
        }} /> Показать архив</label>}
      </div>
    </div>
    {!album && volumeInventory && <details className="rd-panel">
      <summary>Ревизии для проверки объёмов бетона: {volumeInventory.length}</summary>
      {!volumeInventory.length && <p>Позиций для проверки не найдено.</p>}
      {volumeInventory.map((r) => <p key={r.id}><button type="button" onClick={() => {
        setShowArchive(!!r.archived); selectRevision(String(r.id));
      }}>{r.cipher_norm} · ревизия {r.revision} · {r.archived ? 'архив' : STATUS[r.status]} · №{r.id} · позиций: {r.positions.length}</button></p>)}
    </details>}
    {error && <div className="rd-alert" role="alert">{error}</div>}
    {notice && <div className="rd-panel" role="status">{notice}</div>}
    {meta && <div className="rd-panel rd-status" aria-live="polite">
      <div><strong>{meta.cipher_norm || meta.filename}</strong>
        <small>{meta.reparse_of != null && `Повторный разбор №${meta.id} · `}{meta.revision && `Ревизия ${meta.revision} · `}{meta.archived ? 'В архиве' : STATUS[meta.status]}
          {meta.pages > 0 && ` · ${meta.pages_done}/${meta.pages} страниц`}
          {aiParsed && ' · ИИ-парсер'}</small></div>
      {meta.ai_note && <p className={`rd-ai-note${meta.status === 'parsing' ? ' is-active' : ''}`} role="status">
        {meta.status === 'parsing' && <span className="rd-ai-dot" aria-hidden="true" />}
        {meta.ai_note}
      </p>}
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
        <button onClick={() => task(() => download(`${revision}/export.xlsx`))} disabled={busy}>XLSX</button>
        {canOpenDraft && <button disabled={busy} onClick={openReparseDraft}>Выполнить повторный разбор</button>}
        {!meta.archived && <button disabled={busy || comparing}
          title="Сравнить результат с сохранёнными данными ревизии" onClick={() => task(async () => {
          await post(`${revision}/compare`);
          setMeta((old) => ({ ...old, comparison: { status: 'queued' } }));
          setPollVersion((value) => value + 1);
        })}>Сравнить с новым разбором</button>}
        {reviewing && meta.reparse_of == null && <button disabled={busy || comparing} onClick={() => task(async () => {
          await post(`${revision}/reparse`);
          setSheets([]); setData(null); setIssues(null); setSheetId(null); setTableId(null); setFocus(null);
          setEditing(null); setResolving(null); setDiff(null);
          setMeta((old) => ({ ...old, status: 'queued', pages_done: 0, failure: null }));
          setPollVersion((value) => value + 1);
        })}>Повторить разбор</button>}
        {reviewing && <button className="rd-primary" disabled={busy || meta.sheets_unaccepted > 0}
          title={meta.sheets_unaccepted ? 'Примите все листы' : undefined}
          onClick={() => task(async () => {
            await post(`${revision}/commit`); await refresh(); await loadList();
            if (album) setAssignmentAlbum(album);
          })}>{album ? 'Завершить проверку' : 'Опубликовать'}</button>}
        {!reviewing && !meta.archived && <button onClick={() => task(() => download(`${revision}/export.xlsx`, { order_only: true }))} disabled={busy || errors > 0}
          title={errors ? 'Закройте ошибки в комментариях альбома' : undefined}>XLSX для заказа</button>}
      </div>}
    </div>}
    {meta && !meta.archived && <NetworkPlanPanel revisionId={meta.id} />}
    {ready && !!meta.volume_candidates?.length && <section className="rd-panel rd-publish-check" aria-label="Проверка объёмов бетона">
      <strong>Проверьте основание объёмов: {meta.volume_candidates.length} поз.</strong>
      <p>Уточните, указан объём на одно изделие или на всю позицию. Данные ревизии сохраняются до подтверждения переноса.</p>
      {!reviewing && !meta.archived && <button type="button" disabled={busy} onClick={openVolumeDraft}>Создать черновик для пересчёта</button>}
      <ul>{meta.volume_candidates.map((r) => <li key={r.id}>Лист {r.sheet_no} · {r.pos} · {r.qty} шт. · {r.volume} м³
        {reviewing && <> · <button type="button" disabled={busy} onClick={() => {
          selectSheet(r.sheet_id); setTableId(r.table_id);
          requestAnimationFrame(() => document.querySelector('.rd-workspace')?.scrollIntoView({ block: 'start' }));
        }}>Открыть лист</button></>}</li>)}</ul>
    </section>}
    {ready && !!meta.volume_reconciliation?.length && <section className="rd-panel rd-publish-check" aria-label="Сверка объёмов бетона">
      <strong>Сверка с ведомостью</strong><p>Проверьте, что состав позиций совпадает с ведомостью.</p>
      {meta.volume_reconciliation.map((r) => <p key={r.label}>{r.label}: рассчитано {r.calculated} м³
        {r.reference != null && ` · ведомость, лист ${r.reference_sheet}: ${r.reference} м³`}
        {r.incomplete ? ` · не подтверждено позиций: ${r.incomplete}` : r.difference != null && ` · разница: ${r.difference} м³`}
        {r.multiple_tables && ' · несколько таблиц, требуется сверка состава'}</p>)}
    </section>}
    {reviewing && meta.sheets_unaccepted > 0 && <section className="rd-panel rd-publish-check" aria-label="Готовность к публикации">
      <strong>Осталось принять листов: {meta.sheets_unaccepted}</strong>
      <p>Откройте и примите каждый оставшийся лист, включая титульные страницы и листы без таблиц.
        Ошибки разбора публикацию не блокируют.</p>
      {!!unaccepted.length && <div className="rd-actions">
        {unaccepted.map((s) => <button type="button" key={s.id} disabled={busy}
          title={s.title || undefined} onClick={() => openPendingSheet(s.id)}>{sheetLabel(s)}</button>)}
      </div>}
    </section>}
    {meta?.status === 'committed' && !meta.archived && <section className="rd-panel rd-publish-check" aria-label="Назначение работ из РД">
      <strong>Работы из РД</strong>
      <p>Назначьте виды работ спецификациям, проверьте объёмы и подтвердите перенос. Этот шаг можно открыть повторно после публикации.</p>
      {assignmentAlbum ? <button type="button" onClick={() => setAssignmentAlbum(null)}>Свернуть назначение работ</button>
        : <button type="button" className="rd-primary" disabled={busy} onClick={() => task(async () => {
          setAssignmentAlbum(album || await get(`/api/work-places/rd/${meta.id}/import-album`));
        })}>Добавить работы из РД</button>}
      {!album && <> <Link to="/structure">Открыть «Древо объекта»</Link></>}
    </section>}
    {assignmentAlbum && meta?.status === 'committed' && !meta.archived && <RdAlbumApply
      key={`${assignmentAlbum.id}:${meta.id}`} album={assignmentAlbum} revision={meta} workTypes={workTypes}
      prioritizeUnassigned onApplied={(result) => {
        setAssignmentAlbum(null);
        if (onApplied) onApplied(result);
        else setNotice(result.already_applied ? 'Ревизия уже сохранена в альбоме.' : 'Работы и объёмы сохранены в альбоме.');
      }} />}
    <ComparisonReport comparison={meta?.comparison} onOpenNewReview={canOpenDraft ? openReparseDraft : null} busy={busy} />
    {ready && <>
      <div className="rd-selects">
        <label>Лист<select value={sheetId || ''} disabled={busy} onChange={(e) => selectSheet(Number(e.target.value))}>
          {sheets.map((s) => <option key={s.id} value={s.id}>{sheetLabel(s)} · {s.title}{hasOcrStamp(s) ? ' · OCR' : ''}{s.accepted ? ' ✓' : reviewing ? ' · не принят' : ''}</option>)}
        </select></label>
        {!!tables.length && <label>Таблица<select value={table?.id || ''} disabled={busy}
          onChange={(e) => selectTable(Number(e.target.value))}>
          {tables.map((t) => <option key={t.id} value={t.id}>{t.label} · {t.title}</option>)}</select></label>}
        {!!meta.related.length && <label>Сравнение<select value={diff?.base || ''} onChange={(e) => {
          const base = e.target.value;
          if (!base) setDiff(null);
          else task(async () => setDiff({ base, items: await get(`${revision}/diff`, { base_id: base }) }));
        }}><option value="">Выберите ревизию</option>
          {meta.related.map((r) => <option key={r.id} value={r.id}>РЕВ {r.revision} · {r.filename}{r.reparse_of != null && ` · Повторный разбор №${r.id}`}</option>)}</select></label>}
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
            {reviewing && <button disabled={busy || !!sheet.accepted || !data || pendingRows.length > 0} onClick={() => task(async () => {
              const result = await post(`${BASE}/sheets/${sheet.id}/accept`);
              await refresh();
              if (result.materials_added) setNotice(`Новых записей в справочнике материалов: ${result.materials_added}.`);
            })}>{sheet.accepted ? 'Лист принят ✓' : 'Принять лист'}</button>}
          </header>
          {reviewing && pendingRows.length > 0 && <div className="rd-actions" style={{ alignItems: 'center' }}>
            <span className="rd-empty" style={{ margin: 0 }}>
              Сверьте и примите строки {aiParsed ? 'ИИ' : 'OCR'} во всех таблицах листа. Осталось: {pendingRows.length}.
            </span>
            {!sheet.accepted && <button type="button" disabled={busy} onClick={() => task(async () => {
              await post(`${BASE}/sheets/${sheet.id}/verify-items`);
              await refresh();
            })}>Принять все позиции листа ({pendingRows.length})</button>}
          </div>}
          {!table && <p className="rd-empty">{data ? 'На этом листе нет таблиц.' : 'Загрузка позиций…'}</p>}
          {!!table?.rows.length && <div className="rd-table-scroll"><table className="rd-table">
            <thead><tr><th>Марка / группа</th><th>Наименование</th><th>Ø</th><th>Количество</th>
              {!hasNoteColumn && <th>{table.kind === 'spec_concrete' ? 'Объём работ по РД (м³)' : hasReferenceVolume ? 'Масса, кг / объём, м³' : 'Масса всего, кг'}</th>}
              {hasNoteColumn && <th>Примечание</th>}
              <th>Проверка</th></tr></thead>
            <tbody>{table.rows.map((r) => (
              <tr key={r.id} className={focus?.id === r.id || hovered === r.id ? 'rd-selected' : ''}
                onClick={() => setFocus({ id: r.id, bbox: r.prov.bbox })}
                onMouseEnter={() => setHovered(r.id)} onMouseLeave={() => setHovered(null)}>
                <td><button className="rd-link" onClick={() => setFocus({ id: r.id, bbox: r.prov.bbox })}>{r.pos}</button><small>{r.element_mark || r.parent_pos || r.group}</small></td>
                <td>{r.name}{r.prov?.source === 'ocr' && <small>OCR</small>}
                  {r.prov?.source === 'llm' && <small>ИИ</small>}
                  {hasNoteColumn && r.designation && <small>{r.designation}</small>}
                  {!hasNoteColumn && r.note && r.uncertain && <small>{r.note}</small>}{r.group === 'Материалы' && <small>Справочно, без переноса в объёмы</small>}
                  {r.uncertain && <span className="rd-pill rd-warning">Неопределённо</span>}</td>
                <td>{label(r.diameter_mm)}</td><td>{r.qty != null ? `${r.qty} ${r.unit || ''}` : '—'}
                  {r.assembly_count_required && !r.assembly_count && <small>На одно изделие · укажите количество изделий</small>}
                  {r.assembly_count > 1 && <small>На одно изделие · количество изделий: {r.assembly_count}</small>}</td>
                <td>{hasNoteColumn ? label(r.note) : table.kind === 'spec_concrete' && r.volume_basis
                  ? <>{label(r.volume_total_m3)}<small>{r.volume_basis === 'per_unit'
                    ? `${r.qty} шт. × ${r.volume_unit_m3} м³` : 'Объём на всю позицию'}</small></>
                  : r.group === 'Материалы' && r.volume_m3 != null
                    ? `${r.volume_m3} м³` : label(r.volume_m3 ?? r.mass_total_kg)}</td>
                <td>{r.verified ? <span title="Проверено">✓</span> : reviewing && <button disabled={busy} onClick={() =>
                  task(async () => { await post(`${BASE}/items/${r.id}/verify`); await refresh(); })}>Принять</button>}
                  {reviewing && <button disabled={busy} onClick={() => setEditing({ row: r })}>Правка</button>}
                  {reviewing && <button disabled={busy} onClick={(event) => { event.stopPropagation(); deleteRow(r); }}>Удалить</button>}</td>
              </tr>
            ))}</tbody>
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
              {reviewing && <td><button disabled={busy} onClick={() => setEditing({ row: r })}>Правка</button>
                <button disabled={busy} onClick={(event) => { event.stopPropagation(); deleteRow(r, 'vrs'); }}>Удалить</button></td>}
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
              {reviewing && <td><button disabled={busy} onClick={() => setEditing({ row: r })}>Правка</button>
                <button disabled={busy} onClick={(event) => { event.stopPropagation(); deleteRow(r, 'details'); }}>Удалить</button></td>}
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
              ? `подтверждено ${totals.toLocaleString('ru-RU')} м³` : 'по данным чертежа'}</span>}
            {reviewing && <button disabled={busy} onClick={() => setEditing({ row: null })}>{schedule ? 'Добавить строку' : 'Добавить позицию'}</button>}
          </div>}
          {editing && (schedule
            ? <EditSchedule key={editing.row?.id || 'new'} kind={schedule} row={editing.row} busy={busy}
                onCancel={() => setEditing(null)} onSave={saveChanges} onError={setError} />
            : <EditRow key={editing.row?.id || 'new'} kind={table.kind} row={editing.row} busy={busy}
                onCancel={() => setEditing(null)} onSave={saveChanges} />)}
        </section>
      </div>}
      <section className="rd-panel rd-issues" aria-label="Замечания">
        <header className="rd-panel-header"><strong>Замечания</strong></header>
        <FindingsText findings={issues} />
      </section>
      {reviewing && openIssues.length > 0 && <details key={revisionId} className="rd-panel rd-findings-actions">
        <summary>Закрыть замечание с обоснованием</summary>
        <form className="rd-resolution" onSubmit={(e) => {
          e.preventDefault();
          if (!resolving || !reason.trim()) return;
          task(async () => { await post(`${BASE}/issues/${resolving}/resolve`, { note: reason }); setResolving(null); setReason(''); await refresh(); });
        }}>
          <select aria-label="Замечание для закрытия" value={resolving ?? ''} disabled={busy}
            onChange={(e) => { setResolving(e.target.value || null); setReason(''); }}>
            <option value="">Выберите замечание</option>
            {openIssues.map((f) => <option key={f.id} value={f.id}>{findingLocation(f)}. {findingText(f)}</option>)}
          </select>
          <input required maxLength={2000} aria-label="Обоснование" placeholder="Обоснование закрытия"
            value={reason} disabled={busy || !resolving} onChange={(e) => setReason(e.target.value)} />
          <button type="submit" className="rd-primary" disabled={busy || !resolving || !reason.trim()}>Закрыть</button>
        </form>
      </details>}
    </>}
  </div>;
}
