/* Дашборд офиса: KPI недели, очередь проверки, возвраты, опоздания,
 * дисциплина отчётности, календарь сдачи, просрочки и прогресс по модулям.
 * Прорабу дашборд не показывается (требование заказчика). */
import { Translate } from '../i18n';
import React, { useState } from 'react';
import { Link, Navigate } from 'react-router-dom';
import { get, nf, post, dt, errText } from '../api';
import { useApp, useLoad, useToast } from '../store';
import {
  Badge, Bar, Btn, Card, Kpi, Loading, Notice, PageHeader, Select, Table,
} from '../components/ui';

const ST = { draft: 'warn', submitted: 'info', verified: 'ok', returned: 'err' };

export default function Dashboard() {
  const { can } = useApp();
  const { toast } = useToast();
  const [days, setDays] = useState(14);
  const { data, loading, error, reload } = useLoad(() => get('/api/dashboard'), []);
  const reporting = useLoad(() => get('/api/dashboard/reporting', { days }), [days]);
  const overdue = useLoad(() => get('/api/dashboard/overdue', { days: 30 }), []);

  if (loading) return <Loading />;
  if (error) return <Notice kind="err">{errText(error)}</Notice>;
  if (!data) return null;
  if (data.no_dashboard) {
    return (
      <div>
        <Notice kind="warn">{data.message}</Notice>
        <Navigate to={data.redirect || '/daily-report'} replace />
      </div>
    );
  }

  const k = data.kpi;
  const verify = async (rid) => {
    try { await post(`/api/reports/${rid}/verify`, {}); toast('Отчёт проверен', 'ok'); reload(); }
    catch (e) { toast(errText(e), 'err', 8000); }
  };

  return (
    <div>
      <PageHeader title="Дашборд объекта"
        subtitle={`${(data.site && data.site.name) || ''} · на ${data.date} · неделя до ${data.date}`}
        right={<Btn kind="ghost" icon="⟳" onClick={reload}><Translate id="common.refresh" /></Btn>} />

      <div className="grid cols-6" style={{ marginBottom: 12 }}>
        <Kpi label="Отчётов за неделю" value={k.reports_week} sub={`черновики: ${k.reports_draft}`} />
        <Kpi label="Отправлено" value={k.reports_submitted} kind="info" />
        <Kpi label="Проверено" value={k.reports_verified} kind="ok" />
        <Kpi label="Возвращено" value={k.reports_returned} kind={k.reports_returned ? 'err' : 'ok'} />
        <Kpi label="Фактов за неделю" value={k.facts_week}
          sub={`с примечаниями: ${k.deviations_week} · скрытых: ${k.hidden_week}`} />
        <Kpi label="Людей сегодня" value={k.people_today} kind={k.people_today ? 'ok' : 'warn'}
          sub={`часы за неделю: ${nf(k.hours_week, 1)}`} />
      </div>

      {!!data.missing_rollcall_today.length && (
        <Notice kind="warn" title="Перекличка не подана сегодня">
          {data.missing_rollcall_today.join(', ')}
        </Notice>
      )}

      <div className="grid cols-2">
        <Card title={`Очередь проверки (${data.queue_verification.length})`}
          subtitle={`Дедлайны: день — ${data.deadlines.day_shift}, ночь — ${data.deadlines.night_shift}`}>
          <Table compact rows={data.queue_verification} empty="Все отчёты проверены" columns={[
            { key: 'report_date', title: 'Дата' },
            { key: 'foreman', title: 'Прораб' },
            { key: 'shift', title: 'Смена', render: (r) => (r.shift === 'night' ? 'Ночь' : 'День') },
            { key: 'works', title: 'Работ', num: true },
            { key: 'brigade', title: 'Бригада', num: true },
            { key: 'submitted_at', title: 'Отправлен', render: (r) => dt(r.submitted_at) },
            { key: 'act', title: '', render: (r) => (
              <span className="btn-row">
                <Link className="btn sm" to={`/reports/${r.id}`}>Открыть</Link>
                {can.office && <Btn sm kind="primary" onClick={() => verify(r.id)}>Проверить</Btn>}
              </span>
            ) },
          ]} />
        </Card>

        <Card title={`Возвраты (${data.returned.length})`}>
          <Table compact rows={data.returned} empty="Возвратов нет" columns={[
            { key: 'report_date', title: 'Дата' },
            { key: 'foreman', title: 'Прораб' },
            { key: 'return_reason', title: 'Причина' },
            { key: 'return_count', title: 'Раз', num: true },
            { key: 'id', title: '', render: (r) => <Link className="btn sm" to={`/reports/${r.id}`}>Открыть</Link> },
          ]} />
        </Card>
      </div>

      <div className="grid cols-2">
        <Card title={`Опоздания (${data.late.length})`}>
          <Table compact rows={data.late} empty="Опозданий нет" columns={[
            { key: 'report', title: 'Отчёт', render: (r) => (
              <Link to={`/reports/${r.report.id}`}>{r.report.report_date} · {r.report.foreman}</Link>
            ) },
            { key: 'late_hours', title: 'Опоздание, ч', num: true, render: (r) => <Badge kind="err">{nf(r.late_hours, 1)}</Badge> },
            { key: 'deadline', title: 'Дедлайн', render: (r) => r.report.deadline },
          ]} />
        </Card>

        <Card title="Дисциплина отчётности" subtitle="За последние 7 дней">
          <Table compact rows={data.discipline} empty={<Translate id="common.empty" />} columns={[
            { key: 'foreman', title: 'Прораб' },
            { key: 'code', title: 'Шифр' },
            { key: 'reports', title: 'Ожидалось', num: true },
            { key: 'submitted', title: 'Отправлено', num: true },
            { key: 'verified', title: 'Проверено', num: true },
            { key: 'returned', title: 'Возвраты', num: true },
            { key: 'percent', title: '% охвата', num: true, render: (r) => (
              <div style={{ minWidth: 86 }}>
                <div>{nf(r.percent, 1)} %</div><Bar value={r.percent} kind={r.percent >= 90 ? 'ok' : 'warn'} />
              </div>
            ) },
          ]} />
        </Card>
      </div>

      <Card title="Прогресс по модулям" flat>
        <div className="grid cols-3">
          <div>
            <h4>Арматура</h4>
            <div className="pill-list">
              <span className="chip">Объём работ по РД: {nf(data.progress.rebar.planned, 1)} кг</span>
              <span className="chip">Изготовлено: {nf(data.progress.rebar.manufactured, 1)} кг</span>
              <span className="chip">Смонтировано: {nf(data.progress.rebar.installed, 1)} кг</span>
              <span className="chip">Остаток монтажа: {nf(data.progress.rebar.remaining, 1)} кг</span>
              <span className="chip">% изготовления: {nf(data.progress.rebar.manufacture_readiness, 2)}</span>
            </div>
          </div>
          <div>
            <h4>Бетон</h4>
            <div className="pill-list">
              <span className="chip">Конструкций: {data.progress.concrete.structures}</span>
              <span className="chip">Объём работ по РД: {nf(data.progress.concrete.volume, 1)} м³</span>
              <span className="chip">Уложено: {nf(data.progress.concrete.poured, 1)} м³</span>
              <span className="chip">{nf(data.progress.concrete.percent, 1)} %</span>
            </div>
          </div>
          <div>
            <h4>Машино-часы за неделю</h4>
            <div className="pill-list">
              <span className="chip">{nf(k.machinery_hours_week, 1)} м-ч</span>
              <Link className="chip" to="/reports-center">Центр отчётов →</Link>
            </div>
          </div>
        </div>
        {!!data.progress.work_types.length && (
          <Table compact className="detailed" rows={data.progress.work_types} columns={[
            { key: 'name', title: 'Вид работ (неделя)' },
            { key: 'facts', title: 'Фактов', num: true },
            { key: 'volume', title: 'Объём', num: true, render: (r) => nf(r.volume, 2) },
          ]} />
        )}
      </Card>

      <Card title="Отчётность прорабов по дням"
        right={(
          <Select value={days} style={{ width: 130 }} onChange={(e) => setDays(Number(e.target.value))}
            options={[{ id: 7, title: '7 дней' }, { id: 14, title: '14 дней' }, { id: 30, title: '30 дней' }]} />
        )}>
        {reporting.data && <ReportingChart days={reporting.data.days} foremen={reporting.data.foremen} />}
        {reporting.loading ? <Loading /> : (
          <Table compact rows={((reporting.data && reporting.data.days) || []).slice().reverse()}
            empty={<Translate id="common.empty" />} columns={[
              { key: 'date', title: 'Дата', render: (r) => `${r.date} (${r.weekday})` },
              ...((reporting.data && reporting.data.foremen) || []).map((f) => ({
                key: f.username, title: `${f.full_name}${f.code ? ` · ${f.code}` : ''}`,
                render: (r) => {
                  const c = r[f.username] || {};
                  return (
                    <span className="btn-row" style={{ gap: 4 }}>
                      <Badge kind={c.day ? ST[c.day] : undefined} title="День">Д: {c.day || '—'}</Badge>
                      <Badge kind={c.night ? ST[c.night] : undefined} title="Ночь">Н: {c.night || '—'}</Badge>
                      <span className="tiny muted">{c.people || 0} чел</span>
                    </span>
                  );
                },
              })),
              { key: 'total', title: 'Людей', num: true },
            ]} />
        )}
      </Card>

      <Card title="Просрочки по отчётам" flat>
            <h4>Отчёты ({(overdue.data && overdue.data.counts.reports) || 0})</h4>
            <Table compact rows={(overdue.data && overdue.data.reports) || []} empty="Просрочек по отчётам нет" columns={[
              { key: 'report', title: 'Отчёт', render: (r) => (
                <Link to={`/reports/${r.report.id}`}>{r.report.report_date} · {r.report.foreman}</Link>
              ) },
              { key: 'deadline', title: 'Дедлайн', render: (r) => dt(r.deadline) },
              { key: 'state', title: 'Состояние', render: (r) => <Badge kind={r.state === 'не отправлен' ? 'err' : 'warn'}>{r.state}</Badge> },
            ]} />
      </Card>
    </div>
  );
}


