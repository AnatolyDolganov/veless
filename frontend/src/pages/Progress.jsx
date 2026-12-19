import { Translate } from '../i18n';
import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { get, nf, shiftIso, todayIso, errText } from '../api';
import { useLoad } from '../store';
import { Bar, Btn, Card, DateInput, Kpi, Loading, Notice, PageHeader, Table } from '../components/ui';

export default function Progress() {
  const [from, setFrom] = useState(shiftIso(-30));
  const [to, setTo] = useState(todayIso());
  const prog = useLoad(() => get('/api/dashboard/progress', { date_from: from, date_to: to }), [from, to]);
  if (prog.loading) return <Loading />;
  if (prog.error) return <Notice kind="err">{errText(prog.error)}</Notice>;
  const p = prog.data || {};
  const rb = p.rebar || {};
  const sh = p.shop || {};

  return (
    <div>
      <PageHeader title="Прогресс объекта" subtitle="Прогресс по РД за всё время"
        right={(
          <>
            <Btn kind="ghost" icon="⟳" onClick={prog.reload}><Translate id="common.refresh" /></Btn>
            <Link className="btn" to="/reports-center">Центр отчётов</Link>
          </>
        )} />

      <div className="grid cols-5" style={{ marginBottom: 12 }}>
        <Kpi label="Арматура: объём работ по РД" value={`${nf(rb.planned, 1)} кг`} />
        <Kpi label="Изготовлено" value={`${nf(rb.manufactured, 1)} кг`} kind="info"
          sub={`${nf(rb.manufacture_readiness, 2)} % объёма по РД`} />
        <Kpi label="Смонтировано" value={`${nf(rb.installed, 1)} кг`} kind="ok"
          sub={`${nf(rb.readiness, 2)} % объёма по РД`} />
        <Kpi label="Остаток монтажа по РД" value={`${nf(rb.remaining, 1)} кг`} kind="warn" />
        <Kpi label="Цех" value={`${nf(sh.weight, 1)} кг`} sub={`${sh.records} записей`} />
      </div>

      <Card title="Выполнение работ по РД"
        subtitle="Накопленный факт по альбомам и конструкциям за всё время">
        <Table compact rows={p.rd_work || []} empty="В ведомостях РД и журнале нет работ по альбомам" columns={[
          { key: 'album', title: 'Альбом РД' },
          { key: 'construction', title: 'Конструкция', render: (r) => r.construction || '—' },
          { key: 'work_type', title: 'Вид работ' },
          { key: 'unit', title: 'Ед.' },
          { key: 'rd_volume', title: 'Объём работ по РД', num: true, render: (r) => r.rd_volume == null ? '—' : nf(r.rd_volume, 3) },
          { key: 'actual', title: 'Выполнено всего', num: true, render: (r) => nf(r.actual, 3) },
          { key: 'remaining', title: 'Остаток по РД', num: true, render: (r) => r.remaining == null ? '—' : nf(r.remaining, 3) },
          { key: 'percent', title: '% от объёма по РД', num: true, render: (r) => r.percent == null ? '—' : `${nf(r.percent, 1)} %` },
        ]} />
      </Card>

      <Card title="Изготовление в цехе за период">
        <div className="row">
          <label>С <DateInput value={from} onChange={(e) => setFrom(e.target.value)} /></label>
          <label>По <DateInput value={to} onChange={(e) => setTo(e.target.value)} /></label>
          <strong>{nf(sh.period_weight, 1)} кг</strong>
        </div>
      </Card>

      <Card title="Альбомы РД: армирование и бетон">
        <Table compact rows={p.albums || []} empty={<Translate id="common.empty" />} columns={[
          { key: 'album', title: 'Альбом' },
          { key: 'name', title: 'Название' },
          { key: 'section', title: 'Секция' },
          { key: 'rebar_planned', title: 'Арматура: объём работ по РД (кг)', num: true, render: (r) => nf(r.rebar_planned, 1) },
          { key: 'rebar_manufactured', title: 'изготовлено', num: true, render: (r) => nf(r.rebar_manufactured, 1) },
          { key: 'rebar_installed', title: 'смонтировано', num: true, render: (r) => nf(r.installed !== undefined ? r.installed : r.rebar_installed, 1) },
          { key: 'rebar_percent', title: '%', num: true, render: (r) => nf(r.rebar_percent, 1) },
          { key: 'concrete_volume', title: 'Бетон: объём работ по РД (м³)', num: true, render: (r) => nf(r.concrete_volume, 1) },
          { key: 'concrete_poured', title: 'уложено, м³', num: true, render: (r) => nf(r.concrete_poured, 1) },
          { key: 'concrete_percent', title: '%', num: true, render: (r) => (
            <div style={{ minWidth: 86 }}>
              <div>{nf(r.concrete_percent, 1)} %</div><Bar value={r.concrete_percent} kind={r.concrete_percent >= 100 ? 'ok' : 'warn'} />
            </div>
          ) },
        ]} />
      </Card>

    </div>
  );
}
