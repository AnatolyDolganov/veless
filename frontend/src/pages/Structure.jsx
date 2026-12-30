/* Древо объекта: единая страница структуры и мест выполнения работ.
 * obiekt → блоки/зоны → секции → альбомы РД (конечные листики).
 * Клик по альбому открывает ведомость объёмов работ (объём по РД и факт) с правкой.
 * Паспорт площадки и показатели структуры — компактно сверху.
 */
import { Translate } from '../i18n';
import React, { useEffect, useId, useMemo, useState } from 'react';
import { Link, Navigate, useLocation, useNavigate, useParams } from 'react-router-dom';
import { del, download, get, nf, patch, post, put, errText, dmy } from '../api';
import { useApp, useLoad, useToast } from '../store';
import { ActionSteps, RecordPages, useMobileScreen, useMobileWorkflow } from '../components/mobileWorkflow';
import {
  Area, Badge, Btn, Card, Check, DateInput, Field, Input, Kpi, Loading, Modal, Notice, Num,
  PageHeader, Select, Table,
} from '../components/ui';

import AlbumImport from '../components/AlbumImport';
import { AlbumExcelHistory } from './ExcelHistory';
import RdReview from './RdReview';
import RdProgressWorks from '../components/RdProgressWorks';
import RdAlbumSketches from '../components/RdSketches';
import RdAlbumComments from '../components/RdAlbumComments';
import AlbumProgressSettings from '../components/AlbumProgressSettings';
import { albumTotals } from '../albumTotals';
import { sourceValues, summaryColumns } from '../albumProgressView';
import { ConstructionForm, ConstructionList, ConstructionSelect } from '../components/AlbumConstructions';
import GroupedWorkTable from '../components/GroupedWorkTable';
import LocationSelect, { flattenLocationTree, LOCATION_KIND_LABELS } from '../components/LocationSelect';
import { groupTotals, normalizeWorkRows } from '../components/groupedWorkRows';
import NotFound from './NotFound';

const MATERIAL_TOTALS = { ref: 'material_id', name: 'name', plan: 'planned_quantity', actual: 'used_quantity' };

const nodeKey = (n) => `${n.type}:${n.id}`;
const HISTORY_MATERIALS = [
  { id: 'concrete_fact', name: 'Бетон уложен', unit: 'м³', plan: 'concrete_plan' },
  { id: 'rebar_install', name: 'Арматура смонтирована', unit: 'кг', plan: 'rebar_plan' },
  { id: 'rebar_shop', name: 'Арматура изготовлена', unit: 'кг' },
];
const historyAmount = (amount, unit) => amount == null ? '—' : `${nf(amount, 3)} ${unit}`;
const historyPlan = (stats, plan, unit) => plan && stats[plan + '_missing']
  ? <>{historyAmount(stats[plan], unit)} <span className="tiny muted">· неполный</span></>
  : historyAmount(stats[plan], unit);
const historyBalance = (value, unit) => value < 0
  ? `Превышение объёма: ${historyAmount(-value, unit)}` : historyAmount(value, unit);
const albumHistoryBalance = (stats, id, unit) => stats[id + '_unallocated_overlap']
  ? 'Веб-факт без альбома' : historyBalance(stats[id + '_balance'], unit);

function MaterialHistory({ stats, compact = false, progress, onSettings, onAddRdWorks, onEditWork, onRemoveWork, onOpenHistory }) {
  const [expanded, setExpanded] = useState(null);
  const detailPrefix = useId();
  if (!stats && compact) return null;
  const history = stats || {};
  const materials = HISTORY_MATERIALS.filter(({ id, plan }) =>
    history[id] != null || history[plan] != null || history[plan + '_missing'] || history[id + '_web']);
  if (compact) return <span className="tiny muted">Прогресс: {materials.map(({ id, name, unit, plan }, i) =>
    <React.Fragment key={id}>{i > 0 && ' · '}{name.toLowerCase()} {historyAmount(history[id + '_total'], unit)}
      {plan && <> · объём по РД {historyPlan(history, plan, unit)} · остаток: {albumHistoryBalance(history, id, unit)}</>}
    </React.Fragment>)}</span>;
  const pdf = progress?.pdf_revision != null;
  const toggleRow = (row) => setExpanded((current) => current === row.id ? null : row.id);
  const detailId = (row) => `${detailPrefix}-${encodeURIComponent(row.id)}`;
  const rowName = (row) => <button type="button" className="album-progress-toggle"
    aria-expanded={expanded === row.id} aria-controls={detailId(row)}
    onClick={(event) => { event.stopPropagation(); toggleRow(row); }}>
    <span aria-hidden="true">{expanded === row.id ? '▾' : '▸'}</span> {row.name}
  </button>;
  const details = (row) => {
    if (expanded !== row.id) return null;
    const values = sourceValues(row, history, pdf && !row.history_reference);
    return <div className="album-progress-details" id={detailId(row)} onClick={(event) => event.stopPropagation()}>
      <b>Источники выполнения</b>
      {!pdf && row.web_only && <p className="tiny muted">
        {row.has_excel_plan ? 'Объём из Excel' : row.plan == null ? 'Только веб-факт' : 'Ведомость работ · веб-факт'}
        {row.has_excel_plan && row.editable_item_ids?.length > 0 && ' + ведомость работ'}
      </p>}
      <div className="album-progress-sources">
        <div><span>История Excel{pdf && !row.history_reference ? ' без пересечений' : ''}</span><b>{historyAmount(values.excel, row.unit)}</b></div>
        <div><span>Пересечение с вебом</span><b>{historyAmount(values.overlap, row.unit)}</b></div>
        <div><span>Веб-учёт</span><b>{historyAmount(values.web, row.unit)}</b></div>
        <div><span>Из Excel без проекта</span><b>{historyAmount(values.unplanned, row.unit)}</b></div>
      </div>
      <p className="tiny muted">Пересечения учитываются при расчёте итога и не добавляются повторно.</p>
      {onOpenHistory && <Btn sm onClick={onOpenHistory}>Строки Excel по альбому</Btn>}
    </div>;
  };
  const render = {
    name: rowName,
    plan: (r) => r.web_only ? historyAmount(r.plan, r.unit) : historyPlan(history, r.plan, r.unit),
    balance: (r) => r.web_only ? historyBalance(r.balance, r.unit) : albumHistoryBalance(history, r.id, r.unit),
  };
  const historyKeys = { excel: '', overlap: '_overlap', web: '_web', total: '_total', unplanned: '_without_plan' };
  const overlaps = progress?.excel_overlaps || [];
  const columns = summaryColumns(progress?.columns || []).map(({ source, title }) => ({
    key: source, title, render: render[source] || ((r) =>
      historyAmount((pdf && !r.history_reference) || r.web_only ? r[source] : history[r.id + historyKeys[source]], r.unit)),
  }));
  if (pdf) columns.splice(columns.findIndex((column) => column.key === 'name') + 1, 0, {
    key: 'scope', title: 'Конструкция', render: (r) => r.scope || '—',
  });
  const actions = onEditWork ? [{
    key: 'actions', title: 'Действия', render: (r) => r.editable_item_ids?.length
      ? <span className="btn-row" onClick={(event) => event.stopPropagation()}>
        <Btn sm aria-label={`Изменить объём: ${r.name}`} onClick={() => onEditWork(r)}><Translate id="common.edit" /></Btn>
        <Btn sm kind="ghost" aria-label={`Удалить позиции ведомости: ${r.name}`} onClick={() => onRemoveWork(r)}>Удалить позиции</Btn>
      </span>
      : null,
  }] : [];
  return <Card title="Прогресс по альбому"
    right={(onSettings || onAddRdWorks) && <div className="btn-row">
      {onAddRdWorks && <Btn sm onClick={onAddRdWorks}>Добавить работы из РД</Btn>}
      {onSettings && <Btn sm onClick={onSettings}>Настроить столбцы</Btn>}
    </div>}
    subtitle={pdf ? `Объём работ по РД из опубликованной ревизии PDF ${progress.pdf_revision}.`
      : 'PDF ещё не перенесён. Показаны имеющиеся данные альбома.'}>
    {progress?.pdf_plan_needs_refresh && onAddRdWorks && <Notice kind="warn">
      Повторно перенесите опубликованный PDF, чтобы проверить позиции, пропущенные при прежних импортах.
    </Notice>}
    <Table compact rows={pdf ? [...progress.work_rows, ...(history.rebar_shop_total != null ? [{
      id: 'rebar_shop', name: 'Арматура изготовлена (справочно)', unit: 'кг', history_reference: true,
    }] : [])] : (progress?.work_rows || [])}
      onRow={toggleRow} rowTriggerInCells renderExpanded={details}
      empty={pdf ? 'Работы ещё не назначены спецификациям РД' : 'Объёмы работ и факт по альбому ещё не внесены'}
      columns={[...columns, ...actions]} />
    {pdf && !!progress.unlinked_rows.length && <details className="album-extra">
      <summary>Выполнение без привязки к позициям РД ({progress.unlinked_rows.length})</summary>
      <p className="muted">Эти объёмы не уменьшают остатки по работам. Проверьте вид работ и конструкцию в исходной записи.</p>
      <Table compact rows={progress.unlinked_rows} onRow={toggleRow} rowTriggerInCells renderExpanded={details} columns={[
        { key: 'name', title: 'Работа', render: rowName }, { key: 'scope', title: 'Конструкция' },
        { key: 'total', title: 'Выполнено всего', render: (r) => historyAmount(r.total, r.unit) },
      ]} />
    </details>}
    {!!overlaps.length && <details className="album-extra">
      <summary><Badge kind="warn">Сверка PDF и Excel: {overlaps.length}</Badge></summary>
      <p className="muted">Проверьте пересекающиеся позиции. Объём из Excel не заменяет объём работ по РД.</p>
      <Table compact rows={overlaps.map((row) => ({ ...row, __cls: 'album-plan-overlap' }))} columns={[
        { key: 'excel', title: 'Строка Excel', render: (r) => `«${r.sheet}», строка ${r.row_no}` },
        { key: 'amount', title: 'Объём Excel', render: (r) => historyAmount(r.amount, r.family === 'concrete' ? 'м³' : 'кг') },
        { key: 'pdf', title: 'Позиции PDF для сверки', render: (r) => r.pdf.map((p) =>
          <div key={p.id}>{[p.scope, p.name, historyAmount(p.quantity, r.family === 'concrete' ? 'м³' : 'кг')].filter(Boolean).join(' · ')}</div>) },
      ]} />
    </details>}
  </Card>;
}

