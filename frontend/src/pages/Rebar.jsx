/* Арматура (п. 9–11): три вкладки — Свод (2018 позиций по 18 альбомам),
 * Цех (журнал изготовления), разрезы изготовления и монтажа. */
import { Translate } from '../i18n';
import React, { useEffect, useState } from 'react';
import SpecialtyPlanForm from '../components/SpecialtyPlanForm';
import { WorkLocation, placeValue } from '../components/WorkLocation';
import { del, download, get, nf, patch, post, shiftIso, todayIso, errText } from '../api';
import { useApp, useLoad, useToast } from '../store';
import { uid } from '../offline/queue';
import {
  Badge, Bar, Btn, Card, Check, DateInput, Field, Input, Kpi, Loading, Modal, Notice,
  Num, PageHeader, Pager, Select, Table, Tabs,
} from '../components/ui';

export default function Rebar() {
  const [tab, setTab] = useState('svod');
  return (
    <div>
      <PageHeader title="Арматура" subtitle="Свод армирования · журнал цеха · изготовление и монтаж" />
      <Tabs value={tab} onChange={setTab} items={[
        { id: 'svod', title: 'Свод' }, { id: 'shop', title: 'Цех' }, { id: 'stock', title: 'Изготовление и монтаж' },
      ]} />
      {tab === 'svod' && <SvodTab />}
      {tab === 'shop' && <ShopTab />}
      {tab === 'stock' && <StockTab />}
    </div>
  );
}

