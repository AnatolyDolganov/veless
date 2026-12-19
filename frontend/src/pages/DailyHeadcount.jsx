import { Translate } from '../i18n';
import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { dmy, dt, errText, get } from '../api';
import { Badge, Btn, Card, DateInput, Field, Kpi, Loading, Notice, PageHeader, Select, Table } from '../components/ui';
import { albumPeople, objectPeople } from './dailyHeadcountTotals';
const SHIFT_LABELS = { night: 'Ночь', day: 'День' };

function ShiftCount({ report }) {
  return <Link to={`/reports/${report.report_id}`}>
    {report.people == null ? <Badge kind="warn">Не подана</Badge> : <Badge kind="ok">Подана</Badge>}
  </Link>;
}

export default function DailyHeadcount() {
  const [date, setDate] = useState('');
  const [shift, setShift] = useState('');
  const [foreman, setForeman] = useState('');
  const [revision, setRevision] = useState(0);
  const [state, setState] = useState({ loading: true, data: null, error: null });

  useEffect(() => {
    let active = true;
    setState({ loading: true, data: null, error: null });
    get('/api/headcount/daily-dashboard', { on_date: date })
      .then((data) => { if (active) setState({ loading: false, data, error: null }); })
      .catch((error) => { if (active) setState({ loading: false, data: null, error }); });
    return () => { active = false; };
  }, [date, revision]);

  const { data, loading, error } = state;
  const foremen = [...new Map(data?.reports.map((r) => [r.foreman_id, r.foreman])).entries()]
    .sort((a, b) => a[1].localeCompare(b[1], 'ru'));
  const reports = (data?.reports || []).filter((r) =>
    (!shift || r.shift === shift) && (!foreman || String(r.foreman_id) === foreman));
  const submitted = reports.filter((r) => r.people != null);
  const onShift = (s) => submitted.filter((r) => r.shift === s);
  const people = (rows) => rows.length ? rows.reduce((sum, r) => sum + r.people, 0) : '—';
  const absences = submitted.flatMap((r) => r.absence_reasons || []);
  const absenceCount = absences.reduce((sum, r) => sum + r.count, 0);
  const albums = albumPeople(reports);
  return <div>
    <PageHeader title="Численность за сутки"
      subtitle="Поданные данные на начало смены: ночь предыдущего дня + день выбранной даты"
      right={<>
        <Field label={<Translate id="common.date" />}><DateInput min="0001-01-02" value={date || data?.date || ''} onChange={(e) => { setDate(e.target.value); setForeman(''); }} /></Field>
        <Btn kind="ghost" icon="⟳" onClick={() => setRevision((n) => n + 1)}><Translate id="common.refresh" /></Btn>
      </>} />
    {loading && <Loading />}
    {error && <Notice kind="err">{errText(error)}</Notice>}
    {data && <>
      <div className="btn-row" style={{ marginBottom: 12 }}>
        <Field label="Смена"><Select value={shift} onChange={(e) => setShift(e.target.value)}>
          <option value="">Обе смены</option>
          <option value="night">Ночь</option>
          <option value="day">День</option>
        </Select></Field>
        <Field label="Прораб"><Select value={foreman} onChange={(e) => setForeman(e.target.value)}>
          <option value="">Все прорабы</option>
          {foremen.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
        </Select></Field>
      </div>
      <div className="grid cols-2" style={{ marginBottom: 12 }}>
        <Kpi label={shift ? 'Явки за смену' : 'Явки за сутки'} value={people(submitted)} kind="ok" sub="По поданным перекличкам" />
        <Kpi label="Не вышли" value={submitted.some((r) => r.brigade_size != null) ? absenceCount : '—'} sub="По поданным перекличкам" />
        {Object.entries(SHIFT_LABELS).filter(([s]) => !shift || s === shift).map(([s, label]) =>
          <Kpi key={s} label={`${label} · ${dmy(data.shifts[s].date)}`} value={people(onShift(s))}
            sub={`Подано перекличек: ${onShift(s).length}`} />)}
        {Object.entries(SHIFT_LABELS).filter(([s]) => !shift || s === shift).flatMap(([s]) => [
          <Kpi key={`${s}-vzis`} label={`Итого рабочих в ${s === 'night' ? 'ночь' : 'день'} на ВЗиС`}
            value={objectPeople(reports, s, 'vzis')} sub="По поданным перекличкам" />,
          <Kpi key={`${s}-terminal`} label={`Итого рабочих в ${s === 'night' ? 'ночь' : 'день'} на Аэровокзальный комплекс`}
            value={objectPeople(reports, s, 'terminal')} sub="По поданным перекличкам" />,
        ])}
      </div>
      <p className="muted small">Численность — все сотрудники в поданной перекличке. Один сотрудник может учитываться в нескольких отчётах.</p>
      <h2>Численность по альбомам РД аэровокзального комплекса</h2>
      {albums === null ? <p className="muted small">Данные по альбомам недоступны. Обновите данные при подключении к сети.</p> :
        albums.length ? <div className="grid cols-2" style={{ marginBottom: 12 }}>
          {albums.map((album) => <Kpi key={album.album_id}
            label={`Альбом РД · ${album.code || `#${album.album_id}`}`}
            value={album.count} sub="По поданным перекличкам" />)}
        </div> : <p className="muted small">Нет явок по альбомам РД аэровокзального комплекса.</p>}
      <Card>
        <Table compact rows={reports} rowKey="report_id" empty="Отчётов за выбранный период нет" columns={[
          { key: 'shift', title: 'Смена', render: (r) => <>{SHIFT_LABELS[r.shift]}<br /><span className="muted">{dmy(r.date)}</span></> },
          { key: 'foreman', title: 'Прораб' },
          { key: 'rollcall', title: 'Перекличка', render: (r) => <><ShiftCount report={r} />{r.rollcall_at && <div className="muted small">{dt(r.rollcall_at)}</div>}</> },
          { key: 'brigade_size', title: 'Численность', num: true },
          { key: 'people', title: 'На смене', num: true },
          { key: 'absence_reasons', title: 'Не вышли/причина', render: (r) => r.brigade_size == null ? '—' :
            r.absence_reasons.length ? r.absence_reasons.map(({ reason, count }) =>
              <div key={reason ?? ''}>{count} чел./{reason ?? 'причина не указана'}</div>) : '0' },
          { key: 'places', title: 'Место выполнения работ', render: (r) => r.people == null ? '—' :
            r.places?.length ? r.places.map(({ path, count }) =>
              <div key={path ?? ''}>{path ?? 'Место не указано'} ({count} чел.)</div>) :
              r.people === 0 ? 'Нет явок' : '—' },
          { key: 'front', title: 'Фронт работ', render: (r) => <span style={{ whiteSpace: 'pre-line' }}>{r.front || '—'}</span> },
        ]} />
      </Card>
    </>}
  </div>;
}
