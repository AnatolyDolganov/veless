/* «Работы на сегодня» (п. 5.1): внесённые факты прораба.
 * Факт можно ввести и без связи — он уйдёт в офлайн-очередь. */
import { Translate } from '../i18n';
import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { get, del, nf, shiftIso, todayIso, errText, dmy } from '../api';
import { useLoad, useToast } from '../store';
import { useRefs } from '../data';
import FactForm from '../components/FactForm';
import {
  Badge, Btn, Card, DateInput, Kpi, Loading, Notice, PageHeader, Select, Table,
} from '../components/ui';

export default function FactsToday() {
  const { toast } = useToast();
  const { refs } = useRefs();
  const [date, setDate] = useState(todayIso());
  const [shift, setShift] = useState('day');
  const [form, setForm] = useState(null);   // null | {} | {fact}
  const { data, loading, error, reload } = useLoad(
    () => get('/api/facts/today', { on_date: date, shift }), [date, shift]);

  const remove = async (fid) => {
    if (!window.confirm('Удалить факт? Объёмы и позиции свода будут пересчитаны.')) return;
    try { await del(`/api/facts/${fid}`); toast('Факт удалён', 'ok'); reload(); }
    catch (e) { toast(errText(e), 'err', 8000); }
  };

  if (loading) return <Loading />;
  if (error) return <Notice kind="err">{errText(error)}</Notice>;
  if (!data) return null;

  const totals = data.totals || { facts: 0, hours: 0, volume_by_unit: {} };
  const units = totals.volume_by_unit || {};

  /* Офисным ролям страница «мои работы на сегодня» не положена по смыслу:
   * API отдаёт is_office_view — показываем переход к сводным разделам. */
  if (data.is_office_view) {
    return (
      <div>
        <PageHeader title="Работы на сегодня" subtitle={data.message}
          right={<Btn kind="ghost" icon="⟳" onClick={reload}><Translate id="common.refresh" /></Btn>} />
        <Notice kind="warn" title="Раздел прораба">
          «Работы на сегодня» — экран прораба: внесённые факты за день.
          Офису доступны сводные разделы.
        </Notice>
        <div className="grid cols-3" style={{ marginTop: 12 }}>
          <Card title="Дашборд объекта" flat>
            <div className="tiny muted">Сводка дня: отчёты, перекличка, прогресс, дисциплина.</div>
            <div style={{ marginTop: 10 }}><Link className="btn primary" to="/dashboard">Открыть дашборд</Link></div>
          </Card>
          <Card title="Журнал фактов" flat>
            <div className="tiny muted">Все факты выполнения по объекту с фильтрами и выгрузкой.</div>
            <div style={{ marginTop: 10 }}><Link className="btn" to="/facts">Открыть журнал</Link></div>
          </Card>
          <Card title="Реестр отчётов" flat>
            <div className="tiny muted">Отчёты прорабов: проверка, возврат, печать формы за смену.</div>
            <div style={{ marginTop: 10 }}><Link className="btn" to="/reports">Открыть реестр</Link></div>
          </Card>
        </div>
      </div>
    );
  }

  return (
    <div>
      <PageHeader title="Работы на сегодня"
        subtitle={`${dmy(data.date)} · смена: ${data.shift === 'night' ? 'ночь' : 'день'}`}
        right={(
          <>
            <DateInput value={date} max={shiftIso(14)} onChange={(e) => setDate(e.target.value)} />
            <Select value={shift} style={{ width: 110 }} onChange={(e) => setShift(e.target.value)}
              options={[{ id: 'day', title: 'День' }, { id: 'night', title: 'Ночь' }]} />
            <Btn kind="ghost" icon="⟳" onClick={reload}><Translate id="common.refresh" /></Btn>
            <Btn kind="primary" icon="+" onClick={() => setForm({})}>Внести факт</Btn>
          </>
        )} />

      {data.frozen && (
        <Notice kind="err" title="День заморожен">
          Отчёт за {dmy(data.date)} отправлен (#{data.report && data.report.id}) — факты этой даты
          недоступны для правки до возврата отчёта офисом.
        </Notice>
      )}

      <div className="grid cols-3" style={{ marginBottom: 12 }}>
          <Kpi label="Фактов за смену" value={totals.facts} />
          <Kpi label="Часы исполнителей" value={nf(totals.hours, 1)} />
          <Kpi label="Отчёт за смену" value={data.report ? (data.report.status === 'draft' ? 'черновик' : data.report.status) : 'не создан'}
            kind={data.report ? (data.report.status === 'draft' ? 'warn' : 'ok') : undefined}
            sub={data.report ? `#${data.report.id}` : 'откроется при перекличке'} />
      </div>

      <Card title={`Факты за ${dmy(data.date)} (${data.facts.length})`}
        right={!data.frozen && (
          <Btn kind="primary" icon="+" onClick={() => setForm({})}>Внести факт</Btn>
        )}>
        {!!Object.keys(units).length && (
          <div className="pill-list" style={{ marginBottom: 8 }}>
            {Object.entries(units).map(([u, v]) => (
              <span className="chip" key={u}>Итого {u}: <b>{nf(v, 2)}</b></span>
            ))}
          </div>
        )}
        <Table compact rows={data.facts} empty="Фактов пока нет — внесите первый" columns={[
          { key: 'id', title: '№', render: (r) => <Link to={`/facts/${r.id}`}>#{r.id}</Link> },
          { key: 'work_type', title: 'Вид работ', render: (r) => (
            <>{r.work_type}{r.is_hidden && <Badge kind="info">скрытые</Badge>}{r.is_auto && <Badge kind="brand">цех</Badge>}</>
          ) },
          { key: 'work_place_path', title: 'Место выполнения' },
          { key: 'volume', title: 'Объём', num: true, render: (r) => `${nf(r.volume, 2)} ${r.unit || ''}` },
          { key: 'status', title: 'Статус', render: (r) => <Badge>{r.status}</Badge> },
          { key: 'deviation_reason', title: 'Примечание к объёму', render: (r) => (r.deviation_reason
            ? <span className="tiny" style={{ color: 'var(--warn)' }}>{r.deviation_reason}</span> : '—') },
          { key: 'source', title: 'Источник', cls: 'detailed', render: (r) => (r.source === 'auto' ? 'авто (цех)' : 'вручную') },
          !data.frozen && {
            key: 'act', title: '', render: (r) => (
              <span className="btn-row">
                {!r.is_auto && <Btn sm onClick={() => setForm({ fact: r.id })}>✎</Btn>}
                {!r.is_auto && <Btn sm kind="ghost" onClick={() => remove(r.id)}>✕</Btn>}
              </span>
            ),
          },
        ].filter(Boolean)} />
        <div className="tiny muted" style={{ marginTop: 8 }}>
          Факты синхронизируются с отчётом за смену:
          работы из отчёта создают факты автоматически и наоборот.
        </div>
      </Card>

      {form && (
        <FactLoader id={form.fact} refs={refs} onClose={() => setForm(null)} onSaved={reload}
          date={date} shift={shift} />
      )}
    </div>
  );
}

/* Подгружает полный факт перед правкой (в списке нет исполнителей/техники). */
function FactLoader({ id, refs, onClose, onSaved, date, shift }) {
  const [fact, setFact] = React.useState(id ? undefined : null);
  const [err, setErr] = React.useState(null);
  React.useEffect(() => {
    if (!id) return;
    let alive = true;
    get(`/api/facts/${id}`).then((d) => { if (alive) setFact(d); })
      .catch((e) => { if (alive) setErr(e); });
    return () => { alive = false; };
  }, [id]);
  if (err) return <Notice kind="err">{errText(err)}</Notice>;
  if (id && !fact) return <Loading />;
  if (!refs) return <Loading />;
  return (
    <FactForm open onClose={onClose} onSaved={onSaved} fact={fact} refs={refs}
      defaultDate={date} defaultShift={shift} />
  );
}