/* собрать плоские списки зон и секций из дерева (для селекторов форм) */
function collect(nodes, acc) {
  (nodes || []).forEach((n) => {
    if (n.type === 'zone') acc.zones.push(n);
    if (n.type === 'section') acc.sections.push(n);
    collect(n.children, acc);
  });
  return acc;
}

export default function Structure() {
  const app = useApp();
  const mobile = useMobileWorkflow();
  const mobileScreen = useMobileScreen();
  const { toast } = useToast();
  const [expanded, setExpanded] = useState({});
  const [zoneForm, setZoneForm] = useState(null);     // null | {zone?, parent_id?}
  const [sectionForm, setSectionForm] = useState(null); // null | {section?, zone_id?}
  const [albumForm, setAlbumForm] = useState(null);    // null | {album?, section_id?}
  const [siteForm, setSiteForm] = useState(false);
  const [viewMode, setViewMode] = useState('albums'); // 'albums' — прежнее дерево альбомов, 'places' — по местам
  const [locationForm, setLocationForm] = useState(null);
  const [locSearch, setLocSearch] = useState('');
  const placesTree = useLoad(() => get('/api/work-locations/tree', { search: locSearch.trim() || undefined }), [locSearch], { skip: viewMode !== 'places' });
  const pdfOnly = app.role === 'foreman';
  const compactTree = pdfOnly && mobileScreen;
  const TreeSteps = compactTree ? React.Fragment : ActionSteps;

  const sites = useLoad(() => get('/api/sites'), [pdfOnly], { skip: pdfOnly });
  const tree = useLoad(() => get('/api/object-tree', { include_rd_pdf: true, with_stats: !pdfOnly }), [pdfOnly]);

  if (sites.loading || tree.loading) return <Loading />;
  if (sites.error || tree.error) return (
    <Notice kind="err" title="Не удалось загрузить древо объекта.">
      {errText(sites.error || tree.error)}{' '}
      <Btn sm onClick={() => {
        if (sites.error) sites.reload();
        if (tree.error) tree.reload();
      }}>Повторить</Btn>
    </Notice>
  );

  const site = (sites.data && sites.data.items && sites.data.items[0]) || null;
  const data = tree.data || { tree: [], unattached: [], counts: {}, can_edit: false };
  const canEdit = !!data.can_edit && app.can.editRefs;
  const { zones, sections } = collect([...(data.tree || []), ...(data.unattached || [])],
    { zones: [], sections: [] });
  const counts = data.counts || {};

  const mutate = async (fn, okText) => {
    try { await fn(); toast(okText, 'ok'); tree.reload(); }
    catch (e) { toast(errText(e), e && e.status === 409 ? 'warn' : 'err', 9000); tree.reload(); }
  };
  const toggle = (n) => setExpanded((p) => ({ ...p, [nodeKey(n)]: !(p[nodeKey(n)] ?? !compactTree) }));
  const isOpen = (n) => expanded[nodeKey(n)] ?? !compactTree;

  /* --- рендер узла дерева ------------------------------------------------ */
  const renderNode = (n, nested = true) => {
    const kids = n.children || [];
    const hasKids = kids.length > 0;
    const open = isOpen(n);
    if (compactTree && n.type !== 'album') {
      const content = <>
        <span className="object-tree-branch-arrow" aria-hidden="true">{hasKids ? (open ? '▾' : '▸') : '·'}</span>
        <b>{n.name}</b>
        {n.code && <Badge>{n.code}</Badge>}
        {n.type === 'section' && <span className="tiny muted">альбомов: {kids.length}</span>}
      </>;
      return <li key={nodeKey(n)}>
        {hasKids
          ? <button type="button" className={`object-tree-node object-tree-branch ${n.type}`}
            aria-expanded={open} onClick={() => toggle(n)}>{content}</button>
          : <div className={`object-tree-node object-tree-branch ${n.type}`}>{content}</div>}
        {hasKids && open && <ul>{kids.map((child) => renderNode(child))}</ul>}
      </li>;
    }
    const row = [];
    if (n.type === 'zone') {
      row.push(
        <div className="object-tree-node zone" key={nodeKey(n)}>
          {hasKids
            ? <button type="button" className="object-tree-toggle" aria-expanded={open}
              aria-label={`${open ? 'Свернуть' : 'Развернуть'} ${n.name}`} onClick={() => toggle(n)}>{open ? '▾' : '▸'}</button>
            : <span className="object-tree-spacer" />}
          <Badge kind="brand">{n.kind || 'зона'}</Badge>
          <b>{n.name}</b>
          {n.code && <Badge>{n.code}</Badge>}
          <MaterialHistory stats={n.excel_history} compact />
          {!n.is_active && <Badge kind="err">неактивна</Badge>}
          {n.facts != null && <span className="tiny muted">фактов: {n.facts}</span>}
          <span className="tiny muted">#{n.id}</span>
          {canEdit && (
            <span className="btn-row" style={{ marginLeft: 'auto' }}>
              <Btn sm onClick={() => setZoneForm({ parent_id: n.id })}>+ ветка</Btn>
              <Btn sm onClick={() => setSectionForm({ zone_id: n.id })}>+ секция</Btn>
              <Btn sm kind="ghost" aria-label={`Изменить зону ${n.name}`} onClick={() => setZoneForm({ zone: n })}>✎</Btn>
              <Btn sm kind="ghost" aria-label={`Удалить зону ${n.name}`} onClick={() => window.confirm(`Удалить зону «${n.name}»?`)
                && mutate(() => del(`/api/zones/${n.id}`), 'Зона удалена')}>✕</Btn>
            </span>
          )}
        </div>);
    } else if (n.type === 'section') {
      row.push(
        <div className="object-tree-node section" key={nodeKey(n)}>
          {hasKids
            ? <button type="button" className="object-tree-toggle" aria-expanded={open}
              aria-label={`${open ? 'Свернуть' : 'Развернуть'} ${n.name}`} onClick={() => toggle(n)}>{open ? '▾' : '▸'}</button>
            : <span className="object-tree-spacer" />}
          <span aria-hidden="true">📁</span>
          <b>{n.name}</b>
          {n.is_subobject && <Badge kind="info">подобъект</Badge>}
          {n.code && <Badge>{n.code}</Badge>}
          <span className="tiny muted">альбомов: {n.albums_count != null ? n.albums_count : (n.children || []).length}</span>
          {n.concrete_volume != null && n.concrete_volume > 0
            && <span className="tiny muted">бетон: {nf(n.concrete_volume, 1)} м³</span>}
          <MaterialHistory stats={n.excel_history} compact />
          {!n.is_active && <Badge kind="err">неактивна</Badge>}
          {canEdit && (
            <span className="btn-row" style={{ marginLeft: 'auto' }}>
              <Btn sm onClick={() => setAlbumForm({ section_id: n.id })}>+ альбом</Btn>
              <Btn sm kind="ghost" aria-label={`Изменить секцию ${n.name}`} onClick={() => setSectionForm({ section: n })}>✎</Btn>
              <Btn sm kind="ghost" aria-label={`Удалить секцию ${n.name}`} onClick={() => window.confirm(`Удалить секцию «${n.name}»? Если используется — будет деактивирована.`)
                && mutate(() => del(`/api/work-places/sections/${n.id}`), 'Секция удалена')}>✕</Btn>
            </span>
          )}
        </div>);
    } else { // album — конечный листик
      row.push(
        <div className="object-tree-node album" key={nodeKey(n)}>
          {!compactTree && <span className="object-tree-spacer" />}
          <span aria-hidden="true">📄</span>
          {pdfOnly ? <b>{n.code}</b> : <Link className="album-leaf" to={`/structure/albums/${n.id}`}>
            <b>{n.code}</b>
          </Link>}
          {n.name && <span className="muted">{n.name}</span>}
          {n.kind && <Badge kind="brand">{n.kind}</Badge>}
          {n.boq_lines > 0 && <Badge kind="ok">ВОР: {n.boq_lines}</Badge>}
          {n.concrete_volume > 0 && <span className="tiny muted">{nf(n.concrete_volume, 1)} м³</span>}
          {n.rebar_positions > 0 && <span className="tiny muted">арм. {n.rebar_positions} поз.</span>}
          <MaterialHistory stats={n.excel_history} compact />
          {!n.is_active && <Badge kind="err">неактивен</Badge>}
          {n.has_rd_pdf ? <span className="btn-row">
            <Btn sm aria-label={`Скачать PDF альбома ${n.code}`} onClick={async () => {
              try { await download(`/api/work-places/albums/${n.id}/rd-pdf`, undefined, `${n.code}.pdf`); }
              catch (e) { toast(`Не удалось скачать PDF: ${errText(e)}`, 'err'); }
            }}>Скачать PDF{n.rd_pdf_revision ? ` · рев. ${n.rd_pdf_revision}` : ''}</Btn>
          </span> : <span className="tiny muted">PDF не перенесён</span>}
          {canEdit && (
            <span className="btn-row" style={{ marginLeft: 'auto' }}>
              <Link className="btn sm" to={`/structure/albums/${n.id}`}>Открыть</Link>
              <Btn sm kind="ghost" aria-label={`Изменить альбом ${n.code}`} onClick={() => setAlbumForm({ album: n })}>✎</Btn>
              <Btn sm kind="ghost" aria-label={`Удалить альбом ${n.code}`} onClick={() => window.confirm(`Удалить альбом «${n.code}»? Если используется — будет деактивирован.`)
                && mutate(() => del(`/api/work-places/albums/${n.id}`), 'Альбом удалён')}>✕</Btn>
            </span>
          )}
        </div>);
    }
    if (nested && hasKids && open) {
      row.push(<ul key={nodeKey(n) + '-kids'}>{kids.map((child) => renderNode(child))}</ul>);
    }
    return <li key={nodeKey(n)}>{row}</li>;
  };

  const visibleNodes = (nodes, parents = []) => nodes.flatMap((node) => [
    { node, parents },
    ...(isOpen(node) ? visibleNodes(node.children || [], [...parents, node.name || node.code]) : []),
  ]);

  const mobileNodes = mobile && !compactTree ? [
    ...visibleNodes(data.tree || []),
    ...visibleNodes(data.unattached || [], ['Без привязки к зоне']),
  ] : [];
  return (
    <div>
      <PageHeader title="Древо объекта"
        subtitle={site ? `${site.name} · ${site.code}` : ''}
        right={<div className="btn-row">
          <Btn kind={viewMode === 'places' ? 'primary' : 'ghost'} onClick={() => setViewMode('places')}>По местам</Btn>
          <Btn kind={viewMode === 'albums' ? 'primary' : 'ghost'} onClick={() => setViewMode('albums')}>По альбомам РД</Btn>
          {canEdit && viewMode === 'albums' && <>
            <Btn icon="+" onClick={() => setZoneForm({})}>Корневая зона</Btn>
            <Btn kind="primary" icon="+" onClick={() => setSectionForm({})}>Секция</Btn>
          </>}
          {canEdit && viewMode === 'places' && <Btn kind="primary" icon="+" onClick={() => setLocationForm({ parent_id: null })}>Место</Btn>}
        </div>} />

      <TreeSteps>
      {site && (
        <Card title="Площадка" flat
          right={app.can.admin && (
            <Btn sm kind="ghost" icon="✎" onClick={() => setSiteForm(true)}>Править паспорт</Btn>
          )}>
          <div className="pill-list">
            <span className="chip">Заказчик: {site.customer || '—'}</span>
            <span className="chip">Генподрядчик: {site.general_contractor || '—'}</span>
            <span className="chip">Сроки: {dmy(site.start_date)} … {dmy(site.end_date)}</span>
          </div>
          <div className="small muted" style={{ marginTop: 8 }}>{site.address}</div>
        </Card>
      )}

      {!compactTree && <div className="grid cols-2" style={{ marginBottom: 12 }}>
        <Kpi label="Секций / подобъектов" value={counts.sections || 0} />
        <Kpi label="Альбомов РД" value={counts.albums || 0}
          sub="конечные листики древа" />
      </div>}

      {viewMode === 'places' && <Card title="Места выполнения работ"
        subtitle="Отметки, помещения, участки и участки сетей. Альбомы РД — документы-источники, отдельным списком ниже."
        right={canEdit && <Btn sm kind="primary" icon="+" onClick={() => setLocationForm({ parent_id: null })}>Добавить место</Btn>}>
        <Field label="Поиск по месту (номер помещения, отметка, колодец)">
          <Input value={locSearch} onChange={(e) => setLocSearch(e.target.value)} placeholder="Например 101, -0.050, КОЛ-12" />
        </Field>
        {placesTree.loading ? <Loading /> : placesTree.error ? <Notice kind="err">{errText(placesTree.error)}</Notice> : (
          (placesTree.data?.items || []).length
            ? <ul className="object-tree">{(placesTree.data?.items || []).map((n) => renderPlaceNode(n, placesTree, canEdit, setLocationForm))}</ul>
            : <Notice kind="info">Места пока не заведены.{canEdit ? ' Добавьте первое место кнопкой «Добавить место».' : ''}</Notice>
        )}
        <details style={{ marginTop: 12 }}>
          <summary><b>Альбомы РД (документы-источники)</b> — перейти в карточку документа</summary>
          <div className="pill-list" style={{ marginTop: 8 }}>
            {collectAlbums(data.tree || []).map((a) => (
              <Link key={a.id} className="chip" to={`/structure/albums/${a.id}`}>{a.code || a.name}</Link>
            ))}
          </div>
        </details>
      </Card>}

      {viewMode === 'albums' && <Card title="Древо объекта"
        subtitle={compactTree ? 'Откройте ветку и выберите альбом.' : pdfOnly ? 'Выберите альбом и скачайте актуальный PDF.' : 'Объект → блоки/зоны → секции → альбомы РД. Альбом — конечный листик ветки: клик открывает ведомость объёмов работ.'}>
        {mobile && !compactTree ? (mobileNodes.length ? <RecordPages label="Древо объекта"
          items={mobileNodes}
          itemKey={({ node }) => nodeKey(node)} render={({ node, parents }) => (
            <>
              {parents.length > 0 && <div className="small muted">{parents.join(' → ')}</div>}
              <ul className="object-tree">{renderNode(node, false)}</ul>
            </>
          )} /> : <Notice kind="warn">Древо пусто.</Notice>) : data.tree && data.tree.length
          ? <ul className="object-tree">{data.tree.map((node) => renderNode(node))}</ul>
          : (!compactTree || !data.unattached?.length) && <Notice kind="warn">Древо пусто.{!compactTree && ' Добавьте корневую зону.'}</Notice>}
        {(!mobile || compactTree) && data.unattached && data.unattached.length > 0 && (
          <div style={{ marginTop: 10 }}>
            <div className="tiny muted" style={{ marginBottom: 4 }}>Без привязки к зоне:</div>
            <ul className="object-tree">{data.unattached.map((node) => renderNode(node))}</ul>
          </div>
        )}
      </Card>}

      {locationForm && site && (
        <LocationForm item={locationForm.item} parentId={locationForm.parent_id} siteId={site.id} sections={sections} zones={zones}
          onClose={() => setLocationForm(null)}
          onSave={async (body) => {
            if (locationForm.item) await mutate(() => patch(`/api/work-locations/${locationForm.item.id}`, body), 'Место обновлено');
            else await mutate(() => post('/api/work-locations', body), 'Место создано');
            setLocationForm(null);
            placesTree.reload();
          }} />
      )}

      </TreeSteps>

      {zoneForm && (
        <ZoneForm open zone={zoneForm.zone} parentId={zoneForm.parent_id} zones={zones}
          onClose={() => setZoneForm(null)}
          onSave={async (body) => {
            if (zoneForm.zone) await mutate(() => patch(`/api/zones/${zoneForm.zone.id}`, body), 'Зона обновлена');
            else await mutate(() => post('/api/zones', body), 'Зона создана');
            setZoneForm(null);
          }} />
      )}
      {sectionForm && (
        <SectionForm open item={sectionForm.section} zoneId={sectionForm.zone_id} zones={zones}
          onClose={() => setSectionForm(null)}
          onSave={async (body) => {
            await mutate(sectionForm.section
              ? () => patch(`/api/work-places/sections/${sectionForm.section.id}`, body)
              : () => post('/api/work-places/sections', body), 'Секция сохранена');
            setSectionForm(null);
          }} />
      )}
      {albumForm && (
        <AlbumForm open item={albumForm.album} sectionId={albumForm.section_id} sections={sections}
          onClose={() => setAlbumForm(null)}
          onSave={async (body) => {
            await mutate(albumForm.album
              ? () => patch(`/api/work-places/albums/${albumForm.album.id}`, body)
              : () => post('/api/work-places/albums', body), 'Альбом сохранён');
            setAlbumForm(null);
          }} />
      )}
      {siteForm && site && (
        <SiteForm open site={site} onClose={() => setSiteForm(false)}
          onSave={async (body) => {
            try { await patch(`/api/sites/${site.id}`, body); toast('Паспорт площадки обновлён', 'ok'); sites.reload(); }
            catch (e) { toast(errText(e), e && e.status === 409 ? 'warn' : 'err', 8000); }
            setSiteForm(false);
          }} />
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ *
 * Панель альбома: краткая информация + ведомость объёмов работ (ВОР)
 * ------------------------------------------------------------------ */
export function AlbumPage() {
  const app = useApp();
  const { albumId, section } = useParams();
  const location = useLocation();
  if (app.role === 'foreman') return <Navigate replace to="/structure" />;
  const legacy = { '#album-works': 'works', '#album-materials': 'materials', '#album-rd': 'rd',
    '#album-sketches': 'sketches', '#album-comments': 'comments' };
  if (!section && legacy[location.hash]) {
    return <Navigate replace to={{ pathname: `/structure/albums/${albumId}/${legacy[location.hash]}`, search: location.search }} />;
  }
  if (section && !['works', 'materials', 'rd', 'sketches', 'comments'].includes(section)) return <NotFound />;
  return <AlbumContent key={albumId} albumId={albumId} section={section} />;
}

function AlbumSteps({ overview, children }) {
  return overview ? <ActionSteps>{children}</ActionSteps> : children;
}

function AlbumContent({ albumId, section }) {
  const app = useApp();
  const mobile = useMobileWorkflow();
  const navigate = useNavigate();
  const location = useLocation();
  const overview = !section;
  const albumPath = `/structure/albums/${albumId}`;
  const { toast } = useToast();
  const [d, setD] = useState(null);
  const [loadError, setLoadError] = useState('');
  const canEdit = !!d?.can_edit && app.can.editRefs;
  const [progressOpen, setProgressOpen] = useState(false);
  const [showDetails, setShowDetails] = useState(false);
  const [showWorkDetails, setShowWorkDetails] = useState(false);
  const [itemForm, setItemForm] = useState(null);
  const [progressWork, setProgressWork] = useState(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [materialForm, setMaterialForm] = useState(null);
  const [importOpen, setImportOpen] = useState(false);
  const [openRdWorks, setOpenRdWorks] = useState(false);
  const [constructionForm, setConstructionForm] = useState(null);   // null | {item?}
  const load = () => get(`/api/work-places/albums/${albumId}`).then((value) => {
    setLoadError('');
    setD(value);
  }).catch((e) => { setLoadError(errText(e)); toast(errText(e), 'err'); });
  useEffect(() => { load(); }, [albumId]);           // eslint-disable-line
  useEffect(() => {
    if (d && overview && !mobile && ['#album-progress', '#album-constructions'].includes(location.hash)) {
      requestAnimationFrame(() => document.getElementById(location.hash.slice(1))?.scrollIntoView({ block: 'start' }));
    }
  }, [d, overview, mobile, location.hash]);
  const workTypes = useLoad(() => get('/api/refs/work-types', { active: true, limit: 1000 }), []);
  const allLocations = useLoad(() => get('/api/work-locations', { active: true }), []);
  const [sourcesModal, setSourcesModal] = useState(null);
  const [fWCategory, setFWCategory] = useState('');
  const [fWType, setFWType] = useState('');
  const [fWQ, setFWQ] = useState('');
  const [overviewMaterialsOpen, setOverviewMaterialsOpen] = useState(false);
  const categoryByWorkType = useMemo(() => {
    const m = {};
    (workTypes.data?.items || []).forEach((w) => {
      m[w.id] = { category_name: w.category_name || w.category || 'Без категории', category_id: w.category_id };
    });
    return m;
  }, [workTypes.data]);
  const locationById = useMemo(() => {
    const m = {};
    (allLocations.data?.items || []).forEach((l) => { m[l.id] = l.label || l.name; });
    return m;
  }, [allLocations.data]);

  const mutate = async (fn, okText) => {
    try { await fn(); toast(okText, 'ok'); load(); }
    catch (e) { toast(errText(e), e && e.status === 409 ? 'warn' : 'err', 9000); load(); }
  };

  if (loadError && !d) return <div className="stack"><Link to="/structure">← Древо объекта</Link>
    <Notice kind="err" title="Не удалось открыть альбом">{loadError}</Notice></div>;
  if (!d) return <div className="stack"><Link to="/structure">← Древо объекта</Link><Loading /></div>;

  const openImport = () => navigate(`${albumPath}/rd`);

  const removeProgressWork = (r) => {
    const ids = r.editable_item_ids;
    const message = `Удалить из ведомости позиции работы «${r.name}»? Позиций: ${ids.length}.\n`
      + 'Фактические объёмы и данные Excel сохранятся.';
    if (window.confirm(message)) {
      mutate(() => post(`/api/work-places/albums/${albumId}/boq/remove`, { item_ids: ids }), 'Позиции удалены из ведомости');
    }
  };

  const hasPdfPlan = d.progress?.pdf_revision != null;
  const materialRows = d.materials || [];
  const materials = showDetails ? materialRows : albumTotals(materialRows, MATERIAL_TOTALS);
  const byConstruction = new Map();
  materialRows.forEach((r) => {
    if (!r.construction_id) return;
    const items = byConstruction.get(r.construction_id) || [];
    items.push(r);
    byConstruction.set(r.construction_id, items);
  });
  const workRows = d.boq || [];
  const progressItems = progressWork
    ? workRows.filter((item) => progressWork.editable_item_ids.includes(item.id) && !item.read_only)
    : [];
  const editProgressWork = (row) => {
    const items = workRows.filter((item) => row.editable_item_ids.includes(item.id) && !item.read_only);
    if (items.length === 1) setItemForm({ item: items[0] });
    else if (items.length > 1) setProgressWork(row);
  };
  const boq = showWorkDetails ? workRows : albumTotals(workRows.filter((r) => r.planned_volume != null), {
    ref: 'work_type_id', name: 'work_type', plan: 'planned_volume', actual: 'fact_volume',
  }).map((r) => ({ ...r, percent: r.planned_volume > 0 ? r.fact_volume / r.planned_volume * 100 : null }));
  const constructions = d.constructions || [];
  const openSources = async (workItemId, title) => {
    if (!workItemId) return;
    setSourcesModal({ title, loading: true, items: [] });
    try {
      const res = await get(`/api/work-items/${workItemId}/sources`);
      setSourcesModal({ title, items: Array.isArray(res) ? res : (res?.items || []), loading: false });
    } catch (e) {
      setSourcesModal({ title, error: errText(e), items: [], loading: false });
    }
  };
  const normWorks = normalizeWorkRows(workRows, categoryByWorkType);
  const optUniq = (arr) => Array.from(new Map(arr.filter(([id]) => id != null && id !== '').map(([id, label]) => [String(id), label])).entries())
    .map(([id, title]) => ({ id, title })).sort((a, b) => String(a.title).localeCompare(String(b.title), 'ru'));
  const wCatOpts = optUniq(normWorks.map((r) => [r.categoryId || r.categoryName, r.categoryName]));
  const wTypeOpts = optUniq(normWorks.map((r) => [r.typeId || r.typeName, r.typeName]));
  const filteredWorkRows = workRows.filter((r, i) => {
    const n = normWorks[i];
    if (fWCategory && String(n.categoryId || n.categoryName) !== String(fWCategory)) return false;
    if (fWType && String(n.typeId || n.typeName) !== String(fWType)) return false;
    if (fWQ.trim()) {
      const hay = `${r.work_type || ''} ${r.construction?.designation || ''} ${r.location_label || ''} ${n.categoryName}`.toLowerCase();
      if (!hay.includes(fWQ.trim().toLowerCase())) return false;
    }
    return true;
  });
  const renderWorkActions = (r) => (
    <span className="btn-row" style={{ flexWrap: 'wrap' }}>
      {r.id && <Btn sm kind="ghost" onClick={() => openSources(r.id, `${r.work_type}${r.construction?.designation ? ` · ${r.construction.designation}` : ''}`)}>Источники</Btn>}
      {canEdit && d.is_active && !r.read_only && (
        <>
          <Btn sm onClick={() => setItemForm({ item: r })}><Translate id="common.edit" /></Btn>
          <Btn sm kind="ghost" onClick={() => window.confirm('Удалить позицию ведомости?')
            && mutate(() => del(`/api/work-places/album-work-items/${r.id}`), 'Позиция удалена')}><Translate id="common.delete" /></Btn>
        </>
      )}
    </span>
  );
  const base = `/api/work-places/albums/${albumId}`;
  const scopeColumns = [
    { key: 'construction_name', title: 'Наименование конструкции',
      render: (r) => r.construction ? (r.construction.is_group ? `${r.construction.name} (группа)` : r.construction.name) : 'Без привязки' },
    { key: 'designation', title: 'Обозначение', render: (r) => r.construction?.designation || '—' },
  ];
  return (
    <div className="album-page stack">
      <Link className="album-back" to={overview ? '/structure' : albumPath}>
        {overview ? '← Древо объекта' : `← Альбом ${d.code}`}
      </Link>
      <PageHeader title={`Альбом ${d.code}`} subtitle={d.name || undefined} />
      <nav className="album-page-nav" aria-label="Разделы альбома">
        <Link to={albumPath} aria-current={overview && location.hash !== '#album-constructions' ? 'page' : undefined}>Прогресс</Link>
        <Link to={`${albumPath}/works`} aria-current={section === 'works' ? 'page' : undefined}>Работы</Link>
        <Link to={`${albumPath}/materials`} aria-current={section === 'materials' ? 'page' : undefined}>Материалы</Link>
        {!mobile && <Link to={`${albumPath}#album-constructions`} aria-current={overview && location.hash === '#album-constructions' ? 'location' : undefined}>Конструкции</Link>}
        {canEdit && d.is_active && <Link to={`${albumPath}/rd`} aria-current={section === 'rd' ? 'page' : undefined}>Импорт РД</Link>}
        {canEdit && <Link to={`${albumPath}/sketches`} aria-current={section === 'sketches' ? 'page' : undefined}>Эскизы</Link>}
        {canEdit && <Link to={`${albumPath}/comments`} aria-current={section === 'comments' ? 'page' : undefined}>Комментарии</Link>}
      </nav>
      <AlbumSteps overview={overview}>
      {overview && <div className="pill-list" style={{ marginBottom: 8 }}>
        {d.kind && <span className="chip">Раздел: {d.kind}</span>}
        {d.section && <span className="chip">Секция: {d.section}</span>}
        {d.issued_at && <span className="chip">Выдан: {dmy(d.issued_at)}</span>}
        <span className="chip">Бетон: {nf(d.concrete_volume, 2)} м³</span>
        <span className="chip">Арматура: {d.rebar_positions} поз. · {nf(d.rebar_planned, 1)} кг</span>
        {(d.former_codes || []).length > 0
          && <span className="chip">Прежние шифры: {d.former_codes.join(', ')}</span>}
      </div>}

      {overview && !d.rebar_positions && canEdit && d.is_active && <Notice kind="info">
        {d.rd_rebar_status === 'ready'
          ? 'Арматура распознана в утверждённом PDF. Подтвердите перенос, чтобы она появилась в альбоме.'
          : d.rd_rebar_status === 'check_transfer'
            ? 'В утверждённом PDF есть арматура, но в альбоме её нет. Проверьте подтверждённые позиции в спецификации и объёмы в разделе «Материалы».'
            : 'В альбоме нет данных об арматуре. Проверьте спецификации РД.'}{' '}
        <Btn sm onClick={openImport}>Открыть импорт РД</Btn>
      </Notice>}
      {overview && <section id="album-progress" aria-label="Прогресс по альбому">
        <div className="card flat" style={{ marginBottom: 10 }}>
          <div className="spread" style={{ alignItems: 'center', flexWrap: 'wrap' }}>
            <span className="small"><b>Источник проектных объёмов:</b> альбом {d.code}
              {(d.progress?.pdf_revision || d.rd_pdf_revision) ? `, рев. ${d.progress?.pdf_revision || d.rd_pdf_revision}` : ''} · PDF</span>
            {d.has_rd_pdf !== false && <Btn sm onClick={() => download(`/api/work-places/albums/${albumId}/rd-pdf`, undefined, `${d.code}.pdf`).catch((e) => toast(errText(e), 'err'))}>Скачать PDF</Btn>}
          </div>
        </div>
        <MaterialHistory stats={d.excel_history} progress={d.progress}
          onEditWork={canEdit && d.is_active ? editProgressWork : undefined}
          onOpenHistory={canEdit && d.is_active ? () => {
            setHistoryOpen(true);
            requestAnimationFrame(() => document.getElementById('album-excel-history')?.scrollIntoView({ block: 'start' }));
          } : undefined}
          onRemoveWork={canEdit && d.is_active ? removeProgressWork : undefined}
          onSettings={canEdit && d.is_active && d.progress ? () => setProgressOpen(true) : undefined}
          onAddRdWorks={canEdit && d.is_active ? () => setOpenRdWorks(true) : undefined} />
        <div className="card" style={{ marginTop: 12 }}>
          <h3 style={{ marginTop: 0 }}>Работы (проект / факт)</h3>
          <GroupedWorkTable rows={d.progress?.work_rows?.length ? d.progress.work_rows : workRows}
            categoryByWorkType={categoryByWorkType}
            renderActions={renderWorkActions}
            empty="Позиций работ пока нет" />
        </div>
        <div className="card" style={{ marginTop: 12 }}>
          <div className="spread">
            <button type="button" aria-expanded={overviewMaterialsOpen} onClick={() => setOverviewMaterialsOpen((v) => !v)}
              style={{ background: 'none', border: 0, cursor: 'pointer', font: 'inherit', padding: 0 }}>
              <h3 style={{ margin: 0, display: 'inline' }}>{overviewMaterialsOpen ? '▾' : '▸'} Материалы (потребность / расход)</h3>
            </button>
            <Link className="small" to={`${albumPath}/materials`}>Все материалы и правка →</Link>
          </div>
          {overviewMaterialsOpen && <Table compact rows={materialRows} empty="Материалов пока нет" columns={[
            { key: 'name', title: 'Материал' }, { key: 'unit', title: 'Ед.' },
            { key: 'planned_quantity', title: 'Потребность по РД', num: true, render: (r) => r.planned_quantity == null ? '—' : nf(r.planned_quantity, 3) },
            { key: 'used_quantity', title: 'Расход', num: true, render: (r) => nf(r.used_quantity || 0, 3) },
          ]} />}
        </div>
      </section>}
      {overview && historyOpen && canEdit && <section id="album-excel-history" className="card" aria-label="Строки Excel">
        <div className="spread"><h2>Строки Excel по альбому</h2><Btn sm onClick={() => setHistoryOpen(false)}>Свернуть</Btn></div>
        <AlbumExcelHistory albumId={albumId} siteId={d.site_id} onChange={load} />
      </section>}
      {overview && openRdWorks && canEdit && d.is_active &&
        <RdProgressWorks key={albumId} album={d} workTypes={workTypes.data?.items || []}
          onClose={() => setOpenRdWorks(false)} onReview={() => { setOpenRdWorks(false); openImport(); }}
          onApplied={({ counts, already_applied }) => {
            toast(already_applied ? 'Ревизия уже сохранена в альбоме'
              : `Сохранено. Добавлено: ${counts.create || 0} · Обновлено: ${counts.update || 0}`, 'ok');
            setOpenRdWorks(false);
            load();
            workTypes.reload();
          }} />}
      {section === 'works' && <section id="album-works" className="card album-section" aria-labelledby="album-works-title">
        <header className="spread album-section-header">
          <div><h2 id="album-works-title">Работы</h2><p>Ведомость объёмов работ по альбому</p></div>
          {canEdit && d.is_active && <div className="btn-row">
            {!hasPdfPlan && <Btn sm kind="primary" icon="+" onClick={() => setItemForm({})}>Добавить работу</Btn>}
            <Btn sm onClick={() => setImportOpen(true)}>{hasPdfPlan ? 'Сверить ведомость Excel' : 'Импорт из Excel'}</Btn>
          </div>}
        </header>
      <div className="filters" style={{ flexWrap: 'wrap', margin: '8px 0' }}>
        <Field label="Категория работ"><Select value={fWCategory} placeholder="Все" options={wCatOpts} onChange={(e) => setFWCategory(e.target.value)} /></Field>
        <Field label="Тип конструкции"><Select value={fWType} placeholder="Все" options={wTypeOpts} onChange={(e) => setFWType(e.target.value)} /></Field>
        <Field label="Поиск" className="grow"><Input value={fWQ} onChange={(e) => setFWQ(e.target.value)} placeholder="Марка, работа, место…" /></Field>
        {(fWCategory || fWType || fWQ) && <Btn sm kind="ghost" onClick={() => { setFWCategory(''); setFWType(''); setFWQ(''); }}>Сбросить</Btn>}
      </div>
      <Btn sm onClick={() => setShowWorkDetails((prev) => !prev)}>
        {showWorkDetails ? 'Свод по видам работ' : 'Детализация работ по конструкциям'}
      </Btn>
      {showWorkDetails
        ? <GroupedWorkTable rows={filteredWorkRows} categoryByWorkType={categoryByWorkType} renderActions={renderWorkActions} empty="Позиций пока нет — добавьте виды работ и объёмы." />
        : <CategoryWorkSummary rows={filteredWorkRows} categoryByWorkType={categoryByWorkType} renderActions={renderWorkActions} />}
      <div className="small muted" style={{ marginTop: 6 }}>
        Позиций в выборке: {filteredWorkRows.length}. Подытоги выводятся раздельно по единицам измерения.
      </div>

      </section>}

      {section === 'materials' && <section id="album-materials" className="card album-section" aria-labelledby="album-materials-title">
        <header className="spread album-section-header">
          <div><h2 id="album-materials-title">Материалы</h2><p>Потребность по РД и расход</p></div>
          {canEdit && d.is_active && <div className="btn-row">
            {!hasPdfPlan && <Btn sm kind="primary" icon="+" onClick={() => setMaterialForm({})}>Добавить материал</Btn>}
            <Btn sm onClick={() => setImportOpen(true)}>{hasPdfPlan ? 'Сверить ведомость Excel' : 'Импорт из Excel'}</Btn>
          </div>}
        </header>
        <Btn sm onClick={() => setShowDetails((prev) => !prev)}>
          {showDetails ? 'Свод по материалам' : 'Детализация по конструкциям'}
        </Btn>
        <Table compact rows={materials} empty="Потребность по РД пока не внесена" columns={[
        { key: 'name', title: 'Материал' }, { key: 'code', title: 'Код' }, ...(showDetails ? scopeColumns : []), { key: 'unit', title: 'Ед.' },
        { key: 'planned_quantity', title: 'Потребность по РД', num: true,
          render: (r) => r.planned_quantity == null ? '—' : nf(r.planned_quantity, 3) },
        { key: 'used_quantity', title: 'Расход', num: true, render: (r) => nf(r.used_quantity || 0, 3) },
        showDetails && { key: 'note', title: 'Примечание' },
        showDetails && canEdit && d.is_active && { key: 'actions', title: '', render: (r) => r.read_only ? null : <span className="btn-row">
          <Btn sm onClick={() => setMaterialForm(r)}><Translate id="common.edit" /></Btn>
          <Btn sm kind="ghost" onClick={() => window.confirm('Удалить позицию материала?')
            && mutate(() => del(`${base}/materials/${r.material_id}${r.construction_id ? `?construction_id=${r.construction_id}` : ""}`), 'Позиция удалена')}><Translate id="common.delete" /></Btn>
        </span> },
      ].filter(Boolean)} />
      </section>}

      {overview && <section id="album-constructions" className="card album-section" aria-labelledby="album-constructions-title">
        <header className="spread album-section-header">
          <div><h2 id="album-constructions-title">Конструкции</h2><p>Тип → семейство марки → марка: проект и факт работ, отдельно материалы</p></div>
          {canEdit && d.is_active && <div className="btn-row">
            <Btn sm kind="primary" icon="+" onClick={() => setConstructionForm({})}>Добавить конструкцию</Btn>
            <Btn sm icon="+" disabled={constructions.filter((r) => !r.is_group).length < 2}
              onClick={() => setConstructionForm({ is_group: true })}>Создать группу</Btn>
            <Btn sm onClick={() => setImportOpen(true)}>{hasPdfPlan ? 'Сверить ведомость Excel' : 'Импорт из Excel'}</Btn>
          </div>}
        </header>
        <ConstructionHierarchy rows={constructions} workRows={workRows}
          materialsFor={(r) => albumTotals(byConstruction.get(r.id) || [], MATERIAL_TOTALS)}
          locationById={locationById}
          canEdit={canEdit && d.is_active} onEdit={setConstructionForm} onDelete={(r) =>
            mutate(() => del(`${base}/constructions/${r.id}`), 'Конструкция удалена')} />
      </section>}

      {section === 'rd' && canEdit && d.is_active && <section id="album-rd" className="card album-section">
        <header className="album-section-header"><h2>Импорт РД (PDF)</h2></header>
        <RdReview album={d} workTypes={workTypes.data?.items || []}
          onApplied={({ counts, already_applied }) => {
            toast(already_applied ? 'Ревизия уже сохранена в альбоме'
              : `Сохранено. Добавлено: ${counts.create || 0} · Обновлено: ${counts.update || 0}`, 'ok');
            load();
            workTypes.reload();
          }} />
      </section>}
      {section === 'sketches' && canEdit && <section id="album-sketches" className="card album-section">
        <header className="album-section-header"><h2>Эскизы деталей</h2></header>
        <RdAlbumSketches key={albumId} albumId={albumId} />
      </section>}
      {section === 'comments' && canEdit && <section id="album-comments" className="card album-section">
        <header className="album-section-header"><h2>Комментарии</h2></header>
        <RdAlbumComments key={albumId} albumId={albumId} />
      </section>}
      {((section === 'rd' && (!canEdit || !d.is_active)) || (['sketches', 'comments'].includes(section) && !canEdit)) &&
        <Notice kind="err" title="Раздел недоступен">Проверьте права доступа и состояние альбома.</Notice>}
      </AlbumSteps>
      {progressOpen && <AlbumProgressSettings albumId={albumId} progress={d.progress}
        onClose={() => setProgressOpen(false)} onSave={(columns) => {
          setD((prev) => ({ ...prev, progress: { ...prev.progress, columns } }));
          setProgressOpen(false);
          toast('Настройка прогресса сохранена', 'ok');
        }} />}
      {importOpen && <AlbumImport album={d} onClose={() => setImportOpen(false)} onApplied={(counts) => {
        setImportOpen(false);
        toast(`Добавлено: ${counts.create} · Обновлено: ${counts.update} · Пропущено: ${counts.skip}`, 'ok');
        load();
        workTypes.reload();
      }} />}
      {constructionForm && <ConstructionForm item={constructionForm} rows={constructions}
        onClose={() => setConstructionForm(null)} onSave={async (body) => {
          if (constructionForm.id) await put(`${base}/constructions/${constructionForm.id}`, body);
          else await post(`${base}/constructions`, body);
          setConstructionForm(null);
          toast('Сохранено', 'ok');
          load();
        }} />}
      {sourcesModal && <SourcesModal state={sourcesModal} onClose={() => setSourcesModal(null)} />}
      {materialForm && <AlbumMaterialForm item={materialForm} constructions={constructions} onClose={() => setMaterialForm(null)}
        onSave={async (body) => {
          await put(`/api/work-places/albums/${albumId}/materials`, body);
          setMaterialForm(null);
          load();
          toast('Материал сохранён', 'ok');
        }} />}

      {progressWork && !itemForm && canEdit && d.is_active && (
        <Modal open title={`Позиции ведомости: ${progressWork.name}`} onClose={() => setProgressWork(null)}>
          <p>Выберите позицию, чтобы изменить объём работ по конструкции.</p>
          <Table compact rows={progressItems} empty="Доступных позиций нет" columns={[
            ...scopeColumns,
            { key: 'plan', title: hasPdfPlan ? 'Объём работ по РД' : 'Объём по ведомости', render: (r) => historyAmount(r.planned_volume, r.unit) },
            { key: 'act', title: 'Действия', render: (r) => (
              <Btn sm onClick={() => setItemForm({ item: r })}><Translate id="common.edit" /></Btn>
            ) },
          ]} />
        </Modal>
      )}

      {itemForm && (
        <BoqItemForm open fromRd={hasPdfPlan} item={itemForm.item} constructions={constructions.filter((r) => !r.is_group)} workTypes={(workTypes.data && workTypes.data.items) || []}
          onClose={() => setItemForm(null)}
          onSave={async (body) => {
            if (itemForm.item) await patch(`/api/work-places/album-work-items/${itemForm.item.id}`, body);
            else await post(`/api/work-places/albums/${albumId}/boq`, body);
            setItemForm(null);
            setProgressWork(null);
            toast('Позиция сохранена', 'ok');
            load();
            if (body.reference) workTypes.reload();
          }} />
      )}
    </div>
  );
}

const emptyReference = { name: '', code: '', unit_id: '' };
const referencePayload = (draft) => ({ name: draft.name.trim(), code: draft.code.trim() || null,
  unit_id: Number(draft.unit_id) });
const validReference = (draft) => !!(draft.name.trim() && draft.unit_id);

function NewAlbumReference({ draft, onChange }) {
  const units = useLoad(() => get('/api/refs/units', { active: true, limit: 300 }), []);
  const change = (key) => (e) => onChange({ ...draft, [key]: e.target.value });
  return <>
    <Field label="Наименование новой позиции">
      <Input maxLength={255} value={draft.name} onChange={change('name')} />
    </Field>
    <Field label="Код (необязательно)"><Input maxLength={32} value={draft.code} onChange={change('code')} /></Field>
    <Field label="Единица измерения">
      <Select value={draft.unit_id} options={units.data?.items || []} titleKey="name"
        placeholder="Выберите…" onChange={change('unit_id')} />
    </Field>
    {units.error && <Notice kind="err">{errText(units.error)}</Notice>}
    <p className="small muted">После сохранения позиция появится в каталоге объекта и в подборе сменного отчёта.</p>
  </>;
}

function AlbumMaterialForm({ item, constructions, onClose, onSave }) {
  const [createRef, setCreateRef] = useState(false);
  const [draft, setDraft] = useState(emptyReference);
  const [scope, setScope] = useState(item.construction_id || '');
  const [id, setId] = useState(item.material_id || '');
  const [quantity, setQuantity] = useState(item.planned_quantity ?? '');
  const [note, setNote] = useState(item.note || '');
  const [query, setQuery] = useState('');
  const [search, setSearch] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const materials = useLoad(() => get('/api/refs/materials', { active: true, limit: 100, search }),
    [search, createRef], { skip: !!item.material_id || createRef });
  return <Modal open narrow onClose={onClose} title="Потребность по РД в материале"
    footer={<Btn kind="primary" busy={busy} disabled={!(createRef ? validReference(draft) : id) || (!scope && (!item.id || !!item.construction_id)) || quantity === '' || Number(quantity) < 0}
      onClick={async () => {
        setBusy(true); setError('');
        try { await onSave({ item_id: item.id || null, construction_id: Number(scope) || null, material_id: createRef ? null : Number(id),
          reference: createRef ? referencePayload(draft) : null, planned_quantity: Number(quantity), note: note.trim() || null }); }
        catch (e) { setError(errText(e)); }
        finally { setBusy(false); }
      }}><Translate id="common.save" /></Btn>}>
    {error && <Notice kind="err">{error}</Notice>}
    {!item.material_id && <Check label="Создать новый материал в каталоге" checked={createRef}
      onChange={(e) => setCreateRef(e.target.checked)} />}
    {item.material_id ? <p>{item.name} · {item.unit}</p> : createRef
      ? <NewAlbumReference draft={draft} onChange={setDraft} /> : <>
      <Field label="Поиск по справочнику">
        <Input value={query} onChange={(e) => setQuery(e.target.value)} />
        <Btn sm onClick={() => { setId(''); setSearch(query.trim()); }}>Найти</Btn>
      </Field>
      {materials.error && <Notice kind="err">{errText(materials.error)}</Notice>}
      <Field label="Материал">
        <Select value={id} placeholder="Выберите…" onChange={(e) => setId(e.target.value)}>
          {(materials.data?.items || []).filter((m) => m.unit_id).map((m) =>
            <option key={m.id} value={m.id}>{m.name} · {m.unit}</option>)}
        </Select>
      </Field>
    </>}
    <ConstructionSelect rows={constructions} value={scope} onChange={setScope} allowEmpty={!!item.id && !item.construction_id} />
    {!constructions.length && <Notice>Добавьте конструкцию во вкладке «Конструкции».</Notice>}
    <Field label="Количество по РД"><Num min="0" value={quantity} onChange={(e) => setQuantity(e.target.value)} /></Field>
    <Field label="Примечание"><Input value={note} maxLength={2000} onChange={(e) => setNote(e.target.value)} /></Field>
  </Modal>;
}

function BoqItemForm({ open, onClose, onSave, fromRd, item, workTypes, constructions }) {
  const [createRef, setCreateRef] = useState(false);
  const [draft, setDraft] = useState(emptyReference);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [f, setF] = useState({
    work_type_id: (item && item.work_type_id) || '',
    construction_id: item?.construction_id || '',
    planned_volume: (item && item.planned_volume) || 0,
    note: (item && item.note) || '',
    sort_order: (item && item.sort_order) || 0,
    is_active: item ? item.is_active !== false : true,
    location_id: item?.location_id || null,
  });
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));
  const savedWork = item && !workTypes.some((w) => w.id === item.work_type_id)
    ? { id: item.work_type_id, name: item.work_type, unit: item.unit } : null;
  const choices = savedWork ? [savedWork, ...workTypes] : workTypes;
  const wt = choices.find((w) => String(w.id) === String(f.work_type_id));
  return (
    <Modal open={open} onClose={onClose} narrow title={item ? 'Позиция ведомости' : 'Новая работа в альбом'}
      footer={(
        <>
          <Btn kind="ghost" onClick={onClose}><Translate id="common.cancel" /></Btn>
          <Btn kind="primary" busy={busy} disabled={!(createRef ? validReference(draft) : f.work_type_id)} onClick={async () => {
              setBusy(true); setError('');
              try {
                await onSave({
                  work_type_id: createRef ? null : Number(f.work_type_id),
                  ...(createRef ? { reference: referencePayload(draft) } : {}),
                  construction_id: Number(f.construction_id) || null,
                  location_id: f.location_id ? Number(f.location_id) : null,
                  unit_id: createRef ? Number(draft.unit_id)
                    : item && String(item.work_type_id) === String(f.work_type_id) ? item.unit_id : wt?.unit_id || null,
                  planned_volume: Number(f.planned_volume || 0),
                  note: f.note.trim() || null,
                  sort_order: Number(f.sort_order || 0),
                  is_active: createRef || !!f.is_active,
                });
              } catch (e) { setError(errText(e)); }
              finally { setBusy(false); }
            }}><Translate id="common.save" /></Btn>
        </>
      )}>
      {error && <Notice kind="err">{error}</Notice>}
      {!item && <Check label="Создать новый вид работ в каталоге" checked={createRef}
        onChange={(e) => setCreateRef(e.target.checked)} />}
      {createRef ? <NewAlbumReference draft={draft} onChange={setDraft} /> : <Field label="Вид работы *" hint={wt ? `Единица: ${wt.unit || '—'}` : undefined}>
        <Select value={f.work_type_id} placeholder="— выберите —" onChange={(e) => set('work_type_id', e.target.value)}>
          {choices.map((w) => (
            <option key={w.id} value={w.id}>{w.name}{w.code ? ` (${w.code})` : ''}</option>
          ))}
        </Select>
      </Field>}
      <ConstructionSelect rows={constructions} value={f.construction_id}
        onChange={(value) => set('construction_id', value)} allowEmpty label="Конструкция (необязательно)" />
      <Field label="Место выполнения работ">
        <LocationSelect value={f.location_id} onChange={(id) => set('location_id', id)} />
      </Field>
      <div className="grid cols-2">
        <Field label={fromRd ? "Объём работ по РД" : "Объём по ведомости"}><Num value={f.planned_volume} onChange={(e) => set('planned_volume', e.target.value)} /></Field>
        <Field label="Порядок"><Num value={f.sort_order} onChange={(e) => set('sort_order', e.target.value)} /></Field>
      </div>
      <Field label="Примечание"><Input value={f.note} onChange={(e) => set('note', e.target.value)} /></Field>
      {!createRef && <Check label="Позиция активна" checked={f.is_active} onChange={(e) => set('is_active', e.target.checked)} />}
    </Modal>
  );
}

/* ------------------------------------------------------------------ *
 * Формы зоны / секции / альбома / паспорта
 * ------------------------------------------------------------------ */
function ZoneForm({ open, onClose, onSave, zone, parentId, zones }) {
  const [f, setF] = useState({
    name: (zone && zone.name) || '', code: (zone && zone.code) || '',
    kind: (zone && zone.kind) || '', sort_order: (zone && zone.sort_order) || 0,
    parent_id: (zone && zone.parent_id) || parentId || '',
  });
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));
  return (
    <Modal open={open} onClose={onClose} narrow title={zone ? `Зона: ${zone.name}` : 'Новая зона'}
      footer={(
        <>
          <Btn kind="ghost" onClick={onClose}><Translate id="common.cancel" /></Btn>
          <Btn kind="primary" disabled={!f.name.trim()} onClick={() => onSave({
            name: f.name.trim(), code: f.code.trim() || null, kind: f.kind.trim() || null,
            sort_order: Number(f.sort_order || 0),
            parent_id: f.parent_id ? Number(f.parent_id) : null,
          })}><Translate id="common.save" /></Btn>
        </>
      )}>
      <Field label="Название *"><Input value={f.name} onChange={(e) => set('name', e.target.value)} /></Field>
      <div className="grid cols-2">
        <Field label="Код"><Input value={f.code} onChange={(e) => set('code', e.target.value)} placeholder="АВК-1" /></Field>
        <Field label="Тип узла">
          <Input list="zone-kinds" value={f.kind} onChange={(e) => set('kind', e.target.value)}
            placeholder="объект / блок / участок" />
        </Field>
      </div>
      <datalist id="zone-kinds">
        {['объект', 'корпус', 'блок', 'секция', 'участок', 'захватка', 'ярус', 'зона'].map((k) => <option key={k} value={k} />)}
      </datalist>
      <Field label="Родительский узел">
        <Select value={f.parent_id} placeholder="— корень —" onChange={(e) => set('parent_id', e.target.value)}>
          {zones.filter((z) => !zone || z.id !== zone.id).map((z) => (
            <option key={z.id} value={z.id}>{z.name}{z.code ? ` (${z.code})` : ''}</option>
          ))}
        </Select>
      </Field>
      <Field label="Порядок сортировки"><Num value={f.sort_order} onChange={(e) => set('sort_order', e.target.value)} /></Field>
    </Modal>
  );
}

function SectionForm({ open, onClose, onSave, item, zoneId, zones }) {
  const [f, setF] = useState({
    name: (item && item.name) || '', code: (item && item.code) || '',
    zone_id: (item && item.zone_id) || zoneId || '', is_subobject: !!(item && item.is_subobject),
    sort_order: (item && item.sort_order) || 0, is_active: item ? item.is_active !== false : true,
  });
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));
  return (
    <Modal open={open} onClose={onClose} narrow title={item ? `Секция: ${item.name}` : 'Новая секция / подобъект'}
      footer={(
        <>
          <Btn kind="ghost" onClick={onClose}><Translate id="common.cancel" /></Btn>
          <Btn kind="primary" disabled={!f.name.trim()} onClick={() => onSave({
            name: f.name.trim(), code: f.code.trim() || null,
            zone_id: f.zone_id ? Number(f.zone_id) : null,
            is_subobject: !!f.is_subobject, sort_order: Number(f.sort_order || 0),
            is_active: !!f.is_active,
          })}><Translate id="common.save" /></Btn>
        </>
      )}>
      <Field label="Название *"><Input value={f.name} onChange={(e) => set('name', e.target.value)} placeholder="Секция 5" /></Field>
      <div className="grid cols-2">
        <Field label="Код"><Input value={f.code} onChange={(e) => set('code', e.target.value)} /></Field>
        <Field label="Ветка древа (зона)">
          <Select value={f.zone_id} placeholder="—" onChange={(e) => set('zone_id', e.target.value)}>
            {zones.map((z) => <option key={z.id} value={z.id}>{z.name}{z.code ? ` (${z.code})` : ''}</option>)}
          </Select>
        </Field>
      </div>
      <Check label="Это подобъект (не секция)" checked={f.is_subobject} onChange={(e) => set('is_subobject', e.target.checked)} />
      <div className="grid cols-2">
        <Field label="Порядок"><Num value={f.sort_order} onChange={(e) => set('sort_order', e.target.value)} /></Field>
        <Field label=" "><Check label="Активна" checked={f.is_active} onChange={(e) => set('is_active', e.target.checked)} /></Field>
      </div>
    </Modal>
  );
}

