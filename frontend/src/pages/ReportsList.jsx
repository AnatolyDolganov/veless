import { Translate } from '../i18n';
import { ActionSteps } from '../components/mobileWorkflow';
/* Реестр отчётов прорабов: офис видит всех, прораб — только свои. */
import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { download, dt, get, nf, shiftIso, errText } from '../api';
import { useApp, useToast, useLoad } from '../store';
import { Badge, Btn, Card, DateInput, Field, Input, Kpi, Loading, Notice, PageHeader, Select, Table } from '../components/ui';

const STATUSES = [
  { id: 'draft', title: 'Черновик' }, { id: 'submitted', title: 'Отправлен' },
  { id: 'verified', title: 'Проверен' }, { id: 'returned', title: 'Возвращён' },
];

const KIND = { draft: 'warn', submitted: 'info', verified: 'ok', returned: 'err' };

export default function ReportsList() {
  const app = useApp();
  const { toast } = useToast();
  const [from, setFrom] = useState(shiftIso(-14));
  const [to, setTo] = useState(shiftIso(0));
  const [foremanId, setForemanId] = useState('');
  const [shift, setShift] = useState('');
  const [status, setStatus] = useState('');
  const [search, setSearch] = useState('');
  const [codeLetter, setCodeLetter] = useState('');
  const [sortBy, setSortBy] = useState('date');
  const [foremen, setForemen] = useState([]);

  const { data, loading, error, reload } = useLoad(
    () => get('/api/reports', {
      date_from: from, date_to: to, foreman_id: foremanId, shift, status, search,
      code_letter: codeLetter, sort_by: sortBy, limit: 500,
    }),
    [from, to, foremanId, shift, status, search, codeLetter, sortBy],
  );

  useEffect(() => {
    if (!app.can.office) return;
    get('/api/reports-center/list').then((d) => setForemen((d.filters_meta && d.filters_meta.foremen) || []))
      .catch(() => {});
  }, [app.can.office]);

  const items = (data && data.items) || [];
  const byStatus = (data && data.by_status) || {};

  return (
    <div>
      <PageHeader title="Отчёты прорабов"
        subtitle={data ? `Период ${data.period.from} … ${data.period.to} · найдено ${data.total}` : ''}
        right={<Btn kind="ghost" icon="⟳" onClick={reload}><Translate id="common.refresh" /></Btn>} />

      <ActionSteps>
      {error && <Notice kind="err">{errText(error)}</Notice>}

      <div className="grid cols-4 workflow-metrics" data-workflow-group style={{ marginBottom: 12 }}>
        <Kpi label="Черновики" value={byStatus.draft || 0} kind={(byStatus.draft || 0) ? 'warn' : undefined} />
        <Kpi label="Отправлены" value={byStatus.submitted || 0} kind="info" sub="ждут проверки офиса" />
        <Kpi label="Проверены" value={byStatus.verified || 0} kind="ok" />
        <Kpi label="Возвращены" value={byStatus.returned || 0} kind={(byStatus.returned || 0) ? 'err' : undefined} />
      </div>

      <Card title={<Translate id="common.filters" />} flat>
        <div className="filters">
          <ActionSteps>
          <Field label="Период с"><DateInput value={from} onChange={(e) => setFrom(e.target.value)} /></Field>
          <Field label="по"><DateInput value={to} onChange={(e) => setTo(e.target.value)} /></Field>
          {app.can.office && (
            <Field label="Прораб">
              <Select value={foremanId} placeholder="Все" onChange={(e) => setForemanId(e.target.value)}>
                {foremen.map((f) => <option key={f.id} value={f.id}>{f.name} ({f.code || '—'})</option>)}
              </Select>
            </Field>
          )}
          <Field label="Смена">
            <Select value={shift} placeholder="Любая" options={[{ id: 'day', title: 'День' }, { id: 'night', title: 'Ночь' }]}
              onChange={(e) => setShift(e.target.value)} />
          </Field>
          <Field label="Статус">
            <Select value={status} placeholder="Любой" options={STATUSES} onChange={(e) => setStatus(e.target.value)} />
          </Field>
          <Field label="Литера шифра">
            <Input value={codeLetter} maxLength={1} placeholder="Все" onChange={(e) => setCodeLetter(e.target.value)} />
          </Field>
          <Field label="Сортировка">
            <Select value={sortBy} onChange={(e) => setSortBy(e.target.value)}>
              <option value="date">По дате</option>
              <option value="letter">По литере</option>
            </Select>
          </Field>
          <Field label="Поиск по прорабу / шифру" className="grow">
            <Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Фамилия или ПС-01" />
          </Field>
          <Btn onClick={reload}><Translate id="common.apply" /></Btn>
          </ActionSteps>
        </div>
      </Card>

      <div key="results">{loading ? <Loading /> : (
        <Table rows={items} empty="Отчётов за период нет"
          columns={[
            { key: 'report_date', title: 'Дата' },
            { key: 'shift', title: 'Смена', render: (r) => (r.shift === 'night' ? 'Ночь' : 'День') },
            { key: 'foreman', title: 'Прораб' },
            { key: 'foreman_code', title: 'Шифр', render: (r) => r.foreman_code || '—' },
            { key: 'status', title: 'Статус', render: (r) => <Badge kind={KIND[r.status]}>{r.status_title}</Badge> },
            { key: 'works', title: 'Работ', num: true },
            { key: 'brigade', title: 'Бригада', num: true, render: (r) => `${r.brigade}/${r.brigade_total}` },
            { key: 'hours', title: 'Часы', num: true, render: (r) => nf(r.hours, 1) },
            { key: 'machinery', title: 'Техника', num: true },
            { key: 'rollcall_at', title: 'Перекличка', cls: 'detailed', render: (r) => (r.rollcall_at ? dt(r.rollcall_at) : <Badge kind="err">нет</Badge>) },
            { key: 'submitted_at', title: 'Отправлен', render: (r) => (r.submitted_at
              ? <>{dt(r.submitted_at)}{r.late && <Badge kind="err">опоздание</Badge>}</> : '—') },
            { key: 'deadline', title: 'Дедлайн', cls: 'detailed' },
            { key: 'verified_by', title: 'Проверил', cls: 'detailed', render: (r) => r.verified_by || '—' },
            { key: 'return_count', title: 'Возвратов', num: true, cls: 'detailed' },
            {
              key: 'act', title: '', render: (r) => (
                <span className="btn-row">
                  <Link className="btn sm" to={`/reports/${r.id}`}>Открыть</Link>
                  <Btn sm kind="ghost" onClick={() => download(`/api/reports/${r.id}/shift.xlsx`, {}, 'otchet-za-smenu.xlsx')
                    .then((n) => toast(`Сохранено: ${n}`, 'ok')).catch((e) => toast(errText(e), 'err'))}>XLSX</Btn>
                </span>
              ),
            },
          ]} />
      )}</div>
      </ActionSteps>
    </div>
  );
}
