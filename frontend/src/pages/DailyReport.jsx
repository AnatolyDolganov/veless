import { Translate } from '../i18n';
import CurrentWeather, { useCaptureReportWeather } from '../components/CurrentWeather';
import RollcallPdf from '../components/RollcallPdf';
import { RecordPages, StepNav, useMobileScreen, useMobileWorkflow } from '../components/mobileWorkflow';
/* Ежедневный отчёт прораба — главный экран этапа 1.
 *
 * Цикл: перекличка → работы за смену → техника → материалы → табель →
 * простая электронная подпись → отправка. Заполняется за несколько сессий:
 * всё сохраняется на сервере сразу, а без связи — в офлайн-очередь устройства.
 * После отправки данные за дату заморожены (409) до возврата офисом.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { del, download, get, isOffline, nf, openPrint, patch, post, errText, dt } from '../api';
import { useApp, useLoad, useToast } from '../store';
import { STATUS_KEYS, useI18n } from '../i18n';
import { CatalogTranslations, catalogText, useCatalogPack, useCatalogText } from '../catalogTranslations';
import { MobileWorkPicker } from '../components/MobileWorkPicker';
import { loadLocalRecentWorkIds, rememberLocalRecentWorkId } from '../workPicker';
import { useRefs, useWorkerSearch } from '../data';
import { constructionLabel, ConstructionCascader, ConstructionSelect } from "../components/AlbumConstructions";
import LocationSelect from "../components/LocationSelect";
import { CatalogReviewBadge, CatalogSelect } from "../components/Catalog";
import { WorkLocation, ReportWorkLocation, placeValue, useWorkLocations } from '../components/WorkLocation';
import { enqueue, listQueue } from '../offline/queue';
import { ShopDayPanel } from './ShopMyDay';
import ShopProductionDetails from '../components/ShopProductionDetails';
import { normalizePagePath } from '../pageAccess';
import {
  Area, Badge, Bar, Btn, Card, Check, DateInput, Empty, Field, Input, Loading,
  Modal, Notice, Num, PageHeader, Select, Table, cx,
} from '../components/ui';

const STATUSES = [
  { id: 'in_progress', title: 'В работе' }, { id: 'done', title: 'Выполнено' },
  { id: 'accepted', title: 'Принята' }, { id: 'rejected', title: 'Отклонена' },
];

const EMPTY_REBAR_SCOPE = { positions: [], materials: [] };
const rebarWeight = (row) => row.position_id
  ? Math.round(Number(row.count || 0) * Number(row.length || 0) * Number(row.weight_per_meter || 0) * 1000) / 1000
  : Number(row.weight || 0);

const rebarPositionLabel = (p, pos = "поз.", metre = "м") => [
  p.position_no && `${pos} ${p.position_no}`, p.element || p.construct,
  [p.diameter && `Ø${p.diameter}`, p.grade].filter(Boolean).join(' '),
  p.length != null && `${p.length} ${metre}`,
].filter(Boolean).join(' · ');

const newRebarRow = (p) => ({
  position_id: p.id, count: 1, length: p.length, weight_per_meter: p.weight_per_meter,
  title: [p.album_code, rebarPositionLabel(p)].filter(Boolean).join(' · '),
});

const STAGE_KEYS = {
  rollcall: 'report.rollcall', works: 'report.works', timesheet: 'report.timesheet',
  machinery: 'report.machinery', materials: 'report.materials', signed: 'stage.signed',
  submitted: 'stage.submitted', verified: 'status.verified', returned: 'status.returned',
};

/* ------------------------------------------------------------------ работа */
function MobileDisclosure({ title, summary, defaultOpen = false, onOpenChange, children }) {
  const [open, setOpen] = useState(defaultOpen);
  useEffect(() => { setOpen(defaultOpen); onOpenChange?.(defaultOpen); }, [defaultOpen]);
  return (
    <div className="mobile-disclosure">
      <button type="button" className="mobile-disclosure-toggle" aria-expanded={open}
        onClick={() => { const next = !open; setOpen(next); onOpenChange?.(next); }}>
        <span>{title}</span>
        <small>{summary ? `${summary} · ` : ''}{open ? 'скрыть' : 'открыть'}</small>
      </button>
      {open && <div className="mobile-disclosure-body">{children}</div>}
    </div>
  );
}