/* ------------------------------------------------------------------- СВОД */
function SvodTab() {
  const app = useApp();
  const { toast } = useToast();
  const [place, setPlace] = useState({});
  const [diameter, setDiameter] = useState('');
  const [grade, setGrade] = useState('');
  const [search, setSearch] = useState('');
  const [onlyMoving, setOnlyMoving] = useState(false);
  const [offset, setOffset] = useState(0);
  const [detail, setDetail] = useState(null);
  const [planForm, setPlanForm] = useState(false);
  const LIMIT = 100;

  const kpi = useLoad(() => get('/api/rebar/kpi'), []);
  const facets = useLoad(() => get('/api/rebar/facets'), []);
  const albums = useLoad(() => get('/api/rebar/albums'), []);
  const materials = useLoad(() => get('/api/rebar/materials'), []);
  const pos = useLoad(() => get('/api/rebar/positions', {
    ...place, diameter, grade, search,
    only_moving: onlyMoving || undefined, limit: LIMIT, offset,
  }), [place, diameter, grade, search, onlyMoving, offset]);

  const f = facets.data || {};
  const p = pos.data || {};
  const k = kpi.data || {};

  const exportXlsx = () => download('/api/rebar/export', {
    ...place, diameter, grade, search,
    only_moving: onlyMoving || undefined,
  }, 'svod-armirovaniya.xlsx').then((n) => toast(`Сохранено: ${n}`, 'ok'))
    .catch((e) => toast(errText(e), 'err'));

  const admin = async (path, okText) => {
    try { const r = await post(path, {}); toast(`${okText}: ${JSON.stringify(r).slice(0, 200)}`, 'ok', 7000);
      kpi.reload(); albums.reload(); materials.reload(); pos.reload(); }
    catch (e) { toast(errText(e), 'err', 8000); }
  };

  return (
    <div>
      <p className="small muted">Итоги по проекту. Изготовление в цеху и монтаж в конструкциях учитываются отдельно.</p>
      <div className="grid cols-6" style={{ marginBottom: 12 }}>
        <Kpi label="Объём работ по РД (кг)" value={nf(k.planned, 1)} sub={`${nf(k.positions, 0)} позиций · ${k.albums} альбомов`} />
        <Kpi label="Изготовлено, кг" value={nf(k.manufactured, 1)} kind="info"
          sub={`${nf(k.shop_records, 0)} записей цеха`} />
        <Kpi label="Смонтировано, кг" value={nf(k.installed, 1)} kind="ok" />
        <Kpi label="Осталось смонтировать, кг" value={nf(k.remaining, 1)} kind="warn"
          sub="объём по РД − монтаж по позициям с указанным объёмом" />
        <Kpi label="Готовность монтажа" value={`${nf(k.readiness, 2)} %`} sub="смонтировано / объём по РД" />
        <Kpi label="Готовность изготовления" value={`${nf(k.manufacture_readiness, 2)} %`} sub="изготовлено / объём по РД" />
      </div>

      <Card title="Разбивка по альбомам РД" flat
        right={app.can.admin && (
          <>
            <Btn sm kind="ghost" onClick={() => admin('/api/rebar/recalc', 'Пересчёт выполнен')}>Пересчитать</Btn>
            <Btn sm kind="ghost" onClick={() => admin('/api/rebar/reload', 'Свод перезагружен')}>Перезагрузить из XLSX</Btn>
          </>
        )}>
        <Table compact rows={(albums.data && albums.data.items) || []} empty={<Translate id="common.empty" />} columns={[
          { key: 'album_code', title: 'Альбом' },
          { key: 'name', title: 'Название' },
          { key: 'former_codes', title: 'Прежние шифры', cls: 'detailed', render: (r) => (r.former_codes || []).join(', ') || '—' },
          { key: 'section', title: 'Секция' },
          { key: 'positions', title: 'Позиций', num: true },
          { key: 'pieces', title: 'Штук', num: true, render: (r) => nf(r.pieces, 0) },
          { key: 'planned', title: 'Объём работ по РД (кг)', num: true, render: (r) => nf(r.planned, 1) },
          { key: 'manufactured', title: 'Изготовлено, кг', num: true, render: (r) => nf(r.manufactured, 1) },
          { key: 'installed', title: 'Смонтировано, кг', num: true, render: (r) => nf(r.installed, 1) },
          { key: 'remaining', title: 'Остаток монтажа, кг', num: true, render: (r) => nf(r.remaining, 1) },
          { key: 'readiness', title: 'Готовность', num: true, render: (r) => (
            <div style={{ minWidth: 84 }}>
              <div>{nf(r.readiness, 1)} %</div><Bar value={r.readiness} kind={r.readiness >= 100 ? 'ok' : 'warn'} />
            </div>
          ) },
        ]} total={{ album_code: 'Итого', positions: albums.data && albums.data.totals.positions,
          planned: albums.data && nf(albums.data.totals.planned, 1),
          manufactured: albums.data && nf(albums.data.totals.manufactured, 1),
          installed: albums.data && nf(albums.data.totals.installed, 1),
          remaining: albums.data && nf(albums.data.totals.remaining, 1) }} />
      </Card>

      <Card title="По типам арматуры (Ø / класс)">
        <Table compact rows={(materials.data && materials.data.items) || []} empty={<Translate id="common.empty" />} columns={[
          { key: 'name', title: 'Тип' },
          { key: 'diameter', title: 'Ø', num: true, render: (r) => nf(r.diameter, 0) },
          { key: 'grade', title: 'Класс' },
          { key: 'weight_per_meter', title: 'кг/м', num: true, render: (r) => nf(r.weight_per_meter, 3) },
          { key: 'planned', title: 'Объём работ по РД (кг)', num: true, render: (r) => nf(r.planned, 1) },
          { key: 'manufactured', title: 'Изготовлено, кг', num: true, render: (r) => nf(r.manufactured, 1) },
          { key: 'installed', title: 'Смонтировано, кг', num: true, render: (r) => nf(r.installed, 1) },
          { key: 'remaining', title: 'Остаток монтажа, кг', num: true, render: (r) => nf(r.remaining, 1) },
        ]} />
      </Card>

      <Card title="Позиции свода" right={<span className="btn-row">
        {app.can.editRefs && <Btn icon="+" onClick={() => setPlanForm(true)}>Добавить конструкцию, арматуру или деталь</Btn>}
        <Btn icon="⬇" onClick={exportXlsx}>Выгрузить Excel</Btn>
      </span>}>
        <div className="filters">
          <Field label="Ветка древа объекта">
            <WorkLocation filter value={placeValue(place)} onChange={(ids) => { setPlace(ids); setOffset(0); }} />
          </Field>
          <Field label="Диаметр">
            <Select value={diameter} placeholder="Любой" onChange={(e) => { setDiameter(e.target.value); setOffset(0); }}>
              {(f.diameters || []).map((d) => <option key={d} value={d}>Ø{nf(d, 0)}</option>)}
            </Select>
          </Field>
          <Field label="Класс">
            <Select value={grade} placeholder="Любой" onChange={(e) => { setGrade(e.target.value); setOffset(0); }}>
              {(f.grades || []).map((g) => <option key={g} value={g}>{g}</option>)}
            </Select>
          </Field>
          <Field label={<Translate id="common.search" />} className="grow">
            <Input value={search} placeholder="Позиция, конструкция, альбом (в т.ч. прежний шифр)"
              onChange={(e) => { setSearch(e.target.value); setOffset(0); }} />
          </Field>
          <Field label=" ">
            <Check label="Только с движением" checked={onlyMoving}
              onChange={(e) => { setOnlyMoving(e.target.checked); setOffset(0); }} />
          </Field>
        </div>

        {pos.loading ? <Loading /> : (
          <>
            <Table compact rows={p.items || []} empty="Позиций по фильтрам нет"
              onRow={(r) => { if (typeof r.id === 'number') setDetail(r.id); }} columns={[
                { key: 'work_place_path', title: 'Место работ', render: (r) => r.work_place_path || r.album_code || '—' },
                { key: 'construct', title: 'Конструкция' },
                { key: 'element', title: 'Элемент' },
                { key: 'position_no', title: 'Поз.' },
                { key: 'diameter', title: 'Ø', num: true, render: (r) => nf(r.diameter, 0) },
                { key: 'grade', title: 'Класс' },
                { key: 'length', title: 'Длина, м', num: true, render: (r) => nf(r.length, 2) },
                { key: 'total_count', title: 'Шт', num: true, render: (r) => nf(r.total_count, 0) },
                { key: 'weight_per_meter', title: 'кг/м', num: true, render: (r) => nf(r.weight_per_meter, 3) },
                { key: 'planned_weight', title: 'Объём работ по РД (кг)', num: true, render: (r) => nf(r.planned_weight, 1) },
                { key: 'manufactured_weight', title: 'Изготовлено, кг', num: true, render: (r) => nf(r.manufactured_weight, 1) },
                { key: 'installed_weight', title: 'Смонтировано, кг', num: true, render: (r) => nf(r.installed_weight, 1) },
                { key: 'readiness', title: '%', num: true, render: (r) => nf(r.readiness, 1) },
              ]} />
            <Pager page={Math.floor(offset / LIMIT) + 1}
              pages={Math.max(1, Math.ceil((p.total || 0) / LIMIT))} total={p.total}
              onPage={(pg) => setOffset((pg - 1) * LIMIT)} />
            {p.totals && (
              <div className="muted small" style={{ marginTop: 6 }}>
                По выборке: объём работ по РД {nf(p.totals.planned, 1)} кг · изготовлено {nf(p.totals.manufactured, 1)} кг ·
                смонтировано {nf(p.totals.installed, 1)} кг · штук {nf(p.totals.pieces, 0)}
              </div>
            )}
          </>
        )}
      </Card>

      {planForm && <SpecialtyPlanForm specialty="rebar" initialPlace={place} onClose={() => setPlanForm(false)}
        onSaved={(aid, material) => {
          setPlanForm(false);
          if (material) { setPlace({ album_id: aid }); setDiameter(''); setGrade(''); setSearch(''); setOnlyMoving(false); setOffset(0); }
          kpi.reload(); facets.reload(); albums.reload(); materials.reload(); pos.reload();
          toast(material ? 'Масса по РД сохранена' : 'Конструкция добавлена в альбом РД', 'ok');
        }} />}
      {detail && <PositionModal pid={detail} onClose={() => setDetail(null)} />}
    </div>
  );
}