function AlbumForm({ open, onClose, onSave, item, sectionId, sections }) {
  const [f, setF] = useState({
    code: (item && item.code) || '', name: (item && item.name) || '', kind: (item && item.kind) || 'КЖ',
    section_id: (item && item.section_id) || sectionId || '', former_codes: ((item && item.former_codes) || []).join(', '),
    issued_at: (item && item.issued_at) || '', sort_order: (item && item.sort_order) || 0,
    is_active: item ? item.is_active !== false : true,
  });
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));
  const normalized = f.code.trim().toUpperCase().replace(/^([А-ЯA-Z]+)\s*(\d)/, '$1-$2');
  return (
    <Modal open={open} onClose={onClose} title={item ? `Альбом: ${item.code}` : 'Новый альбом РД'}
      footer={(
        <>
          <Btn kind="ghost" onClick={onClose}><Translate id="common.cancel" /></Btn>
          <Btn kind="primary" disabled={!f.code.trim()} onClick={() => onSave({
            code: f.code.trim(), name: f.name.trim() || null, kind: f.kind.trim() || null,
            section_id: f.section_id ? Number(f.section_id) : null,
            former_codes: f.former_codes.split(',').map((x) => x.trim()).filter(Boolean),
            issued_at: f.issued_at || null, sort_order: Number(f.sort_order || 0),
            is_active: !!f.is_active,
          })}><Translate id="common.save" /></Btn>
        </>
      )}>
      <div className="grid cols-2">
        <Field label="Шифр альбома *" hint={`Сервер нормализует: ${normalized}`}>
          <Input value={f.code} onChange={(e) => set('code', e.target.value)} placeholder="КЖ 15.1" />
        </Field>
        <Field label="Раздел">
          <Input list="album-kinds" value={f.kind} onChange={(e) => set('kind', e.target.value)} placeholder="КЖ / КМ / АР" />
        </Field>
      </div>
      <datalist id="album-kinds">
        {['КЖ', 'КМ', 'АР', 'ОВ', 'ВК', 'ЭОМ', 'СС', 'ТХ'].map((k) => <option key={k} value={k} />)}
      </datalist>
      <Field label="Название альбома"><Input value={f.name} onChange={(e) => set('name', e.target.value)} /></Field>
      <div className="grid cols-3">
        <Field label="Секция / подобъект (ветка древа)">
          <Select value={f.section_id} placeholder="—" onChange={(e) => set('section_id', e.target.value)}>
            {sections.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </Select>
        </Field>
        <Field label="Дата выдачи"><DateInput value={f.issued_at || ''} onChange={(e) => set('issued_at', e.target.value)} /></Field>
        <Field label="Порядок"><Num value={f.sort_order} onChange={(e) => set('sort_order', e.target.value)} /></Field>
      </div>
      <Field label="Прежние шифры (через запятую)" hint="Участвуют в поиске и в отчётах как «ранее …»">
        <Input value={f.former_codes} onChange={(e) => set('former_codes', e.target.value)} placeholder="КЖ-29, КЖ 29" />
      </Field>
      <Check label="Активен" checked={f.is_active} onChange={(e) => set('is_active', e.target.checked)} />
    </Modal>
  );
}