export function WorkItemModal({ open, onClose, onSave, saving = false, item, refs, brigade, reportId, locationTree, reportAlbumId, reportSiteId, reportPlaceLabel = '', serverRecentIds = [], shiftHours = 10, entries, catalogState, constructions, selectedRebar, mobileScroll = false, reportLocationId = '', networkPlanItems = [], networkLocations = [], onRefreshCatalog, onDelete }) {
  const { t, lang } = useI18n();
  const localize = useCatalogText();
  const mobileForm = useMobileWorkflow();
  const scrollForm = mobileForm || mobileScroll;
  const format = (value, digits) => new Intl.NumberFormat(lang, { maximumFractionDigits: digits }).format(value);
  const workName = item?.manual_name || localize('work', item?.work_type_id, item?.work_type);
  const empty = {
    work_type_id: '', mode: 'db', manual_name: '', manual_unit_id: '', construction_id: '', location_id: '', inherits_place: true, section_id: '', album_id: '', zone_id: '', volume: '',
    planned_volume: '', selected_plan_id: '',
    status: 'in_progress', is_hidden: false, hours: '',
    deviation_reason: '', description: '', workers: [], rebar_items: [],
  };
  const [f, setF] = useState(empty);
  const [catFilter, setCatFilter] = useState('');
  const [pq, setPq] = useState('');
  const [pfound, setPfound] = useState([]);
  const [loadedRebar, setLoadedRebar] = useState(null);
  const [localRecentIds, setLocalRecentIds] = useState(loadLocalRecentWorkIds);
  const [placeEditOpen, setPlaceEditOpen] = useState(false);
  const [customPlaceLabel, setCustomPlaceLabel] = useState('');
  const [rebarExpanded, setRebarExpanded] = useState(false);
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));
  useEffect(() => {
    if (!open) return;
    if (item) {
      setF({
        ...empty, inherits_place: item.inherits_place,
        construction_id: item.construction_id || '',
        location_id: item.location_id || '',
        mode: item.manual_name && !item.work_type_id ? 'manual' : 'db',
        manual_name: item.manual_name || '', manual_unit_id: item.manual_unit_id || '',
        work_type_id: item.work_type_id || '', section_id: item.section_id || '',
        album_id: item.album_id || '', zone_id: item.zone_id || '',
        volume: item.volume ?? '', planned_volume: item.planned_volume ?? '', selected_plan_id: '',
        status: item.status || 'in_progress', is_hidden: !!item.is_hidden,
        hours: item.hours ?? '', deviation_reason: item.deviation_reason || '',
        description: item.description || '',
        workers: (item.workers || []).map((w) => ({ worker_id: w.worker_id, hours: w.hours ?? 0 })),
        rebar_items: (item.rebar_items || []).map((r) => ({
          position_id: r.position_id, count: r.count, length: r.length, weight: r.weight,
          weight_per_meter: r.weight_per_meter, title: r.title || [r.album_code, r.element || r.construct, r.position_no && `поз. ${r.position_no}`, r.diameter && `Ø${r.diameter}`, r.grade].filter(Boolean).join(' · '),
        })).concat(selectedRebar && !item.rebar_items?.some((r) => r.position_id === selectedRebar.id)
          ? [newRebarRow(selectedRebar)] : []),
      });
    } else setF(empty);
    setPq(''); setPfound([]); setCatFilter('');
    setLocalRecentIds(loadLocalRecentWorkIds());
    setPlaceEditOpen(false);
    setCustomPlaceLabel(item?.location_label || item?.work_place_path || '');
    setRebarExpanded(!!item?.rebar_items?.length);
    // eslint-disable-next-line
  }, [open, item, selectedRebar]);

  const albumId = f.inherits_place ? reportAlbumId : (f.album_id || reportAlbumId);
  const manual = f.mode === 'manual';
  const fallbackUnits = useLoad(() => get('/api/refs/units', { limit: 200 }), [open, manual],
    { skip: !open || !manual || !!refs?.units?.length });
  const unitOptions = refs?.units?.length ? refs.units : (fallbackUnits.data?.items || []);
  const wt = !manual && entries.find((w) => w.id === Number(f.work_type_id));
  const workScopeIds = new Set((wt?.scopes || []).map((s) => Number(s.construction_id)).filter(Boolean));
  const scopes = constructions.filter((r) => !r.is_group
    && (albumId ? Number(r.album_id) === Number(albumId) : (!workScopeIds.size || workScopeIds.has(Number(r.id)))));
  const reqConstruction = manual ? false
    : (wt && wt.requires_construction != null ? !!wt.requires_construction : !!(item && item.construction_id));
  const scopeMissing = reqConstruction && !f.construction_id;
  const catChoices = Array.from(new Map(entries.filter((e) => e.category_id || e.category)
    .map((e) => [String(e.category_id || e.category), e.category_name || e.category])).entries());
  const visibleEntries = catFilter ? entries.filter((e) => String(e.category_id || e.category) === String(catFilter)) : entries;
  const rebarKg = f.rebar_items.reduce((sum, row) => sum + rebarWeight(row), 0);
  const rebarIncomplete = !manual && f.rebar_items.some((row) => row.position_id
    && !(Number(row.length) > 0 && Number(row.weight_per_meter) > 0));
  const showRebar = wt && (wt.is_rebar || (wt.category || '').toLowerCase().includes('арматур'));

  const rebarUrl = open && showRebar && f.construction_id && (!mobileForm || rebarExpanded)
    ? `/api/reports/${reportId}/constructions/${f.construction_id}/rebar` : null;
  const scopeRebar = rebarUrl && loadedRebar?.url === rebarUrl
    ? loadedRebar : { ...EMPTY_REBAR_SCOPE, loading: Boolean(rebarUrl) };

  useEffect(() => {
    if (!rebarUrl) return;
    let active = true;
    setLoadedRebar(null);
    get(rebarUrl)
      .then((data) => { if (active) setLoadedRebar({ ...data, url: rebarUrl }); })
      .catch(() => { if (active) setLoadedRebar({ ...EMPTY_REBAR_SCOPE, url: rebarUrl, error: true }); });
    return () => { active = false; };
  }, [rebarUrl]);

  useEffect(() => {
    if (!showRebar || f.construction_id || pq.trim().length < 2) { setPfound([]); return; }
    let active = true;
    const id = setTimeout(() => {
      get('/api/rebar/shop/positions-search', { q: pq.trim(), limit: 12 })
        .then((d) => { if (active) setPfound(d.items || []); }).catch(() => { if (active) setPfound([]); });
    }, 300);
    return () => { active = false; clearTimeout(id); };
  }, [pq, showRebar, f.construction_id]);

  const setWorker = (workerId, hours) => {
    const wid = Number(workerId);
    setF((p) => {
      const has = p.workers.find((w) => w.worker_id === wid);
      if (hours === '' || hours === null) return { ...p, workers: p.workers.filter((w) => w.worker_id !== wid) };
      if (has) return { ...p, workers: p.workers.map((w) => (w.worker_id === wid ? { ...w, hours } : w)) };
      return { ...p, workers: [...p.workers, { worker_id: wid, hours }] };
    });
  };

  const changeWorkerHours = (workerId, hours) => {
    const wid = Number(workerId);
    setF((p) => ({ ...p, workers: p.workers.map((w) => (w.worker_id === wid ? { ...w, hours } : w)) }));
  };

  const payload = () => {
    const num = (v) => (v === '' || v === null || v === undefined ? null : Number(v));
    return {
      construction_id: Number(f.construction_id) || null,
      location_id: f.location_id ? Number(f.location_id) : null,
      work_type_id: manual ? null : Number(f.work_type_id),
      manual_name: manual ? f.manual_name.trim() : null,
      manual_unit_id: manual ? Number(f.manual_unit_id) : null,
      inherits_place: f.inherits_place,
      section_id: f.section_id ? Number(f.section_id) : null,
      album_id: f.album_id ? Number(f.album_id) : null,
      zone_id: f.zone_id ? Number(f.zone_id) : null,
      volume: Number(f.volume || 0),
      ...(f.planned_volume !== '' && f.planned_volume !== null && f.planned_volume !== undefined
        ? { planned_volume: Number(f.planned_volume) } : {}),
      status: f.status,
      is_hidden: wt ? (wt.is_hidden ? true : f.is_hidden) : f.is_hidden,
      hours: num(f.hours),
      deviation_reason: f.deviation_reason.trim() || null,
      description: f.description.trim() || null,
      workers: f.workers.filter((w) => w.worker_id
        // баг-фикс: в работы попадают только сотрудники с явкой в перекличке
        && brigade.some((b) => Number(b.worker_id) === Number(w.worker_id)))
        .map((w) => ({ worker_id: w.worker_id, hours: w.hours === '' || w.hours == null ? 0 : Number(w.hours) })),
      clear_rebar_items: !!item?.rebar_items?.length && !f.rebar_items.length,
      rebar_items: (manual ? [] : f.rebar_items).map((r) => ({
        position_id: num(r.position_id), count: Number(r.count || 0),
        weight: r.position_id ? null : num(r.weight),
        length: r.length === '' || r.length === null ? null : Number(r.length),
        weight_per_meter: r.weight_per_meter === '' || r.weight_per_meter === null
          ? null : Number(r.weight_per_meter),
      })),
    };
  };

  // Позиции плана наружных сетей, доступные для выбранного места (участок + система над ним).
  const effectiveLocId = Number(f.inherits_place ? (reportLocationId || 0) : (f.location_id || 0));
  const netLocById = new Map(networkLocations.map((l) => [Number(l.id), l]));
  const subtreeIds = new Set(effectiveLocId ? [effectiveLocId] : []);
  let treeChanged = true;
  while (treeChanged) {
    treeChanged = false;
    for (const loc of networkLocations) {
      if (loc.parent_id && subtreeIds.has(Number(loc.parent_id)) && !subtreeIds.has(Number(loc.id))) {
        subtreeIds.add(Number(loc.id));
        treeChanged = true;
      }
    }
  }
  const netNode = netLocById.get(effectiveLocId) || null;
  const matchingPlans = netNode ? networkPlanItems.filter((p) =>
    (p.location_id && subtreeIds.has(Number(p.location_id)))
    || (p.scope === 'system' && netNode.system_label && p.system_label === netNode.system_label)) : [];
  const activePlan = manual ? null
    : (networkPlanItems.find((p) => String(p.id) === String(f.selected_plan_id))
      || (f.construction_id && networkPlanItems.find((p) => Number(p.work_type_id) === Number(f.work_type_id)
        && Number(p.construction_id) === Number(f.construction_id)))
      || (effectiveLocId && networkPlanItems.find((p) => Number(p.work_type_id) === Number(f.work_type_id)
        && Number(p.location_id) === effectiveLocId))
      || null);
  const planVal = activePlan ? Number(activePlan.planned_volume)
    : (f.planned_volume !== '' && f.planned_volume !== null ? Number(f.planned_volume) : null);
  const doneBefore = activePlan ? Number(activePlan.done_before || 0) : 0;
  const curVol = Number(f.volume || 0);
  const remBefore = planVal != null ? Math.round((planVal - doneBefore) * 1000) / 1000 : null;
  const overAmount = planVal != null ? Math.max(0, Math.round((doneBefore + curVol - planVal) * 1000) / 1000) : 0;
  const willOver = planVal != null && overAmount > 0.0005;
  const planUnit = activePlan?.unit || wt?.unit || '';

  const applyNetworkPlan = (planId) => {
    const p = networkPlanItems.find((row) => String(row.id) === String(planId));
    if (!p) { setF((cur) => ({ ...cur, selected_plan_id: '' })); return; }
    setF((cur) => ({
      ...cur, mode: 'db', selected_plan_id: String(p.id), work_type_id: String(p.work_type_id),
      construction_id: p.construction_id ? String(p.construction_id) : '',
      album_id: String(p.album_id), location_id: p.location_id ? String(p.location_id) : '',
      inherits_place: false, planned_volume: String(p.planned_volume),
    }));
  };

  const measures = (
    <div className="workflow-field-group">
      <Field label={`${t('fact.volume')}${showRebar && f.rebar_items.length ? ', кг' : wt?.unit ? `, ${localize('unit', wt.unit_id, wt.unit)}` : ''}`}>
        <Num value={f.volume} min="0" onChange={(e) => set('volume', e.target.value)} />
      </Field>
      {/* Статус и часы задаются сервером или рассчитываются из матрицы. */}
      <Field>
        <Check label={t('fact.hidden')} checked={!!f.is_hidden}
          onChange={(e) => set('is_hidden', e.target.checked)} />
      </Field>
    </div>
  );

  const chooseWorkType = (entry) => {
    const id = Number(entry.id);
    setLocalRecentIds(rememberLocalRecentWorkId(id));
    setF((p) => {
      const scopeIds = [...new Set((entry.scopes || []).map((s) => Number(s.construction_id)).filter(Boolean))];
      const keepScope = p.construction_id && scopeIds.includes(Number(p.construction_id));
      const autoScope = !keepScope && scopeIds.length === 1 ? scopeIds[0] : (keepScope ? Number(p.construction_id) : '');
      const cRow = constructions.find((c) => String(c.id) === String(autoScope));
      const effectiveLoc = Number(p.inherits_place ? (reportLocationId || 0) : (p.location_id || 0));
      const plan = matchingPlans.find((pl) => Number(pl.work_type_id) === id
        && ((autoScope && Number(pl.construction_id) === Number(autoScope))
          || (effectiveLoc && Number(pl.location_id) === effectiveLoc))) || null;
      return {
        ...p, mode: 'db', work_type_id: String(id),
        construction_id: autoScope ? String(autoScope) : '',
        location_id: p.location_id || cRow?.location_id || '',
        selected_plan_id: plan ? String(plan.id) : '',
        planned_volume: plan ? String(plan.planned_volume) : p.planned_volume,
      };
    });
  };

  if (mobileForm) {
    const placeLabel = f.inherits_place
      ? (reportPlaceLabel || t('place.inherit'))
      : (customPlaceLabel || (f.location_id ? `Место #${f.location_id}` : t('place.inherit')));
    const unassignedBrigade = brigade.filter((b) => !f.workers.some((w) => Number(w.worker_id) === Number(b.worker_id)));
    const scopePositions = (f.construction_id ? scopeRebar.positions : pfound).filter((p) =>
      [p.position_no, p.diameter, p.grade, p.element, p.construct].some((v) =>
        String(v || '').toLocaleLowerCase().includes(pq.trim().toLocaleLowerCase()))).slice(0, 8);
    return (
      <Modal mobileScroll open={open} onClose={onClose} wide
        title={item ? `Работа №${item.no}` : t('daily.newWork')}
        footer={(
          <>
            <Btn kind="ghost" onClick={onClose}>{t('common.cancel')}</Btn>
            <Btn kind="primary" busy={saving} disabled={scopeMissing || rebarIncomplete || !(manual ? f.manual_name.trim() && f.manual_unit_id : f.work_type_id)}
              onClick={() => onSave(payload())}>{t('common.save')}</Btn>
          </>
        )}>
        <div className="mobile-work-form">
          <div className="mobile-mode-switch btn-row">
            <Btn sm block kind={!manual ? 'primary' : 'ghost'} onClick={() => set('mode', 'db')}>{t('daily.fromDb')}</Btn>
            {!item?.work_type_id && <Btn sm block kind={manual ? 'primary' : 'ghost'} onClick={() => set('mode', 'manual')}>{t('daily.manual')}</Btn>}
          </div>
          {!manual && catalogState && (
            <div className="mobile-catalog-state">
              <CatalogAvailability state={catalogState} />
              {catalogState === 'error' && onRefreshCatalog && <Btn sm kind="ghost" onClick={() => onRefreshCatalog()}>Повторить загрузку базы</Btn>}
            </div>
          )}

          {manual ? (
            <>
              <Field label={t('daily.workName')}><Input maxLength={255} value={f.manual_name}
                placeholder="Какая работа выполнена за смену"
                onChange={(e) => set('manual_name', e.target.value)} /></Field>
              <Field label={t('daily.unit')}><Select value={f.manual_unit_id} placeholder={fallbackUnits.loading ? t('common.loading') : t('common.select')}
                options={unitOptions.map((u) => ({ ...u, name: localize('unit', u.id, u.name) }))} titleKey="name"
                onChange={(e) => set('manual_unit_id', e.target.value)} /></Field>
            </>
          ) : (
            <MobileWorkPicker entries={entries} albumId={albumId} scopeId={f.construction_id}
              value={f.work_type_id} currentLabel={workName} recentIds={[...localRecentIds, ...serverRecentIds]}
              onSelect={chooseWorkType} />
          )}

          <div className="mobile-volume-box">
            <Field label={`${t('fact.volume')} за смену${showRebar && f.rebar_items.length ? ', кг' : (manual ? '' : (wt?.unit ? `, ${localize('unit', wt.unit_id, wt.unit)}` : ''))}`}>
              <Num value={f.volume} min="0" placeholder="0" onChange={(e) => set('volume', e.target.value)} />
            </Field>
            {planVal != null && (
              <div className={`small muted mobile-plan-brief${willOver ? ' warn' : ''}`}>
                План: <b>{nf(planVal)} {planUnit}</b> · Остаток до смены: <b>{nf(Math.max(0, remBefore ?? 0))} {planUnit}</b>
              </div>
            )}
          </div>

          {matchingPlans.length > 0 && !manual && (
            <Field label="Работа из плана наружных сетей (подставит место и план)">
              <Select value={activePlan && matchingPlans.some((p) => p.id === activePlan.id) ? String(activePlan.id) : ''}
                placeholder="Не выбрана — обычный выбор из базы"
                onChange={(e) => applyNetworkPlan(e.target.value)}
                options={matchingPlans.map((p) => ({ id: String(p.id), title: `${p.label || p.system_label || ''} · ${p.work_name} (остаток ${nf(p.remaining)} ${p.unit || ''})` }))} />
            </Field>
          )}

          <div className="mobile-place-block">
            <div className="mobile-place-summary">
              <div>
                <small className="muted">Место выполнения</small>
                <b>{placeLabel}</b>
              </div>
              <Btn sm kind="ghost" type="button" onClick={() => setPlaceEditOpen((v) => !v)}>{placeEditOpen ? 'Готово' : 'Изменить'}</Btn>
            </div>
            {placeEditOpen && (
              <div className="mobile-place-editor">
                <Btn sm block kind={f.inherits_place ? 'primary' : 'ghost'} type="button" onClick={() => {
                  setCustomPlaceLabel('');
                  setF((p) => ({ ...p, inherits_place: true, location_id: '', section_id: '', album_id: '', zone_id: '' }));
                }}>Использовать место из шапки смены</Btn>
                <LocationSelect value={f.location_id} siteId={reportSiteId}
                  placeholder="Выбрать помещение, отметку или участок…"
                  onChange={(id, loc) => {
                    setCustomPlaceLabel(loc?.label || '');
                    setF((p) => ({
                      ...p, location_id: id || '', inherits_place: !id,
                      section_id: loc?.section_id || '', zone_id: loc?.zone_id || '',
                      album_id: id ? (p.album_id || reportAlbumId || '') : '',
                    }));
                  }} />
              </div>
            )}
          </div>

          {(reqConstruction || (!reqConstruction && placeEditOpen && scopes.length > 0)) && (
            <Field label={`${t('daily.construction')}${reqConstruction ? ' *' : ' (необязательно)'}`}>
              <Select value={f.construction_id} placeholder="Выберите марку конструкции"
                options={[...scopes].sort((a, b) => String(a.designation).localeCompare(String(b.designation), 'ru', { numeric: true }))
                  .map((r) => ({ id: r.id, name: `${r.designation}${r.name && r.name !== r.designation ? ` — ${String(r.name).slice(0, 32)}` : ''}` }))}
                titleKey="name" onChange={(e) => {
                  const row = scopes.find((r) => String(r.id) === String(e.target.value));
                  setF((p) => ({ ...p, construction_id: e.target.value, location_id: row?.location_id || p.location_id }));
                }} />
            </Field>
          )}
          {scopeMissing && <Notice kind="warn">Для этого вида работ нужно выбрать марку конструкции.</Notice>}

          {(showRebar || (!manual && f.rebar_items.length > 0)) && (
            <MobileDisclosure title={t('daily.rebarHeading')} summary={f.rebar_items.length ? `выбрано ${f.rebar_items.length}` : ''}
              defaultOpen={!!item?.rebar_items?.length} onOpenChange={setRebarExpanded}>
              {f.construction_id && (
                <>
                  {scopeRebar.loading && <div className="muted small">{t('common.loading')}</div>}
                  {scopeRebar.error && <Notice kind="err">{t('daily.rebarError')}</Notice>}
                  {!scopeRebar.loading && !scopeRebar.error && !scopeRebar.positions.length && <div className="muted small">{t('daily.rebarEmpty')}</div>}
                </>
              )}
              <Input value={pq} onChange={(e) => setPq(e.target.value)} placeholder={t('daily.rebarHint')} />
              <div className="mobile-rebar-suggestions">
                {scopePositions.map((p) => (
                  <button type="button" className="mobile-rebar-add" key={p.id} onClick={() => setF((s) => ({
                    ...s, rebar_items: s.rebar_items.some((r) => Number(r.position_id) === p.id)
                      ? s.rebar_items : [...s.rebar_items, newRebarRow(p)],
                  }))}>+ {rebarPositionLabel(p, t('daily.pos'), t('daily.m'))}</button>
                ))}
              </div>
              {f.rebar_items.map((r, i) => (
                <div className="mobile-rebar-selected" key={`${r.position_id}-${i}`}>
                  <div className="small"><b>{r.title || `${t('daily.pos')} #${r.position_id}`}</b><span className="muted"> · {format(rebarWeight(r), 2)} {t('daily.kg')}</span></div>
                  <div className="mobile-rebar-nums">
                    <Field label={t('daily.pieces')}><Num value={r.count} min="0" onChange={(e) => setF((s) => ({
                      ...s, rebar_items: s.rebar_items.map((x, j) => (j === i ? { ...x, count: e.target.value } : x)),
                    }))} /></Field>
                    <Field label={`${t('daily.length')}, ${t('daily.m')}`}><Num value={r.length ?? ''} min="0" onChange={(e) => setF((s) => ({
                      ...s, rebar_items: s.rebar_items.map((x, j) => (j === i ? { ...x, length: e.target.value } : x)),
                    }))} /></Field>
                    <Btn sm kind="ghost" onClick={() => setF((s) => ({
                      ...s, rebar_items: s.rebar_items.filter((x, j) => j !== i),
                      volume: s.rebar_items.length === 1 && s.volume === item?.volume ? '' : s.volume,
                    }))}>Убрать</Btn>
                  </div>
                </div>
              ))}
              {rebarIncomplete && <Notice kind="warn">{t('daily.rebarDimensions')}</Notice>}
              {!!f.rebar_items.length && <div className="small">{t('daily.rebarTotal')}: <b>{format(rebarKg, 3)} {t('daily.kg')}</b></div>}
            </MobileDisclosure>
          )}

          <MobileDisclosure title="Исполнители и примечание"
            summary={f.workers.length ? `исполнителей: ${f.workers.length}` : `${brigade.length} в перекличке`}
            defaultOpen={!!item?.workers?.length}>
            {brigade.length ? (
              <>
                {unassignedBrigade.length > 0 && (
                  <Select value="" placeholder="Добавить исполнителя из переклички" onChange={(e) => {
                    const id = Number(e.target.value);
                    if (id) setF((p) => ({ ...p, workers: [...p.workers, { worker_id: id, hours: shiftHours }] }));
                  }} options={unassignedBrigade.map((b) => ({ id: b.worker_id, title: b.full_name }))} />
                )}
                {f.workers.map((w) => {
                  const b = brigade.find((row) => Number(row.worker_id) === Number(w.worker_id));
                  return (
                    <div className="mobile-worker-row" key={w.worker_id}>
                      <span className="small">{b?.full_name || `#${w.worker_id}`}</span>
                      <Num value={w.hours} min="0" max={shiftHours * 2} aria-label={`Часы: ${b?.full_name || w.worker_id}`}
                        onChange={(e) => changeWorkerHours(w.worker_id, e.target.value)} />
                      <Btn sm kind="ghost" onClick={() => setF((p) => ({ ...p, workers: p.workers.filter((x) => x.worker_id !== w.worker_id) }))}>Убрать</Btn>
                    </div>
                  );
                })}
              </>
            ) : <div className="muted small">{t('daily.noBrigade')}</div>}
            <Field label={t('daily.description')}><Area value={f.description} rows={2} onChange={(e) => set('description', e.target.value)} /></Field>
            {!willOver && <Field label={t('daily.volumeNote')}><Area value={f.deviation_reason} rows={2} onChange={(e) => set('deviation_reason', e.target.value)} /></Field>}
            <Check label={t('fact.hidden')} checked={!!f.is_hidden} onChange={(e) => set('is_hidden', e.target.checked)} />
          </MobileDisclosure>

          {willOver && (
            <Field label="Причина превышения остатка плана">
              <Area value={f.deviation_reason} rows={2} onChange={(e) => set('deviation_reason', e.target.value)} />
            </Field>
          )}

          {item && !item.is_auto && onDelete && (
            <Btn kind="danger" block disabled={saving} onClick={async () => {
              if (!window.confirm(`Удалить работу «${workName}» из сменного отчёта?`)) return;
              await onDelete(item);
            }}>Удалить работу</Btn>
          )}
        </div>
      </Modal>
    );
  }

  return (
    <Modal steps={!mobileScroll} mobileScroll={mobileScroll} open={open} onClose={onClose} wide
      title={item ? t('daily.editWork', { no: item.no, name: workName }) : t('daily.newWork')}
      footer={(
        <>
          <Btn kind="ghost" onClick={onClose}>{t('common.cancel')}</Btn>
          <Btn kind="primary" busy={saving} disabled={scopeMissing || rebarIncomplete || !(manual ? f.manual_name.trim() && f.manual_unit_id : f.work_type_id)}
            onClick={() => onSave(payload())}>{t('common.save')}</Btn>
        </>
      )}>
      <div className="grid cols-3">
        <div className="field">
          <span>{t('fact.worktype')} *</span>
          <div className="btn-row">
            <Btn sm kind={!manual ? 'primary' : 'ghost'} onClick={() => set('mode', 'db')}>{t('daily.fromDb')}</Btn>
            {!item?.work_type_id && <Btn sm kind={manual ? 'primary' : 'ghost'}
              onClick={() => set('mode', 'manual')}>{t('daily.manual')}</Btn>}
          </div>
        </div>
        <Field label={t('fact.place')}>
          <WorkLocation hierarchical sharedTree={locationTree} currentIds={f.inherits_place ? null : f} value={f.inherits_place ? '' : placeValue(f)}
            currentPath={item?.work_place_path} placeholder={t('place.inherit')}
            onChange={(place, key) => setF((p) => ({ ...p, ...place, inherits_place: !key, construction_id:
              Number(p.inherits_place ? reportAlbumId : p.album_id) === Number(key ? place.album_id : reportAlbumId) ? p.construction_id : "" }))} />
        </Field>
        {!scrollForm && measures}
      </div>
      <Field label={f.location_id ? 'Место выполнения работ (из справочника мест)' : 'Место выполнения работ (помещение, отметка, участок сети)'}>
        <LocationSelect value={f.location_id} siteId={reportSiteId}
          onChange={(id) => setF((p) => ({ ...p, location_id: id || '', inherits_place: id ? false : p.inherits_place }))} />
      </Field>
      {networkPlanItems.length > 0 && !manual && (
        <Field label={matchingPlans.length ? `Позиция плана наружных сетей для места «${netNode?.label || ''}»` : 'Позиция плана наружных сетей'}>
          <Select value={activePlan && matchingPlans.some((p) => p.id === activePlan.id) ? String(activePlan.id) : ''}
            placeholder={netNode ? (matchingPlans.length ? 'Выберите работу участка/системы — место и план подставятся' : 'Для этого места плановых позиций не найдено') : 'Выберите участок сети выше или в шапке смены'}
            onChange={(e) => applyNetworkPlan(e.target.value)}
            options={matchingPlans.map((p) => ({ id: String(p.id), title: `${p.label || p.system_label || ''} · ${p.work_name} — план ${p.planned_volume} ${p.unit || ''} (остаток ${p.remaining})` }))} />
        </Field>
      )}
      {(scopes.length > 0 || reqConstruction) && (
        <ConstructionCascader label={t('daily.construction')} rows={scopes} value={f.construction_id}
          required={reqConstruction} allowEmpty={!reqConstruction}
          onChange={(id, row) => setF((p) => ({
            ...p, construction_id: id || '',
            location_id: row?.location_id ? row.location_id : p.location_id,
            album_id: !p.inherits_place && row?.album_id ? row.album_id : p.album_id,
          }))} />
      )}
      {scopeMissing && <Notice kind="warn">Для этого вида работ конструкция обязательна (категория с признаком «Требуется конструкция»). Выберите марку или измените место/вид работ.</Notice>}
      {!manual && catalogState && <CatalogAvailability state={catalogState} />}
      {manual ? <div className="grid cols-2" data-workflow-group>
        <Field label={t('daily.workName')}><Input maxLength={255} value={f.manual_name}
          onChange={(e) => set('manual_name', e.target.value)} /></Field>
        <Field label={t('daily.unit')}><Select value={f.manual_unit_id} placeholder={t('common.select')} options={refs.units.map((u) => ({ ...u, name: localize('unit', u.id, u.name) }))}
          titleKey="name" onChange={(e) => set('manual_unit_id', e.target.value)} /></Field>
        <Notice>{t('daily.reviewWork')}</Notice>
      </div> : <>
        {catChoices.length > 1 && <div className="btn-row" style={{ flexWrap: 'wrap', marginBottom: 6 }}>
          <Btn sm kind={!catFilter ? 'primary' : 'ghost'} type="button" onClick={() => setCatFilter('')}>Все категории</Btn>
          {catChoices.map(([cid, cname]) => (
            <Btn key={cid} sm kind={String(catFilter) === cid ? 'primary' : 'ghost'} type="button"
              onClick={() => setCatFilter(String(catFilter) === cid ? '' : cid)}>{cname}</Btn>
          ))}
        </div>}
        <CatalogSelect entries={visibleEntries} albumId={albumId} scopeId={f.construction_id}
          value={f.work_type_id} currentLabel={workName} translationKind="work" onChange={(e) => set('work_type_id', e.target.value)} />
      </>}
      {scrollForm && measures}
      {planVal != null && (
        <div className="card flat" style={{ marginBottom: 10, background: '#f6f8fa', borderLeft: `4px solid ${willOver ? '#d1242f' : '#1f6feb'}`, padding: 10 }}>
          <div><b>План: {nf(planVal)} {planUnit}</b> · Выполнено ранее: {nf(doneBefore)} · Остаток: {nf(Math.max(0, remBefore ?? 0))} {planUnit}</div>
          {activePlan?.label && <div className="tiny muted">{activePlan.label}{activePlan.scope === 'system' ? ' (суммарный объём системы)' : ''}</div>}
          {curVol > 0 && <div className="small">С учётом этого отчёта будет выполнено: {nf(Math.round((doneBefore + curVol) * 1000) / 1000)} {planUnit}</div>}
          {willOver && <Notice kind="warn">Превышен проектный остаток на {nf(overAmount)} {planUnit}. Сохранение не заблокировано (возможны допобъёмы по РГИ), но укажите причину отклонения в поле ниже.</Notice>}
        </div>
      )}
      <div style={willOver && !f.deviation_reason.trim() ? { border: '2px solid #d1242f', borderRadius: 8, padding: 6 } : undefined}>
        <Field label={willOver ? 'Причина отклонения от плана (укажите при превышении остатка)' : t('daily.volumeNote')}>
          <Area value={f.deviation_reason} onChange={(e) => set('deviation_reason', e.target.value)} />
        </Field>
      </div>
      <Field label={t('daily.description')}>
        <Area value={f.description} onChange={(e) => set('description', e.target.value)} />
      </Field>

      {(showRebar || (!manual && f.rebar_items.length > 0)) && (
        <div className="card flat" style={{ marginBottom: 12 }}>
          <h4 style={{ marginBottom: 6 }}>{t('daily.rebarHeading')}</h4>
          {f.construction_id && <>
            {scopeRebar.loading && <div className="muted small">{t('common.loading')}</div>}
            {scopeRebar.error && <Notice kind="err">{t('daily.rebarError')}</Notice>}
            {!scopeRebar.loading && !scopeRebar.error && !scopeRebar.positions.length && !scopeRebar.materials.length
              && <div className="muted small">{t('daily.rebarEmpty')}</div>}
            {!!scopeRebar.materials.length && <div className="small" style={{ marginBottom: 8 }}>
              <b>{t('daily.projectMaterials')}:</b> {scopeRebar.materials.map((m) => m.name).join(', ')}.
              {t('daily.enterMaterials')}
            </div>}
          </>}
          <Field label={f.construction_id ? t('daily.scopeSearch') : t('daily.rebarSearch')}>
            <Input value={pq} onChange={(e) => setPq(e.target.value)} placeholder={t('daily.rebarHint')} />
          </Field>
          {!!(f.construction_id ? scopeRebar.positions : pfound).length && (
            <div className="pill-list" style={{ marginBottom: 8 }}>
              <RecordPages label={t('daily.rebarHeading')} items={(f.construction_id ? scopeRebar.positions.filter((p) => [p.position_no, p.diameter, p.grade, p.element, p.construct].some(
                (v) => String(v || '').toLocaleLowerCase().includes(pq.trim().toLocaleLowerCase()))) : pfound)} render={(p) => (
                <button type="button" className="chip" key={p.id}
                  onClick={() => setF((s) => ({
                    ...s,
                    rebar_items: s.rebar_items.some((r) => Number(r.position_id) === p.id)
                      ? s.rebar_items
                      : [...s.rebar_items, newRebarRow(p)],
                  }))}>
                  + {rebarPositionLabel(p, t('daily.pos'), t('daily.m'))}
                </button>
              )} />
            </div>
          )}
          {f.construction_id && !scopeRebar.loading && !scopeRebar.error && f.rebar_items.some(
            (r) => r.position_id && !scopeRebar.positions.some((p) => p.id === Number(r.position_id))) &&
            <Notice kind="warn">{t('daily.outsideRebar')}</Notice>}
          <RecordPages list={mobileScroll} items={f.rebar_items} itemKey={(r) => r.position_id} label={t('daily.rebarHeading')} render={(r, i) => (
            <div className="row tight" key={`${r.position_id}-${i}`}>
              <div style={{ flex: 1, minWidth: 160 }} className="small">
                {r.title || (r.position_id ? `${t('daily.pos')} #${r.position_id}` : t('daily.weightOnly'))}
              </div>
              <Num disabled={!r.position_id} style={{ width: 80 }} value={r.count} title={t('daily.pieces')}
                onChange={(e) => setF((s) => ({
                  ...s,
                  rebar_items: s.rebar_items.map((x, j) => (j === i ? { ...x, count: e.target.value } : x)),
                }))} />
              <Num disabled={!r.position_id} style={{ width: 90 }} value={r.length ?? ''} title={`${t('daily.length')}, ${t('daily.m')}`}
                onChange={(e) => setF((s) => ({
                  ...s,
                  rebar_items: s.rebar_items.map((x, j) => (j === i ? { ...x, length: e.target.value } : x)),
                }))} />
              <Num disabled={!r.position_id} style={{ width: 100 }} value={r.weight_per_meter ?? ''} min="0" title={`${t('daily.kg')}/${t('daily.m')}`}
                onChange={(e) => setF((s) => ({
                  ...s,
                  rebar_items: s.rebar_items.map((x, j) => (j === i ? { ...x, weight_per_meter: e.target.value } : x)),
                }))} />
              <span className="small mono nowrap">
                = {format(rebarWeight(r), 3)} {t('daily.kg')}
              </span>
              <Btn sm kind="ghost" onClick={() => setF((s) => ({
                ...s, rebar_items: s.rebar_items.filter((x, j) => j !== i),
                volume: s.rebar_items.length === 1 && s.volume === item?.volume ? '' : s.volume,
              }))}>✕</Btn>
            </div>
          )} />
          {rebarIncomplete && <Notice kind="warn">{t('daily.rebarDimensions')}</Notice>}
          {!!f.rebar_items.length && (
            <div className="small muted" style={{ marginTop: 6 }}>
              {t('daily.rebarTotal')}: <b>{format(rebarKg, 3)} {t('daily.kg')}</b>.
            </div>
          )}
        </div>
      )}

      <div className="card flat">
        <h4 style={{ marginBottom: 6 }}>{t('fact.workers')}</h4>
        {!brigade.length && <div className="muted small">{t('daily.noBrigade')}</div>}
        <RecordPages list={mobileScroll} items={brigade} label={t('fact.workers')} render={(b) => {
          const w = f.workers.find((x) => Number(x.worker_id) === Number(b.worker_id));
          return (
            <div className="row tight" key={b.id}>
              <div style={{ flex: 1 }} className="small">
                {b.full_name} <span className="muted tiny">{b.speciality || b.position || ''}</span>
              </div>
              <Num style={{ width: 90 }} value={w ? w.hours : ''} placeholder={t('daily.hours')}
                onChange={(e) => setWorker(b.worker_id, e.target.value)} />
            </div>
          );
        }} />
      </div>
    </Modal>
  );
}

