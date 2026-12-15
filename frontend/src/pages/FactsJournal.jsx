import { ActionSteps } from '../components/mobileWorkflow';
/* Журнал фактов выполнения (п. 5.5): фильтры, итоги, карточка факта, выгрузка. */
import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { download, get, nf, shiftIso, errText } from '../api';
import { useApp, useLoad, useToast } from '../store';
import { useRefs } from '../data';
import FactForm from '../components/FactForm';
import {
  Badge, Btn, Card, Check, DateInput, Field, Input, Kpi, Loading, Notice, PageHeader,
  Pager, Select, Table,
} from '../components/ui';

const STATUSES = [
  { id: 'in_progress', title: 'В работе' }, { id: 'done', title: 'Выполнено' },
  { id: 'accepted', title: 'Принята' }, { id: 'rejected', title: 'Отклонена' },
];
const PAGE = 100;

export default function FactsJournal() {
  const app = useApp();
  const { toast } = useToast();
  const { refs } = useRefs();
  const [from, setFrom] = useState(shiftIso(-30));
  const [to, setTo] = useState(shiftIso(0));
  const [wt, setWt] = useState('');
  const [section, setSection] = useState('');
  const [album, setAlbum] = useState('');
  const [status, setStatus] = useState('');
  const [hidden, setHidden] = useState('');
  const [deviation, setDeviation] = useState(false);
  const [search, setSearch] = useState('');
  const [mine, setMine] = useState(false);
  const [offset, setOffset] = useState(0);
  const [formOpen, setFormOpen] = useState(false);

  const params = {
    date_from: from, date_to: to, work_type_id: wt, section_id: section, album_id: album,
    status, search, limit: PAGE, offset,
    hidden: hidden === '' ? undefined : hidden === 'yes',
    with_deviation: deviation || undefined,
    mine: mine || undefined,
  };
  const { data, loading, error, reload } = useLoad(() => get('/api/facts', params),
    [from, to, wt, section, album, status, hidden, deviation, search, mine, offset]);

  const items = (data && data.items) || [];
  const totals = (data && data.totals) || {};
  const page = Math.floor(offset / PAGE) + 1;
  const pages = data ? Math.max(1, Math.ceil(data.total / PAGE)) : 1;

  const exportXlsx = () => download('/api/reports-center/work_journal/export', {
    date_from: from, date_to: to, work_type_id: wt, section_id: section, album_id: album,
    status, search, fmt: 'xlsx',
  }, 'zhurnal-rabot.xlsx').then((n) => toast(`Сохранено: ${n}`, 'ok')).catch((e) => toast(errText(e), 'err'));

  return (
    <div>
      <PageHeader title="Журнал фактов выполнения"
        subtitle={data ? `Период ${data.period.from} … ${data.period.to} · всего ${data.total}` : ''}
        right={(
          <>
            <Btn kind="ghost" icon="⟳" onClick={reload}>Обновить</Btn>
            {app.can.office && <Btn icon="⬇" onClick={exportXlsx}>Выгрузить Excel</Btn>}
            {(app.can.foreman || app.can.admin) && (
              <Btn kind="primary" icon="+" onClick={() => setFormOpen(true)}>Внести факт</Btn>
            )}
          </>
        )} />

      <ActionSteps>
      {error && <Notice kind="err">{errText(error)}</Notice>}

      <div className="grid cols-4 workflow-metrics" data-workflow-group style={{ marginBottom: 12 }}>
        <Kpi label="Фактов" value={data ? data.total : '—'} sub={`на странице: ${items.length}`} />
        <Kpi label="Скрытые работы" value={totals.hidden || 0} kind={(totals.hidden || 0) ? 'info' : undefined} />
        <Kpi label="С отклонением" value={totals.deviations || 0} kind={(totals.deviations || 0) ? 'warn' : 'ok'}
          sub="причина обязательна" />
        <Kpi label="Объёмы по единицам"
          value={Object.keys(totals.volume_by_unit || {}).length || 0}
          sub={Object.entries(totals.volume_by_unit || {}).map(([u, v]) => `${u}: ${nf(v, 1)}`).join(' · ') || '—'} />
      </div>

      <Card title="Фильтры" flat>
        <div className="filters">
          <ActionSteps>
          <Field label="Период с"><DateInput value={from} onChange={(e) => { setFrom(e.target.value); setOffset(0); }} /></Field>
          <Field label="по"><DateInput value={to} onChange={(e) => { setTo(e.target.value); setOffset(0); }} /></Field>
          <Field label="Вид работ">
            <Select value={wt} placeholder="Все" onChange={(e) => { setWt(e.target.value); setOffset(0); }}>
              {(refs ? refs.workTypes : []).map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
            </Select>
          </Field>
          <Field label="Секция">
            <Select value={section} placeholder="Все" onChange={(e) => { setSection(e.target.value); setOffset(0); }}>
              {(refs ? refs.sections : []).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </Select>
          </Field>
          <Field label="Альбом РД">
            <Select value={album} placeholder="Все" onChange={(e) => { setAlbum(e.target.value); setOffset(0); }}>
              {(refs ? refs.albums : []).map((a) => <option key={a.id} value={a.id}>{a.code} · {a.name}</option>)}
            </Select>
          </Field>
          <Field label="Статус">
            <Select value={status} placeholder="Любой" options={STATUSES}
              onChange={(e) => { setStatus(e.target.value); setOffset(0); }} />
          </Field>
          <Field label="Скрытые работы">
            <Select value={hidden} placeholder="Все" onChange={(e) => { setHidden(e.target.value); setOffset(0); }}
              options={[{ id: 'yes', title: 'Только скрытые' }, { id: 'no', title: 'Без скрытых' }]} />
          </Field>
          <Field label="Поиск" className="grow">
            <Input value={search} placeholder="Вид работ, место, прораб, описание"
              onChange={(e) => { setSearch(e.target.value); setOffset(0); }} />
          </Field>
          </ActionSteps>
        </div>
        <div className="row">
          <Check label="Только с отклонением от плана" checked={deviation}
            onChange={(e) => { setDeviation(e.target.checked); setOffset(0); }} />
          {app.can.office && (
            <Check label="Только мои факты" checked={mine} onChange={(e) => { setMine(e.target.checked); setOffset(0); }} />
          )}
        </div>
      </Card>

      <div key="results">{loading ? <Loading /> : (
        <>
          <Table compact rows={items} empty="Фактов по фильтрам нет" columns={[
            { key: 'id', title: '№', render: (r) => r.source === "Excel" ? <Badge>Excel</Badge> : <Link to={`/facts/${r.id}`}>#{r.id}</Link> },
            { key: 'fact_date', title: 'Дата' },
            { key: 'shift', title: 'Смена', render: (r) => (r.source === 'Excel' ? r.shift || '—' : r.shift === 'night' ? 'Ночь' : 'День') },
            { key: 'work_type', title: 'Вид работ', render: (r) => (
              <>{r.work_type}{r.is_hidden && <Badge kind="info">скрытые</Badge>}{r.is_auto && <Badge kind="brand">цех</Badge>}</>
            ) },
            { key: 'work_place_path', title: 'Место выполнения', render: (r) => <>
              {r.work_place_path || '—'}
              {r.construction_designation && <div className="tiny muted">{r.construction_designation} · {r.construction_name}</div>}
            </> },
            { key: 'zone', title: 'Зона', cls: 'detailed', render: (r) => r.zone || '—' },
            { key: 'volume', title: 'Объём', num: true, render: (r) => `${nf(r.volume, 2)} ${r.unit || ''}` },
            { key: 'planned_volume', title: 'План', num: true, render: (r) => (r.planned_volume ? nf(r.planned_volume, 2) : '—') },
            { key: 'percent', title: '%', num: true, render: (r) => nf(r.percent, 0) },
            { key: 'status', title: 'Статус', render: (r) => <Badge>{r.status}</Badge> },
            { key: 'foreman', title: 'Прораб', cls: 'detailed' },
            { key: 'deviation_reason', title: 'Причина отклонения', render: (r) => (r.deviation_reason
              ? <span className="tiny" style={{ color: 'var(--warn)' }}>{r.deviation_reason}</span> : '—') },
            { key: 'report_id', title: 'Отчёт', cls: 'detailed', render: (r) => (r.report_id ? <Link to={`/reports/${r.report_id}`}>#{r.report_id}</Link> : '—') },
          ]} />
          <Pager page={page} pages={pages} total={data && data.total}
            onPage={(p) => setOffset((p - 1) * PAGE)} />
        </>
      )}</div>

      </ActionSteps>

      {formOpen && refs && (
        <FactForm open onClose={() => setFormOpen(false)} onSaved={reload} refs={refs}
          defaultDate={to} defaultShift="day" />
      )}
    </div>
  );
}