function SiteForm({ open, onClose, onSave, site }) {
  const [f, setF] = useState({
    name: site.name || '', code: site.code || '', address: site.address || '',
    customer: site.customer || '', general_contractor: site.general_contractor || '',
    start_date: site.start_date || '', end_date: site.end_date || '',
    description: site.description || '', is_active: site.is_active !== false,
  });
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));
  return (
    <Modal open={open} onClose={onClose} title="Паспорт площадки"
      footer={(
        <>
          <Btn kind="ghost" onClick={onClose}><Translate id="common.cancel" /></Btn>
          <Btn kind="primary" disabled={!f.name.trim()} onClick={() => onSave({
            name: f.name.trim(), code: f.code.trim() || null, address: f.address.trim() || null,
            customer: f.customer.trim() || null, general_contractor: f.general_contractor.trim() || null,
            start_date: f.start_date || null, end_date: f.end_date || null,
            description: f.description.trim() || null, is_active: f.is_active,
          })}><Translate id="common.save" /></Btn>
        </>
      )}>
      <Field label="Название объекта *"><Input value={f.name} onChange={(e) => set('name', e.target.value)} /></Field>
      <div className="grid cols-2">
        <Field label="Код"><Input value={f.code} onChange={(e) => set('code', e.target.value)} placeholder="ГОР-АВК" /></Field>
        <Field label="Сроки строительства">
          <div className="btn-row" style={{ gap: 6 }}>
            <DateInput value={f.start_date || ''} onChange={(e) => set('start_date', e.target.value)} />
            <span className="muted">…</span>
            <DateInput value={f.end_date || ''} onChange={(e) => set('end_date', e.target.value)} />
          </div>
        </Field>
      </div>
      <Field label="Заказчик"><Input value={f.customer} onChange={(e) => set('customer', e.target.value)} /></Field>
      <Field label="Генподрядчик"><Input value={f.general_contractor} onChange={(e) => set('general_contractor', e.target.value)} /></Field>
      <Field label="Адрес"><Input value={f.address} onChange={(e) => set('address', e.target.value)} /></Field>
      <Field label="Описание"><Area rows={3} value={f.description} onChange={(e) => set('description', e.target.value)} /></Field>
      <Check checked={f.is_active} onChange={(e) => set('is_active', e.target.checked)}>Объект активен</Check>
    </Modal>
  );
}