/* ----------------------------------------------------------------- техника */
function MachineryModal({ open, onClose, onSave, saving, item, refs }) {
  const { t } = useI18n();
  const empty = { machinery_id: '', hours_work: '', hours_idle: '', idle_reason: '', driver_id: '', note: '' };
  const [f, setF] = useState(empty);
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));
  useEffect(() => {
    if (!open) return;
    setF(item ? {
      machinery_id: item.machinery_id || '', hours_work: item.hours_work ?? '',
      hours_idle: item.hours_idle ?? '', idle_reason: item.idle_reason || '',
      driver_id: item.driver_id || '', note: item.note || '',
    } : empty);
    // eslint-disable-next-line
  }, [open, item]);
  return (
    <Modal mobileScroll open={open} onClose={onClose} title={t(item ? 'machinery.edit' : 'machinery.shift')} narrow
      footer={(
        <>
          <Btn kind="ghost" onClick={onClose}>{t('common.cancel')}</Btn>
          <Btn kind="primary" busy={saving} disabled={!f.machinery_id}
            onClick={() => onSave({
              machinery_id: Number(f.machinery_id),
              hours_work: Number(f.hours_work || 0), hours_idle: Number(f.hours_idle || 0),
              idle_reason: f.idle_reason.trim() || null,
              driver_id: f.driver_id ? Number(f.driver_id) : null,
              note: f.note.trim() || null,
            })}>{t('common.save')}</Btn>
        </>
      )}>
      <Field label={t('machinery.unit')}>
        <Select value={f.machinery_id} onChange={(e) => set('machinery_id', e.target.value)} placeholder={t('common.select')}>
          {refs.machinery.map((m) => (
            <option key={m.id} value={m.id}>{m.plate_number} · {m.model || ''} ({m.type || ''})</option>
          ))}
        </Select>
      </Field>
      <div className="workflow-field-group">
      <div className="grid cols-2">
        <Field label={t('machinery.workHours')}><Num value={f.hours_work} min="0" max="24" onChange={(e) => set('hours_work', e.target.value)} /></Field>
        <Field label={t('machinery.idleHours')}><Num value={f.hours_idle} min="0" max="24" onChange={(e) => set('hours_idle', e.target.value)} /></Field>
      </div>
      <Field label={t('machinery.idleReason')}><Input value={f.idle_reason} onChange={(e) => set('idle_reason', e.target.value)} /></Field>
      </div>
      <div className="workflow-field-group">
      <Field label={t('machinery.driver')}>
        <Select value={f.driver_id} onChange={(e) => set('driver_id', e.target.value)} placeholder="—">
          {refs.drivers.map((w) => <option key={w.id} value={w.id}>{w.full_name} · {w.speciality || w.position || ''}</option>)}
        </Select>
      </Field>
      <Field label={t('common.note')}><Input value={f.note} onChange={(e) => set('note', e.target.value)} /></Field>
      </div>
    </Modal>
  );
}

