/* «Утренняя численность офиса» (п. 6): сколько людей на работах, где именно,
 * кто не подал перекличку, динамика за 7 дней. Прорабу экран недоступен (403). */
import { Translate } from '../i18n';
import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { download, dt, get, nf, todayIso, errText } from '../api';
import { useLoad, useToast } from '../store';
import { useRefs } from '../data';
import {
  Badge, Bar, Btn, Card, DateInput, Field, Kpi, Loading, Modal, Notice, PageHeader,
  Select, Table,
} from '../components/ui';

export default function Headcount() {
  const { toast } = useToast();
  const { refs } = useRefs();
  const [date, setDate] = useState(todayIso());
  const [shift, setShift] = useState('');
  const [section, setSection] = useState('');
  const [album, setAlbum] = useState('');
  const [sort, setSort] = useState('place');
  const [days, setDays] = useState(7);
  const [place, setPlace] = useState(null);

  const { data, loading, error, reload } = useLoad(
    () => get('/api/headcount', { on_date: date, shift, section_id: section, album_id: album, sort }),
    [date, shift, section, album, sort]);
  const sum = useLoad(() => get('/api/headcount/summary', { days, date_to: date }), [days, date]);

  const exportXlsx = () => download('/api/headcount/export', { on_date: date, shift }, 'chislennost.xlsx')
    .then((n) => toast(`Сохранено: ${n}`, 'ok')).catch((e) => toast(errText(e), 'err'));

  if (loading) return <Loading />;
  if (error) return <Notice kind="err">{errText(error)}</Notice>;
  if (!data) return null;

  const maxPeople = Math.max(1, ...data.places.map((p) => p.count));

  return (
    <div>
      <PageHeader title="Утренняя численность офиса"
        subtitle={`${data.date}${data.shift ? ` · смена ${data.shift === 'night' ? 'ночь' : 'день'}` : ' · обе смены'}`}
        right={(
          <>
            <DateInput value={date} onChange={(e) => setDate(e.target.value)} />
            <Select value={shift} style={{ width: 120 }} placeholder="Обе смены"
              options={[{ id: 'day', title: 'День' }, { id: 'night', title: 'Ночь' }]}
              onChange={(e) => setShift(e.target.value)} />
            <Btn kind="ghost" icon="⟳" onClick={reload}><Translate id="common.refresh" /></Btn>
            <Btn icon="⬇" onClick={exportXlsx}>Excel</Btn>
            <Btn kind="ghost" onClick={() => window.open(`/api/headcount/print?on_date=${date}${shift ? `&shift=${shift}` : ''}`, '_blank')}>
              Печать A4
            </Btn>
          </>
        )} />

      {!!data.warnings.length && (
        <Notice kind="warn" title="Перекличка не подана">
          {data.warnings.join('; ')}
        </Notice>
      )}

      <div className="grid cols-6" style={{ marginBottom: 12 }}>
        <Kpi label="Людей на работах" value={data.total_people} kind="ok" sub="уникальных сотрудников" />
        <Kpi label="Записей по местам" value={data.entries} sub="человек × место работ" />
        <Kpi label="Часы (табель)" value={nf(data.total_hours, 1)} />
        <Kpi label="Отчётов за дату" value={data.reports} sub={`ожидалось прорабов: ${data.foremen_expected}`} />
        <Kpi label="Мест работ" value={data.places.length} />
        <Kpi label="Нет переклички" value={data.missing_rollcall.length}
          kind={data.missing_rollcall.length ? 'err' : 'ok'} />
      </div>

      <Card title={<Translate id="common.filters" />} flat>
        <div className="filters">
          <Field label="Секция / подобъект">
            <Select value={section} placeholder="Все" onChange={(e) => setSection(e.target.value)}>
              {(refs ? refs.sections : []).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </Select>
          </Field>
          <Field label="Альбом РД">
            <Select value={album} placeholder="Все" onChange={(e) => setAlbum(e.target.value)}>
              {(refs ? refs.albums : []).map((a) => <option key={a.id} value={a.id}>{a.code} · {a.name}</option>)}
            </Select>
          </Field>
          <Field label="Сортировка">
            <Select value={sort} onChange={(e) => setSort(e.target.value)}
              options={[{ id: 'place', title: 'По месту работ' }, { id: 'count', title: 'По числу людей' },
                { id: 'hours', title: 'По часам' }]} />
          </Field>
        </div>
      </Card>

      <div className="grid cols-2">
        <Card title="Численность по местам выполнения работ"
          subtitle="Клик по строке — список людей">
          <Table compact rows={data.places} empty="За эту дату перекличек нет" onRow={(r) => setPlace(r)}
            columns={[
              { key: 'place', title: 'Место выполнения работ' },
              { key: 'section', title: 'Секция', render: (r) => r.section || '—' },
              { key: 'album', title: 'Альбом', render: (r) => r.album || '—' },
              { key: 'count', title: 'Людей', num: true, render: (r) => (
                <div style={{ minWidth: 90 }}>
                  <b>{r.count}</b>
                  <Bar value={(r.count / maxPeople) * 100} />
                </div>
              ) },
              { key: 'hours', title: 'Часы', num: true, render: (r) => nf(r.hours, 1) },
              { key: 'foremen', title: 'Прорабы', cls: 'detailed', render: (r) => (r.foremen || []).join(', ') || '—' },
            ]}
            total={{ place: 'Итого', count: data.entries, hours: nf(data.total_hours, 1) }} />
        </Card>

        <Card title="По прорабам">
          <Table compact rows={data.by_foreman} empty="Отчётов нет" columns={[
            { key: 'foreman', title: 'Прораб', render: (r) => (r.report_id
              ? <Link to={`/reports/${r.report_id}`}>{r.foreman}</Link> : r.foreman) },
            { key: 'code', title: 'Шифр' },
            { key: 'shift', title: 'Смена', render: (r) => (r.shift === 'night' ? 'Ночь' : 'День') },
            { key: 'brigade', title: 'Явка', num: true, render: (r) => `${r.brigade}/${r.brigade_listed}` },
            { key: 'absent', title: 'Не вышли', num: true },
            { key: 'hours', title: 'Часы', num: true, render: (r) => nf(r.hours, 1) },
            { key: 'rollcall_submitted', title: 'Перекличка', render: (r) => (r.rollcall_submitted
              ? <Badge kind="ok">{dt(r.rollcall_at)}</Badge> : <Badge kind="err">нет</Badge>) },
            { key: 'status', title: 'Отчёт', render: (r) => <Badge>{r.status}</Badge> },
            { key: 'places', title: 'Места работ', cls: 'detailed', render: (r) => (r.places || []).join(', ') },
          ]} />
        </Card>
      </div>

      <Card title={`Динамика численности (${days} дней)`}
        right={(
          <Select value={days} style={{ width: 110 }} onChange={(e) => setDays(Number(e.target.value))}
            options={[{ id: 7, title: '7 дней' }, { id: 14, title: '14 дней' }, { id: 30, title: '30 дней' }]} />
        )}>
        {sum.loading ? <Loading /> : (
          <Table compact rows={(sum.data && sum.data.items) || []} empty={<Translate id="common.empty" />} columns={[
            { key: 'date', title: 'Дата' },
            { key: 'people', title: 'Людей', num: true },
            { key: 'hours', title: 'Часы', num: true, render: (r) => nf(r.hours, 1) },
            { key: 'reports', title: 'Отчётов', num: true },
            { key: 'missing_rollcall', title: 'Нет переклички', num: true,
              render: (r) => (r.missing_rollcall ? <Badge kind="err">{r.missing_rollcall}</Badge> : '0') },
            { key: 'by_foreman', title: 'По прорабам', cls: 'detailed',
              render: (r) => Object.entries(r.by_foreman || {}).map(([k, v]) => `${k}: ${v}`).join(' · ') || '—' },
          ]} />
        )}
      </Card>

      <Modal open={!!place} onClose={() => setPlace(null)} title={place ? place.place : ''}
        footer={<Btn kind="ghost" onClick={() => setPlace(null)}><Translate id="common.close" /></Btn>}>
        {place && (
          <>
            <div className="pill-list" style={{ marginBottom: 10 }}>
              <span className="chip">Людей: {place.count}</span>
              <span className="chip">Часы: {nf(place.hours, 1)}</span>
              <span className="chip">Прорабы: {(place.foremen || []).join(', ')}</span>
            </div>
            <Table compact rows={place.people} columns={[
              { key: 'full_name', title: 'Сотрудник' },
              { key: 'speciality', title: 'Специальность', render: (r) => r.speciality || '—' },
              { key: 'position', title: 'Должность', render: (r) => r.position || '—' },
              { key: 'organization', title: 'Организация', render: (r) => r.organization || '—' },
              { key: 'foreman', title: 'Прораб' },
              { key: 'shift', title: 'Смена', render: (r) => (r.shift === 'night' ? 'Ночь' : 'День') },
              { key: 'hours', title: 'Часы', num: true, render: (r) => nf(r.hours, 1) },
            ]} total={{ full_name: 'Итого', hours: nf(place.hours, 1) }} />
          </>
        )}
      </Modal>
    </div>
  );
}