/* ---------------- Вспомогательные компоненты Задачи 5 ---------------- */

function collectAlbums(nodes) {
  const out = [];
  const walk = (list) => (list || []).forEach((n) => {
    if (n.type === 'album') out.push(n);
    walk(n.children);
  });
  walk(nodes);
  return out;
}

function renderPlaceNode(n, placesTree, canEdit, setLocationForm) {
  const kids = n.children || [];
  const remove = async () => {
    if (!window.confirm(`Удалить место «${n.label || n.name}»? Связанные факты не удаляются.`)) return;
    try { await del(`/api/work-locations/${n.id}`); placesTree.reload(); }
    catch (e) { window.alert(errText(e)); placesTree.reload(); }
  };
  return (
    <li key={n.id}>
      <div className="object-tree-node section">
        <Badge kind="brand">{LOCATION_KIND_LABELS[n.kind] || n.kind}</Badge>
        <b>{n.label || n.name}</b>
        {n.code && <Badge>{n.code}</Badge>}
        {n.elevation_label && <span className="tiny muted">отм. {n.elevation_label}</span>}
        {(n.point_from || n.point_to) && <span className="tiny muted">{[n.point_from, n.point_to].filter(Boolean).join(' → ')}</span>}
        {canEdit && (
          <span className="btn-row" style={{ marginLeft: 'auto' }}>
            <Btn sm onClick={() => setLocationForm({ parent_id: n.id })}>+ вложенное</Btn>
            <Btn sm kind="ghost" onClick={() => setLocationForm({ item: n })}>✎</Btn>
            <Btn sm kind="ghost" onClick={remove}>✕</Btn>
          </span>
        )}
      </div>
      {kids.length > 0 && <ul>{kids.map((c) => renderPlaceNode(c, placesTree, canEdit, setLocationForm))}</ul>}
    </li>
  );
}

