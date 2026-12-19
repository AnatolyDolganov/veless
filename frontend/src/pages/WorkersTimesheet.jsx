/* «Табель сотрудников рабочих специальностей»: ФИО, отработанные часы за смену /
 * неделю / месяц / весь период, места выполнения работ, у какого прораба в бригаде
 * был каждый день, все фильтры и сортировки. Прорабу недоступна (403, роль офиса). */
import { Translate } from '../i18n';
import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { dmy, download, get, nf, todayIso, errText } from '../api';
import { useLoad, useToast } from '../store';
import {
  Badge, Btn, Card, DateInput, Field, Kpi, Loading, Modal, Notice, PageHeader,
  Select, Table,
} from '../components/ui';

const Chip = ({ children, title }) => <span className="chip" title={title}>{children}</span>;

const SHIFT_RU = { day: 'День', night: 'Ночь' };
const PRESETS = [
  { id: 'day', title: 'Смена (день)' },
  { id: 'week', title: 'Неделя' },
  { id: 'month', title: 'Месяц' },
  { id: 'all', title: 'Весь период' },
  { id: 'custom', title: 'Произвольный диапазон' },
];
const SORTS = [
  { id: 'name', title: 'ФИО' },
  { id: 'hours_period', title: 'Часы за период' },
  { id: 'hours_day', title: 'Часы за смену' },
  { id: 'hours_week', title: 'Часы за неделю' },
  { id: 'hours_month', title: 'Часы за месяц' },
  { id: 'hours_all', title: 'Часы за всё время' },
  { id: 'days', title: 'Дни в бригадах' },
];

