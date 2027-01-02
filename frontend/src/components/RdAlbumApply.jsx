import React, { useEffect, useRef, useState } from 'react';
import { errText, get, post } from '../api';
import { hasWorkAssignment } from './rdWorkAssignments';
import LocationSelect from './LocationSelect';
import NetworkPlanPanel from './NetworkPlanPanel';

const INITIAL_OPTIONS = { concrete_work_id: '', rebar_work_id: '', replace_existing: false, restore_removed_works: false, work_bindings: {}, auxiliary_work_rules: {}, default_location_id: '', network_overrides: null };

function networkDraftFromPlan(net) {
  if (!net) return null;
  return {
    segments: [
      ...(net.segments || []).map((s) => ({
        id: s.segment_id || s.id || null, system: s.system || '',
        point_from: s.point_from || '', point_to: s.point_to || '',
        length_m: String(s.length_m ?? ''), needs_review: !!s.needs_review,
      })),
      // Сегменты без начала/конца показываем для дозаполнения — до ввода обеих точек в импорт не попадут.
      ...(net.unresolved_segments || []).map((s) => ({
        id: s.id || null, system: s.system || '',
        point_from: s.point_from || '', point_to: s.point_to || '',
        length_m: String(s.length_m ?? ''), needs_review: true,
      })),
    ],
    quantities: Object.fromEntries((net.work_items || [])
      .filter((w) => w.network_scope === 'system')
      .map((w) => [w.key, String(w.quantity)])),
  };
}