function LocationForm({ item = {}, parentId = null, siteId, sections = [], onClose, onSave }) {
  const [f, setF] = useState({
    kind: item.kind || (item.parent_id || parentId ? 'room' : 'level'),
    name: item.name || '', code: item.code || '', elevation_label: item.elevation_label || '',
    axes: item.axes || '', section_id: item.section_id || '',
    system_label: item.system_label || '', point_from: item.point_from || '', point_to: item.point_to || '',
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));
  const save = async () => {
    setBusy(true); setError('');
    try {
      await onSave({
        kind: f.kind, name: f.name.trim(), site_id: Number(siteId),
        code: f.code.trim() || null, elevation_label: f.elevation_label.trim() || null,
        axes: f.axes.trim() || null, section_id: f.section_id ? Number(f.section_id) : (item.section_id || null),
        parent_id: item ? item.parent_id : (parentId || null),
        system_label: f.kind === 'network_segment' ? (f.system_label.trim() || null) : (f.system_label.trim() || null),
        point_from: f.kind === 'network_segment' ? (f.point_from.trim() || null) : null,
        point_to: f.kind === 'network_segment' ? (f.point_to.trim() || null) : null,
      });
    } catch (e) { setError(errText(e)); setBusy(false); }
  };
  return (
    <Modal open onClose={busy ? undefined : onClose} title={item?.id ? 'Изменить место' : 'Новое место выполнения работ'}
      footer={<><Btn kind="ghost" onClick={onClose}><Translate id="common.cancel" /></Btn>
        <Btn kind="primary" busy={busy} disabled={!f.name.trim()} onClick={save}><Translate id="common.save" /></Btn></>}>
      {error && <Notice kind="err">{error}</Notice>}
      <Field label="Вид места">
        <Select value={f.kind} onChange={(e) => set('kind', e.target.value)}>
          {Object.entries(LOCATION_KIND_LABELS).map(([k, title]) => <option key={k} value={k}>{title}</option>)}
        </Select>
      </Field>
      <Field label="Название *"><Input value={f.name} onChange={(e) => set('name', e.target.value)} placeholder={f.kind === 'network_segment' ? 'Участок сети К1' : 'Помещение 101 / отметка -0.050'} /></Field>
      <div className="grid cols-2">
        <Field label="Код (номер помещения)"><Input value={f.code} onChange={(e) => set('code', e.target.value)} /></Field>
        <Field label="Отметка"><Input value={f.elevation_label} onChange={(e) => set('elevation_label', e.target.value)} placeholder="-0.050" /></Field>
      </div>
      <Field label="Оси / участок"><Input value={f.axes} onChange={(e) => set('axes', e.target.value)} placeholder="А–Д / 1–5" /></Field>
      <Field label="Секция">
        <Select value={f.section_id} placeholder="— без секции —" options={sections} titleKey="name" onChange={(e) => set('section_id', e.target.value)} />
      </Field>
      {f.kind === 'network_segment' && <>
        <Field label="Система"><Input value={f.system_label} onChange={(e) => set('system_label', e.target.value)} placeholder="К1, В1, НВК" /></Field>
        <div className="grid cols-2">
          <Field label="От точки (колодца, ПК)"><Input value={f.point_from} onChange={(e) => set('point_from', e.target.value)} placeholder="КОЛ-12" /></Field>
          <Field label="До точки"><Input value={f.point_to} onChange={(e) => set('point_to', e.target.value)} placeholder="КОЛ-13" /></Field>
        </div>
      </>}
    </Modal>
  );
}

