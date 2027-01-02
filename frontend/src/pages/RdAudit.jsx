import React, { useCallback, useEffect, useState } from 'react';
import { del, download, get, patch, post } from '../api';
import { findingText } from './rdFindings';
import { uploadPdf } from './rdUpload';
import {
  BASE, EditRow, EditSchedule, KIND, PagePreview, hasOcrStamp,
  label, sheetLabel,
} from './RdReview';
import './rdReview.css';

const STATUS = {
  queued: 'В очереди на анализ', parsing: 'Выполняется анализ', review: 'Анализ выполнен',
  committed: 'Завершено', failed: 'Ошибка анализа',
};
const SEVERITY_LABEL = { error: 'Ошибка', warning: 'Предупреждение', info: 'Инфо' };
const SEVERITY_CLASS = { error: 'rd-error', warning: 'rd-warning', info: 'rd-done' };
const CATEGORY_LABEL = {
  structure: 'Структура', drawing: 'Графика и узлы', calc: 'Расчёт и сверки',
  gost: 'Нормы и оформление', data: 'Позиции и таблицы',
};
const TABLE_CATEGORY = {
  summary: 'Сводные таблицы', fragmentary: 'Фрагментарные таблицы', mixed: 'Сводные и фрагментарные',
  graphic: 'Графический лист / без таблиц', cover: 'Титул / общие данные',
};
const CHECK_STATUS = { ok: ['✓', 'rd-done'], warning: ['⚠', 'rd-warning'], error: ['✕', 'rd-error'], na: ['—', ''] };

function formatRemarkLocation({ page_index: pageIndex, sheet_no: sheetNo, sheet_label: sheetLabelValue }) {
  const labelText = String(sheetLabelValue || '').trim();
  const sheetLabelClean = /^\d+(\.\d+)*$/.test(labelText) ? labelText
    : (sheetNo > 0 ? String(sheetNo) : null);
  const pdfPage = pageIndex !== null && pageIndex !== undefined ? pageIndex + 1 : null;
  if (sheetLabelClean && pdfPage) return `Лист ${sheetLabelClean} · стр. PDF ${pdfPage}`;
  if (pdfPage) return `Стр. PDF ${pdfPage}`;
  if (sheetLabelClean) return `Лист ${sheetLabelClean}`;
  return 'Комплект в целом';
}