function PositionModal({ pid, onClose }) {
  const { data, loading, error } = useLoad(() => get(`/api/rebar/positions/${pid}`), [pid]);
  return (
    <Modal open onClose={onClose} wide title={data ? `Позиция ${data.position_no} · ${data.album_code}` : 'Позиция'}
      footer={<Btn kind="ghost" onClick={onClose}><Translate id="common.close" /></Btn>}>
      {loading && <Loading />}
      {error && <Notice kind="err">{errText(error)}</Notice>}
      {data && (
        <>
          <div className="pill-list" style={{ marginBottom: 10 }}>
            <span className="chip">{data.album_code} · {data.album_name}</span>
            {data.album && (data.album.former_codes || []).length > 0 && (
              <span className="chip">прежние шифры: {data.album.former_codes.join(', ')}</span>
            )}
            <span className="chip">{data.section}</span>
            <span className="chip">{data.construct} · {data.element}</span>
            <span className="chip">Ф{nf(data.diameter, 0)} {data.grade} · L={nf(data.length, 2)} м · {nf(data.weight_per_meter, 3)} кг/м</span>
            <span className="chip">Объём работ по РД: {nf(data.planned_weight, 1)} кг ({nf(data.total_count, 0)} шт)</span>
            <span className="chip">Изготовлено: {nf(data.manufactured_weight, 1)} кг</span>
            <span className="chip">Смонтировано: {nf(data.installed_weight, 1)} кг</span>
            <span className="chip">Остаток монтажа: {nf(data.remaining_weight, 1)} кг</span>
            <span className="chip">Готовность: {nf(data.readiness, 1)} %</span>
          </div>
          <div className="grid cols-2">
            <Card title={`Изготовление в цехе (${data.totals.shop_records})`} flat>
              <Table compact rows={data.shop_history || []} empty="Записей цеха нет" columns={[
                { key: 'date', title: 'Дата' },
                { key: 'count', title: 'Шт', num: true, render: (r) => nf(r.count, 0) },
                { key: 'weight', title: 'Вес, кг', num: true, render: (r) => nf(r.weight, 1) },
                { key: 'brigade', title: 'Бригада', render: (r) => r.brigade || '—' },
                { key: 'shift', title: 'Смена', render: (r) => r.shift || '—' },
                { key: 'source', title: 'Источник', render: (r) => <Badge>{r.source}</Badge> },
              ]} />
            </Card>
            <Card title={`Монтаж (${data.totals.install_records})`} flat>
              <Table compact rows={data.install_history || []} empty="Монтажа пока нет" columns={[
                { key: 'date', title: 'Дата' },
                { key: 'count', title: 'Шт', num: true, render: (r) => nf(r.count, 0) },
                { key: 'weight', title: 'Вес, кг', num: true, render: (r) => nf(r.weight, 1) },
                { key: 'foreman', title: 'Прораб', render: (r) => r.foreman || '—' },
                { key: 'report_id', title: 'Отчёт', render: (r) => (r.report_id ? `#${r.report_id}` : '—') },
              ]} />
            </Card>
          </div>
        </>
      )}
    </Modal>
  );
}