export default function WorkersTimesheet() {
  const { toast } = useToast();
  const [period, setPeriod] = useState('month');
  const [onDate, setOnDate] = useState(todayIso());
  const [from, setFrom] = useState(`${todayIso().slice(0, 7)}-01`);
  const [to, setTo] = useState(todayIso());
  const [shift, setShift] = useState('');
  const [foreman, setForeman] = useState('');
  const [section, setSection] = useState('');
  const [album, setAlbum] = useState('');
  const [org, setOrg] = useState('');
  const [spec, setSpec] = useState('');
  const [q, setQ] = useState('');
  const [sort, setSort] = useState('name');
  const [order, setOrder] = useState('asc');
  const [limit, setLimit] = useState('250');
  const [open, setOpen] = useState(null); // работник для модалки «по дням»

  const params = {
    on_date: onDate, period, shift, foreman_id: foreman, section_id: section,
    album_id: album, organization_id: org, speciality_id: spec, search: q,
    sort, order, limit,
  };
  if (period === 'custom') { params.date_from = from; params.date_to = to; }

  const { data, loading, error, reload } = useLoad(
    () => get('/api/headcount/timesheet', params),
    [onDate, period, from, to, shift, foreman, section, album, org, spec, q, sort, order, limit]);

  const exportXlsx = () => download('/api/headcount/timesheet/export', params, 'tabel.xlsx')
    .then((n) => toast(`Сохранено: ${n}`, 'ok')).catch((e) => toast(errText(e), 'err'));

  if (loading) return <Loading />;
  if (error) return <Notice kind="err">{errText(error)}</Notice>;
  if (!data) return null;

  const periodLabel = period === 'custom' ? `Период ${dmy(from)}–${dmy(to)}`
    : period === 'all' ? 'Весь период'
      : period === 'month' ? `Месяц ${onDate.slice(0, 7)}`
        : period === 'week' ? `Неделя ${onDate}` : `Смена ${onDate}`;
  const k = data.kpi;

  return (
    <div>
      <PageHeader title="Табель сотрудников рабочих специальностей"
        subtitle={`${periodLabel}${shift ? ` · смена ${SHIFT_RU[shift] || shift}` : ' · обе смены'} · на ${dmy(onDate)}`}
        right={(
          <>
            <Btn kind="ghost" icon="⟳" onClick={reload}><Translate id="common.refresh" /></Btn>
            <Btn icon="⬇" onClick={exportXlsx}>Excel</Btn>
          </>
        )} />

      <Card title={<Translate id="common.filters" />} flat>
        <div className="filters">
          <Field label={<Translate id="common.period" />}>
            <Select value={period} options={PRESETS} onChange={(e) => setPeriod(e.target.value)} />
          </Field>
          {period !== 'custom' && (
            <Field label={period === 'all' ? 'Дата отсчёта' : 'Дата (смена)'}>
              <DateInput value={onDate} onChange={(e) => setOnDate(e.target.value)} />
            </Field>
          )}
          {period === 'custom' && (
            <>
              <Field label="С даты"><DateInput value={from} onChange={(e) => setFrom(e.target.value)} /></Field>
              <Field label="По дату"><DateInput value={to} onChange={(e) => setTo(e.target.value)} /></Field>
            </>
          )}
          <Field label="Смена">
            <Select value={shift} placeholder="Обе" style={{ width: 110 }}
              options={[{ id: 'day', title: 'День' }, { id: 'night', title: 'Ночь' }]}
              onChange={(e) => setShift(e.target.value)} />
          </Field>
          <Field label="Прораб">
            <Select value={foreman} placeholder="Все" style={{ width: 200 }}
              options={data.facets.foremen} onChange={(e) => setForeman(e.target.value)} />
          </Field>
          <Field label="Секция / подобъект">
            <Select value={section} placeholder="Все" style={{ width: 190 }}
              options={data.facets.sections} onChange={(e) => setSection(e.target.value)} />
          </Field>
          <Field label="Альбом РД">
            <Select value={album} placeholder="Все" style={{ width: 170 }}
              options={data.facets.albums} onChange={(e) => setAlbum(e.target.value)} />
          </Field>
          <Field label="Организация">
            <Select value={org} placeholder="Все" style={{ width: 200 }}
              options={data.facets.organizations} onChange={(e) => setOrg(e.target.value)} />
          </Field>
          <Field label="Специальность">
            <Select value={spec} placeholder="Все" style={{ width: 190 }}
              options={data.facets.specialities} onChange={(e) => setSpec(e.target.value)} />
          </Field>
          <Field label="Поиск по ФИО">
            <input value={q} placeholder="начните вводить…" onChange={(e) => setQ(e.target.value)}
              style={{ width: 170, padding: '6px 8px' }} />
          </Field>
          <Field label="Сортировка">
            <Select value={sort} options={SORTS} onChange={(e) => setSort(e.target.value)} />
          </Field>
          <Field label="Порядок">
            <Select value={order} style={{ width: 110 }}
              options={[{ id: 'asc', title: 'по возрастанию' }, { id: 'desc', title: 'по убыванию' }]}
              onChange={(e) => setOrder(e.target.value)} />
          </Field>
          <Field label="Строк">
            <Select value={limit} style={{ width: 100 }}
              options={[{ id: '100', title: '100' }, { id: '250', title: '250' }, { id: '500', title: '500' }, { id: '1000', title: '1000' }]}
              onChange={(e) => setLimit(e.target.value)} />
          </Field>
          <Field label="&nbsp;">
            <Btn kind="ghost" icon="✕" onClick={() => {
              setPeriod('month'); setShift(''); setForeman(''); setSection(''); setAlbum('');
              setOrg(''); setSpec(''); setQ(''); setSort('name'); setOrder('asc');
            }}><Translate id="common.reset" /></Btn>
          </Field>
        </div>
      </Card>

      <div className="grid cols-4" style={{ margin: '12px 0' }}>
        <Kpi label="Сотрудников в выборке" value={nf(k.workers)} kind={k.workers ? 'ok' : undefined}
          sub={`всего показывается: ${data.items.length}`} />
        <Kpi label={`Часы за период (${periodLabel})`} value={nf(k.hours_period, 1)} kind="info" />
        <Kpi label="Человеко-дней за период" value={nf(k.person_days)}
          sub={`отсутствий: ${nf(k.absences)}`} />
        <Kpi label="Часы: смена / неделя" value={`${nf(k.hours_day, 0)} / ${nf(k.hours_week, 0)}`}
          sub={`месяц ${nf(k.hours_month, 0)} · всё время ${nf(k.hours_all, 0)}`} />
      </div>

      <Card title={`Сотрудники (${data.items.length})`} flat>
        <Table compact rows={data.items} rowKey="worker_id" onRow={setOpen}
          empty="Нет сотрудников по заданным фильтрам"
          columns={[
            { key: 'full_name', title: 'ФИО', render: (r) => (
              <><b>{r.full_name}</b>{r.personnel_number ? <div className="muted small">таб. № {r.personnel_number}</div> : null}</>) },
            { key: 'speciality', title: 'Специальность', render: (r) => r.speciality || '—' },
            { key: 'organization', title: 'Организация', cls: 'small', render: (r) => r.organization || '—' },
            { key: 'places', title: 'Места выполнения работ', render: (r) => (r.places.length
              ? r.places.map((pl, i) => <Chip key={i}>{pl}</Chip>) : '—') },
            { key: 'foremen', title: 'Прорабы (бригады), дней', render: (r) => (r.foremen.length
              ? r.foremen.map((f) => <Chip key={f.id} title={`${nf(f.hours, 1)} ч`}>{f.name} · {f.days} дн</Chip>) : '—') },
            { key: 'hours_day', title: 'Смена', num: true, render: (r) => nf(r.hours_day, 1) },
            { key: 'hours_week', title: 'Неделя', num: true, render: (r) => nf(r.hours_week, 1) },
            { key: 'hours_month', title: 'Месяц', num: true, render: (r) => nf(r.hours_month, 1) },
            { key: 'hours_all', title: 'Всё время', num: true, render: (r) => nf(r.hours_all, 1) },
            { key: 'hours_period', title: 'Период', num: true, render: (r) => <b>{nf(r.hours_period, 1)}</b> },
            { key: 'days', title: 'Дней', num: true },
            { key: 'absences', title: 'Отсут.', num: true, render: (r) => r.absences || '' },
          ]} />
        <div className="muted small" style={{ marginTop: 8 }}>
          Клик по строке — детализация «по дням» (у какого прораба, место работ, часы, отчёт).
          Часы берутся из перекличек ежедневных отчётов; «всё время» — вся история наблюдений.
        </div>
      </Card>

      {open && (
        <Modal open onClose={() => setOpen(null)} title={open.full_name} wide>
          <div className="muted small" style={{ marginBottom: 8 }}>
            {open.speciality || '—'} · {open.organization || '—'} · всего часов: {nf(open.hours_all, 1)}
            {' · '}период: смена {nf(open.hours_day, 1)} / неделя {nf(open.hours_week, 1)} / месяц {nf(open.hours_month, 1)}
          </div>
          <div style={{ maxHeight: '55vh', overflow: 'auto' }}>
            <Table compact rows={open.days_rows} rowKey={(r) => `${r.date}-${r.shift}-${r.report_id}`}
              empty="В выбранном периоде выходов не было"
              columns={[
                { key: 'date', title: 'Дата', render: (r) => dmy(r.date) },
                { key: 'shift', title: 'Смена', render: (r) => SHIFT_RU[r.shift] || r.shift },
                { key: 'foreman', title: 'Прораб', render: (r) => r.foreman || '—' },
                { key: 'work_place', title: 'Место выполнения работ', cls: 'small', render: (r) => (
                  <>{r.work_place || '—'}
                    {r.absence_reason ? <Chip>нет: {r.absence_reason}</Chip> : null}</>) },
                { key: 'hours', title: 'Часы', num: true, render: (r) => (r.present ? nf(r.hours, 1) : '—') },
                { key: 'present', title: 'Статус', render: (r) => (r.present
                  ? <Badge kind="ok">присутствует</Badge> : <Badge kind="err">отсутствует</Badge>) },
                { key: 'report_id', title: 'Отчёт', render: (r) => (r.report_id
                  ? <Link to={`/reports/${r.report_id}`} onClick={(e) => e.stopPropagation()}>
                      <Badge kind="muted">{r.report_status || 'отчёт'}</Badge>
                    </Link> : '—') },
              ]} />
          </div>
</Modal>
      )}
    </div>
  );
}