/* Графики (этап D): статусы отчётов по дням — стековые бары, чистый SVG
 * (без внешних библиотек). Слоты дня = прорабы × 2 смены. */
const CH_COLORS = {
  verified: '#1f7a4d', submitted: '#2b6cb0', returned: '#b42318',
  draft: '#d69e2e', missing: '#dde3ea',
};
const CH_TITLES = {
  verified: 'проверено', submitted: 'отправлено', returned: 'возвращено',
  draft: 'черновик', missing: 'нет отчёта',
};

function ReportingChart({ days, foremen }) {
  const rows = days || [];
  if (!rows.length) return null;
  const slots = Math.max(1, (foremen || []).length * 2);
  const bars = rows.map((d) => {
    const cnt = { verified: 0, submitted: 0, returned: 0, draft: 0, missing: 0 };
    (foremen || []).forEach((f) => ['day', 'night'].forEach((sh) => {
      const stt = (d[f.username] || {})[sh];
      if (stt && cnt[stt] !== undefined) cnt[stt] += 1;
      else cnt.missing += 1;
    }));
    return { d, cnt };
  });
  const bw = 100 / bars.length;
  return (
    <div style={{ marginBottom: 12 }}>
      <svg viewBox="0 0 100 42" preserveAspectRatio="none" role="img"
        aria-label="Статусы отчётов по дням"
        style={{ width: '100%', height: 120, display: 'block' }}>
        {bars.map(({ d, cnt }, i) => {
          let y = 40;
          return (
            <g key={d.date}>
              {['verified', 'submitted', 'returned', 'draft', 'missing'].map((k) => {
                const h = (cnt[k] / slots) * 38;
                const rect = cnt[k] > 0 ? (
                  <rect key={k} x={i * bw + bw * 0.15} y={y - h} width={bw * 0.7} height={h}
                    fill={CH_COLORS[k]}>
                    <title>{`${d.date}: ${CH_TITLES[k]} — ${cnt[k]}`}</title>
                  </rect>
                ) : null;
                y -= h;
                return rect;
              })}
            </g>
          );
        })}
      </svg>
      <div className="pill-list" style={{ marginTop: 6 }}>
        {Object.keys(CH_COLORS).map((k) => (
          <span key={k} className="chip tiny">
            <i style={{
              display: 'inline-block', width: 10, height: 10, borderRadius: 2,
              background: CH_COLORS[k], marginRight: 5,
            }} />
            {CH_TITLES[k]}
          </span>
        ))}
        <span className="tiny muted">слотов в дне: {slots} (прорабы × 2 смены)</span>
      </div>
    </div>
  );
}