/* ------------------------------------------------------------------- ЦЕХ */
function ShopTab() {
  const app = useApp();
  const { toast } = useToast();
  const [from, setFrom] = useState(shiftIso(-90));
  const [to, setTo] = useState(todayIso());
  const [place, setPlace] = useState({});
  const [source, setSource] = useState('');
  const [onlyUnlinked, setOnlyUnlinked] = useState(false);
  const [mine, setMine] = useState(false);
  const [search, setSearch] = useState('');
  const [offset, setOffset] = useState(0);
  const [form, setForm] = useState(null);
  const LIMIT = 100;

  const kpi = useLoad(() => get('/api/rebar/shop/kpi', { date_from: from, date_to: to }), [from, to]);
  const progress = useLoad(() => get('/api/rebar/shop/progress', { date_from: from, date_to: to, ...place }), [from, to, place]);
  const dynamics = useLoad(() => get('/api/rebar/shop/dynamics', { date_from: from, date_to: to, ...place }), [from, to, place]);
  const recs = useLoad(() => get('/api/rebar/shop/records', {
    date_from: from, date_to: to, ...place, source, search,
    only_unlinked: onlyUnlinked || undefined, mine: mine || undefined, limit: LIMIT, offset,
  }), [from, to, place, source, search, onlyUnlinked, mine, offset]);

  const k = kpi.data || {};
  const pr = progress.data || {};
  const r = recs.data || {};
  const dyn = ((dynamics.data && dynamics.data.items) || []).filter((d) => d.weight > 0);
  const maxW = Math.max(1, ...dyn.map((d) => d.weight));

  const exportXlsx = (path, name, params) => download(path, params, name)
    .then((n) => toast(`Сохранено: ${n}`, 'ok')).catch((e) => toast(errText(e), 'err'));

  const adminAction = async (path, okText) => {
    try { const res = await post(path, {}); toast(`${okText}: ${JSON.stringify(res).slice(0, 200)}`, 'ok', 7000);
      kpi.reload(); progress.reload(); recs.reload(); }
    catch (e) { toast(errText(e), 'err', 8000); }
  };

  const removeRecord = async (id) => {
    if (!window.confirm('Удалить запись журнала цеха? Изготовленный вес позиции будет пересчитан.')) return;
    try { await del(`/api/rebar/shop/records/${id}`); toast('Запись удалена', 'ok'); recs.reload(); kpi.reload(); }
    catch (e) { toast(errText(e), 'err', 8000); }
  };

  return (
    <div>
      <div className="grid cols-6" style={{ marginBottom: 12 }}>
        <Kpi label="Изготовлено за период" value={`${nf(k.manufactured, 1)} кг`} kind="info"
          sub={k.period ? `${k.period.from} … ${k.period.to}` : ''} />
        <Kpi label="Деталей, шт" value={nf(k.pieces, 0)} />
        <Kpi label="Записей журнала" value={k.records || 0} sub={`вручную: ${nf(k.manual_weight, 1)} кг`} />
        <Kpi label="Среднее в день" value={`${nf(k.avg_per_day, 1)} кг`} />
        <Kpi label="Среднее на запись" value={`${nf(k.avg_per_record, 1)} кг`} />
        <Kpi label="Без привязки к своду" value={k.unlinked_records || 0}
          kind={(k.unlinked_records || 0) ? 'warn' : 'ok'} sub="позиция не найдена" />
      </div>

      <Card title="Период и фильтры" flat>
        <div className="filters">
          <Field label="Период с"><DateInput value={from} onChange={(e) => { setFrom(e.target.value); setOffset(0); }} /></Field>
          <Field label="по"><DateInput value={to} onChange={(e) => { setTo(e.target.value); setOffset(0); }} /></Field>
          <Field label="Ветка древа объекта">
            <WorkLocation filter value={placeValue(place)} onChange={(ids) => { setPlace(ids); setOffset(0); }} />
          </Field>
          <Field label="Источник">
            <Select value={source} placeholder="Любой" onChange={(e) => { setSource(e.target.value); setOffset(0); }}
              options={[{ id: 'import', title: 'Импорт из Excel' }, { id: 'manual', title: 'Ручной ввод' }]} />
          </Field>
          <Field label={<Translate id="common.search" />} className="grow">
            <Input value={search} placeholder="Позиция, конструкция, бригада"
              onChange={(e) => { setSearch(e.target.value); setOffset(0); }} />
          </Field>
        </div>
        <div className="row">
          <Check label="Только без привязки к своду" checked={onlyUnlinked}
            onChange={(e) => { setOnlyUnlinked(e.target.checked); setOffset(0); }} />
          <Check label="Только мои записи" checked={mine} onChange={(e) => { setMine(e.target.checked); setOffset(0); }} />
        </div>
        <div className="btn-row">
          <Btn icon="⬇" onClick={() => exportXlsx('/api/rebar/shop/export', 'zhurnal-ceha.xlsx', {
            date_from: from, date_to: to, ...place, source, search, mine: mine || undefined, only_unlinked: onlyUnlinked || undefined,
          })}>Журнал цеха (XLSX)</Btn>
          <Btn kind="ghost" icon="⬇" onClick={() => exportXlsx('/api/rebar/shop/progress.xlsx', 'progress-ceh.xlsx', {
            date_from: from, date_to: to, ...place,
          })}>Прогресс цеха (XLSX)</Btn>
          {(app.can.foreman || app.can.admin) && (
            <Btn kind="primary" icon="+" onClick={() => setForm({})}>Запись изготовления</Btn>
          )}
          {app.can.admin && (
            <>
              <Btn kind="ghost" onClick={() => adminAction('/api/rebar/shop/reload', 'Журнал перезагружен')}>Перезагрузить из XLSX</Btn>
              <Btn kind="ghost" onClick={async () => {
                try { const v = await get('/api/rebar/shop/verify'); toast(`Проверка: ${JSON.stringify(v).slice(0, 260)}`, 'ok', 9000); }
                catch (e) { toast(errText(e), 'err', 8000); }
              }}>Проверить журнал</Btn>
            </>
          )}
        </div>
      </Card>

      {!!dyn.length && (
        <Card title="Динамика изготовления, кг/день" flat>
          <div className="row" style={{ alignItems: 'flex-end', gap: 3, height: 120, overflow: 'auto' }}>
            {dyn.map((d) => (
              <div key={d.date} title={`${d.date}: ${nf(d.weight, 1)} кг · ${d.records} зап.`}
                style={{
                  width: 14, height: `${Math.max(3, (d.weight / maxW) * 110)}px`,
                  background: d.weekend ? 'var(--warn)' : 'var(--brand)', borderRadius: '3px 3px 0 0',
                }} />
            ))}
          </div>
          <div className="tiny muted" style={{ marginTop: 6 }}>
            {dyn[0].date} … {dyn[dyn.length - 1].date} · оранжевым — выходные
          </div>
        </Card>
      )}

      <Card title="Прогресс цеха по альбомам"
        subtitle={pr.period ? `Период ${pr.period.from} … ${pr.period.to}` : ''}>
        <Table compact rows={pr.items || []} empty={<Translate id="common.empty" />} columns={[
          { key: 'work_place_path', title: 'Место работ' },
          { key: 'name', title: 'Название' },
          { key: 'former_codes', title: 'Прежние шифры', cls: 'detailed', render: (x) => (x.former_codes || []).join(', ') || '—' },
          { key: 'section', title: 'Секция' },
          { key: 'positions', title: 'Позиций', num: true },
          { key: 'planned', title: 'Объём работ по РД (кг)', num: true, render: (x) => nf(x.planned, 1) },
          { key: 'manufactured', title: 'Изготовлено, кг', num: true, render: (x) => nf(x.manufactured, 1) },
          { key: 'period_weight', title: 'За период, кг', num: true, render: (x) => nf(x.period_weight, 1) },
          { key: 'installed', title: 'Смонтировано, кг', num: true, render: (x) => nf(x.installed, 1) },
          { key: 'remaining', title: 'Остаток монтажа, кг', num: true, render: (x) => nf(x.remaining, 1) },
          { key: 'manufacture_percent', title: '% изготовления', num: true, render: (x) => (
            <div style={{ minWidth: 84 }}>
              <div>{nf(x.manufacture_percent, 1)} %</div><Bar value={x.manufacture_percent} />
            </div>
          ) },
        ]} total={{ code: 'Итого', planned: pr.totals && nf(pr.totals.planned, 1),
          manufactured: pr.totals && nf(pr.totals.manufactured, 1),
          period_weight: pr.totals && nf(pr.totals.period_weight, 1),
          installed: pr.totals && nf(pr.totals.installed, 1),
          remaining: pr.totals && nf(pr.totals.remaining, 1) }} />
        {pr.unassigned_album_weight > 0 && (
          <div className="tiny muted" style={{ marginTop: 6 }}>
            Без привязки к альбому: {nf(pr.unassigned_album_weight, 1)} кг
          </div>
        )}
      </Card>

      <Card title={`Журнал изготовления (${r.total || 0})`}>
        {recs.loading ? <Loading /> : (
          <>
            <Table compact rows={r.items || []} empty="Записей нет" columns={[
              { key: 'record_date', title: 'Дата' },
              { key: 'album_code', title: 'Место работ', render: (r) => r.work_place_path || r.album_code || '—' },
              { key: 'construct', title: 'Конструкция' },
              { key: 'element', title: 'Элемент' },
              { key: 'position_no', title: 'Поз.' },
              { key: 'diameter', title: 'Ø', num: true, render: (x) => nf(x.diameter, 0) },
              { key: 'grade', title: 'Класс' },
              { key: 'count', title: 'Шт', num: true, render: (x) => nf(x.count, 0) },
              { key: 'length', title: 'Длина, м', num: true, render: (x) => nf(x.length, 2) },
              { key: 'weight_per_meter', title: 'кг/м', num: true, render: (x) => nf(x.weight_per_meter, 3) },
              { key: 'weight', title: 'Вес, кг', num: true, render: (x) => <b>{nf(x.weight, 1)}</b> },
              { key: 'brigade', title: 'Бригада' },
              { key: 'shift', title: 'Смена' },
              { key: 'linked', title: 'Свод', render: (x) => (x.linked ? <Badge kind="ok">привязана</Badge> : <Badge kind="warn">нет</Badge>) },
              { key: 'source', title: 'Источник', cls: 'detailed', render: (x) => <Badge>{x.source}</Badge> },
              (app.can.foreman || app.can.admin) && { key: 'act', title: '', render: (x) => (
                <span className="btn-row">
                  {x.source === 'manual' && <Btn sm onClick={() => setForm({ item: x })}>✎</Btn>}
                  {(x.source === 'manual' || (app.can.admin && x.source !== 'Excel')) && <Btn sm kind="ghost" onClick={() => removeRecord(x.id)}>✕</Btn>}
                </span>
              ) },
            ].filter(Boolean)} />
            <Pager page={Math.floor(offset / LIMIT) + 1}
              pages={Math.max(1, Math.ceil((r.total || 0) / LIMIT))} total={r.total}
              onPage={(pg) => setOffset((pg - 1) * LIMIT)} />
            {r.selection_totals && (
              <div className="muted small" style={{ marginTop: 6 }}>
                По выборке: {nf(r.selection_totals.weight, 1)} кг · {nf(r.selection_totals.pieces, 0)} шт
              </div>
            )}
          </>
        )}
      </Card>

      {form && (
        <ShopRecordForm open item={form.item} onClose={() => setForm(null)}
          onSaved={() => { setForm(null); recs.reload(); kpi.reload(); progress.reload(); }} />
      )}
    </div>
  );
}