function SourcesModal({ state, onClose }) {
  return (
    <Modal open onClose={onClose} title={`Источники объёмов: ${state.title || ''}`} wide
      footer={<Btn kind="ghost" onClick={onClose}>Закрыть</Btn>}>
      {state.loading && <Loading />}
      {state.error && <Notice kind="err">{state.error}</Notice>}
      {!state.loading && !state.error && (
        <Table compact rows={state.items || []} empty="Источники не найдены" columns={[
          { key: 'origin', title: 'Источник', render: (r) => <Badge kind={r.origin === 'pdf' ? 'ok' : r.origin === 'excel' ? 'info' : 'brand'}>{r.origin}</Badge> },
          { key: 'amount', title: 'Вклад в объём', num: true, render: (r) => nf(r.amount, 3) },
          { key: 'overlap', title: 'Статус', render: (r) => r.is_overlap ? <Badge kind="warn">пересечение, не суммируется</Badge> : 'учитывается' },
          { key: 'src', title: 'Лист / строка / правило', render: (r) => [
            r.album_id ? `альбом #${r.album_id}` : null,
            r.sheet_no != null ? `лист ${r.sheet_no}` : null,
            r.source_row_id ? `стр. ${r.source_row_id}` : null,
            r.excel_row_id ? `Excel #${r.excel_row_id}` : null,
            r.rule_id ? `правило #${r.rule_id}` : null,
          ].filter(Boolean).join(' · ') || '—' },
        ]} />
      )}
    </Modal>
  );
}