function CatalogAvailability({ state }) {
  const { t } = useI18n();
  if (state === 'loading') return <div className="small muted">{t('catalog.loading')}</div>;
  if (state === 'error') return <Notice kind="warn">{t('catalog.unavailable')}</Notice>;
  return null;
}

/* -------------------------------------------------------------- материалы */
function ConstructionRebarMaterials({ reportId, work, onOpenRebar }) {
  const [selected, setSelected] = useState('');
  const { data, loading, error } = useLoad(
    () => get(`/api/reports/${reportId}/constructions/${work.construction_id}/rebar`),
    [reportId, work.construction_id],
  );
  const positions = data?.positions || [];
  const position = positions.find((row) => row.id === Number(selected));
  if (loading) return <div className="small muted">Загрузка спецификации арматуры…</div>;
  if (error) return <Notice kind="warn">Не удалось загрузить спецификацию арматуры.</Notice>;
  if (!positions.length) return <div className="small muted">В спецификации конструкции нет арматурных позиций.</div>;
  return <div className="card flat">
    <Field label="Арматура и детали по спецификации">
      <Select value={selected} onChange={(e) => setSelected(e.target.value)} placeholder="Выберите позицию…">
        {positions.map((row) => <option key={row.id} value={row.id}>
          {rebarPositionLabel(row)}{work.rebar_items?.some((r) => r.position_id === row.id) ? ' (есть в работе)' : ''}
        </option>)}
      </Select>
    </Field>
    <Btn sm disabled={!position} onClick={() => onOpenRebar(work, position)}>Указать монтаж позиции</Btn>
    <div className="small muted">Количество и вес позиции сохраняются в связанной работе и показываются в материалах.</div>
  </div>;
}

function MaterialModal({ open, onClose, onSave, saving, refs, items, entries, reportAlbumId, reportId, catalogState, constructions, onOpenRebar }) {
  const { t } = useI18n();
  const empty = { material_id: '', construction_id: '', location_id: '', manual_name: '', mode: 'db', quantity: '', unit_id: '', work_item_id: '', note: '' };
  const [f, setF] = useState(empty);
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));
  useEffect(() => { if (open) setF(empty); /* eslint-disable-next-line */ }, [open]);
  const mat = entries.find((m) => m.id === Number(f.material_id));
  const linkedWork = items.find((item) => item.id === Number(f.work_item_id));
  const albumId = linkedWork ? linkedWork.album_id : reportAlbumId;
  const scopes = constructions.filter((r) => r.album_id === Number(albumId) && (
    !linkedWork?.construction_id || r.id === linkedWork.construction_id
    || r.member_ids.includes(linkedWork.construction_id)
  ));
  const scope = f.construction_id || linkedWork?.construction_id || '';
  const showSpecification = linkedWork?.construction_id && !linkedWork.is_auto && !linkedWork.is_shop
    && (linkedWork.is_rebar || /арматур/i.test(linkedWork.work_type || ''));
  const manualName = f.manual_name.trim();
  const canSave = (!scopes.length || !!scope || (linkedWork && !linkedWork.construction_id)) && (f.mode === 'db' ? !!f.material_id : !!manualName && !!f.unit_id);
  const matLocationId = f.location_id || linkedWork?.location_id || '';
  return (
    <Modal mobileScroll open={open} onClose={onClose} title={t('material.shift')} narrow
      footer={(
        <>
          <Btn kind="ghost" onClick={onClose}>{t('common.cancel')}</Btn>
          <Btn kind="primary" busy={saving} disabled={!canSave}
            onClick={() => onSave({
              construction_id: Number(scope) || null,
              location_id: matLocationId ? Number(matLocationId) : null,
              material_id: f.mode === 'db' ? Number(f.material_id) : null,
              manual_name: f.mode === 'manual' ? manualName : null,
              quantity: Number(f.quantity || 0),
              unit_id: f.unit_id ? Number(f.unit_id) : (mat && mat.unit_id) || null,
              work_item_id: f.work_item_id ? Number(f.work_item_id) : null,
              note: f.note.trim() || null,
            })}>{t('common.save')}</Btn>
        </>
      )}>
      <Field label={t('material.linkWork')}>
        <Select value={f.work_item_id} onChange={(e) => setF((p) => ({ ...p, work_item_id: e.target.value, construction_id: '', material_id: '', unit_id: '' }))} placeholder="—">
          {(items || []).map((it) => <option key={it.id} value={it.id}>№{it.no} {it.work_type}</option>)}
        </Select>
      </Field>
      {scopes.length > 0 && <ConstructionSelect label={scope ? t('daily.construction') : 'Конструкция (необязательно)'} rows={scopes} value={scope}
        onChange={(value) => setF((p) => ({ ...p, construction_id: value, material_id: '', unit_id: '' }))} allowEmpty={!!linkedWork && !linkedWork.construction_id} />}
      <Field label="Место расхода материала (необязательно)">
        <LocationSelect value={matLocationId} onChange={(id) => set('location_id', id || '')} />
      </Field>

      {showSpecification && f.mode === 'db' && <ConstructionRebarMaterials key={linkedWork.id}
        reportId={reportId} work={linkedWork} onOpenRebar={onOpenRebar} />}
      <div className="field">
          <span>{t('material.source')}</span>
        <div className="btn-row">
          <Btn sm kind={f.mode === 'db' ? 'primary' : 'ghost'} onClick={() => set('mode', 'db')}>{t('material.fromCatalog')}</Btn>
          <Btn sm kind={f.mode === 'manual' ? 'primary' : 'ghost'} onClick={() => set('mode', 'manual')}>{t('daily.manual')}</Btn>
        </div>
      </div>
      {f.mode === 'db' ? (
        <>{catalogState && <CatalogAvailability state={catalogState} />}<CatalogSelect key={`${albumId}:${scope}`} entries={entries} albumId={albumId} scopeId={scope}
          value={f.material_id} onChange={(e) => setF((prev) => ({ ...prev, material_id: e.target.value, unit_id: '' }))} /></>
      ) : (
        <Field label={t('material.name')}>
          <Input value={f.manual_name} onChange={(e) => set('manual_name', e.target.value)}
            placeholder={t('material.example')} />
        </Field>
      )}
      {!entries.length && f.mode === 'db' && (
        <Notice kind="warn">{t('material.emptyCatalog')}</Notice>
      )}
      {f.mode === 'manual' && (
        <Notice kind="info">{t('material.manualReview')}</Notice>
      )}
      <div className="grid cols-2">
        <Field label={t('material.quantity')}><Num value={f.quantity} min="0" onChange={(e) => set('quantity', e.target.value)} /></Field>
        <Field label={t('daily.unit')}>
          <Select value={f.unit_id} onChange={(e) => set('unit_id', e.target.value)} placeholder={mat ? (mat.unit || '—') : '—'}>
            {refs.units.map((u) => <option key={u.id} value={u.id}>{u.name}</option>)}
          </Select>
        </Field>
      </div>
      <Field label={t('common.note')}><Input value={f.note} onChange={(e) => set('note', e.target.value)} /></Field>
    </Modal>
  );
}

function RollcallCopyDialog({ message, reportId, reportDate, shift, onClose }) {
  const { t } = useI18n();
  const textArea = useRef(null);
  const [status, setStatus] = useState('');
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(message);
      setStatus(t('rollcall.copied'));
    } catch {
      textArea.current?.focus();
      textArea.current?.select();
      setStatus(t('rollcall.copyManually'));
    }
  };

  return (
    <Modal mobileScroll open onClose={onClose} title={t('rollcall.saved')} closeLabel={t('common.close')}
      footer={<Btn kind="primary" onClick={copy}>{t('rollcall.copyMessage')}</Btn>}>
      <p>{t('rollcall.pasteInMax')}</p>
      <label className="field">
        <span>{t('rollcall.message')}</span>
        <textarea ref={textArea} value={message} readOnly rows={9} />
      </label>
      <p className="small" role="status">{status}</p>
      <RollcallPdf reportId={reportId} reportDate={reportDate} shift={shift} />
    </Modal>
  );
}