function ShopRecordForm({ open, onClose, onSaved, item }) {
  const { toast } = useToast();
  const [q, setQ] = useState('');
  const [found, setFound] = useState([]);
  const [f, setF] = useState({
    position_id: (item && item.position_id) || '', record_date: (item && item.record_date) || todayIso(),
    count: (item && item.count) || '', length: item ? (item.length ?? '') : '',
    weight_per_meter: item ? (item.weight_per_meter ?? '') : '', brigade: (item && item.brigade) || '',
    shift: (item && item.shift) || 'day', note: (item && item.note) || '',
  });
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));

  useEffect(() => {
    if (q.trim().length < 2) { setFound([]); return undefined; }
    const id = setTimeout(() => {
      get('/api/rebar/shop/positions-search', { q: q.trim(), limit: 15 })
        .then((d) => setFound(d.items || [])).catch(() => setFound([]));
    }, 280);
    return () => clearTimeout(id);
  }, [q]);

  const weight = Number(f.count || 0) * Number(f.length || 0) * Number(f.weight_per_meter || 0);

  const save = async () => {
    const body = {
      record_date: f.record_date, position_id: Number(f.position_id), count: Number(f.count || 0),
      length: f.length === '' ? null : Number(f.length),
      weight_per_meter: f.weight_per_meter === '' ? null : Number(f.weight_per_meter),
      brigade: f.brigade.trim() || null, shift: f.shift || null, note: f.note.trim() || null,
      client_uid: item ? undefined : uid(),
    };
    try {
      if (item) await patch(`/api/rebar/shop/records/${item.id}`, body);
      else await post('/api/rebar/shop/records', body);
      toast(item ? 'Запись обновлена' : 'Запись журнала добавлена', 'ok');
      onSaved();
    } catch (e) { toast(errText(e), 'err', 8000); }
  };

  return (
    <Modal open={open} onClose={onClose} title={item ? 'Правка записи цеха' : 'Изготовление арматурных деталей'}
      footer={(
        <>
          <Btn kind="ghost" onClick={onClose}><Translate id="common.cancel" /></Btn>
          <Btn kind="primary" disabled={!f.position_id || !Number(f.count)} onClick={save}><Translate id="common.save" /></Btn>
        </>
      )}>
      <Notice>
        Вес считает сервер: штуки × длина × кг/м. Запись автоматически создаёт работу
        «Изготовление арматурных деталей» в ежедневном отчёте мастера цеха.
      </Notice>
      <Field label="Поиск позиции свода">
        <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Номер позиции, Ø, шифр альбома" />
      </Field>
      {!!found.length && (
        <Table compact rows={found} columns={[
          { key: 'album_code', title: 'Альбом' },
          { key: 'position_no', title: 'Поз.' },
          { key: 'construct', title: 'Конструкция' },
          { key: 'element', title: 'Элемент' },
          { key: 'diameter', title: 'Ø', num: true },
          { key: 'grade', title: 'Класс' },
          { key: 'length', title: 'Длина', num: true },
          { key: 'weight_per_meter', title: 'кг/м', num: true },
          { key: 'act', title: '', render: (p) => (
            <Btn sm onClick={() => {
              setF((s) => ({
                ...s, position_id: p.id, length: p.length, weight_per_meter: p.weight_per_meter,
              }));
              setFound([]); setQ('');
            }}>Выбрать</Btn>
          ) },
        ]} />
      )}
      <div className="grid cols-3">
        <Field label="Позиция свода *">
          <Input value={f.position_id} onChange={(e) => set('position_id', e.target.value)} placeholder="ID позиции" />
        </Field>
        <Field label="Дата изготовления"><DateInput value={f.record_date} onChange={(e) => set('record_date', e.target.value)} /></Field>
        <Field label="Штук *"><Num value={f.count} min="0" onChange={(e) => set('count', e.target.value)} /></Field>
        <Field label="Длина, м"><Num value={f.length} min="0" onChange={(e) => set('length', e.target.value)} /></Field>
        <Field label="кг/м"><Num value={f.weight_per_meter} min="0" onChange={(e) => set('weight_per_meter', e.target.value)} /></Field>
        <Field label="Вес (расчёт)"><Input value={`${nf(weight, 1)} кг`} disabled /></Field>
        <Field label="Бригада"><Input value={f.brigade} onChange={(e) => set('brigade', e.target.value)} placeholder="Цех-1" /></Field>
        <Field label="Смена">
          <Select value={f.shift} onChange={(e) => set('shift', e.target.value)}
            options={[{ id: 'day', title: 'День' }, { id: 'night', title: 'Ночь' }]} />
        </Field>
        <Field label="Примечание"><Input value={f.note} onChange={(e) => set('note', e.target.value)} /></Field>
      </div>
    </Modal>
  );
}