function CategoryWorkSummary({ rows, categoryByWorkType, renderActions }) {
  const norm = normalizeWorkRows(rows, categoryByWorkType);
  const cats = new Map();
  norm.forEach((r) => {
    if (!cats.has(r.categoryName)) cats.set(r.categoryName, []);
    cats.get(r.categoryName).push(r);
  });
  return (
    <div className="table-wrap" style={{ marginTop: 8 }}>
      <table className="data compact">
        <thead><tr><th>Категория / Вид работ</th><th>Ед.</th><th className="num">План</th><th className="num">Факт</th><th className="num">Остаток</th><th /></tr></thead>
        <tbody>
          {Array.from(cats.entries()).sort(([a], [b]) => a.localeCompare(b, 'ru')).map(([cat, list]) => {
            const wtMap = new Map();
            list.forEach((r) => {
              const k = `${r.workType}|${r.unit}`;
              if (!wtMap.has(k)) wtMap.set(k, { ...r, plan: 0, fact: 0 });
              const acc = wtMap.get(k); acc.plan += r.plan; acc.fact += r.fact;
            });
            const t = groupTotals(list);
            return (
              <React.Fragment key={cat}>
                <tr style={{ background: 'rgba(31,59,87,.07)', fontWeight: 650 }}>
                  <td>{cat}</td><td>{t.byUnit.map((u) => u.unit).filter(Boolean).join(', ')}</td>
                  <td className="num">{t.planText}</td><td className="num">{t.factText}</td><td className="num">{t.remainingText}</td><td />
                </tr>
                {Array.from(wtMap.values()).sort((a, b) => a.workType.localeCompare(b.workType, 'ru')).map((w) => (
                  <tr key={`${cat}-${w.workType}-${w.unit}`}>
                    <td style={{ paddingLeft: 20 }}>{w.workType}</td><td>{w.unit}</td>
                    <td className="num">{nf(w.plan, 3)}</td><td className="num">{nf(w.fact, 3)}</td><td className="num">{nf(w.plan - w.fact, 3)}</td>
                    <td>{renderActions && renderActions({ ...w.raw, work_type: w.workType, unit: w.unit })}</td>
                  </tr>
                ))}
              </React.Fragment>
            );
          })}
          {!norm.length && <tr><td colSpan={6}>Позиций пока нет</td></tr>}
        </tbody>
      </table>
    </div>
  );
}

function ConstructionHierarchy({ rows, workRows, materialsFor, canEdit, onEdit, onDelete, locationById }) {
  const leafRows = rows.filter((r) => !r.is_group);
  const groupRows = rows.filter((r) => r.is_group);
  const types = new Map();
  leafRows.forEach((r) => {
    const t = r.construction_type ? (typeof r.construction_type === 'object' ? r.construction_type.name : r.construction_type) : 'Без типа';
    if (!types.has(t)) types.set(t, new Map());
    const fams = types.get(t);
    const f = r.family_key || r.designation;
    if (!fams.has(f)) fams.set(f, []);
    fams.get(f).push(r);
  });
  const worksFor = (c) => {
    const ids = new Set(c.is_group ? (c.member_ids || []) : [c.id]);
    return workRows.filter((w) => ids.has(w.construction_id));
  };
  return (
    <div>
      {!rows.length && <Notice>Конструкции ещё не добавлены.</Notice>}
      {Array.from(types.entries()).sort(([a], [b]) => a.localeCompare(b, 'ru')).map(([typeName, fams]) => (
        <details key={typeName} open className="album-extra" style={{ marginBottom: 8 }}>
          <summary><b>{typeName}</b> <span className="tiny muted">(семейств: {fams.size}, марок: {Array.from(fams.values()).reduce((s, l) => s + l.length, 0)})</span></summary>
          {Array.from(fams.entries()).sort(([a], [b]) => a.localeCompare(b, 'ru')).map(([famKey, famRows]) => (
            <details key={famKey} open style={{ margin: '6px 0 6px 14px' }}>
              <summary style={{ cursor: 'pointer' }}><b>Семейство {famKey}</b> <span className="tiny muted">(марок: {famRows.length})</span></summary>
              <ConstructionList rows={famRows} materialsFor={materialsFor} worksFor={worksFor} locationById={locationById}
                canEdit={canEdit} onEdit={onEdit} onDelete={onDelete} />
            </details>
          ))}
        </details>
      ))}
      {groupRows.length > 0 && (
        <div style={{ marginTop: 12 }}>
          <div className="small muted" style={{ marginBottom: 6, fontWeight: 650 }}>Ручные группы конструкций</div>
          <ConstructionList rows={groupRows} materialsFor={materialsFor} worksFor={worksFor} locationById={locationById}
            canEdit={canEdit} onEdit={onEdit} onDelete={onDelete} />
        </div>
      )}
    </div>
  );
}