/* ---------------------------------------------------------------- страница */
export default function DailyReport({ shopWorkflow = false }) {
  const app = useApp();
  const isReinforcement = app.role === 'reinforcement';
  const mobile = useMobileWorkflow();
  const mobileScreen = useMobileScreen();
  const { toast } = useToast();
  const { t } = useI18n();
  const [sp, setSp] = useSearchParams();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const requestedDate = sp.get('date') || '';
  const initialDate = /^\d{4}-\d{2}-\d{2}$/.test(requestedDate) ? requestedDate : '';
  const [localDate, setLocalDate] = useState(initialDate);
  const [localShift, setLocalShift] = useState(sp.get('shift') === 'night' ? 'night' : 'day');
  const date = shopWorkflow ? initialDate : localDate;
  const shift = shopWorkflow ? (sp.get('shift') === 'night' ? 'night' : 'day') : localShift;
  const setPeriod = (field, value) => {
    const params = new URLSearchParams(sp);
    if (value) params.set(field, value);
    else params.delete(field);
    setSp(params);
  };
  const [data, setData] = useState(null);
  const onWeatherCaptured = useCallback((id, met_weather) => {
    setData((previous) => previous?.id === id ? { ...previous, met_weather } : previous);
  }, []);
  useCaptureReportWeather(data, app.can.foreman && !data?.office_view, onWeatherCaptured);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [silentSaving, setSilentSaving] = useState(false);
  const pendingSilentSave = useRef(null);
  const [workModal, setWorkModal] = useState(null);   // null | {item?}
  const [machModal, setMachModal] = useState(null);
  const [matModal, setMatModal] = useState(false);
  // На телефоне 16 глобальных справочников не нужны, пока не открыта техника или материалы.
  const { refs: refsRaw } = useRefs(!mobile || !!(machModal || matModal));
  const [signModal, setSignModal] = useState(false);
  const [replyDraft, setReplyDraft] = useState(null);
  const [replyBusy, setReplyBusy] = useState(false);
  const [replySaving, setReplySaving] = useState(false);
  const [signName, setSignName] = useState('');
  const [signNote, setSignNote] = useState('');
  const [returnReason, setReturnReason] = useState('');
  const [returnOpen, setReturnOpen] = useState(false);
  /* Вкладка «Смена и погода» убрана из системы: прямые ссылки tab=weather
   * ведут на «Перекличку», вкладка по умолчанию — тоже она. */
  const TABS = ['rollcall', 'works', 'machinery', 'materials', 'timesheet', 'sign'];
  const requested = sp.get('tab');
  const initialTab = (requested && requested !== 'weather' && !(isReinforcement && requested === 'materials') && TABS.includes(requested))
    ? requested : 'rollcall';
  const [localTab, setLocalTab] = useState(initialTab);
  const tab = shopWorkflow ? (normalizePagePath(pathname) === '/shop/my-day' ? 'works' : initialTab) : localTab;
  const [localStep, setLocalStep] = useState(null);
  const mobileStep = mobile && localStep ? localStep : tab;
  useEffect(() => {
    if (!requested || requested !== initialTab) return;
    setLocalStep(null);
    if (!shopWorkflow) setLocalTab(initialTab);
  }, [requested, initialTab, shopWorkflow]);
  const shopTitle = t('nav.shopday');
  const worksTitle = shopWorkflow ? shopTitle : t('report.works');
  const setTab = (next) => {
    if (!shopWorkflow) { setLocalTab(next); return; }
    const params = new URLSearchParams({ date: date || data.report_date, shift });
    if (next !== 'works') params.set('tab', next);
    navigate({ pathname: next === 'works' ? '/shop/my-day' : '/daily-report', search: params.toString() });
  };
  const [hoursDraft, setHoursDraft] = useState({});
  const [pickerOpen, setPickerOpen] = useState(false);
  const [frontDraft, setFrontDraft] = useState('');
  const [rollcallMessage, setRollcallMessage] = useState(null);
  const search = useWorkerSearch(2);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const d = await get('/api/daily-report', { on_date: date, shift, auto_weather: false });
      setData(d);
      if (!shopWorkflow && !date && d.report_date) setLocalDate(d.report_date);
      setError(null);
      setHoursDraft({});
    } catch (e) { setError(e); } finally { setLoading(false); }
  }, [date, shift, app.can.foreman, shopWorkflow]);

  useEffect(() => { load(); }, [load]);

  const [drivers, setDrivers] = useState([]);
  const refs = useMemo(() => (refsRaw ? { ...refsRaw, drivers } : null), [refsRaw, drivers]);

  /* водители/машинисты — короткий список для выбора машиниста */
  useEffect(() => {
    if (!refsRaw || (mobile && !machModal)) return;
    get('/api/refs/workers', { limit: 1500, active: true }).then((d) => {
      const items = d.items || [];
      const isDriver = (w) => /машинист|водитель|крановщик|тракторист|экскаваторщик/i
        .test(`${w.position || ''} ${w.speciality || ''}`);
      const found = items.filter(isDriver);
      setDrivers(found.length ? found : items.slice(0, 60));
    }).catch(() => setDrivers([]));
  }, [refsRaw, mobile, machModal]);

  const locationTree = useWorkLocations(data?.site_id, !data || data.office_view === true
    || (mobile && mobileStep !== 'place' && mobileStep !== 'rollcall'));
  const rid = data && data.id;
  useEffect(() => {
    setFrontDraft(data?.rollcall_front || '');
    pendingSilentSave.current = null;
    setSilentSaving(false);
  }, [rid]);
  const pack = useCatalogPack(rid);
  const localize = (kind, id, source) => catalogText(pack, kind, id, source);
  const reportCatalog = useLoad(() => get(`/api/reports/${rid}/catalog`), [rid], { skip: !rid });
  const forReport = reportCatalog.data?.report_id === rid ? reportCatalog.data : null;
  const common = (rows) => (rows || []).filter((row) => !row.catalog_only && !row.is_shop && row.is_active !== false)
    .map((row) => ({ ...row, album_ids: [], on_site: false }));
  const catalogState = !forReport ? (reportCatalog.loading ? 'loading' : reportCatalog.error ? 'error' : null) : null;
  /* норматив смены в часах: сервер отдаёт shift_hours (SHIFT_HOURS, по умолчанию
   * 10 ч) — система помнит его и применяет в расчётах без колонок переклички */
  const shiftHours = Number((data && data.shift_hours) || 10);
  const rollcallTime = (value) => {
    if (!value) return t('common.no');
    const instant = new Date(/(?:Z|[+-]\d\d:\d\d)$/i.test(value) ? value : `${value}Z`);
    return Number.isNaN(instant.getTime()) ? value : instant.toLocaleString('ru-RU', {
      timeZone: data.rollcall_timezone, day: '2-digit', month: '2-digit', year: 'numeric',
      hour: '2-digit', minute: '2-digit',
    });
  };

  /* Единая точка записи: онлайн — сразу на сервер, офлайн — в очередь устройства. */
  const send = useCallback(async (op) => {
    setBusy(true);
    try {
      if (isOffline()) {
        if (op.path.endsWith('/submit')) {
          toast(t('rollcall.copyOnline'), 'warn');
          return false;
        }
        await enqueue(op);
        app.refreshQueue();
        if (!op.silent) toast('Нет связи — сохранено в офлайн-очередь, уйдёт на сервер автоматически', 'warn', 6000);
        return true;
      }
      let res;
      if (op.method === 'DELETE') res = await del(op.path);
      else if (op.method === 'PATCH') res = await patch(op.path, op.body);
      else res = await post(op.path, op.body);
      if (res && res.id && res.stages) setData(res);
      else await load();
      if (!op.silent) toast(op.okText || 'Сохранено', 'ok');
      return true;
    } catch (e) {
      toast(errText(e), 'err', 8000);
      if (e && e.status === 409) await load();
      return false;
    } finally { setBusy(false); }
  }, [app, load, t, toast]);

  // Keep section navigation available while a field saves on blur, and wait
  // for that save before leaving the section.
  const saveSilently = (op) => {
    setSilentSaving(true);
    const save = { op, pending: send(op), failed: false };
    pendingSilentSave.current = save;
    save.pending.finally(() => {
      if (pendingSilentSave.current === save) setSilentSaving(false);
    });
    return save;
  };
  const clearPendingField = (field) => {
    if (pendingSilentSave.current?.op.body && field in pendingSilentSave.current.op.body) {
      pendingSilentSave.current = null;
    }
  };

  const copyYesterday = async () => {
    if (isOffline()) { toast(t('rollcall.copyOnline'), 'warn'); return; }
    setBusy(true);
    try {
      const result = await post(`/api/reports/${rid}/rollcall/copy-yesterday`, { draft_only: true });
      const { added, present, inactive } = result.copy_yesterday;
      await load();
      const message = added ? t('rollcall.copyAdded', { count: added })
        : present ? t('rollcall.copyNoneNew') : t('rollcall.copyEmpty');
      toast(inactive ? `${message} ${t('rollcall.copyInactive', { count: inactive })}` : message,
        added ? 'ok' : 'warn', 8000);
    } catch (e) {
      toast(e.status === 0 ? t('rollcall.copyOnline') : errText(e), 'err', 8000);
      if (e.status === 409) await load();
    } finally { setBusy(false); }
  };

  const confirmRollcall = async () => {
    if (isOffline()) { toast(t('rollcall.copyOnline'), 'warn'); return; }
    if ((await listQueue()).length) { toast(t('rollcall.pendingQueue'), 'warn', 8000); return; }
    setBusy(true);
    try {
      const result = await post(`/api/reports/${rid}/rollcall/confirm`, isReinforcement ? {} : { front: frontDraft });
      if (result.rollcall_message) {
        setRollcallMessage({ id: result.id, text: result.rollcall_message, date: result.report_date, shift: result.shift });
      } else {
        toast(t('rollcall.confirmed'), 'ok');
      }
      await load();
      if (shopWorkflow && !mobile && !result.rollcall_message) setTab('works');
    } catch (e) {
      toast(e.status === 0 ? t('rollcall.copyOnline') : errText(e), 'err', 8000);
    } finally { setBusy(false); }
  };

  const rollcallCopyDialog = rollcallMessage && rollcallMessage.id === rid && (
    <RollcallCopyDialog message={rollcallMessage.text} reportId={rid} reportDate={rollcallMessage.date} shift={rollcallMessage.shift} onClose={() => {
      setRollcallMessage(null);
      if (shopWorkflow && !mobile) setTab('works');
    }} />
  );
  if (loading) return <Loading text={t('common.loading')} />;
  if (error) return <><Notice kind="err">{errText(error)}</Notice>{rollcallCopyDialog}</>;
  if (!data) return null;

  if (data.office_view) {
    return (
      <div>
        <PageHeader title="Ежедневный отчёт" subtitle="Офисный режим" />
        <Notice kind="warn">
          {data.message}. Выберите отчёт прораба для проверки.
        </Notice>
        <Card title={`Отчёты за ${data.date}`}>
          <Table columns={[
            { key: 'foreman', title: 'Прораб' },
            { key: 'shift', title: 'Смена', render: (r) => t(`shift.${r.shift}`) },
            { key: 'status_title', title: t('daily.status'), render: (r) => <Badge kind={r.status === 'draft' ? 'warn' : 'ok'}>{r.status_title}</Badge> },
            { key: 'works', title: 'Работ', num: true },
            { key: 'brigade', title: 'Бригада', num: true },
            { key: 'id', title: '', render: (r) => <Link className="btn sm" to={`/reports/${r.id}`}>Открыть</Link> },
          ]} rows={data.reports} empty="За эту дату отчётов нет" />
        </Card>
      </div>
    );
  }

  const st = data.stages || {};
  const frozen = data.frozen;
  const canEdit = !frozen;
  const brigade = (data.rollcall || []).filter((r) => r.present);
  const editedHours = brigade.filter((r) => hoursDraft[r.id] !== undefined && hoursDraft[r.id] !== '');
  const next = data.next_actions || [];

  const stageList = ['rollcall', 'works', 'machinery', 'materials', 'timesheet', 'signed', 'submitted']
    .filter((stage) => !isReinforcement || stage !== 'materials');

  const exportFile = (kind, name) => download(`/api/reports/${rid}/${kind}`, {}, name)
    .then((n) => toast(`Файл сохранён: ${n}`, 'ok')).catch((e) => toast(errText(e), 'err'));
  const printReport = () => openPrint(`/api/reports/${rid}/print`).catch((e) => toast(errText(e), 'err'));

  const period = <>
    <DateInput value={date || data.report_date} max={new Intl.DateTimeFormat('en-CA', { timeZone: data.rollcall_timezone || 'Asia/Barnaul' }).format(new Date())} onChange={(e) => (shopWorkflow ? setPeriod('date', e.target.value) : setLocalDate(e.target.value))} />
    <Select value={shift} onChange={(e) => (shopWorkflow ? setPeriod('shift', e.target.value) : setLocalShift(e.target.value))} style={{ width: 110 }}
      options={[{ id: 'day', title: t('shift.day') }, { id: 'night', title: t('shift.night') }]} />
  </>;
  const netLocationsOrdered = (() => {
    const list = forReport?.network_locations || [];
    if (!list.length) return [];
    const byId = new Map(list.map((l) => [Number(l.id), l]));
    const children = new Map();
    for (const l of list) {
      const key = l.parent_id && byId.has(Number(l.parent_id)) ? Number(l.parent_id) : null;
      if (!children.has(key)) children.set(key, []);
      children.get(key).push(l);
    }
    const out = [];
    const walk = (pid, depth) => {
      for (const node of children.get(pid) || []) {
        out.push({ ...node, depth });
        walk(Number(node.id), depth + 1);
      }
    };
    walk(null, 0);
    return out;
  })();
  const location = (
    <div style={{ display: 'grid', gap: 6 }}>
      <ReportWorkLocation key={data.id} value={data} tree={locationTree}
        disabled={!canEdit || busy} style={{ maxWidth: 'min(100%, 45ch)' }}
        onChange={(body) => send({
          method: 'PATCH', path: `/api/reports/${rid}`, body,
          title: t('fact.place'), okText: t('daily.savedPlace'),
        })} />
      {netLocationsOrdered.length > 0 && (
        <label style={{ maxWidth: 'min(100%, 45ch)', fontSize: 13, display: 'block' }}>
          <span>Место смены в наружных сетях (альбом → система → участок):</span>
          <select value={netLocationsOrdered.some((l) => Number(l.id) === Number(data.location_id)) ? String(data.location_id) : ''}
            disabled={!canEdit || busy}
            onChange={(e) => {
              const loc = netLocationsOrdered.find((l) => String(l.id) === e.target.value);
              send({
                method: 'PATCH', path: `/api/reports/${rid}`,
                body: loc ? { location_id: Number(loc.id), album_id: loc.album_id, section_id: null, zone_id: null } : { location_id: null },
                title: 'Место сети', okText: 'Место сети сохранено',
              });
            }}>
            <option value="">— выбрать систему или участок сети —</option>
            {netLocationsOrdered.map((l) => <option key={l.id} value={l.id}>{`${'— '.repeat(l.depth)}${l.label || l.name}`}</option>)}
          </select>
        </label>
      )}
    </div>
  );
  const reportWeather = data.shift === shift && (!date || data.report_date === date)
    ? data.met_weather : null;
  const weather = <CurrentWeather weather={reportWeather} timeZone={data.rollcall_timezone} />;
  const reportActions = <>
    <Btn kind="ghost" onClick={load} icon="⟳">{t('common.refresh')}</Btn>
    <Btn onClick={() => exportFile('shift.xlsx', 'otchet-za-smenu.xlsx')} icon="⬇">
      {t('report.printform')}
    </Btn>
    <Btn kind="ghost" onClick={printReport} icon="🖨">
      {t('common.print')}
    </Btn>
  </>;
  const reportStatus = <>
      {frozen && (
        <Notice kind="warn" title={t('report.frozen')}>
          Отчёт отправлен {dt(data.submitted_at)}. Правки недоступны до возврата офисом
          {data.return_count ? ` (возвратов: ${data.return_count})` : ''}.
        </Notice>
      )}
      {data.status === 'returned' && (
        <Notice kind="err" title="Отчёт возвращён на доработку">
          {data.return_reason} · вернул: {data.verified_by || 'офис'} {dt(data.returned_at)}
        </Notice>
      )}
      {app.hasActionRole && data.status === 'returned' && (
        <div style={{ marginBottom: 12 }}>
          <Btn kind="ghost" busy={replyBusy} onClick={async () => {
            setReplyBusy(true);
            try {
              const d = await post('/api/assistant/draft',
                { kind: 'reply_return', report_id: data.id });
              setReplyDraft(d.draft);
            } catch { /* помощник деградирует молча */ }
            finally { setReplyBusy(false); }
          }}>✨ Черновик ответа офису</Btn>
          {replyDraft !== null && (
            <div style={{ marginTop: 8 }}>
              <Area value={replyDraft} onChange={(e) => setReplyDraft(e.target.value)} />
              <div style={{ display: 'flex', gap: 8, marginTop: 6 }}>
                <Btn kind="primary" busy={replySaving} onClick={async () => {
                  setReplySaving(true);
                  try {
                    await patch(`/api/reports/${data.id}`, { note: replyDraft.trim() });
                    setData((p) => ({ ...p, note: replyDraft.trim() }));
                    setReplyDraft(null);
                    toast('Ответ сохранён в примечание отчёта', 'ok');
                  } catch (e) { toast(errText(e), 'err'); }
                  finally { setReplySaving(false); }
                }}>Принять: в примечание отчёта</Btn>
                <Btn kind="ghost" onClick={() => setReplyDraft(null)}><Translate id="common.cancel" /></Btn>
              </div>
            </div>
          )}
        </div>
      )}
      {data.status === 'verified' && (
        <Notice kind="ok" title="Отчёт проверен офисом">
          {data.office_signature ? `${data.office_signature.name || ''} · ${dt(data.office_signature.at)}` : ''}
        </Notice>
      )}

  </>;
  const progress = (
    <Card title={t('report.next')} flat>
      <div className="pill-list">
        {stageList.map((s) => {
          const done = !!st[s];
          const isNext = next.includes(s);
          return (
            <span key={s} className="chip"
              style={{
                borderColor: done ? 'rgba(31,122,77,.5)' : (isNext ? 'rgba(184,134,11,.6)' : undefined),
                background: done ? 'rgba(31,122,77,.10)' : (isNext ? 'rgba(184,134,11,.10)' : undefined),
                fontWeight: isNext ? 650 : 400,
              }}>
              {done ? '✓' : isNext ? '→' : '·'} {t(STAGE_KEYS[s] || s)}
            </span>
          );
        })}
      </div>
      <div className="bar" style={{ marginTop: 8 }}>
        <i style={{ width: `${Math.round((stageList.filter((s) => st[s]).length / stageList.length) * 100)}%` }} />
      </div>
    </Card>
  );
  const crewActions = <>
    <Btn kind="primary" icon="+" onClick={() => setPickerOpen(true)}>{t('rollcall.add')}</Btn>
    <Btn disabled={busy} onClick={copyYesterday}>{t('rollcall.copyYesterday')}</Btn>
    {!!brigade.length && (
      <Btn onClick={() => send({
        method: 'PATCH', path: `/api/reports/${rid}/timesheet`,
        body: { entries: brigade.map((b) => ({ worker_id: b.worker_id, hours: shiftHours })) },
        title: t('rollcall.assignHours', { hours: nf(shiftHours, 0) }),
        okText: t('rollcall.hoursSaved', { hours: nf(shiftHours, 0) }),
      })}>{t('rollcall.assignHours', { hours: nf(shiftHours, 0) })}</Btn>
    )}
  </>;
  const confirmButton = canEdit && (<Btn kind="primary" data-rollcall-confirm="true" disabled={busy} onClick={confirmRollcall}>{t(data.rollcall_at ? 'rollcall.confirmAgain' : 'rollcall.confirm')}</Btn>);
  const frontField = !isReinforcement && (
    <Field label={t('rollcall.front')}>
        <Area value={frontDraft} disabled={!canEdit || busy} maxLength={4000}
          onChange={(e) => setFrontDraft(e.target.value)}
          onBlur={(e) => {
            if (e.relatedTarget?.dataset?.rollcallConfirm || !canEdit) return;
            if (frontDraft !== (data.rollcall_front || '')) saveSilently({
              method: 'PATCH', path: `/api/reports/${rid}`, body: { rollcall_front: frontDraft },
              title: t('rollcall.front'), silent: true,
            });
            else clearPendingField('rollcall_front');
          }} />
      </Field>
  );
  const exports = (
    <div className="btn-row">
      <Btn onClick={() => exportFile('shift.xlsx', 'otchet-za-smenu.xlsx')}>{t('report.printform')} (XLSX)</Btn>
      <Btn kind="ghost" onClick={() => exportFile('full.xlsx', 'otchet-polnyy.xlsx')}>Полный отчёт (XLSX)</Btn>
      <Btn kind="ghost" onClick={() => exportFile('machinery.xlsx', 'mashino-chasy.xlsx')}>Машино-часы (XLSX)</Btn>
      <Btn kind="ghost" onClick={() => exportFile('timesheet.xlsx', 'tabel.xlsx')}>Табель (XLSX)</Btn>
      <Btn kind="ghost" onClick={printReport}>Печать (A4)</Btn>
    </div>
  );
  const steps = [
    ['place', t('shift.period')], ['rollcall', t('report.rollcall')], ['works', worksTitle],
    ...(shopWorkflow ? [['shop-records', t('workflow.shopRecords')], ['work-list', t('report.works')]] : []),
    ['machinery', t('report.machinery')],
    ...(!isReinforcement ? [['materials', t('report.materials')]] : []),
    ['timesheet', t('report.timesheet')], ['sign', t('report.sign')], ['exports', t('workflow.exports')],
  ];
  const mobileIndex = steps.findIndex(([id]) => id === mobileStep);
  const changeStep = async (id) => {
    let save = pendingSilentSave.current;
    if (save) {
      if (save.failed) save = saveSilently(save.op);
      if (!(await save.pending)) {
        save.failed = true;
        return;
      }
      if (pendingSilentSave.current === save) pendingSilentSave.current = null;
    }
    if (!TABS.includes(id)) setLocalStep(id);
    else {
      setLocalStep(null);
      setTab(id);
    }
    window.scrollTo({ top: 0 });
  };
  return (
    <CatalogTranslations value={pack}><div className={mobile ? 'workflow-report' : undefined}>
      {mobile ? <>
        <header className="workflow-report-heading">
          <b>{t('nav.daily')}</b>
          <span className="small muted">{data.report_date} · {t(`shift.${shift}`)}</span>
        </header>
        <nav className="daily-section-tabs" role="tablist" aria-label={t('workflow.sections')}>
          {steps.map(([id, title]) => (
            <button key={id} type="button" role="tab" aria-selected={mobileStep === id}
              className={mobileStep === id ? 'active' : ''} disabled={busy && !silentSaving}
              onClick={() => changeStep(id)}>{title}</button>
          ))}
        </nav>
        {reportStatus}
        {mobileStep === 'place' && <>
          <Card title={t('fact.place')}>
            <div className="btn-row daily-period">{period}</div>
            {location}
            {weather}
          </Card>
        </>}
      </> : <>
      <PageHeader
        title={t('nav.daily')}
        subtitle={`${localize('site', data.site_id, data.site) || ''} · ${data.foreman ? data.foreman.full_name : ''}${data.foreman && data.foreman.code ? ` (${data.foreman.code})` : ''}`}
        right={(
          <>
            {period}{location}{reportActions}
          </>
        )}
      />
        {weather}
      {reportStatus}
      {!mobileScreen && progress}

      {!mobileScreen && !frozen && (
        <div style={{ marginTop: 12 }}>
          <ReportAssistant data={data} st={st} worksTitle={worksTitle} isReinforcement={isReinforcement}
            gotoTab={(tb) => { setTab(tb); window.scrollTo({ top: 0, behavior: 'smooth' }); }}
            openSign={() => {
              setTab('sign');
              setSignName((data.signature && data.signature.name) || (app.user && app.user.full_name) || '');
              setSignModal(true);
            }} />
        </div>
      )}

      <div className="tabs" style={{ marginTop: 12 }}>
        {[
          { id: 'rollcall', title: `${t('report.rollcall')} (${data.totals.brigade_present})` },
          { id: 'works', title: `${worksTitle} (${data.totals.works})` },
          { id: 'machinery', title: `${t('report.machinery')} (${data.machinery_items.length})` },
          ...(!isReinforcement ? [{ id: 'materials', title: `${t('report.materials')} (${data.material_items.length})` }] : []),
          { id: 'timesheet', title: t('report.timesheet') },
          { id: 'sign', title: t('report.sign') },
        ].map((x) => (
          <button key={x.id} type="button" className={cx(tab === x.id && 'active')} onClick={() => setTab(x.id)}>
            {x.title}
          </button>
        ))}
      </div>

      </>}
      {mobileStep === 'rollcall' && (
        <Card title={t('report.rollcall')}
          subtitle={t('rollcall.summary', { at: rollcallTime(data.rollcall_at), present: data.totals.brigade_present, total: data.totals.brigade_total })}
          right={!mobile && canEdit && (
            <>
              {crewActions}{confirmButton}
            </>
          )}>
          {mobile && canEdit && <div className="btn-row">{crewActions}</div>}
          <div className={mobile ? "daily-rollcall-summary" : undefined}>
          {canEdit && <p className="muted small">{t('rollcall.copyHint')}</p>}
          {canEdit && data.rollcall_at && <p className="muted small">{t('rollcall.correctionHint')}</p>}
          {data.rollcall_at && <RollcallPdf key={`${rid}:${data.rollcall_updated_at || data.rollcall_at}`} reportId={rid} reportDate={data.report_date} shift={data.shift} />}
          <p>{t('rollcall.counts', { total: data.totals.brigade_total, present: data.totals.brigade_present, absent: data.totals.brigade_total - data.totals.brigade_present })}</p>
          {!!(data.rollcall || []).filter((r) => !r.present).length && <p className="small muted">
            {Object.entries((data.rollcall || []).filter((r) => !r.present).reduce((acc, r) => {
              const reason = r.absence_reason || 'неизвестно'; acc[reason] = (acc[reason] || 0) + 1; return acc;
            }, {})).map(([reason, count]) => {
              const i = ['болеет', 'медосмотр', 'обучение', 'другой объект', 'налоговая/банк/МВД', 'выходной', 'иное', 'неизвестно'].indexOf(reason);
              return `${i < 0 ? reason : t(`rollcall.reason${i}`)}: ${count}`;
            }).join(' · ')}
          </p>}
          <p className={mobile ? 'small muted' : undefined}>{t('rollcall.deadline', { time: data.rollcall_deadline, zone: data.rollcall_timezone })} {data.rollcall_late ? t('rollcall.late') : ''}</p>
          {data.rollcall_updated_at && <p className="small muted">{t('rollcall.updated', { at: rollcallTime(data.rollcall_updated_at) })}</p>}
          </div>
          {!mobile && frontField}
          <Table compact mobileList columns={[
            { key: 'full_name', mobileFull: true, mobileClass: 'daily-record-name', title: mobile ? '' : t('rollcall.worker'),
              render: mobile ? (r) => <>
                <strong>{r.full_name}</strong>
                {r.speciality && <div className="small muted">{r.speciality}</div>}
              </> : undefined },
            !mobile && { key: 'speciality', title: t('rollcall.speciality') },
            { key: 'organization', title: t('rollcall.organization'), cls: 'detailed' },
            { key: 'work_place_path', mobileFull: true, title: t('fact.place'), render: (r) => canEdit ? (
              <WorkLocation hierarchical aria-label={t('rollcall.place')} sharedTree={locationTree} currentIds={r.inherits_place ? null : r}
                value={r.inherits_place ? '' : placeValue(r)} currentPath={r.work_place_path}
                disabled={busy} style={{ maxWidth: 'min(100%, 30ch)' }}
                placeholder={t('place.inherit')}
                onChange={(body, key) => send({
                  method: 'PATCH', path: `/api/reports/${rid}/rollcall/${r.id}`,
                  body: { ...body, inherits_place: !key }, title: t('rollcall.place'),
                })} />
            ) : r.work_place_path || '—' },
            {
              key: 'present', mobileFull: true,
              title: mobile ? '' : t('rollcall.attendance'),
              render: (r) => (canEdit ? (
                <div><Check disabled={busy} checked={!!r.present} label={r.present ? t('rollcall.present') : t('rollcall.absent')}
                  onChange={(e) => send({
                    method: 'PATCH', path: `/api/reports/${rid}/rollcall/${r.id}`,
                    body: { present: e.target.checked, absence_reason: e.target.checked ? null : 'неизвестно' },
                    title: `${t('report.rollcall')}: ${r.full_name}`,
                  })} />
                  {!r.present && <Select aria-label={t('rollcall.reasonFor', { name: r.full_name })}
                    disabled={busy} value={r.absence_reason || 'неизвестно'}
                    onChange={(e) => send({ method: 'PATCH', path: `/api/reports/${rid}/rollcall/${r.id}`,
                      body: { absence_reason: e.target.value }, title: t('rollcall.reasonFor', { name: r.full_name }) })}>
                    {r.absence_reason && !['болеет', 'медосмотр', 'обучение', 'другой объект', 'налоговая/банк/МВД', 'выходной', 'иное', 'неизвестно'].includes(r.absence_reason) && <option value={r.absence_reason}>{r.absence_reason}</option>}
                    {['болеет', 'медосмотр', 'обучение', 'другой объект', 'налоговая/банк/МВД', 'выходной', 'иное', 'неизвестно'].map((reason, i) => <option key={reason} value={reason}>{t(`rollcall.reason${i}`)}</option>)}
                  </Select>}</div>
              ) : <Badge kind={r.present ? 'ok' : 'err'}>{r.present ? t('rollcall.present') : (!r.absence_reason || r.absence_reason === 'не вышел' ? t('rollcall.absent') : r.absence_reason)}</Badge>),
            },
            /* Столбцы «Часы» и «Работа» из переклички убраны: система помнит
             * норматив смены (SHIFT_HOURS, по умолчанию 10 ч) и сама применяет
             * его в расчётах — табель, своды, выгрузки. Часы правятся на
             * вкладке «Табель», привязка людей к работам — в карточке работы. */
            canEdit && {
              key: 'del', title: '', mobileFull: false, mobileClass: "daily-record-remove", render: (r) => (
                <Btn sm kind="ghost" disabled={busy} aria-label={t('rollcall.remove', { name: r.full_name })} onClick={() => send({
                  method: 'DELETE', path: `/api/reports/${rid}/rollcall/${r.id}`,
                  title: t('rollcall.remove', { name: r.full_name }), okText: t('rollcall.removed'),
                })}>✕</Btn>
              ),
            },
          ].filter(Boolean)} rows={data.rollcall} empty={t('rollcall.empty')} />
          {mobile && <div className="daily-rollcall-confirm">{frontField}{confirmButton}</div>}
        </Card>
      )}

      {shopWorkflow && ['works', 'shop-records'].includes(mobileStep) && (
        <ShopDayPanel key={data.id} date={data.report_date} shift={shift} onChanged={load}
          view={mobile ? (mobileStep === 'works' ? 'production' : 'records') : undefined} />
      )}
      {(mobileStep === 'work-list' || (mobileStep === 'works' && (!mobile || !shopWorkflow))) && (
        <Card title={t('report.works')}
          subtitle={!mobile ? t('daily.worksHint') : `${data.location_label || ''}${data.location_label && data.work_place_path ? ' · ' : ''}${data.work_place_path || ''}`.trim() || t('place.inherit')}
          right={canEdit && <Btn kind="primary" icon={mobile ? undefined : '+'} onClick={() => setWorkModal({})}>{t('daily.addWork')}</Btn>}>
          {mobile ? (
            <div className="daily-work-cards">
              {data.work_items.length ? data.work_items.map((r) => (
                <article className="daily-work-card" key={r.id}>
                  <div className="daily-work-card-title">{r.manual_name || localize('work', r.work_type_id, r.work_type)}</div>
                  <div className="tiny muted">
                    {r.construction ? constructionLabel(r.construction, t('daily.group'))
                      : (r.inherits_place ? (data.location_label || r.work_place_path || t('place.inherit')) : (r.location_label || r.work_place_path || '—'))}
                  </div>
                  <div className="daily-work-card-facts">
                    <span className="daily-work-card-volume">{nf(r.volume, r.is_shop ? 3 : 2)} <small>{r.unit || ''}</small></span>
                    <Badge kind={r.status === 'done' || r.status === 'accepted' ? 'ok' : 'info'}>{t(STATUS_KEYS[r.status] || r.status)}</Badge>
                    <span className="tiny muted">{t('fact.workers')}: {r.workers.length}</span>
                  </div>
                  <CatalogReviewBadge item={r} />
                  {canEdit && <Btn sm block onClick={() => setWorkModal({ item: r })}>{t('common.edit') || 'Изменить'}</Btn>}
                </article>
              )) : <Empty>{t('daily.emptyWorks')}</Empty>}
            </div>
          ) : <Table compact mobileList columns={[
            { key: 'no', title: '№', num: true },
            { key: 'work_type', mobileFull: true, title: t('fact.worktype'), render: (r) => (
              <>
                {r.manual_name || localize('work', r.work_type_id, r.work_type)} <CatalogReviewBadge item={r} />
                {r.construction && <div className="tiny muted">{constructionLabel(r.construction, t('daily.group'))}</div>}
                {r.is_hidden && <Badge kind="info">{t('daily.hidden')}</Badge>}
                {r.is_auto && <Badge kind="brand">{t('daily.shop')}</Badge>}
                <ShopProductionDetails albums={r.shop_albums} />
                {r.unit && <span className="muted tiny"> · {r.unit}</span>}
              </>
            ) },
            { key: 'work_place', title: t('fact.place'), render: (r) => (
              /* место из шапки отчёта не дублируется в каждой строке — показываем только индивидуальное */
              r.inherits_place
                ? <span className="muted" title={t('place.inherit')}>{r.work_place_path || '—'}</span>
                : (r.work_place_path || '—')
            ) },
            { key: 'volume', title: t('fact.volume'), num: true, render: (r) => nf(r.volume, r.is_shop ? 3 : 2) },
            { key: 'status', title: t('daily.status'), render: (r) => <Badge kind={r.status === 'done' || r.status === 'accepted' ? 'ok' : 'info'}>{t(STATUS_KEYS[r.status] || r.status)}</Badge> },
            { key: 'workers', title: t('fact.workers'), num: true, render: (r) => `${r.workers.length} / ${nf(r.hours_total, 1)} ч` },
            canEdit && { key: 'act', title: '', render: (r) => (
              <span className="btn-row">
                <Btn sm onClick={() => setWorkModal({ item: r })}>✎</Btn>
                {!r.is_auto && (
                  <Btn sm kind="ghost" onClick={() => send({
                    method: 'DELETE', path: `/api/reports/${rid}/work-items/${r.id}`,
                    title: `Удалить работу: ${r.work_type}`, okText: 'Работа удалена',
                  })}>✕</Btn>
                )}
              </span>
            ) },
          ].filter(Boolean)} rows={data.work_items} empty={t('daily.emptyWorks')} />}
          {!mobile && !!data.work_items.length && (
            <div className="muted small" style={{ marginTop: 8 }}>
              Итого: {data.totals.works} работ · часы исполнителей по работам {nf(data.totals.matrix_hours, 1)} ч
            </div>
          )}
        </Card>
      )}

      {mobileStep === 'machinery' && (
        <Card title={t('report.machinery')}
          subtitle="Машино-часы и простой с причиной"
          right={canEdit && <Btn kind="primary" icon="+" onClick={() => setMachModal({})}>Добавить технику</Btn>}>
          <Table compact mobileList columns={[
            { key: 'plate_number', title: 'Гос. номер' },
            { key: 'model', title: 'Марка' },
            { key: 'type', title: 'Тип' },
            { key: 'driver', title: 'Машинист' },
            { key: 'hours_work', title: 'Часы работы', num: true, render: (r) => nf(r.hours_work, 1) },
            { key: 'hours_idle', title: 'Простой', num: true, render: (r) => nf(r.hours_idle, 1) },
            { key: 'idle_reason', title: 'Причина простоя', render: (r) => r.idle_reason || '—' },
            { key: 'note', title: 'Примечание', render: (r) => r.note || '—' },
            canEdit && { key: 'act', title: '', render: (r) => (
              <span className="btn-row">
                <Btn sm onClick={() => setMachModal({ item: r })}>✎</Btn>
                <Btn sm kind="ghost" onClick={() => send({
                  method: 'DELETE', path: `/api/reports/${rid}/machinery/${r.id}`,
                  title: `Удалить технику: ${r.plate_number}`, okText: 'Запись удалена',
                })}>✕</Btn>
              </span>
            ) },
          ].filter(Boolean)} rows={data.machinery_items} empty="Техника не заполнена" />
        </Card>
      )}

      {mobileStep === 'materials' && !isReinforcement && (
        <Card title={t('report.materials')}
          subtitle="Расход за смену (включая арматурные позиции в кг)"
          right={canEdit && <Btn kind="primary" icon="+" onClick={() => setMatModal(true)}>Добавить материал</Btn>}>
          <Table compact mobileList columns={[
            { key: 'material', mobileFull: true, title: 'Материал', render: (r) => (
              <>
                {r.material}
                <CatalogReviewBadge item={r} />
                {r.construction && <div className="tiny muted">{constructionLabel(r.construction, t('daily.group'))}</div>}
              </>
            ) },
            { key: 'material_type', title: 'Тип' },
            { key: 'quantity', title: 'Количество', num: true, render: (r) => nf(r.quantity, 2) },
            { key: 'unit', title: 'Ед.' },
            { key: 'work_item_id', title: 'Работа', render: (r) => {
              if (isReinforcement) {
                const assignments = data.work_items.flatMap((item) => item.workers
                  .filter((worker) => worker.worker_id === r.worker_id)
                  .map((worker) => <div key={item.id}>№{item.no} {item.work_type} · {nf(worker.hours, 2)} ч</div>));
                return assignments.length ? assignments : '—';
              }
              const it = data.work_items.find((x) => x.id === r.work_item_id);
              return it ? `№${it.no} ${it.work_type}` : '—';
            } },
            { key: 'note', title: 'Примечание', render: (r) => r.note || '—' },
            canEdit && { key: 'act', title: '', render: (r) => (
              <Btn sm kind="ghost" onClick={() => send({
                method: 'DELETE', path: `/api/reports/${rid}/materials/${r.id}`,
                title: `Удалить материал: ${r.material}`, okText: 'Запись удалена',
              })}>✕</Btn>
            ) },
          ].filter(Boolean)} rows={data.material_items} empty="Материалы не указаны" />
          {data.work_items.some((item) => item.rebar_items.length) && <>
            <h4>Арматура и детали, учтённые в работах</h4>
            <Table compact mobileList rows={data.work_items.flatMap((work) => work.rebar_items.map((row) => ({
              ...row, id: `${work.id}:${row.id}`, work,
            })))} columns={[
              { key: 'position', title: 'Позиция', render: (r) => rebarPositionLabel(r) || r.label },
              { key: 'work', title: 'Работа', render: (r) => `№${r.work.no} ${r.work.work_type}` },
              { key: 'construction', title: 'Конструкция', render: (r) => constructionLabel(r.work.construction) || '—' },
              { key: 'count', title: 'Количество, шт', num: true },
              { key: 'weight', title: 'Масса, кг', num: true, render: (r) => nf(r.weight, 3) },
            ]} />
          </>}
          {!!data.material_summary.length && (
            <div className="detailed" style={{ marginTop: 10 }}>
              <div className="tiny muted" style={{ marginBottom: 4 }}>Сводка по типам материалов:</div>
              <div className="pill-list">
                {data.material_summary.map((m, i) => (
                  <span className="chip" key={i}>{m.material_type || m.material}: {nf(m.quantity, 2)} {m.unit || ''}</span>
                ))}
              </div>
            </div>
          )}
        </Card>
      )}

      {mobileStep === 'timesheet' && (
        <Card title={t('report.timesheet')}
          subtitle={isReinforcement ? "Изготовление деталей занимает оставшееся время смены. Здесь можно задать длительность вручную." : "Часы рассчитываются по работам. Здесь можно задать часы вручную."}
          right={canEdit && (
            <Btn kind="primary" disabled={busy || !editedHours.length} onClick={async () => {
              const saved = await send({
                method: 'PATCH', path: `/api/reports/${rid}/timesheet`,
                body: { entries: editedHours.map((r) => ({
                  worker_id: r.worker_id,
                  hours: Number(hoursDraft[r.id]),
                })) },
                title: 'Табель смены', okText: 'Табель сохранён',
              });
              if (saved) setHoursDraft({});
            }}>{t('common.save')}</Btn>
          )}>
          <Table compact mobileList columns={[
            { key: 'full_name', mobileFull: true, title: 'Сотрудник' },
            { key: 'speciality', title: 'Специальность' },
            { key: 'work_place_path', mobileFull: true, title: 'Место работ' },
            { key: 'present', title: 'Явка', render: (r) => (r.present ? <Badge kind="ok">на смене</Badge> : <Badge kind="err">{r.absence_reason || 'не вышел'}</Badge>) },
            { key: 'hours', title: 'Часы', num: true, render: (r) => (canEdit && r.present ? (
              <Num disabled={busy} style={{ width: 80 }} min="0" max="24"
                value={hoursDraft[r.id] !== undefined ? hoursDraft[r.id] : (r.hours ?? 0)}
                onChange={(e) => setHoursDraft((p) => ({ ...p, [r.id]: e.target.value }))} />
            ) : nf(r.hours, 1)) },
            { key: 'work_item_id', title: 'Работа', render: (r) => {
              if (isReinforcement) {
                const assignments = data.work_items.flatMap((item) => item.workers
                  .filter((worker) => worker.worker_id === r.worker_id)
                  .map((worker) => <div key={item.id}>№{item.no} {item.work_type} · {nf(worker.hours, 2)} ч</div>));
                return assignments.length ? assignments : '—';
              }
              const it = data.work_items.find((x) => x.id === r.work_item_id);
              return it ? `№${it.no} ${it.work_type}` : '—';
            } },
          ]} rows={data.rollcall} empty="Бригада пуста"
            total={{ full_name: 'Итого', hours: nf(data.totals.timesheet_hours, 1) }} />
          <div className="muted small" style={{ marginTop: 8 }}>
            Часы в табеле: {nf(data.totals.timesheet_hours, 1)} · в матрице «люди × работы»:
            {' '}{nf(data.totals.matrix_hours, 1)}
            {Math.abs(data.totals.timesheet_hours - data.totals.matrix_hours) > 0.05 && (
              <span style={{ color: 'var(--warn)' }}> — расхождение: привяжите людей к работам</span>
            )}
          </div>
        </Card>
      )}

      {mobileStep === 'sign' && (
        <Card title={t('report.signature')}
          subtitle="Простая электронная подпись: ФИО + момент времени + запись в журнале аудита (без криптографии)">
          <div className="stack">
            {data.signature ? (
              <div className="signature">
                <b>{data.signature.name}</b> · {dt(data.signature.at)}
                {data.signature.role && <div className="tiny muted">{data.signature.role}</div>}
                {data.signature.note && <div className="small">Примечание: {data.signature.note}</div>}
              </div>
            ) : <Notice kind="warn">Отчёт не подписан — без подписи отправка невозможна.</Notice>}

            {data.office_signature && (
              <div className="signature" style={{ borderLeftColor: 'var(--info)' }}>
                Проверено офисом: <b>{data.office_signature.name}</b> · {dt(data.office_signature.at)}
              </div>
            )}

            <div className="btn-row">
              {canEdit && (
                <>
                  <Btn onClick={() => { setSignName((data.signature && data.signature.name) || (app.user && app.user.full_name) || ''); setSignModal(true); }}>
                    {data.signature ? 'Переподписать' : 'Подписать'}
                  </Btn>
                  <Btn kind="primary" disabled={!data.signature} busy={busy}
                    onClick={() => send({ method: 'POST', path: `/api/reports/${rid}/submit`, title: 'Отправка отчёта', okText: 'Отчёт отправлен в офис' })}>
                    {t('report.submit')}
                  </Btn>
                </>
              )}
              {app.can.office && data.status === 'submitted' && (
                <>
                  <Btn kind="primary" busy={busy}
                    onClick={() => send({ method: 'POST', path: `/api/reports/${rid}/verify`, title: 'Проверка отчёта', okText: 'Отчёт проверен' })}>
                    {t('report.verify')}
                  </Btn>
                  <Btn kind="danger" onClick={() => setReturnOpen(true)}>{t('report.return')}</Btn>
                </>
              )}
              {app.can.office && data.status === 'returned' && (
                <Btn kind="ghost" onClick={() => setReturnOpen(true)}>Изменить причину возврата</Btn>
              )}
            </div>

            {!mobile && <div className="detailed">
              <h4 style={{ marginTop: 6 }}>{t('workflow.exports')}</h4>
              {exports}
            </div>}
          </div>
        </Card>
      )}

      {mobileStep === 'exports' && <Card title={t('workflow.exports')}>{exports}</Card>}

      {/* модалки */}
      {rollcallCopyDialog}

      {workModal && (
        <WorkItemModal open mobileScroll saving={busy} onClose={() => setWorkModal(null)} refs={refs || { units: [] }} locationTree={locationTree}
          brigade={brigade} item={workModal.item} selectedRebar={workModal.selectedRebar} reportId={data && data.id}
          reportAlbumId={data.album_id} reportSiteId={data.site_id}
          reportPlaceLabel={`${data.location_label || ''}${data.location_label && data.work_place_path ? ' · ' : ''}${data.work_place_path || ''}`.trim()}
          reportLocationId={data.location_id || ''} serverRecentIds={forReport?.recent_work_type_ids || []} shiftHours={shiftHours}
          networkPlanItems={forReport?.network_plan_items || []} networkLocations={forReport?.network_locations || []}
          onRefreshCatalog={reportCatalog.reload}
          entries={forReport?.works || common(refs?.workTypes || [])} catalogState={catalogState} constructions={forReport?.constructions || []}
          onSave={async (body) => {
            const isEdit = !!workModal.item;
            const saved = await send({
              method: isEdit ? 'PATCH' : 'POST',
              path: isEdit ? `/api/reports/${rid}/work-items/${workModal.item.id}` : `/api/reports/${rid}/work-items`,
              body, title: `Работа: ${body.manual_name || body.work_type_id}`, okText: isEdit ? 'Работа обновлена' : 'Работа добавлена',
            });
            if (saved) { setWorkModal(null); reportCatalog.reload(); }
          }}
          onDelete={async (row) => {
            const deleted = await send({
              method: 'DELETE', path: `/api/reports/${rid}/work-items/${row.id}`,
              title: `Работа: ${row.work_type || row.manual_name}`, okText: 'Работа удалена',
            });
            if (deleted) setWorkModal(null);
          }} />
      )}
      {refs && machModal && (
        <MachineryModal open saving={busy} onClose={() => setMachModal(null)} refs={refs} item={machModal.item}
          onSave={async (body) => {
            const isEdit = !!machModal.item;
            const saved = await send({
              method: isEdit ? 'PATCH' : 'POST',
              path: isEdit ? `/api/reports/${rid}/machinery/${machModal.item.id}` : `/api/reports/${rid}/machinery`,
              body, title: `Техника: ${body.machinery_id}`, okText: 'Записано',
            });
            if (saved) setMachModal(null);
          }} />
      )}
      {refs && matModal && (
        <MaterialModal open saving={busy} onClose={() => setMatModal(false)} refs={refs} items={data.work_items} reportAlbumId={data.album_id} reportId={rid}
          onOpenRebar={(item, selectedRebar) => { setMatModal(false); setWorkModal({ item, selectedRebar }); }}
          entries={forReport?.materials || common(refs.materials)} catalogState={catalogState} constructions={forReport?.constructions || []}
          onSave={async (body) => {
            const saved = await send({ method: 'POST', path: `/api/reports/${rid}/materials`, body, title: `Материал: ${body.manual_name || body.material_id}`, okText: 'Материал добавлен' });
            if (saved) setMatModal(false);
          }} />
      )}

      <Modal mobileScroll open={signModal} onClose={() => setSignModal(false)} narrow title={t('report.signature')}
        footer={(
          <>
            <Btn kind="ghost" onClick={() => setSignModal(false)}><Translate id="common.cancel" /></Btn>
            <Btn kind="primary" busy={busy} onClick={async () => {
              const saved = await send({
                method: 'POST', path: `/api/reports/${rid}/sign`,
                body: { full_name: signName.trim() || undefined, note: signNote.trim() || undefined },
                title: 'Подпись отчёта', okText: 'Отчёт подписан',
              });
              if (saved) setSignModal(false);
            }}>Подписать</Btn>
          </>
        )}>
        <Notice>
          Подписывая отчёт, вы подтверждаете достоверность объёмов, табеля и данных о технике.
          Подпись — это ФИО, роль и момент времени; действие фиксируется в журнале аудита.
        </Notice>
        <Field label="ФИО *"><Input value={signName} onChange={(e) => setSignName(e.target.value)} /></Field>
        <Field label="Примечание к подписи"><Area value={signNote} onChange={(e) => setSignNote(e.target.value)} /></Field>
      </Modal>

      <Modal mobileScroll open={returnOpen} onClose={() => setReturnOpen(false)} narrow title={t('report.return')}
        footer={(
          <>
            <Btn kind="ghost" onClick={() => setReturnOpen(false)}><Translate id="common.cancel" /></Btn>
            <Btn kind="danger" disabled={returnReason.trim().length < 3} onClick={async () => {
              await send({
                method: 'POST', path: `/api/reports/${rid}/return`, body: { reason: returnReason.trim() },
                title: 'Возврат отчёта', okText: 'Отчёт возвращён прорабу',
              });
              setReturnOpen(false);
            }}>Вернуть прорабу</Btn>
          </>
        )}>
        <Field label="Причина возврата *" hint="Минимум 3 символа; прораб увидит её в отчёте">
          <Area value={returnReason} onChange={(e) => setReturnReason(e.target.value)} />
        </Field>
      </Modal>

      <Modal mobileScroll open={pickerOpen} onClose={() => setPickerOpen(false)} title={t('rollcall.picker')} closeLabel={t('common.close')} narrow
        footer={<Btn kind="ghost" onClick={() => setPickerOpen(false)}>{t('rollcall.done')}</Btn>}>
        <Field label={t('rollcall.search')} className="daily-picker-search">
          <Input value={search.q} onChange={(e) => search.setQ(e.target.value)} autoFocus={!mobile}
            placeholder={t('rollcall.example')} />
        </Field>
        {search.loading && <Loading />}
        {mobile ? <>
        {!!search.items.length && <ul className="daily-record-list daily-picker-results">
          {search.items.map((w) => {
            const inBrigade = data.rollcall.some((r) => r.worker_id === w.id);
            return (
              <li key={w.id} className="daily-picker-result">
                <div>
                  <b>{w.full_name}</b>
                  <div className="small muted">{[w.speciality || w.position, w.organization].filter(Boolean).join(' · ')}</div>
                </div>
                <Btn disabled={inBrigade || busy} onClick={() => send({
                  method: 'POST', path: `/api/reports/${rid}/rollcall`,
                  body: { worker_id: w.id, present: true, draft_only: true },
                  title: `${t('report.rollcall')}: ${w.full_name}`, okText: `${w.full_name} · ${t('rollcall.inBrigade')}`,
                })}>{inBrigade ? t('rollcall.inBrigade') : t('rollcall.addBrigade')}</Btn>
              </li>
            );
          })}
        </ul>}
        {search.q.trim().length >= 2 && !search.items.length && !search.loading && <Empty>{t('rollcall.noResults')}</Empty>}
        </> : (
        <div className="table-wrap" style={{ maxHeight: 340 }}>
          <table className="data compact">
            <tbody>
              {search.items.map((w) => {
                const inBrigade = (data.rollcall || []).some((r) => r.worker_id === w.id);
                return (
                  <tr key={w.id}>
                    <td>
                      <div>{w.full_name}</div>
                      <div className="tiny muted">{w.speciality || w.position || ''} · {w.organization || ''}</div>
                    </td>
                    <td className="num">
                      <Btn sm disabled={inBrigade} onClick={async () => {
                        await send({
                          method: 'POST', path: `/api/reports/${rid}/rollcall`,
                          body: { worker_id: w.id, present: true, draft_only: true },
                          title: `${t('report.rollcall')}: ${w.full_name}`, okText: `${w.full_name} · ${t('rollcall.inBrigade')}`,
                        });
                      }}>{inBrigade ? t('rollcall.inBrigade') : t('rollcall.addBrigade')}</Btn>
                    </td>
                  </tr>
                );
              })}
              {!search.items.length && !search.loading && (
                <tr><td><Empty>{t('rollcall.noResults')}</Empty></td></tr>
              )}
            </tbody>
          </table>
        </div>
        )}
      </Modal>
    </div></CatalogTranslations>
  );
}