/* ------------------------------------------------------------------ СКЛАД */
function StockTab() {
  const { toast } = useToast();
  const [cut, setCut] = useState('section');
  const [place, setPlace] = useState({});
  const [diameter, setDiameter] = useState('');
  const [grade, setGrade] = useState('');
  const [search, setSearch] = useState('');
  const [onlyMoving, setOnlyMoving] = useState(false);
  const [detail, setDetail] = useState(null);

  const kpi = useLoad(() => get('/api/rebar/stock/kpi', {
    ...place, diameter, grade, search, only_moving: onlyMoving || undefined,
  }), [place, diameter, grade, search, onlyMoving]);
  const facets = useLoad(() => get('/api/rebar/stock/facets'), []);
  const rows = useLoad(() => get(`/api/rebar/stock/cuts/${cut}`, {
    ...place, diameter, grade, search,
    only_moving: onlyMoving || undefined,
  }), [cut, place, diameter, grade, search, onlyMoving]);

  const f = facets.data || {};
  const k = kpi.data || {};
  const data = rows.data || {};
  const flat = [];
  (data.rows || []).forEach((r) => {
    flat.push({ ...r, __level: 0 });
    (r.children || []).forEach((c) => flat.push({ ...c, __level: 1, __parent: r.key }));
  });

  const exportXlsx = () => download('/api/rebar/stock/export', {
    cut, ...place, diameter, grade, search,
    only_moving: onlyMoving || undefined,
  }, 'sklad-armatura.xlsx').then((n) => toast(`Сохранено: ${n}`, 'ok'))
    .catch((e) => toast(errText(e), 'err'));

  const openDetail = (r) => {
    if (r.__level || cut === "position") return;
    setDetail({ cut, rowKey: r.key, title: r.work_place_path || r.title });
  };

  return (
    <div>
      <div className="grid cols-6" style={{ marginBottom: 12 }}>
        <Kpi label="Остаток монтажа, кг" value={nf(k.remaining_weight, 1)} kind="warn"
          sub="объём по РД − монтаж по позициям с указанным объёмом" />
        <Kpi label="Остаток монтажа, шт" value={nf(k.remaining_count, 0)} />
        <Kpi label="Изготовлено, кг" value={nf(k.manufactured_weight, 1)} />
        <Kpi label="Смонтировано, кг" value={nf(k.installed_weight, 1)} kind="ok" />
        <Kpi label="Объём работ по РД (кг)" value={nf(k.planned_weight, 1)} sub={`${nf(k.positions, 0)} позиций`} />
        <Kpi label="Готовность монтажа" value={`${nf(k.plan_percent, 2)} %`} sub="от объёма по РД" />
      </div>

      {k.unlinked && k.unlinked.weight > 0 && (
        <Notice kind="warn" title="Изготовлено без привязки к позициям свода">
          {nf(k.unlinked.weight, 1)} кг · {nf(k.unlinked.count_pieces, 0)} шт · записей: {k.unlinked.records}.
          Разница возникает, когда позиция не найдена при импорте журнала цеха.
        </Notice>
      )}

      <Card title="Фильтры и разрез" flat right={<Btn icon="⬇" onClick={exportXlsx}>Выгрузить Excel</Btn>}>
        <div className="filters">
          <Field label="Разрез">
            <Select value={cut} onChange={(e) => setCut(e.target.value)}
              options={[{ id: 'section', title: 'По секциям' }, { id: 'album', title: 'По альбомам' },
                { id: 'type', title: 'По типам (Ø/класс)' }, { id: 'position', title: 'По позициям' }]} />
          </Field>
          <Field label="Ветка древа объекта">
            <WorkLocation filter value={placeValue(place)} onChange={(ids) => { setPlace(ids); }} />
          </Field>
          <Field label="Ø">
            <Select value={diameter} placeholder="Любой" onChange={(e) => setDiameter(e.target.value)}>
              {(f.diameters || []).map((d) => <option key={d} value={d}>Ø{nf(d, 0)}</option>)}
            </Select>
          </Field>
          <Field label="Класс">
            <Select value={grade} placeholder="Любой" onChange={(e) => setGrade(e.target.value)}>
              {(f.grades || []).map((g) => <option key={g} value={g}>{g}</option>)}
            </Select>
          </Field>
          <Field label={<Translate id="common.search" />} className="grow">
            <Input value={search} placeholder="Конструкция, элемент, позиция" onChange={(e) => setSearch(e.target.value)} />
          </Field>
          <Field label=" ">
            <Check label="Только с движением" checked={onlyMoving} onChange={(e) => setOnlyMoving(e.target.checked)} />
          </Field>
        </div>
      </Card>

      <Card title={`Изготовление и монтаж: ${({ section: 'по секциям', album: 'по альбомам', type: 'по типам арматуры', position: 'по позициям' })[cut]}`}
        subtitle="Клик по строке верхнего уровня — детализация (альбомы и позиции)">
        {rows.loading ? <Loading /> : (
          <Table compact rows={flat} rowKey={(r) => `${r.__parent || ''}-${r.key}`}
            onRow={openDetail} empty={<Translate id="common.empty" />} columns={[
              { key: 'title', title: 'Наименование', render: (r) => (
                <span style={{ paddingLeft: r.__level ? 18 : 0 }}>{r.__level ? '└ ' : ''}{r.work_place_path && r.work_place_path !== r.title ? `${r.work_place_path} · ` : ''}{r.title}</span>
              ) },
              { key: 'positions', title: 'Позиций', num: true },
              { key: 'planned_count', title: 'Количество по РД (шт)', num: true, render: (r) => nf(r.planned_count, 0) },
              { key: 'planned_weight', title: 'Объём работ по РД (кг)', num: true, render: (r) => nf(r.planned_weight, 1) },
              { key: 'manufactured_count', title: 'Изготовлено, шт', num: true, render: (r) => nf(r.manufactured_count, 0) },
              { key: 'manufactured_weight', title: 'Изготовлено, кг', num: true, render: (r) => nf(r.manufactured_weight, 1) },
              { key: 'installed_count', title: 'Смонтировано, шт', num: true, render: (r) => nf(r.installed_count, 0) },
              { key: 'installed_weight', title: 'Смонтировано, кг', num: true, render: (r) => nf(r.installed_weight, 1) },
              { key: 'remaining_count', title: 'Остаток монтажа, шт', num: true, render: (r) => nf(r.remaining_count, 0) },
              { key: 'remaining_weight', title: 'Остаток монтажа, кг', num: true, render: (r) => <b>{nf(r.remaining_weight, 1)}</b> },
              { key: 'install_percent', title: '% монтажа', num: true, render: (r) => nf(r.install_percent, 1) },
            ]}
            total={data.total && { title: 'Итого', positions: data.total.positions,
              planned_count: nf(data.total.planned_count, 0), planned_weight: nf(data.total.planned_weight, 1),
              manufactured_count: nf(data.total.manufactured_count, 0),
              manufactured_weight: nf(data.total.manufactured_weight, 1),
              installed_count: nf(data.total.installed_count, 0),
              installed_weight: nf(data.total.installed_weight, 1),
              remaining_count: nf(data.total.remaining_count, 0),
              remaining_weight: nf(data.total.remaining_weight, 1) }} />
        )}
        {data.unlinked && data.unlinked.weight > 0 && (
          <div className="tiny muted" style={{ marginTop: 6 }}>
            Плюс без привязки к позициям: {nf(data.unlinked.weight, 1)} кг ({nf(data.unlinked.count_pieces, 0)} шт)
          </div>
        )}
      </Card>

      {detail && <StockDetailModal {...detail} onClose={() => setDetail(null)} />}
    </div>
  );
}