function NetworkPlanEditor({ draft, setDraft, dirty, systems, onRecalculate, busy }) {
  const systemCodes = Array.from(new Set([...(systems || []).map((s) => s.code), ...draft.segments.map((s) => s.system)].filter(Boolean)));
  const invalid = draft.segments.some((s) => {
    const pf = String(s.point_from).trim(), pt = String(s.point_to).trim();
    if (!pf && !pt) return false;
    return !String(s.system).trim() || !pf || !pt || !(Number(String(s.length_m).replace(',', '.')) > 0);
  });
  const sysItems = Object.entries(draft.quantities || {});
  const updateSeg = (idx, field, value) => {
    setDraft((cur) => ({ ...cur, segments: cur.segments.map((s, i) => (i === idx ? { ...s, [field]: value } : s)) }));
  };
  return <section className="rd-panel" style={{ margin: '12px 0', padding: 12, border: '1px solid #d0d7de', borderRadius: 8 }} aria-label="Наружные сети">
    <h3 style={{ marginTop: 0 }}>Наружные сети: участки, точки и объёмы</h3>
    <p className="small">Участки нарезаются между соседними контрольными точками (колодцами, точками подключения и углами поворотов для напорных сетей).
      Длины труб идут на участки, а суммарные объёмы по ведомости (песок, грунт, колодцы, футляры, бетон, мастика) — на систему целиком без деления по длине.</p>
    {dirty && <p role="status"><strong>Участки или объёмы изменены — нажмите «Пересчитать предпросмотр с правками» перед сохранением.</strong></p>}
    {!!draft.segments.some((s) => s.needs_review) && <p className="muted small">Позиции с пометкой «проверить» требуют сверки с профилем — вы можете поправить точки или длину прямо здесь.</p>}
    <div className="rd-table-scroll"><table className="rd-table">
      <thead><tr><th>Система</th><th>Точка начала</th><th>Точка конца</th><th>Длина, м</th><th></th></tr></thead>
      <tbody>{draft.segments.map((s, idx) => <tr key={idx}>
        <td><select value={s.system} disabled={busy} onChange={(e) => { updateSeg(idx, 'system', e.target.value); }}>
          {!systemCodes.includes(s.system) && <option value={s.system}>{s.system}</option>}
          {systemCodes.map((code) => <option key={code} value={code}>{code}</option>)}
        </select></td>
        <td><input type="text" value={s.point_from} disabled={busy} placeholder="К1.1"
          onChange={(e) => { updateSeg(idx, 'point_from', e.target.value); }} /></td>
        <td><input type="text" value={s.point_to} disabled={busy} placeholder="К1.2"
          onChange={(e) => { updateSeg(idx, 'point_to', e.target.value); }} /></td>
        <td><input type="text" inputMode="decimal" value={s.length_m} disabled={busy} style={{ width: 90 }}
          onChange={(e) => { updateSeg(idx, 'length_m', e.target.value); }} />
          {s.needs_review && <small style={{ display: 'block' }}>проверить</small>}</td>
        <td><button type="button" disabled={busy} onClick={() => setDraft((cur) => ({ ...cur, segments: cur.segments.filter((_, i) => i !== idx) }))}>Убрать</button></td>
      </tr>)}</tbody>
    </table></div>
    <div className="rd-actions" style={{ marginTop: 8 }}>
      <button type="button" disabled={busy} onClick={() => setDraft((cur) => ({ ...cur, segments: [...cur.segments, { id: null, system: systemCodes[0] || 'К1', point_from: '', point_to: '', length_m: '', needs_review: false }] }))}>+ Добавить участок</button>
      {invalid && <span>Заполните систему, начало и конец участка и длину больше 0 у каждого участка.</span>}
    </div>
    {!!sysItems.length && <details style={{ marginTop: 10 }} open>
      <summary>Суммарные объёмы по системам (не делятся на участки): {sysItems.length}</summary>
      <div className="rd-fields" style={{ marginTop: 8, display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(260px, 1fr))', gap: 8 }}>
        {sysItems.map(([key, val]) => {
          const label = key.replace(/^sys:/, '').replace(/:(\w+)$/, ' · ');
          return <label key={key} style={{ fontSize: 13 }}>{label}
            <input type="text" inputMode="decimal" value={val} disabled={busy}
              onChange={(e) => setDraft((cur) => ({ ...cur, quantities: { ...cur.quantities, [key]: e.target.value } }))} />
          </label>;
        })}
      </div>
    </details>}
    <div className="rd-actions" style={{ marginTop: 10 }}>
      <button type="button" className="rd-primary" disabled={busy || invalid} onClick={() => {
        const segments = draft.segments
          .filter((s) => String(s.point_from).trim() && String(s.point_to).trim())
          .map((s) => ({ id: s.id || null, system: s.system.trim(), point_from: s.point_from.trim(), point_to: s.point_to.trim(), length_m: Number(String(s.length_m).replace(',', '.')) }));
        const quantities = {};
        for (const [k, v] of Object.entries(draft.quantities || {})) {
          const n = Number(String(v).replace(',', '.'));
          if (Number.isFinite(n) && n >= 0) quantities[k] = n;
        }
        onRecalculate({ segments, quantities });
      }}>Пересчитать предпросмотр с правками</button>
    </div>
  </section>;
}
const ACTION = { create: 'Добавить', update: 'Обновить', skip: 'Оставить', remove: 'Удалить прежнюю позицию' };
const TAB = { constructions: 'Конструкции', materials: 'Материалы', works: 'Работы' };
const EXCLUDED = {
  uncertain: 'неопределённые позиции', assembly_detail: 'детали, уже учтённые в каркасах',
  missing_amount: 'нет количества', missing_material: 'не определён материал',
};

function AuxiliaryWorkForm({ sources, works, rules, onChange, onCreate, rowText, busy }) {
  const [sourceId, setSourceId] = useState('');
  const [workId, setWorkId] = useState('');
  const [factor, setFactor] = useState('1');
  const [name, setName] = useState('');
  const [manual, setManual] = useState({ quantity: '', reason: '' });
  const material = sources.find((row) => row.id === Number(sourceId));
  const candidates = works.filter((work) => work.auxiliary_available);
  const selected = candidates.find((work) => work.id === Number(workId));
  const needsManual = !!(material && selected && selected.auxiliary_unit !== material.unit);
  const validFactor = /^\d+(?:[.,]\d{1,6})?$/.test(factor) &&
    Number(factor.replace(',', '.')) > 0 && Number(factor.replace(',', '.')) <= 1_000_000;
  const value = { source_id: Number(sourceId), factor: factor.replace(',', '.') };
  const quantity = manual.quantity.trim().replace(',', '.');
  const validManual = /^\d+(?:\.\d{1,3})?$/.test(quantity) && +quantity > 0 && +quantity <= 1_000_000_000
    && !!manual.reason.trim();
  const estimate = (row, coefficient) => Number(row.qty) * Number(String(coefficient).replace(',', '.'));

  return <details className="rd-work-sources">
    <summary>Работы по вспомогательным материалам{Object.keys(rules).length > 0 && ` · расчётов: ${Object.keys(rules).length}`}</summary>
    <p>Выберите строку и вид работ из справочника. При совпадении единиц объём равен количеству материала, умноженному
      на коэффициент. Например, для двух слоёв укажите 0,5. Если единицы разные, укажите объём работы и основание.</p>
    {!!Object.keys(rules).length && <ul>{Object.entries(rules).map(([id, rule]) => {
      const row = sources.find((item) => item.id === rule.source_id);
      const work = works.find((item) => item.id === Number(id));
      return <li key={id}>
        <strong>{work?.name || `Вид работ №${id}`}</strong>
        {row ? ` · лист ${row.sheet}, поз. ${row.pos} · ${rule.manual
          ? `${rowText(rule.manual.quantity, work?.unit)} · ручной ввод`
          : `${rowText(row.qty, row.unit)} × ${rule.factor} = ${rowText(estimate(row, rule.factor), work?.unit || row.unit)}`}`
          : ' · источник недоступен'}
        {' '}<button type="button" disabled={busy || !row} onClick={() => {
          setSourceId(String(row.id)); setWorkId(id); setFactor(String(rule.factor ?? 1)); setName('');
          setManual(rule.manual || { quantity: '', reason: '' });
        }}>Изменить</button>
        {' '}<button type="button" disabled={busy} onClick={() => {
          const copy = { ...rules };
          delete copy[id];
          onChange(copy);
        }}>Убрать расчёт</button>
      </li>;
    })}</ul>}
    <div className="rd-fields">
      <label>Материал для расчёта
        <select value={sourceId} disabled={busy} onChange={(e) => {
          setSourceId(e.target.value); setWorkId(''); setFactor('1'); setName('');
          setManual({ quantity: '', reason: '' });
        }}>
          <option value="">Выберите строку ведомости</option>
          {sources.map((row) => <option key={row.id} value={row.id}>
            Лист {row.sheet}, поз. {row.pos} · {row.name} · {rowText(row.qty, row.unit)}
          </option>)}
        </select>
      </label>
      {material?.note && <small>Примечание в ведомости: {material.note}</small>}
      <label>Вид работ по материалу
        <select value={workId} disabled={busy || !material} onChange={(e) => {
          const id = Number(e.target.value);
          setWorkId(e.target.value);
          setManual({ quantity: '', reason: '' });
          if (candidates.some((work) => work.id === id && work.auxiliary_unit === material?.unit)
              && validFactor && (!rules[id] || rules[id].source_id !== material.id)) {
            onChange({ ...rules, [id]: value });
          }
        }}>
          <option value="">Выберите вид работ</option>
          {candidates.map((work) => <option key={work.id} value={work.id}>{work.name} · {work.unit}{work.is_shop ? ' · цех' : ''}</option>)}
        </select>
      </label>
      {needsManual ? <>
        <label>Объём работы, {selected?.unit}
          <input value={manual.quantity} inputMode="decimal" disabled={busy}
            onChange={(e) => setManual({ ...manual, quantity: e.target.value })} />
        </label>
        <label>Основание ручного ввода
          <input value={manual.reason} maxLength={300} disabled={busy}
            onChange={(e) => setManual({ ...manual, reason: e.target.value })} />
        </label>
      </> : <>
        <label>Коэффициент пересчёта
          <input value={factor} inputMode="decimal" disabled={busy || !material} onChange={(e) => setFactor(e.target.value)} />
        </label>
        {material && validFactor && <output>Расчёт: {rowText(material.qty, material.unit)} × {factor} = {rowText(estimate(material, factor), material.unit)}</output>}
      </>}
      <button type="button" disabled={busy || !selected || !(needsManual ? validManual : validFactor)}
        onClick={() => onChange({ ...rules, [selected.id]: needsManual
          ? { source_id: material.id, manual: { quantity, reason: manual.reason.trim() } } : value })}>
        {rules[workId] ? 'Обновить расчёт' : 'Добавить расчёт'}
      </button>
      {!needsManual && <><label>Название нового вида работ по материалу
        <input value={name} maxLength={255} disabled={busy || !material} onChange={(e) => setName(e.target.value)} />
      </label>
      <button type="button" disabled={busy || !material || !name.trim() || !validFactor}
        onClick={async () => {
          const work = await onCreate(material, name.trim(), value);
          if (work) { setWorkId(String(work.id)); setName(''); }
        }}>Создать вид работ и добавить расчёт</button></> }
    </div>
  </details>;
}

export default function RdAlbumApply({ album, revision, workTypes, onApplied, prioritizeUnassigned = false }) {
  const [options, setOptions] = useState(INITIAL_OPTIONS);
  const [data, setData] = useState(null);
  const [draft, setDraft] = useState(null);
  const [manualDrafts, setManualDrafts] = useState({});
  const [catalogNotice, setCatalogNotice] = useState('');
  const [preview, setPreview] = useState(null);
  const [netDraft, setNetDraft] = useState(null);
  const [netDirty, setNetDirty] = useState(false);
  const [tab, setTab] = useState('materials');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const resultSection = useRef(null);
  const [changed, setChanged] = useState(false);
  const [aiBusy, setAiBusy] = useState(false);
  const [aiNotice, setAiNotice] = useState('');
  const aiPollRef = useRef(null);

  useEffect(() => () => {
    if (aiPollRef.current) clearTimeout(aiPollRef.current);
  }, []);

  useEffect(() => {
    if (preview || error) resultSection.current?.scrollIntoView({ block: 'start' });
  }, [preview, error]);
  const endpoint = `/api/work-places/albums/${album.id}/rd-import/${revision.id}`;

  useEffect(() => {
    let active = true;
    get(`${endpoint}/work-options`).then((result) => {
      if (!active) return;
      setData(result);
      const { concrete_work_id, rebar_work_id, work_bindings } = result.options;
      setOptions((prev) => ({ ...prev, default_location_id: result.options.default_location_id || '' }));
      setManualDrafts(result.same_file ? result.options.manual_quantities || {} : {});
      setOptions({ ...INITIAL_OPTIONS, concrete_work_id: concrete_work_id || '', rebar_work_id: rebar_work_id || '',
        work_bindings: result.same_file ? work_bindings || {} : {},
        auxiliary_work_rules: result.same_file ? result.options.auxiliary_work_rules || {} : {} });
    }).catch((e) => { if (active) setError(errText(e)); });
    return () => { active = false; };
  }, [endpoint]);

  function bind(tableId, id, remove = false) {
    setOptions((current) => {
      const ids = current.work_bindings[tableId] || [];
      const next = remove ? ids.filter((workId) => workId !== id) : [...new Set([...ids, id])];
      return { ...current, work_bindings: { ...current.work_bindings, [tableId]: next } };
    });
    setPreview(null);
    setChanged(true);
  }

  function changeManual(tableId, field, value) {
    setManualDrafts((current) => ({ ...current, [tableId]: { ...current[tableId], [field]: value } }));
    setPreview(null);
    setChanged(true);
  }

  const manualValid = (value, source) => {
    const qty = Number(String(value?.quantity ?? '').replace(',', '.'));
    return Number.isFinite(qty) && qty > 0 && qty <= 1_000_000_000 &&
      (source?.unit === 'шт' ? Number.isSafeInteger(qty) : /^\d+(?:[.,]\d{1,3})?$/.test(String(value?.quantity))) &&
      !!value?.reason?.trim();
  };
  const manualValues = () => Object.fromEntries(Object.entries(manualDrafts)
    .filter(([id, value]) => manualValid(value, data?.sources.find((source) => source.id === Number(id))))
    .map(([id, value]) => [id, { quantity: String(value.quantity).replace(',', '.'), reason: value.reason.trim() }]));
  const unfinishedManual = Object.entries(manualDrafts).some(([id, value]) =>
    !manualValid(value, data?.sources.find((source) => source.id === Number(id))));

  async function createWork(source) {
    setBusy(true); setError(''); setCatalogNotice('');
    try {
      const work = await post(`${endpoint}/work-types`, { table_id: source.id, name: draft.name, counts_in_summary: draft.counts_in_summary,
        manual_quantity: manualValid(manualDrafts[source.id], source)
          ? manualValues()[source.id] : null });
      setData((current) => ({ ...current, works: [...current.works.filter((w) => w.id !== work.id), work],
        sources: current.sources.map((entry) => entry.unit === source.unit
          ? { ...entry, work_ids: [...new Set([...entry.work_ids, work.id])] } : entry) }));
      bind(source.id, work.id);
      setDraft(null);
      setCatalogNotice(work.created ? `В справочник добавлен вид работ «${work.name}».` : `Выбран вид работ «${work.name}» из справочника.`);
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  }

  async function createAuxiliaryWork(material, name, rule) {
    setBusy(true); setError(''); setCatalogNotice('');
    try {
      const work = await post(`${endpoint}/work-types`, {
        table_id: material.table_id, auxiliary_source_id: material.id, name,
      });
      setData((current) => ({
        ...current, works: [...current.works.filter((w) => w.id !== work.id), work],
      }));
      change('auxiliary_work_rules', { ...options.auxiliary_work_rules, [work.id]: rule });
      return work;
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
    return null;
  }

  function change(key, value) {
    setOptions((current) => ({ ...current, [key]: value }));
    setPreview(null);
    setChanged(true);
  }

  async function run(apply, networkOverride, optionsOverride) {
    setBusy(true); setError('');
    const base = optionsOverride || options;
    const nextNetOverride = networkOverride !== undefined ? networkOverride : (base.network_overrides || null);
    const values = { ...base, concrete_work_id: base.concrete_work_id || null,
      rebar_work_id: base.rebar_work_id || null, manual_quantities: manualValues(),
      default_location_id: base.default_location_id ? Number(base.default_location_id) : null,
      network_overrides: nextNetOverride };
    try {
      if (apply) {
        if (netDirty) {
          setError('Правки наружных сетей ещё не учтены в предпросмотре. Нажмите «Пересчитать предпросмотр с правками».');
          return;
        }
        const result = await post(`${endpoint}/apply`, { ...values, token: preview.token });
        setChanged(false);
        setPreview(null);
        onApplied?.(result);
      } else {
        const result = await post(`${endpoint}/preview`, values);
        setPreview(result);
        setOptions((cur) => ({ ...cur, network_overrides: nextNetOverride }));
        setNetDraft(networkDraftFromPlan(result.network));
        setNetDirty(false);
        setTab(prioritizeUnassigned || Object.keys(values.auxiliary_work_rules).length ||
          Object.values(values.work_bindings).some((ids) => ids.length) ? 'works' : 'materials');
      }
    } catch (e) {
      setError(errText(e));
      setPreview(null);
    } finally { setBusy(false); }
  }

  async function requestAiProposal() {
    if (aiBusy) return;
    setAiBusy(true); setError(''); setAiNotice('');
    const listUrl = `${endpoint.slice(0, endpoint.lastIndexOf('/'))}/ai-proposals`;
    try {
      const created = await post(`${endpoint}/ai-proposal`);
      setAiNotice(created.summary || 'ИИ-агент анализирует альбом. Это может занять несколько минут — окно можно не закрывать.');
      let attempts = 0;
      const poll = async () => {
        attempts += 1;
        try {
          const list = await get(listUrl);
          const found = (list || []).find((item) => item.id === created.id);
          if (found?.status === 'draft') {
            const suggested = found.suggested_options || {};
            const next = { ...options };
            for (const key of ['concrete_work_id', 'rebar_work_id', 'default_location_id']) {
              if (suggested[key] !== undefined && suggested[key] !== null) next[key] = suggested[key];
            }
            next.work_bindings = { ...(options.work_bindings || {}), ...(suggested.work_bindings || {}) };
            setOptions(next);
            setChanged(true);
            const notes = Array.isArray(found.notes) && found.notes.length ? ` Примечания: ${found.notes.join(' ')}` : '';
            setAiNotice(`${found.summary || 'Предложение ИИ применено в настройки (черновик).'}${notes}`);
            aiPollRef.current = null;
            setAiBusy(false);
            await run(false, undefined, next);
            return;
          }
          if (found?.status === 'failed') {
            aiPollRef.current = null;
            setAiBusy(false);
            setError(found.summary || 'ИИ-агент не смог подготовить предложение.');
            return;
          }
        } catch (e) {
          // временная ошибка опроса — продолжаем до лимита попыток
          if (attempts >= 100) {
            aiPollRef.current = null;
            setAiBusy(false);
            setError(errText(e));
            return;
          }
        }
        if (attempts >= 100) {
          aiPollRef.current = null;
          setAiBusy(false);
          setAiNotice('ИИ-агент всё ещё готовит предложение. Оно появится в черновиках — можно продолжить заполнение вручную.');
          return;
        }
        aiPollRef.current = setTimeout(poll, 12000);
      };
      aiPollRef.current = setTimeout(poll, 10000);
    } catch (e) {
      setAiBusy(false);
      setError(errText(e));
    }
  }

  const rowText = (value, unit) => value == null ? '—' : `${Number(value).toLocaleString('ru-RU', { maximumFractionDigits: 3 })} ${unit || ''}`;
  const rows = preview?.rows.filter((row) => row.kind === tab) || [];
  const rebar = (preview?.rows || []).filter((row) => row.kind === 'materials' && row.steel);
  const unassigned = (data?.sources || []).filter((source) => !hasWorkAssignment(source, options));
  const savedOptions = { ...data?.options, work_bindings: data?.same_file ? data.options.work_bindings || {} : {} };
  const orderedSources = prioritizeUnassigned
    ? [...(data?.sources || [])].sort((a, b) =>
      Number(hasWorkAssignment(a, savedOptions)) - Number(hasWorkAssignment(b, savedOptions)))
    : data?.sources || [];
  const rebarWrites = rebar.filter((row) => row.action === 'create' || row.action === 'update').length;
  const catalogWorks = [...new Map([...(data?.works || []), ...workTypes].map((work) => [work.id, work])).values()];
  return <section className="rd-panel rd-album" aria-label="Заполнение вкладок альбома">
    <header className="rd-panel-header">
      <div><strong>Сохранение в альбом {album.code}</strong>
        <small>Конструкции, материалы и объёмы работ по РД появятся в карточке альбома.</small></div>
    </header>
    <div className="rd-album-body">
      <div className="rd-actions rd-album-actions">
        <label><input type="checkbox" checked={options.replace_existing} disabled={busy}
          onChange={(e) => change('replace_existing', e.target.checked)} /> Обновить объёмы при совпадении позиций</label>
        {!!data?.options.removed_work_scopes?.length && <label>
          <input type="checkbox" checked={options.restore_removed_works} disabled={busy}
            onChange={(e) => change('restore_removed_works', e.target.checked)} />
          Разрешить восстановление удалённых работ из РД
        </label>}
        <button className="rd-primary" type="button" disabled={busy || aiBusy || !data || unfinishedManual} onClick={() => run(false)}>Проверить перенос</button>
        <button type="button" disabled={busy || aiBusy || !data} onClick={requestAiProposal}
          title="ИИ-агент сам предложит виды работ и место выполнения работ по ведомостям альбома и пересчитает предпросмотр (черновик)">
          {aiBusy ? 'ИИ подбирает работы и места…' : 'Заполнить с ИИ'}</button>
        {changed && <strong role="status">Изменения ещё не сохранены</strong>}
        {unfinishedManual && <span>Заполните объём и основание ручного ввода.</span>}
      </div>
      {(aiBusy || aiNotice) && <div className="rd-panel" style={{ margin: '8px 0', padding: '10px 12px' }}>
        <span role="status">{aiNotice}</span>
      </div>}

      <div className="rd-fields" style={{ marginBottom: 10 }}>
        <label style={{ display: 'block' }}>
          <span>{album.kind === 'КЖ'
            ? `Место выполнения работ по КЖ — этот альбом РД («${album.code}»). Дополнительную точку из справочника мест можно выбрать только при необходимости:`
            : 'Место по умолчанию для работ без привязки к конструкции (секция/зона, отметка, оси, участок сети):'}</span>
          <LocationSelect value={options.default_location_id}
            placeholder={album.kind === 'КЖ' ? 'По умолчанию — место альбома РД в Древе объекта' : undefined}
            onChange={(id) => change('default_location_id', id || '')} />
        </label>
      </div>
      <p>Арматура переносится во вкладку «Материалы» и в свод арматуры. Вид работы нужен только для заполнения вкладки «Работы».</p>
      {data && <>
        <p>Добавьте нужные виды работ к каждой спецификации. Один и тот же объём можно назначить
          отдельным работам, например изготовлению и монтажу.</p>
        {prioritizeUnassigned && <p role="status">
          Спецификаций без назначенного вида работ: {unassigned.length} из {data.sources.length}.
          {unassigned.length > 0 && ' При открытии списка такие спецификации показаны первыми.'}
        </p>}
        {!!data.auxiliary_sources?.length && <AuxiliaryWorkForm key={revision.id}
          sources={data.auxiliary_sources} works={data.works} rules={options.auxiliary_work_rules}
          onChange={(rules) => change('auxiliary_work_rules', rules)} onCreate={createAuxiliaryWork}
          rowText={rowText} busy={busy} />}
        <div className="rd-work-sources">
          {orderedSources.map((source) => {
            const selected = options.work_bindings[source.id] || [];
            const manual = manualDrafts[source.id];
            const ready = Number(source.quantity) > 0 || manualValid(manual, source);
            const amount = Number(source.quantity) > 0 ? source.quantity : manualValid(manual, source) ? manual.quantity : null;
            const candidates = data.works.filter((work) => source.work_ids.includes(work.id) && !selected.includes(work.id));
            const label = `Лист ${source.sheet_no} · ${source.title || source.label}`;
            return <details key={source.id}>
              <summary>{label} · {amount != null ? `${rowText(amount, source.unit)}${manualValid(manual, source) ? ' · ручной ввод' : ''}` : 'нет подтверждённого количества'}
                {selected.length > 0 && ` · работ: ${selected.length}`}
                {prioritizeUnassigned && !hasWorkAssignment(source, options) && ' · вид работ не назначен'}</summary>
              {source.manual_allowed && <>
                <p>Укажите объём работ по этой спецификации и источник данных.
                  Ввод используется для работ; материалы и состав изделия не пересчитываются.</p>
                <div className="rd-actions">
                  <label>Объём работ, {source.unit}
                    <input type="number" min={source.unit === 'шт' ? '1' : '0.001'} max="1000000000"
                      step={source.unit === 'шт' ? '1' : '0.001'} disabled={busy}
                      value={manual?.quantity ?? ''} onChange={(event) => changeManual(source.id, 'quantity', event.target.value)} />
                  </label>
                  <label>Источник или основание
                    <input type="text" maxLength={300} disabled={busy} value={manual?.reason ?? ''}
                      onChange={(event) => changeManual(source.id, 'reason', event.target.value)}
                      placeholder="Например: уточнённый чертёж" />
                  </label>
                  {manual && <button type="button" disabled={busy} onClick={() => {
                    setManualDrafts((current) => { const next = { ...current }; delete next[source.id]; return next; });
                    setOptions((current) => { const next = { ...current.work_bindings }; delete next[source.id];
                      return { ...current, work_bindings: next }; });
                    setPreview(null);
                    setChanged(true);
                  }}>Убрать ручной ввод и назначенные работы</button>}
                </div>
                {manual && !manualValid(manual, source) && <p>Укажите положительный объём и основание. Для штук допустимы только целые значения.</p>}
              </>}
              {ready ? <>
                {selected.length > 0 && <ul>{selected.map((id) => {
                  const work = data.works.find((item) => item.id === id);
                  const name = work?.name || `Вид работ №${id} недоступен`;
                  return <li key={id}>{name}{work?.is_concrete ? ' · факт в своде бетона' : work?.is_rebar ? ' · факт в своде арматуры' : ''} <button type="button" disabled={busy}
                    aria-label={`Убрать назначение: ${name}`} onClick={() => bind(source.id, id, true)}>Убрать</button></li>;
                })}</ul>}
                <div className="rd-actions">
                  <select aria-label={`Добавить вид работ: ${label}`} value="" disabled={busy || !candidates.length}
                    onChange={(event) => { if (event.target.value) bind(source.id, Number(event.target.value)); }}>
                    <option value="">{candidates.length ? 'Выбрать вид работ' : 'Нет доступных видов работ'}</option>
                    {candidates.map((work) => <option key={work.id} value={work.id}>{work.name} · {work.unit}{work.is_concrete ? ' · свод бетона' : work.is_rebar ? ' · свод арматуры' : ''}</option>)}
                  </select>
                  <button type="button" disabled={busy} onClick={() => setDraft({ id: source.id, name: '', counts_in_summary: false })}>Создать вид работ</button>
                </div>
                {draft?.id === source.id && <div className="rd-actions">
                  <input aria-label="Название нового вида работ" placeholder="Название нового вида работ" value={draft.name}
                    maxLength={255} disabled={busy} onChange={(event) => setDraft({ ...draft, name: event.target.value })} />
                  <span>{source.unit}</span>
                  {(source.kind === 'spec_concrete' || source.kind === 'spec_rebar') && <label>
                    <input type="checkbox" disabled={busy} checked={draft.counts_in_summary}
                      onChange={(event) => setDraft({ ...draft, counts_in_summary: event.target.checked })} />
                    {source.kind === 'spec_concrete' ? 'Учитывать факт в своде бетона' : 'Учитывать факт монтажа в своде арматуры'}
                  </label>}
                  {source.kind === 'spec_rebar' && draft.counts_in_summary &&
                    <small>Для учёта монтажа привяжите работу к конструкции.</small>}
                  <button type="button" disabled={busy || !draft.name.trim()} onClick={() => createWork(source)}>Добавить в справочник</button>
                  <button type="button" disabled={busy} onClick={() => setDraft(null)}>Отмена</button>
                </div>}
              </> : !source.manual_allowed && <p>Для работы нужно подтверждённое количество. Состав изделия, ВРС и эскизы не создают объём работ.</p>}
            </details>;
          })}
        </div>
        {(data.options.concrete_work_id || data.options.rebar_work_id) && <div className="rd-fields">
          {[['concrete', 'Бетон'], ['rebar', 'Арматура']].filter(([kind]) => data.options[`${kind}_work_id`])
            .map(([kind, title]) => {
              const eligibleWorks = catalogWorks.filter((work) => work[`is_${kind}`] && !work.is_shop);
              return <label key={kind}>{title}: прежнее назначение ко всем спецификациям
              <select value={options[`${kind}_work_id`]} disabled={busy} onChange={(e) => change(`${kind}_work_id`, e.target.value)}>
                <option value="">Снять общее назначение</option>
                {eligibleWorks.map((work) =>
                  <option key={work.id} value={work.id}>{work.name}</option>)}
                {!eligibleWorks.some((work) => work.id === +data.options[`${kind}_work_id`]) &&
                  <option value={data.options[`${kind}_work_id`]}>{data.works.find(
                    (work) => work.id === +data.options[`${kind}_work_id`])?.name || 'Ранее выбранный вид работ'}</option>}
              </select>
              </label>;
            })}
        </div>}
        {!data.same_file && (Object.keys(data.options.work_bindings || {}).length > 0 ||
          Object.keys(data.options.auxiliary_work_rules || {}).length > 0) &&
          <p>Это другая ревизия. Выберите виды работ для её спецификаций и сверьте изменения в предпросмотре.</p>}
      </>}
      {catalogNotice && <p role="status">{catalogNotice}</p>}
      <div ref={resultSection} className="rd-transfer-result">
      {error && <p className="rd-alert" role="alert">{error}</p>}
      {preview?.already_applied && <p role="status">Эта ревизия уже сохранена в альбоме с такими настройками.</p>}
      {preview && !preview.already_applied && <>
        {preview.network && netDraft && <NetworkPlanEditor draft={netDraft} systems={preview.network.systems}
          dirty={netDirty} busy={busy}
          setDraft={(next) => { setNetDraft(next); setNetDirty(true); }}
          onRecalculate={(overrides) => run(false, overrides)} />}
        {preview.network?.warnings?.length ? <ul className="rd-alert">{preview.network.warnings.map((w) => <li key={w}>{w}</li>)}</ul> : null}
        {!!preview.volume_reconciliation?.length && <section aria-label="Сверка объёмов бетона">
          <strong>Сверка с ведомостью</strong><p>Проверьте совпадение состава позиций.</p>
          {preview.volume_reconciliation.map((r) => <p key={r.label}>{r.label}: рассчитано {r.calculated} м³
            {r.reference != null && ` · ведомость, лист ${r.reference_sheet}: ${r.reference} м³`}
            {r.incomplete ? ` · не подтверждено позиций: ${r.incomplete}` : r.difference != null && ` · разница: ${r.difference} м³`}
            {r.multiple_tables && ' · несколько таблиц, требуется сверка состава'}</p>)}
        </section>}
        {!!preview.shop_positions?.length && <p>Штучных деталей из РД для отчёта прораба и журнала цеха: {preview.shop_positions.length}.</p>}
        {!!preview.classless_concrete && <p>Класс бетона не определён для {preview.classless_concrete} поз.: подтверждённый объём доступен в работах, материал потребуется уточнить.</p>}
        {!!rebar.length && <p role="status">Арматура: к добавлению или обновлению — {rebarWrites},
          без изменений — {rebar.length - rebarWrites}. Причины указаны во вкладке «Материалы» предпросмотра.</p>}
        <div className="rd-actions rd-album-actions">
          <button type="button" className="rd-primary" disabled={busy || !preview.can_apply}
            onClick={() => run(true)}>Подтвердить сохранение в альбом</button>
          <span>Сверьте объёмы и причины пропусков перед сохранением.</span>
        </div>
        {!!preview.work_warnings?.length && <ul className="rd-alert">{preview.work_warnings.map((warning) =>
          <li key={warning}>{warning}</li>)}</ul>}
        {tab === 'works' && !rows.length && <p>Нет строк работ для переноса. Проверьте назначения и объёмы спецификаций.</p>}
        <p>Добавить: {preview.counts.create || 0} · Обновить: {preview.counts.update || 0} · Оставить: {preview.counts.skip || 0}
          {preview.counts.remove > 0 && ` · Удалить прежние позиции: ${preview.counts.remove}`}</p>
        {!!Object.keys(preview.excluded).length && <p className="muted">Замечания к переносу: {Object.entries(preview.excluded)
          .map(([key, n]) => `${EXCLUDED[key] || key} — ${n}`).join('; ')}.</p>}
        {!!preview.issues.length && <ul className="rd-alert">{preview.issues.map((issue, i) => <li key={i}>{issue}</li>)}</ul>}
        <div className="rd-actions">
          {Object.entries(TAB).map(([key, title]) => <button key={key} className={tab === key ? 'rd-primary' : ''}
            type="button" onClick={() => setTab(key)} aria-pressed={tab === key}>{title} ({preview.rows.filter((r) => r.kind === key).length})</button>)}
        </div>
        {!!rows.length && <div className="rd-table-scroll"><table className="rd-table">
          <thead><tr><th>Позиция</th><th>Конструкция</th><th>Было</th><th>{tab === 'works' ? 'Объём работ по РД' : 'По РД'}</th><th>Действие</th></tr></thead>
          <tbody>{rows.map((r, i) => <tr key={i} className={r.excel_overlaps?.length ? 'album-plan-overlap' : undefined}>
            <td>{r.name}</td><td>{r.scope || 'Без привязки'}</td>
            <td>{tab === 'constructions' ? r.before || '—' : rowText(r.before?.quantity, r.unit)}</td>
            <td>{rowText(r.quantity, r.unit)}{r.note && tab === 'works' && <small>{r.note}</small>}</td>
            <td>{ACTION[r.action]}{r.reason && <small>{r.reason}</small>}
              {r.excel_overlaps?.map((row) => <small key={row.id}>
                Сверить с Excel: «{row.sheet}», строка {row.row_no} · {rowText(row.amount, r.family === 'rebar' ? 'кг' : 'м³')}
              </small>)}</td>
          </tr>)}</tbody>
        </table></div>}
      </>}
      </div>
    </div>
  </section>;
}