/* Помощник прораба (этап D): живой чек-лист шагов отчёта с подсказками.
 * Строится из stages/totals — тем же контрактом, что и чипы этапов. */
function ReportAssistant({ data, st, worksTitle, isReinforcement, gotoTab, openSign }) {
  /* Этап D: живой чек-лист шагов отчёта. Показываем только следующий шаг —
   * короткий ответ «что делать сейчас», остальные — счётчиком справа. */
  const { t } = useI18n();
  const steps = [];
  if (!st.rollcall) steps.push({ tab: 'rollcall', title: t('report.rollcall'), hint: t('assistant.rollcall') });
  /* Вкладка «Смена и погода» убрана из системы: подсказка без перехода на вкладку. */
  if (!st.works) steps.push({ tab: 'works', title: worksTitle, hint: t('assistant.works') });
  if (data.totals.idle_hours > 0) steps.push({ tab: 'machinery', title: t('assistant.idleTitle'), hint: t('assistant.idle', { hours: nf(data.totals.idle_hours, 1) }) });
  if (!st.timesheet) steps.push({ tab: 'timesheet', title: t('report.timesheet'), hint: t('assistant.timesheet') });
  if (!st.machinery) steps.push({ tab: 'machinery', title: t('report.machinery'), hint: t('assistant.machinery'), optional: true });
  if (!isReinforcement && !st.materials) steps.push({ tab: 'materials', title: t('report.materials'), hint: t('assistant.materials'), optional: true });
  if (!st.signed) steps.push({ tab: 'sign', title: t('assistant.signature'), hint: t('assistant.signHint'), act: openSign, actTitle: t('assistant.sign') });
  if (!st.submitted) steps.push({ tab: 'sign', title: t('assistant.submit'), hint: t('assistant.submitHint'), primary: true });
  const next = steps[0];
  return (
    <Card title={t('assistant.title')} subtitle={t('assistant.next')} flat
      right={steps.length > 1 ? <span className="tiny muted">{t('assistant.remaining', { count: steps.length })}</span> : null}>
      {!next ? (
        <Notice kind="ok">{t('assistant.complete')}</Notice>
      ) : (
        <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start' }}>
          <span style={{ width: 22, textAlign: 'center', fontSize: 16 }}>{next.primary ? '➤' : next.optional ? '·' : '→'}</span>
          <div style={{ flex: 1 }}>
            <b>{next.title}</b>{next.optional && <span className="tiny muted"> · {t('assistant.optional')}</span>}
            <div className="small muted">{next.hint}</div>
          </div>
          {next.tab ? (
            <Btn sm kind={next.primary ? 'primary' : 'ghost'}
              onClick={() => (next.act ? next.act() : gotoTab(next.tab))}>
              {next.actTitle || t('assistant.go')}
            </Btn>
          ) : null}
        </div>
      )}
    </Card>
  );
}