function StockDetailModal({ cut, rowKey, title, onClose }) {
  const { data, loading, error } = useLoad(() => get('/api/rebar/stock/detail', { cut, key: rowKey }), [cut, rowKey]);
  return (
    <Modal open onClose={onClose} wide title={`Детализация: ${title}`}
      footer={<Btn kind="ghost" onClick={onClose}><Translate id="common.close" /></Btn>}>
      {loading && <Loading />}
      {error && <Notice kind="err">{errText(error)}</Notice>}
      {data && (
        <>
          {data.albums && (
            <Card title="По альбомам" flat>
              <Table compact rows={data.albums} empty="—" columns={[
                { key: 'title', title: 'Альбом' },
                { key: 'positions', title: 'Позиций', num: true },
                { key: 'planned_weight', title: 'Объём работ по РД (кг)', num: true, render: (r) => nf(r.planned_weight, 1) },
                { key: 'manufactured_weight', title: 'Изготовлено, кг', num: true, render: (r) => nf(r.manufactured_weight, 1) },
                { key: 'installed_weight', title: 'Смонтировано, кг', num: true, render: (r) => nf(r.installed_weight, 1) },
                { key: 'remaining_weight', title: 'Остаток монтажа, кг', num: true, render: (r) => nf(r.remaining_weight, 1) },
              ]} />
            </Card>
          )}
          <Card title="Позиции" flat>
            <Table compact rows={data.positions || []} empty="—" columns={[
              { key: 'title', title: 'Позиция' },
              { key: 'positions', title: 'Количество по РД (шт)', num: true, render: (r) => nf(r.planned_count, 0) },
              { key: 'planned_weight', title: 'Объём работ по РД (кг)', num: true, render: (r) => nf(r.planned_weight, 1) },
              { key: 'manufactured_weight', title: 'Изготовлено, кг', num: true, render: (r) => nf(r.manufactured_weight, 1) },
              { key: 'installed_weight', title: 'Смонтировано, кг', num: true, render: (r) => nf(r.installed_weight, 1) },
              { key: 'remaining_weight', title: 'Остаток монтажа, кг', num: true, render: (r) => nf(r.remaining_weight, 1) },
            ]} />
          </Card>
        </>
      )}
    </Modal>
  );
}