export default function RdAudit() {
  const [list, setList] = useState([]);
  const [showArchive, setShowArchive] = useState(false);
  const [revisionId, setRevisionId] = useState('');
  const [meta, setMeta] = useState(null);
  const [sheets, setSheets] = useState([]);
  const [sheetId, setSheetId] = useState(null);
  const [data, setData] = useState(null);
  const [tableId, setTableId] = useState(null);
  const [issues, setIssues] = useState([]);
  const [focus, setFocus] = useState(null);
  const [hovered, setHovered] = useState(null);
  const [editing, setEditing] = useState(null);
  const [file, setFile] = useState(null);
  const [progress, setProgress] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [pollVersion, setPollVersion] = useState(0);
  const [severityFilter, setSeverityFilter] = useState('all');
  const [codeFilter, setCodeFilter] = useState('all');
  const [resolving, setResolving] = useState(null);
  const [reason, setReason] = useState('');

  const revision = revisionId ? `${BASE}/revisions/${revisionId}` : null;
  const sheet = sheets.find((s) => s.id === sheetId);
  const reviewing = meta?.status === 'review';
  const ready = meta?.status === 'review' || meta?.status === 'committed';
  const analysis = meta?.analysis;
  const table = data?.tables.find((t) => t.id === tableId) || data?.tables[0];
  const sheetTables = data?.tables || [];
  const tables = sheetTables.map((t) => {
    const sameKind = sheetTables.filter((item) => item.kind === t.kind);
    const name = sameKind.length > 1 ? `${KIND[t.kind] || t.kind} ${sameKind.indexOf(t) + 1}` : KIND[t.kind] || t.kind;
    const count = t.rows.length + t.vrs.filter((r) => !r.is_subtotal).length + t.details.length;
    return { id: t.id, title: t.title_raw, label: `${name} · ${count} поз.` };
  });

  const loadList = useCallback(async () => {
    setList(await get(`${BASE}/documents`, { archived: showArchive, purpose: 'audit' }));
  }, [showArchive]);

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
        if (['queued', 'parsing'].includes(info.status)) timer = setTimeout(poll, 3000);
        else loadList().catch(() => {});
      } catch (e) { if (active) setError(e.message); }
    }
    poll();
    return () => { active = false; clearTimeout(timer); };
  }, [revision, loadList, pollVersion]);

  const loadReview = useCallback(async () => {
    const [pages, findings] = await Promise.all([
      get(`${revision}/sheets`), get(`${BASE}/issues`, { revision_id: revisionId }),
    ]);
    return { pages, findings };
  }, [revision, revisionId]);

  useEffect(() => {
    let active = true;
    if (ready) {
      loadReview().then(({ pages, findings }) => {
        if (!active) return;
        setSheets(pages);
        setIssues(findings);
        setSheetId((prior) => (prior && pages.some((s) => s.id === prior))
          ? prior : (pages.find((s) => s.sheet_no > 0) || pages[0])?.id);
      }).catch((e) => { if (active) setError(e.message); });
    } else { setSheets([]); setIssues([]); }
    return () => { active = false; };
  }, [loadReview, ready, revisionId]);

  useEffect(() => {
    let active = true;
    if (sheetId) {
      get(`${BASE}/sheets/${sheetId}/items`)
        .then((result) => { if (active) setData(result); })
        .catch((e) => { if (active) setError(e.message); });
    }
    return () => { active = false; };
  }, [sheetId]);

  function selectRevision(id) {
    setNotice(''); setError('');
    setMeta(null); setSheets([]); setData(null); setIssues(null); setFocus(null);
    setSheetId(null); setTableId(null); setEditing(null); setResolving(null);
    setSeverityFilter('all'); setCodeFilter('all');
    setRevisionId(id || '');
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

  async function refresh() {
    const [info, { pages, findings }, items] = await Promise.all([
      get(revision), loadReview(), sheetId ? get(`${BASE}/sheets/${sheetId}/items`) : null,
    ]);
    setMeta(info); setSheets(pages); setIssues(findings); if (items) setData(items);
  }

  function openRemarkLocation(item) {
    if (!item.page_index && item.page_index !== 0 && !(item.sheet_no > 0)) return;
    const target = (item.page_index !== null && item.page_index !== undefined
      ? sheets.find((s) => s.page_index === item.page_index) : null)
      || sheets.find((s) => item.sheet_no > 0 && s.sheet_no === item.sheet_no);
    if (!target) return;
    selectSheet(target.id);
    if (item.bbox) setFocus({ id: `remark-${item.key}`, bbox: item.bbox });
    requestAnimationFrame(() => document.querySelector('.rd-workspace')?.scrollIntoView({ behavior: 'smooth', block: 'start' }));
  }

  const schedule = table?.kind === 'details' ? 'details'
    : ['vrs', 'vrs_opening'].includes(table?.kind) ? 'vrs' : null;
  const markKey = (r) => `${schedule || 'row'}-${r.id}`;
  const marks = table ? (schedule ? table[schedule] : table.rows)
    .filter((r) => r.prov?.bbox).map((r) => ({ ...r, id: schedule ? markKey(r) : r.id })) : [];
  const pendingRows = (data?.tables || []).flatMap((t) => t.rows)
    .filter((r) => ['ocr', 'llm'].includes(r.prov?.source) && !r.verified);

  async function saveChanges(changes) {
    await task(async () => {
      const row = editing.row;
      if (row) {
        const url = schedule ? `${BASE}/tables/${table.id}/${schedule}/${row.id}` : `${BASE}/items/${row.id}`;
        await patch(url, changes);
      } else await post(`${BASE}/tables/${table.id}/${schedule || 'items'}`, changes);
      setEditing(null);
      await refresh();
    });
  }

  function deleteRow(row, kind = null) {
    if (!window.confirm(`Удалить строку «${row.pos ?? row.element_mark}»? Данные листа изменятся, анализ можно будет обновить.`)) return;
    const url = kind ? `${BASE}/tables/${table.id}/${kind}/${row.id}` : `${BASE}/items/${row.id}`;
    task(async () => { await del(url); setEditing(null); setFocus(null); await refresh(); });
  }

  const registerByPage = new Map((analysis?.sheet_register || []).map((s) => [s.page_index, s]));
  const availableCodes = [...new Set((issues || []).map((f) => f.code).filter(Boolean))].sort();
  const concreteRefItems = analysis?.overview?.concrete_reference_items || [];
  const concreteRefPages = [...new Set(concreteRefItems.map((it) => it.page_index + 1))].sort((a, b) => a - b);
  const fmtVol = (v) => (v === null || v === undefined ? '—' : Number(v).toLocaleString('ru-RU', { maximumFractionDigits: 2 }));
  const mergedRemarks = [
    ...((analysis?.remarks || []).map((r, idx) => {
      const reg = r.page_index !== null && r.page_index !== undefined ? registerByPage.get(r.page_index) : null;
      const regLabel = reg?.page_label?.startsWith('Лист ') ? reg.page_label.slice(5) : null;
      return {
        key: `agent-${idx}`, agent: true, severity: r.severity || 'warning',
        category: CATEGORY_LABEL[r.category] || 'Анализ ИИ', basis: r.basis,
        sheet_no: r.sheet_no, page_index: r.page_index, text: r.text, bbox: null, code: null,
        location: formatRemarkLocation({ page_index: r.page_index, sheet_no: r.sheet_no, sheet_label: regLabel }),
      };
    })),
    ...((issues || []).map((f) => {
      const pidx = f.page_index ?? f.payload?.page_index;
      return {
        key: `issue-${f.id}`, agent: false, issueId: f.id, resolved: f.resolved,
        resolution_note: f.resolution_note, severity: f.severity || 'info',
        category: 'Программная сверка', basis: 'program',
        sheet_no: f.sheet_no, page_index: pidx, bbox: f.payload?.bbox,
        text: `${f.pos ? `Марка ${f.pos}: ` : ''}${findingText(f)}`, code: f.code,
        location: formatRemarkLocation({ page_index: pidx, sheet_no: f.sheet_no, sheet_label: f.sheet_label }),
      };
    })),
  ].filter((r) => (severityFilter === 'all' || r.severity === severityFilter)
      && (codeFilter === 'all' || (codeFilter === 'agent' ? r.agent : r.code === codeFilter)))
    .sort((a, b) => ({ error: 0, warning: 1, info: 2 }[a.severity] ?? 3) - ({ error: 0, warning: 1, info: 2 }[b.severity] ?? 3));

  const hasNoteColumn = ['spec_aux', 'spec_metal', 'spec_network', 'work_quantities'].includes(table?.kind);
  const hasReferenceVolume = table?.rows.some((r) => r.group === 'Материалы' && r.volume_m3 != null);

  return <div className="rd-review rd-audit">
    <div className="rd-heading">
      <div><span className="rd-eyebrow">РАБОЧАЯ ДОКУМЕНТАЦИЯ · КОМПЛЕКСНЫЙ АНАЛИЗ</span>
        <h1>Проверка РД</h1>
        <p>Загрузите PDF альбома — ИИ и программа изучат структуру и штампы, спецификации и ВРС, арифметику и проектные решения и сформируют заключение с замечаниями. Данные «Импорта PDF» здесь не используются. Один и тот же документ повторно не проверяется — новая проверка запускается только при изменении данных.</p>
      </div>
    </div>

    <div className="rd-panel rd-import">
      {!showArchive && <form onSubmit={(e) => {
        e.preventDefault();
        task(async () => {
          const result = await uploadPdf(file, setProgress, undefined, { compare: false, purpose: 'audit' });
          const next = String(result.revision_id);
          if (next !== revisionId) selectRevision(next);
          else setPollVersion((v) => v + 1);
          if (result.duplicate && result.requeued) {
            setNotice('Предыдущая попытка анализа этого файла завершилась ошибкой — повторный разбор запущен.');
          } else if (result.duplicate) {
            setNotice(['queued', 'parsing'].includes(result.status)
              ? 'Этот PDF уже загружен и сейчас проверяется — открыта текущая задача, дублирующий анализ не запущен.'
              : 'Этот PDF уже проверялся. Открыто сохранённое заключение — данные документа не менялись, повторная проверка не выполнялась.');
          } else {
            setNotice('PDF загружен. Запущен комплексный анализ альбома.');
          }
          await loadList();
          setFile(null); setProgress(null);
          e.target.reset();
        });
      }}>
        <label htmlFor="rd-audit-file">PDF альбома РД</label>
        <input id="rd-audit-file" type="file" accept="application/pdf,.pdf"
          onChange={(e) => { setFile(e.target.files[0] || null); setProgress(null); }} />
        <button className="rd-primary" disabled={!file || busy} type="submit">
          {progress !== null && busy ? `Загрузка ${progress}%` : 'Загрузить и выполнить анализ'}
        </button>
      </form>}
      <div className="rd-list">
        <label>Загруженные на проверку альбомы
          <select value={revisionId} onChange={(e) => selectRevision(e.target.value)} disabled={busy}>
            <option value="">Выберите альбом</option>
            {list.map((r) => <option key={r.id} value={r.id}>
              {r.filename}{r.cipher_norm && r.filename !== r.cipher_norm ? ` · ${r.cipher_norm}` : ''} · {STATUS[r.status] || r.status}
            </option>)}
          </select>
        </label>
        <label className="rd-audit-inline-check"><input type="checkbox" checked={showArchive} disabled={busy}
          onChange={(e) => { selectRevision(''); setShowArchive(e.target.checked); }} /> Показывать архивные</label>
      </div>
    </div>

    {error && <div className="rd-alert" role="alert">{error}</div>}
    {notice && <div className="rd-panel" style={{ padding: 13 }} role="status">{notice}</div>}

    {meta && <section className="rd-panel rd-status" aria-live="polite" style={{ alignItems: 'flex-start' }}>
      <div style={{ flex: '1 1 260px' }}>
        <strong>{meta.cipher_norm || meta.filename}</strong>
        <small style={{ display: 'block', marginTop: 4 }}>
          {meta.revision && `Ревизия ${meta.revision} · `}{STATUS[meta.status] || meta.status}
          {meta.pages > 0 && ` · страниц PDF ${meta.pages_done || 0}/${meta.pages}`}
        </small>
        {meta.ai_note && <p className={`rd-ai-note${meta.status === 'parsing' ? ' is-active' : ''}`} role="status" style={{ margin: '10px 0 0' }}>
          {meta.status === 'parsing' && <span className="rd-ai-dot" aria-hidden="true" />}{meta.ai_note}
        </p>}
        {meta.status === 'failed' && <p className="rd-alert" role="alert" style={{ marginTop: 10 }}>{meta.failure || 'Не удалось выполнить анализ PDF.'}</p>}
        {meta.status === 'failed' && <p className="rd-empty" style={{ padding: 0, marginTop: 8 }}>
          Повторная загрузка этого же файла автоматически запустит новый разбор. Ничего повторно проверять при неизменном PDF после успешного анализа не требуется.
        </p>}
      </div>
      <div className="rd-actions">
        {ready && <button disabled={busy} onClick={() => task(() => download(`${revision}/export.xlsx`))}>Скачать XLSX</button>}
        {meta.status !== 'committed' && <button disabled={busy} onClick={() => {
          if (!window.confirm(`Удалить результат анализа «${meta.filename}»? Сам PDF при следующей загрузке проверится заново.`)) return;
          task(async () => { await del(revision); selectRevision(''); await loadList(); setNotice('Результат анализа удалён.'); });
        }}>Удалить</button>}
      </div>
    </section>}

    {ready && <>
      <section className="rd-panel rd-audit-summary" aria-label="Заключение по анализу альбома">
        <header className="rd-panel-header">
          <div><strong>Заключение по анализу альбома</strong>
            <small>{analysis ? (analysis.llm_used ? 'ИИ-анализ чертежей + программная сверка таблиц' : 'Программный анализ структуры, таблиц и арифметики') : 'Заключение формируется из текущих данных ревизии'}</small></div>
          <button type="button" disabled={busy} onClick={() => task(async () => {
            const result = await post(`${revision}/analyze`);
            setMeta((old) => ({ ...old, analysis: result.analysis, analysis_stale: false }));
            const findings = await get(`${BASE}/issues`, { revision_id: revisionId });
            setIssues(findings);
            setNotice(result.cached
              ? 'Данные позиций не менялись — повторная проверка не запускалась. Показано ранее сохранённое заключение.'
              : 'Заключение пересчитано по изменённым данным.');
          })}>Пересчитать по текущим данным</button>
        </header>
        {meta.analysis_stale && <div className="rd-audit-stale" role="status">
          Позиции редактировались после последнего анализа. Нажмите «Пересчитать по текущим данным», чтобы обновить цифры и замечания (неизменные документы автоматически повторно не проверяются).
        </div>}
        {analysis ? <div className="rd-audit-body">
          <p className="rd-audit-lead">{analysis.summary_text}</p>
          {analysis.llm_used && analysis.program_summary && <p className="rd-audit-program-summary">{analysis.program_summary}</p>}

          <div className="rd-audit-kpis">
            <div className="rd-kpi"><small>Объём PDF / листов с №</small><strong>{analysis.overview.pages_pdf} стр. · {analysis.overview.numbered_sheets} лист.</strong>
              {!!analysis.overview.fragment_pages?.length && <span>Без №: стр. {analysis.overview.fragment_pages.join(', ')}</span>}</div>
            <div className="rd-kpi"><small>{analysis.overview.concrete_source === 'vrs_materials' ? 'Бетон по ведомости материалов' : 'Подтверждённый бетон'}</small><strong>{fmtVol(analysis.overview.concrete_total_m3)} м³</strong>
              <span>{analysis.overview.concrete_by_class?.length
                ? analysis.overview.concrete_by_class.map((c) => `${c.concrete_class}: ${fmtVol(c.volume_m3)} м³`).join(' · ')
                : (concreteRefItems.length
                  ? `${concreteRefItems.length} поз. · стр. PDF ${concreteRefPages.join(', ')} · класс в ведомости не указан`
                  : '—')}</span></div>
            <div className="rd-kpi"><small>Строки ВРС без подитогов</small><strong>{analysis.overview.vrs_total_kg != null ? `${analysis.overview.vrs_total_kg.toLocaleString('ru-RU')} кг` : '—'}</strong>
              <span>{analysis.overview.vrs_sheets_count ? `Таблиц ВРС: ${analysis.overview.vrs_sheets_count}` : 'ВРС не распознана'}</span></div>
            <div className="rd-kpi"><small>Открытые замечания</small><strong>{analysis.overview.open_errors} ошибок · {analysis.overview.open_warnings} предупр.</strong>
              <span>Сводных таблиц: {analysis.overview.summary_tables_count} · фрагментарных: {analysis.overview.fragmentary_tables_count}</span></div>
          </div>

          {!!concreteRefItems.length && <>
            <h3>Данные по бетону из ведомости материалов/стали ({concreteRefItems.length} поз., {fmtVol(analysis.overview.concrete_reference_total_m3)} м³)</h3>
            <p className="rd-audit-register-note">В альбоме эти объёмы собраны строками «Объём бетона по ведомости стали» (группа «Материалы»), а не таблицей «Спецификация бетона». Сумма {fmtVol(analysis.overview.concrete_reference_total_m3)} м³ посчитана без дублей. Класс бетона в строках ведомости не указан — сверьте его с листами опалубки (например, В30/В35).</p>
            <div className="rd-table-scroll">
              <table className="rd-table">
                <thead><tr><th>Марка (поз.)</th><th>Объём, м³</th><th>Класс бетона в ведомости</th><th>Место</th><th /></tr></thead>
                <tbody>
                  {concreteRefItems.map((it, idx) => <tr key={`${it.pos}-${idx}`}>
                    <td><strong>{it.pos || it.name}</strong></td>
                    <td>{fmtVol(it.volume_m3)}</td>
                    <td>{it.concrete_class || 'не указан'}</td>
                    <td>{formatRemarkLocation(it)}</td>
                    <td><button type="button" onClick={() => openRemarkLocation({ key: `concrete-${idx}`, page_index: it.page_index })}>Показать в PDF</button></td>
                  </tr>)}
                </tbody>
              </table>
            </div>
          </>}

          <h3>Контрольные сверки</h3>
          <div className="rd-audit-checks">
            {analysis.checks.map((check) => {
              const [icon, cls] = CHECK_STATUS[check.status] || CHECK_STATUS.na;
              return <div className="rd-audit-check" key={check.code}>
                <span className={`rd-pill ${cls}`} aria-label={check.status}>{icon}</span>
                <div><strong>{check.title}</strong><p>{check.detail}</p></div>
              </div>;
            })}
          </div>

          {!!analysis.recommendations?.length && <>
            <h3>Рекомендации проверяющему</h3>
            <ul className="rd-audit-recs">{analysis.recommendations.map((rec, i) => <li key={i}>{rec}</li>)}</ul>
          </>}
        </div> : <p className="rd-empty">Сводное заключение для этой ревизии ещё не сохранено. Нажмите «Пересчитать по текущим данным», чтобы сформировать его.</p>}
      </section>

      {!!meta.volume_reconciliation?.length && <section className="rd-panel rd-publish-check" aria-label="Сверка объёмов бетона">
        <strong>Сверка объёмов бетона с ведомостью</strong>
        {meta.volume_reconciliation.map((r) => <p key={r.label}>{r.label}: рассчитано {r.calculated} м³
          {r.reference != null && ` · по ведомости (лист ${r.reference_sheet}): ${r.reference} м³`}
          {r.difference != null && ` · разница: ${r.difference} м³`}
          {r.multiple_tables && ' · несколько таблиц — проверьте, что это не дубли одной ведомости'}</p>)}
      </section>}

      <section className="rd-panel rd-audit-remarks" aria-label="Замечания анализа">
        <header className="rd-panel-header">
          <div><strong>Замечания по результатам анализа</strong><small>Все замечания ИИ и программной проверки в одном списке — с переходом к месту в PDF</small></div>
          <div className="rd-actions rd-audit-filters">
            <select aria-label="Фильтр по коду замечания" value={codeFilter} onChange={(e) => setCodeFilter(e.target.value)}>
              <option value="all">Все коды</option>
              <option value="agent">Замечания ИИ</option>
              {availableCodes.map((code) => <option key={code} value={code}>{code}</option>)}
            </select>
            {[['all', 'Все'], ['error', 'Ошибки'], ['warning', 'Предупреждения'], ['info', 'Инфо']].map(([key, title]) =>
              <button key={key} type="button" className={severityFilter === key ? 'rd-primary' : ''}
                onClick={() => setSeverityFilter(key)}>{title}</button>)}
          </div>
        </header>
        {!mergedRemarks.length && <p className="rd-empty">По выбранному фильтру замечаний нет.</p>}
        <div className="rd-audit-remark-list">
          {mergedRemarks.map((r) => {
            const hasTarget = r.page_index !== null && r.page_index !== undefined || r.sheet_no > 0;
            return <article key={r.key} className="rd-audit-remark">
              <div className="rd-audit-remark-tags">
                <span className={`rd-pill ${SEVERITY_CLASS[r.severity] || ''}`}>{SEVERITY_LABEL[r.severity] || 'Замечание'}</span>
                <span className="rd-pill">{r.category}</span>
                {r.code && <span className="rd-pill">{r.code}</span>}
                <span className="rd-audit-basis">{r.basis === 'verified_pdf' ? 'Проверено по PDF'
                  : r.basis === 'to_verify' ? 'Справочно — сверить с первоисточником/нормой'
                  : r.agent ? 'Замечание ИИ-анализа' : 'Расчёт и правила программы'}</span>
                {r.resolved && <span className="rd-pill rd-done">Закрыто</span>}
              </div>
              <div className="rd-audit-location">Место: <strong>{r.location}</strong></div>
              <p>{r.text}{r.resolved && r.resolution_note ? ` Обоснование закрытия: ${r.resolution_note}` : ''}</p>
              <div className="rd-actions">
                {hasTarget && <button type="button" onClick={() => openRemarkLocation(r)}>Показать в PDF</button>}
                {reviewing && !r.agent && !r.resolved && r.issueId &&
                  <button type="button" onClick={() => { setResolving(resolving === r.issueId ? null : r.issueId); setReason(''); }}>
                    Закрыть с обоснованием
                  </button>}
              </div>
              {resolving === r.issueId && <form className="rd-resolution" onSubmit={(e) => {
                e.preventDefault();
                if (!reason.trim()) return;
                task(async () => {
                  await post(`${BASE}/issues/${r.issueId}/resolve`, { note: reason });
                  setResolving(null); setReason(''); await refresh();
                });
              }}>
                <input required maxLength={2000} placeholder="Обоснование закрытия замечания"
                  aria-label="Обоснование закрытия" value={reason} onChange={(e) => setReason(e.target.value)} />
                <button type="submit" className="rd-primary" disabled={busy || !reason.trim()}>Закрыть</button>
              </form>}
            </article>;
          })}
        </div>
      </section>

      {analysis?.sheet_register?.length > 0 && <details className="rd-panel rd-audit-register">
        <summary><strong>Ведомость листов и состав таблиц ({analysis.sheet_register.length} стр. PDF)</strong></summary>
        <p className="rd-audit-register-note">Сводные таблицы (ВРС, ведомости) и фрагментарные таблицы (позиции по узлам и деталям) разделены и не суммируются вместе, чтобы не задваивать бетон и сталь.</p>
        <div className="rd-table-scroll">
          <table className="rd-table">
            <thead><tr><th>Лист / стр. PDF</th><th>Наименование</th><th>Рев.</th><th>Таблицы</th><th>Категория</th><th /></tr></thead>
            <tbody>{analysis.sheet_register.map((s) => {
              const local = sheets.find((item) => item.page_index === s.page_index);
              return <tr key={s.page_index}>
                <td>{s.page_label}</td><td>{s.title || '—'}</td><td>{s.revision || '—'}</td>
                <td>{s.kinds.length ? s.kinds.join(', ') : '—'}</td><td>{TABLE_CATEGORY[s.category] || s.category}</td>
                <td>{local && <button type="button" onClick={() => {
                  openRemarkLocation({ key: `reg-${s.page_index}`, page_index: s.page_index });
                }}>Открыть</button>}</td>
              </tr>;
            })}</tbody>
          </table>
        </div>
      </details>}

      <div className="rd-selects">
        <label>Лист<select value={sheetId || ''} disabled={busy} onChange={(e) => selectSheet(Number(e.target.value))}>
          {sheets.map((s) => <option key={s.id} value={s.id}>{sheetLabel(s)} · {s.title}{hasOcrStamp(s) ? ' · OCR' : ''}{s.accepted ? ' ✓' : ''}</option>)}
        </select></label>
        {!!tables.length && <label>Таблица<select value={table?.id || ''} disabled={busy}
          onChange={(e) => { setTableId(Number(e.target.value)); setEditing(null); setFocus(null); }}>
          {tables.map((t) => <option key={t.id} value={t.id}>{t.label} · {t.title}</option>)}</select></label>}
      </div>
      {tables.length > 1 && <nav className="rd-actions" aria-label="Таблицы листа">
        {tables.map((t) => <button key={t.id} type="button" title={t.title} disabled={busy}
          className={t.id === table?.id ? 'rd-primary' : ''} aria-pressed={t.id === table?.id}
          onClick={() => { setTableId(t.id); setEditing(null); setFocus(null); }}>{t.label}</button>)}
      </nav>}

      {sheet && <div className="rd-workspace">
        <PagePreview sheet={sheet} marks={marks} focus={focus} hovered={hovered} onFocus={setFocus} onHover={setHovered} />
        <section className="rd-panel rd-data" aria-label="Извлечённые позиции">
          <header className="rd-panel-header">
            <div><strong>{KIND[table?.kind] || 'Данные листа'}</strong><small>{table?.title_raw || sheet.title}</small></div>
            {reviewing && <button disabled={busy || !!sheet.accepted || !data || pendingRows.length > 0} onClick={() => task(async () => {
              await post(`${BASE}/sheets/${sheet.id}/accept`);
              await refresh();
            })}>{sheet.accepted ? 'Лист принят ✓' : 'Принять лист'}</button>}
          </header>
          {reviewing && pendingRows.length > 0 && <div className="rd-actions" style={{ alignItems: 'center' }}>
            <span className="rd-empty" style={{ margin: 0 }}>Неподтверждённых позиций ИИ/OCR: {pendingRows.length}.</span>
            {!sheet.accepted && <button type="button" disabled={busy} onClick={() => task(async () => {
              await post(`${BASE}/sheets/${sheet.id}/verify-items`);
              await refresh();
            })}>Подтвердить позиции листа ({pendingRows.length})</button>}
          </div>}
          {!table && <p className="rd-empty">{data ? 'На этом листе нет таблиц.' : 'Загрузка позиций…'}</p>}
          {!!table?.rows.length && <div className="rd-table-scroll"><table className="rd-table">
            <thead><tr><th>Марка / группа</th><th>Наименование</th><th>Ø</th><th>Количество</th>
              {!hasNoteColumn && <th>{table.kind === 'spec_concrete' ? 'Объём (м³)' : hasReferenceVolume ? 'Масса, кг / объём, м³' : 'Масса всего, кг'}</th>}
              {hasNoteColumn && <th>Примечание</th>}<th>Проверка</th></tr></thead>
            <tbody>{table.rows.map((r) => <tr key={r.id} className={focus?.id === r.id || hovered === r.id ? 'rd-selected' : ''}
              onClick={() => setFocus({ id: r.id, bbox: r.prov.bbox })}
              onMouseEnter={() => setHovered(r.id)} onMouseLeave={() => setHovered(null)}>
              <td><button className="rd-link" onClick={() => setFocus({ id: r.id, bbox: r.prov.bbox })}>{r.pos}</button><small>{r.element_mark || r.parent_pos || r.group}</small></td>
              <td>{r.name}{r.prov?.source === 'ocr' && <small>OCR</small>}{r.prov?.source === 'llm' && <small>ИИ</small>}
                {hasNoteColumn && r.designation && <small>{r.designation}</small>}
                {r.group === 'Материалы' && <small>Справочно, без переноса в объёмы</small>}
                {r.uncertain && <span className="rd-pill rd-warning">Неопределённо</span>}</td>
              <td>{label(r.diameter_mm)}</td>
              <td>{r.qty != null ? `${r.qty} ${r.unit || ''}` : '—'}</td>
              <td>{hasNoteColumn ? label(r.note) : table.kind === 'spec_concrete' && r.volume_basis
                ? <>{label(r.volume_total_m3)}<small>{r.volume_basis === 'per_unit' ? `${r.qty} шт. × ${r.volume_unit_m3} м³` : 'Объём на всю позицию'}</small></>
                : label(r.volume_m3 ?? r.mass_total_kg)}</td>
              <td>{r.verified ? <span title="Проверено">✓</span> : reviewing && <button disabled={busy} onClick={(e) => {
                e.stopPropagation();
                task(async () => { await post(`${BASE}/items/${r.id}/verify`); await refresh(); });
              }}>Принять</button>}
                {reviewing && <button disabled={busy} onClick={(e) => { e.stopPropagation(); setEditing({ row: r }); }}>Правка</button>}
                {reviewing && <button disabled={busy} onClick={(e) => { e.stopPropagation(); deleteRow(r); }}>Удалить</button>}</td>
            </tr>)}</tbody>
          </table></div>}
          {!!table?.vrs.length && <div className="rd-table-scroll">
            <table className="rd-table" aria-label="Ведомость расхода стали">
              <caption>Ведомость расхода стали</caption>
              <thead><tr><th>Марка</th><th>Класс</th><th>Ø / итог</th><th>Масса, кг</th>{reviewing && <th>Правка</th>}</tr></thead>
              <tbody>{table.vrs.map((r) => <tr key={r.id} onMouseEnter={() => setHovered(markKey(r))} onMouseLeave={() => setHovered(null)}
                onClick={() => setFocus({ id: markKey(r), bbox: r.prov?.bbox })}>
                <td>{r.element_mark}</td><td>{r.subtotal_label === 'Всего' ? '—' : r.steel_class}</td>
                <td>{r.diameter_mm ?? r.subtotal_label}</td><td>{r.mass_kg}</td>
                {reviewing && <td><button disabled={busy} onClick={(e) => { e.stopPropagation(); setEditing({ row: r }); }}>Правка</button>
                  <button disabled={busy} onClick={(e) => { e.stopPropagation(); deleteRow(r, 'vrs'); }}>Удалить</button></td>}
              </tr>)}</tbody>
            </table>
          </div>}
          {!!table?.details.length && <div className="rd-table-scroll">
            <table className="rd-table">
              <thead><tr><th>Марка</th><th>Вариант</th><th>Параметры</th>{reviewing && <th>Правка</th>}</tr></thead>
              <tbody>{table.details.map((r) => <tr key={r.id} onClick={() => setFocus({ id: markKey(r), bbox: r.prov?.bbox })}>
                <td>{r.pos}</td><td>{r.variant_idx + 1}</td>
                <td>{Object.entries(r.params).map(([k, v]) => `${k}=${v}`).join(' · ')}{r.variable && ' · Неопределённо'}</td>
                {reviewing && <td><button disabled={busy} onClick={(e) => { e.stopPropagation(); setEditing({ row: r }); }}>Правка</button>
                  <button disabled={busy} onClick={(e) => { e.stopPropagation(); deleteRow(r, 'details'); }}>Удалить</button></td>}
              </tr>)}</tbody>
            </table>
          </div>}
          {table && !(table.rows.length || table.vrs.length || table.details.length) &&
            <p className="rd-empty">Нет извлечённых строк. Сверьте лист с изображением PDF и замечаниями выше.</p>}
          {table && reviewing && <div className="rd-table-footer">
            <span>Правки вносятся в проверяемую копию. Повторный анализ — только после изменения данных.</span>
            <button disabled={busy} onClick={() => setEditing({ row: null })}>{schedule ? 'Добавить строку' : 'Добавить позицию'}</button>
          </div>}
          {editing && (schedule
            ? <EditSchedule key={editing.row?.id || 'new'} kind={schedule} row={editing.row} busy={busy}
                onCancel={() => setEditing(null)} onSave={saveChanges} onError={setError} />
            : <EditRow key={editing.row?.id || 'new'} kind={table.kind} row={editing.row} busy={busy}
                onCancel={() => setEditing(null)} onSave={saveChanges} />)}
        </section>
      </div>}
    </>}
  </div>;
}
