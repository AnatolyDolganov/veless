/* Центр отчётов (п. 3.13): 15 обязательных отчётов + 2 бонусных, конструктор
 * (фильтры, группировки, колонки), шаблоны, рассылка по расписанию, журнал
 * доставок, выгрузка XLSX / CSV / PDF с кириллицей. Доступ — только офис. */
import { Translate } from '../i18n';
import React, { useEffect, useMemo, useState } from 'react';
import { download, dt, get, nf, patch, post, del, shiftIso, errText } from '../api';
import { useApp, useLoad, useToast } from '../store';
import { WorkLocation, placeValue } from '../components/WorkLocation';
import {
  Badge, Btn, Card, Check, DateInput, Field, Input, Kpi, Loading, Modal, Notice, Num,
  PageHeader, Select, Table, Tabs,
} from '../components/ui';

const WEEKDAYS = ['понедельник', 'вторник', 'среда', 'четверг', 'пятница', 'суббота', 'воскресенье'];

const defaultFilters = () => ({
  date_from: shiftIso(-30), date_to: shiftIso(0), search: '',
});
export default function ReportsCenter() {
  const app = useApp();
  const { toast } = useToast();
  const [tab, setTab] = useState('constructor');
  const [code, setCode] = useState('report_registry');
  const [filters, setFilters] = useState(() => defaultFilters());
  const [groupings, setGroupings] = useState([]);
  const [columns, setColumns] = useState([]);
  const [limit, setLimit] = useState(500);
  const [result, setResult] = useState(null);
  const [running, setRunning] = useState(false);
  const [meta, setMeta] = useState(null);          // columns/groupable выбранного отчёта
  const [tplForm, setTplForm] = useState(null);
  const [schedForm, setSchedForm] = useState(null);

  const list = useLoad(() => get('/api/reports-center/list'), []);
  const templates = useLoad(() => get('/api/reports-center/templates'), []);
  const schedules = useLoad(() => get('/api/reports-center/schedules'), []);
  const deliveries = useLoad(() => get('/api/reports-center/deliveries', { limit: 100 }), []);

  const items = list.data?.items || [];
  const selected = items.find((i) => i.code === code) || {};
  const fields = selected.filter_fields || [];
  const fm = (list.data && list.data.filters_meta) || {};

  useEffect(() => {
    get('/api/reports-center/columns', { code }).then((d) => {
      setMeta(d); setColumns([]); setGroupings([]);
    }).catch(() => setMeta(null));
  }, [code]);

  const cleanFilters = useMemo(() => Object.fromEntries(
    Object.entries(filters).filter(([key, v]) => fields.includes(key) && v !== '' && v !== null && v !== undefined)), [filters, fields]);

  const run = async () => {
    setRunning(true);
    try {
      const d = await post(`/api/reports-center/${code}/run`, {
        filters: cleanFilters, groupings, columns, limit,
      });
      setResult(d);
      toast(`Отчёт сформирован: ${d.count} строк`, 'ok');
    } catch (e) { toast(errText(e), 'err', 8000); } finally { setRunning(false); }
  };

  const exportFmt = (fmt) => download(`/api/reports-center/${code}/export`, {
    fmt, ...cleanFilters, limit: limit || undefined,
    groupings: groupings.join(',') || undefined,
    columns: columns.join(',') || undefined,
  }, `${code}.${fmt === 'xlsx' ? 'xlsx' : fmt}`).then((n) => toast(`Сохранено: ${n}`, 'ok'))
    .catch((e) => toast(errText(e), 'err'));

  const applyTemplate = (t) => {
    const cfg = t.config || {};
    setFilters({ ...defaultFilters(), ...(cfg.filters || {}) });
    setResult(null);
    setGroupings(cfg.groupings || []);
    setColumns(cfg.columns || []);
    if (cfg.limit) setLimit(cfg.limit);
    toast(`Шаблон «${t.name}» применён`, 'ok');
  };

  const saveTemplate = async (name, isShared) => {
    try {
      await post('/api/reports-center/templates', {
        name, report_code: code, is_shared: isShared,
        config: { filters: cleanFilters, groupings, columns, limit },
      });
      toast('Шаблон сохранён', 'ok');
      templates.reload();
      setTplForm(null);
    } catch (e) { toast(errText(e), 'err', 8000); }
  };


  return (
    <div>
      <PageHeader title="Центр отчётов"
        subtitle={`${(list.data && list.data.required_count) || 15} обязательных отчётов · всего ${(list.data && list.data.total) || items.length}`}
        right={<Btn kind="ghost" icon="⟳" onClick={() => { list.reload(); templates.reload(); schedules.reload(); deliveries.reload(); }}><Translate id="common.refresh" /></Btn>} />

      <div className="grid cols-4" style={{ marginBottom: 12 }}>
        <Kpi label="Отчётов в каталоге" value={items.length} sub={`обязательных: ${list.data ? list.data.required_count : '—'}`} />
        <Kpi label="Шаблонов" value={(templates.data && templates.data.count) || 0} sub="личные и общие" />
        <Kpi label="Расписаний рассылки" value={(schedules.data && schedules.data.count) || 0}
          sub={app.can.admin ? 'управляет администратор' : 'только просмотр'} />
        <Kpi label="Доставок в журнале" value={(deliveries.data && deliveries.data.count) || 0} />
      </div>

      <Tabs value={tab} onChange={setTab} items={[
        { id: 'constructor', title: 'Конструктор отчёта' },
        { id: 'templates', title: `Шаблоны (${(templates.data && templates.data.count) || 0})` },
        { id: 'schedules', title: `Рассылка (${(schedules.data && schedules.data.count) || 0})` },
        { id: 'deliveries', title: `Журнал доставок (${(deliveries.data && deliveries.data.count) || 0})` },
      ]} />

      {tab === 'constructor' && (
        <div className="grid cols-2" style={{ gridTemplateColumns: '340px 1fr' }}>
          <Card title="Каталог отчётов" flat>
            {list.loading ? <Loading /> : (
              <div className="stack">
                {items.map((r) => (
                  <button type="button" key={r.code} className="queue-item"
                    style={{
                      cursor: 'pointer', textAlign: 'left', width: '100%',
                      borderColor: r.code === code ? 'var(--brand)' : undefined,
                      background: r.code === code ? 'rgba(31,59,87,.10)' : undefined,
                    }}
                    onClick={() => { setCode(r.code); setResult(null); setFilters((p) => ({ ...defaultFilters(), date_from: p.date_from, date_to: p.date_to })); }}>
                    <div style={{ flex: 1 }}>
                      <div className="small" style={{ fontWeight: 650 }}>
                        {r.title} {r.required ? <Badge kind="brand">обязательный</Badge> : <Badge>бонус</Badge>}
                      </div>
                      <div className="tiny muted">{r.module} · {r.desc}</div>
                    </div>
                  </button>
                ))}
              </div>
            )}
          </Card>

          <div className="stack">
            <Card title={`Конструктор: ${selected.title || code}`}
              subtitle={selected.desc}
              right={(
                <>
                  <Btn kind="primary" busy={running} onClick={run}>Сформировать</Btn>
                  <Btn onClick={() => exportFmt('xlsx')}>XLSX</Btn>
                  <Btn kind="ghost" onClick={() => exportFmt('csv')}>CSV</Btn>
                  <Btn kind="ghost" onClick={() => exportFmt('pdf')}>PDF</Btn>
                  {app.can.office && <Btn kind="ghost" onClick={() => setTplForm({})}>Сохранить шаблон</Btn>}
                </>
              )}>
              <div className="filters">
                {fields.includes("date_from") && <>
                <Field label="Период с"><DateInput value={filters.date_from} onChange={(e) => setFilters((p) => ({ ...p, date_from: e.target.value }))} /></Field>
                <Field label="по"><DateInput value={filters.date_to} onChange={(e) => setFilters((p) => ({ ...p, date_to: e.target.value }))} /></Field>
                </>}
                {fields.includes("foreman_id") && <Field label="Прораб">
                  <Select value={filters.foreman_id} placeholder="Все" onChange={(e) => setFilters((p) => ({ ...p, foreman_id: e.target.value }))}>
                    {(fm.foremen || []).map((f) => <option key={f.id} value={f.id}>{f.name} ({f.code || '—'})</option>)}
                  </Select>
                </Field>}
                {fields.includes("zone_id") && <Field label="Ветка древа объекта">
                  <WorkLocation filter value={placeValue(filters)} onChange={(ids) => setFilters((p) => ({ ...p, ...ids }))} />
                </Field>}
                {fields.includes("work_type_id") && <Field label="Вид работ">
                  <Select value={filters.work_type_id} placeholder="Все" onChange={(e) => setFilters((p) => ({ ...p, work_type_id: e.target.value }))}>
                    {(fm.work_types || []).map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
                  </Select>
                </Field>}
                {fields.includes("status") && <Field label="Статус">
                  <Select value={filters.status} placeholder="Любой" onChange={(e) => setFilters((p) => ({ ...p, status: e.target.value }))}>
                    {(fm.statuses || []).map((s) => <option key={s} value={s}>{s}</option>)}
                  </Select>
                </Field>}
                <Field label="Строк не более">
                  <Num value={limit} min="1" onChange={(e) => setLimit(Number(e.target.value || 0))} />
                </Field>
                <Field label="Поиск по строкам" className="grow">
                  <Input value={filters.search} onChange={(e) => setFilters((p) => ({ ...p, search: e.target.value }))} />
                </Field>
              </div>

              {meta && (
                <div className="grid cols-2">
                  <div>
                    <div className="tiny muted" style={{ marginBottom: 4 }}>
                      Группировки (итоговые строки):
                      {' '}<a href="#reset" onClick={(e) => { e.preventDefault(); setGroupings([]); }}>сбросить</a>
                    </div>
                    <div className="pill-list">
                      {(meta.groupable || []).map((g) => (
                        <button type="button" key={g} className="chip"
                          style={{ cursor: 'pointer', fontWeight: groupings.includes(g) ? 700 : 400,
                            borderColor: groupings.includes(g) ? 'var(--brand)' : undefined }}
                          onClick={() => setGroupings((p) => (p.includes(g) ? p.filter((x) => x !== g) : [...p, g]))}>
                          {groupings.includes(g) ? '✓ ' : ''}{g}
                        </button>
                      ))}
                    </div>
                  </div>
                  <div>
                    <div className="tiny muted" style={{ marginBottom: 4 }}>
                      Колонки (пусто — все):
                      {' '}<a href="#all" onClick={(e) => { e.preventDefault(); setColumns(meta.columns || []); }}>все</a>
                      {' · '}<a href="#none" onClick={(e) => { e.preventDefault(); setColumns([]); }}>сбросить</a>
                    </div>
                    <div className="pill-list">
                      {(meta.columns || []).map((c) => (
                        <button type="button" key={c} className="chip"
                          style={{ cursor: 'pointer', fontWeight: columns.includes(c) ? 700 : 400,
                            borderColor: columns.includes(c) ? 'var(--brand)' : undefined }}
                          onClick={() => setColumns((p) => (p.includes(c) ? p.filter((x) => x !== c) : [...p, c]))}>
                          {columns.includes(c) ? '✓ ' : ''}{c}
                        </button>
                      ))}
                    </div>
                  </div>
                </div>
              )}
            </Card>

            <Card title={result ? `${result.title}: ${result.count} строк` : 'Результат'}
              subtitle={result ? `Сформирован ${dt(result.generated_at)}` : 'Нажмите «Сформировать»'} flat>
              {!result && <div className="empty">Отчёт ещё не сформирован</div>}
              {result && (
                <Table compact rows={result.rows} empty="Строк нет"
                  columns={(result.columns || []).map((c) => ({
                    key: c, title: c,
                    num: (result.totals || {})[c] !== undefined,
                    render: (r) => (typeof r[c] === 'number' ? nf(r[c], 2) : (r[c] ?? '—')),
                  }))}
                  total={result.totals && Object.keys(result.totals).length
                    ? Object.fromEntries(Object.entries(result.totals).map(([k, v]) => [k, nf(v, 2)]))
                    : null} />
              )}
            </Card>
          </div>
        </div>
      )}

      {tab === 'templates' && (
        <Card title="Шаблоны отчётов" subtitle="Личные видны только вам, общие — всему офису (создаёт администратор)"
          right={app.can.office && <Btn kind="primary" icon="+" onClick={() => setTplForm({})}>Новый шаблон</Btn>}>
          {templates.loading ? <Loading /> : (
            <Table rows={(templates.data && templates.data.items) || []} empty="Шаблонов нет" columns={[
              { key: 'name', title: 'Название' },
              { key: 'report_code', title: 'Отчёт' },
              { key: 'owner', title: 'Владелец', render: (r) => r.owner || (r.is_shared ? 'общий' : '—') },
              { key: 'is_shared', title: 'Доступ', render: (r) => (r.is_shared ? <Badge kind="info">общий</Badge> : <Badge>личный</Badge>) },
              { key: 'config', title: 'Настройки', cls: 'detailed', render: (r) => (
                <span className="tiny muted">
                  фильтры: {Object.keys((r.config && r.config.filters) || {}).join(', ') || '—'} ·
                  группировки: {((r.config && r.config.groupings) || []).join(', ') || '—'} ·
                  колонок: {((r.config && r.config.columns) || []).length || 'все'}
                </span>
              ) },
              { key: 'updated_at', title: 'Изменён', render: (r) => dt(r.updated_at) },
              { key: 'act', title: '', render: (r) => (
                <span className="btn-row">
                  <Btn sm onClick={() => { setCode(r.report_code); applyTemplate(r); setTab('constructor'); }}><Translate id="common.apply" /></Btn>
                  {app.can.office && <Btn sm kind="ghost" onClick={async () => {
                    if (!window.confirm(`Удалить шаблон «${r.name}»?`)) return;
                    try { await del(`/api/reports-center/templates/${r.id}`); toast('Шаблон удалён', 'ok'); templates.reload(); }
                    catch (e) { toast(errText(e), 'err', 8000); }
                  }}>✕</Btn>}
                </span>
              ) },
            ]} />
          )}
        </Card>
      )}

      {tab === 'schedules' && (
        <Card title="Рассылка по расписанию"
          subtitle="APScheduler: ежедневно или еженедельно, XLSX/CSV/PDF. Без SMTP создаются уведомления адресатам."
          right={app.can.admin && <Btn kind="primary" icon="+" onClick={() => setSchedForm({})}>Новое расписание</Btn>}>
          {!app.can.admin && <Notice kind="warn">Создание и изменение расписаний доступно администратору системы.</Notice>}
          {schedules.loading ? <Loading /> : (
            <Table rows={(schedules.data && schedules.data.items) || []} empty="Расписаний нет" columns={[
              { key: 'name', title: 'Название' },
              { key: 'report_title', title: 'Отчёт' },
              { key: 'frequency', title: 'Периодичность', render: (r) => (r.frequency === 'weekly'
                ? `еженедельно, ${WEEKDAYS[r.weekday || 0]}` : 'ежедневно') },
              { key: 'time', title: 'Время' },
              { key: 'recipients', title: 'Адресаты', render: (r) => ((r.recipients || []).join(', ')
                || (r.roles || []).map((x) => `роль: ${x}`).join(', ') || '—') },
              { key: 'formats', title: 'Форматы', render: (r) => (r.formats || []).map((f) => <Badge key={f}>{f}</Badge>) },
              { key: 'next_run_at', title: 'Ближайший запуск', render: (r) => dt(r.next_run_at) },
              { key: 'last_run_at', title: 'Последний', render: (r) => (r.last_run_at ? dt(r.last_run_at) : '—') },
              { key: 'is_active', title: '', render: (r) => (r.is_active ? <Badge kind="ok">активно</Badge> : <Badge kind="err">выключено</Badge>) },
              app.can.admin && { key: 'act', title: '', render: (r) => (
                <span className="btn-row">
                  <Btn sm kind="primary" onClick={async () => {
                    try { const res = await post(`/api/reports-center/schedules/${r.id}/run`, {});
                      toast(`Запуск: ${res.message || JSON.stringify(res).slice(0, 160)}`, 'ok', 8000);
                      deliveries.reload(); schedules.reload(); }
                    catch (e) { toast(errText(e), 'err', 8000); }
                  }}>Запустить</Btn>
                  <Btn sm onClick={() => setSchedForm({ item: r })}>✎</Btn>
                  <Btn sm kind="ghost" onClick={async () => {
                    if (!window.confirm(`Удалить расписание «${r.name}»? Журнал доставок сохранится.`)) return;
                    try { await del(`/api/reports-center/schedules/${r.id}`); toast('Расписание удалено', 'ok'); schedules.reload(); }
                    catch (e) { toast(errText(e), 'err', 8000); }
                  }}>✕</Btn>
                </span>
              ) },
            ].filter(Boolean)} />
          )}
        </Card>
      )}

      {tab === 'deliveries' && (
        <Card title="Журнал доставок" subtitle="История рассылок сохраняется при удалении расписания" flat>
          {deliveries.loading ? <Loading /> : (
            <Table rows={(deliveries.data && deliveries.data.items) || []} empty="Доставок пока нет" columns={[
              { key: 'ran_at', title: 'Когда', render: (r) => dt(r.ran_at) },
              { key: 'report_code', title: 'Отчёт' },
              { key: 'schedule', title: 'Расписание', render: (r) => r.schedule || 'ручной запуск' },
              { key: 'status', title: 'Статус', render: (r) => <Badge kind={r.status === 'ok' ? 'ok' : 'err'}>{r.status}</Badge> },
              { key: 'recipients', title: 'Адресаты', render: (r) => (r.recipients || []).join(', ') || '—' },
              { key: 'formats', title: 'Форматы', render: (r) => (r.formats || []).join(', ') },
              { key: 'message', title: 'Сообщение' },
            ]} />
          )}
        </Card>
      )}

      {tplForm && (
        <Modal open onClose={() => setTplForm(null)} narrow title="Сохранить шаблон"
          footer={(
            <Btn kind="ghost" onClick={() => setTplForm(null)}><Translate id="common.cancel" /></Btn>
          )}>
          <TemplateForm canShare={app.can.admin} onSave={saveTemplate} />
        </Modal>
      )}

      {schedForm && (
        <ScheduleForm open item={schedForm.item} reports={items} onClose={() => setSchedForm(null)}
          onSaved={() => { setSchedForm(null); schedules.reload(); }}
          currentConfig={{ filters: cleanFilters, groupings, columns, limit }} />
      )}
    </div>
  );
}

function TemplateForm({ onSave, canShare }) {
  const [name, setName] = useState('');
  const [shared, setShared] = useState(false);
  return (
    <div>
      <Field label="Название шаблона *"><Input value={name} onChange={(e) => setName(e.target.value)} autoFocus /></Field>
      {canShare && <Check label="Общий шаблон (виден всему офису)" checked={shared} onChange={(e) => setShared(e.target.checked)} />}
      {!canShare && <div className="tiny muted">Общие шаблоны создаёт только администратор.</div>}
      <Btn kind="primary" disabled={!name.trim()} onClick={() => onSave(name.trim(), shared)}><Translate id="common.save" /></Btn>
    </div>
  );
}

function ScheduleForm({ open, onClose, onSaved, item, reports, currentConfig }) {
  const { toast } = useToast();
  const [f, setF] = useState({
    name: (item && item.name) || '', report_code: (item && item.report_code) || 'report_registry',
    frequency: (item && item.frequency) || 'daily', weekday: item && item.weekday !== null ? item.weekday : 0,
    time: (item && item.time) || '08:00',
    recipients: ((item && item.recipients) || []).join(', '),
    roles: ((item && item.roles) || []).join(', '),
    formats: ((item && item.formats) || ['xlsx']).join(', '),
    is_active: item ? item.is_active !== false : true,
    useCurrent: false,
  });
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));
  const save = async () => {
    const body = {
      name: f.name.trim(), report_code: f.report_code, frequency: f.frequency,
      weekday: f.frequency === 'weekly' ? Number(f.weekday) : null, time: f.time,
      recipients: f.recipients.split(',').map((x) => x.trim()).filter(Boolean),
      roles: f.roles.split(',').map((x) => x.trim()).filter(Boolean),
      formats: f.formats.split(',').map((x) => x.trim()).filter(Boolean),
      is_active: !!f.is_active,
      config: f.useCurrent ? currentConfig : ((item && item.config) || {}),
    };
    try {
      if (item) await patch(`/api/reports-center/schedules/${item.id}`, body);
      else await post('/api/reports-center/schedules', body);
      toast(item ? 'Расписание обновлено' : 'Расписание создано', 'ok');
      onSaved();
    } catch (e) { toast(errText(e), 'err', 9000); }
  };
  return (
    <Modal open={open} onClose={onClose} title={item ? `Расписание: ${item.name}` : 'Новое расписание рассылки'}
      footer={(
        <>
          <Btn kind="ghost" onClick={onClose}><Translate id="common.cancel" /></Btn>
          <Btn kind="primary" disabled={!f.name.trim()} onClick={save}><Translate id="common.save" /></Btn>
        </>
      )}>
      <Notice>
        Адресаты — e-mail через запятую и/или роли (engineer, manager, admin). Если SMTP не настроен,
        запуск создаёт уведомления в системе и пишет результат в журнал доставок.
      </Notice>
      <div className="grid cols-2">
        <Field label="Название *"><Input value={f.name} onChange={(e) => set('name', e.target.value)} /></Field>
        <Field label="Отчёт">
          <Select value={f.report_code} onChange={(e) => set('report_code', e.target.value)}>
            {reports.map((r) => <option key={r.code} value={r.code}>{r.title}</option>)}
          </Select>
        </Field>
        <Field label="Периодичность">
          <Select value={f.frequency} onChange={(e) => set('frequency', e.target.value)}
            options={[{ id: 'daily', title: 'Ежедневно' }, { id: 'weekly', title: 'Еженедельно' }]} />
        </Field>
        {f.frequency === 'weekly' && (
          <Field label="День недели">
            <Select value={f.weekday} onChange={(e) => set('weekday', e.target.value)}>
              {WEEKDAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}
            </Select>
          </Field>
        )}
        <Field label="Время"><Input type="time" value={f.time} onChange={(e) => set('time', e.target.value)} /></Field>
        <Field label="Форматы (xlsx, csv, pdf)"><Input value={f.formats} onChange={(e) => set('formats', e.target.value)} /></Field>
        <Field label="E-mail адресаты"><Input value={f.recipients} onChange={(e) => set('recipients', e.target.value)} placeholder="pto@veles.ru, director@veles.ru" /></Field>
        <Field label="Роли-получатели"><Input value={f.roles} onChange={(e) => set('roles', e.target.value)} placeholder="engineer, manager" /></Field>
      </div>
      <Check label="Активно" checked={f.is_active} onChange={(e) => set('is_active', e.target.checked)} />
      <Check label="Использовать текущие настройки конструктора как фильтры отчёта"
        checked={f.useCurrent} onChange={(e) => set('useCurrent', e.target.checked)} />
      <div className="tiny muted">
        Текущие настройки: {currentConfig.filters?.date_from && (
          <>период {currentConfig.filters.date_from} … {currentConfig.filters.date_to}, </>
        )}
        группировок {(currentConfig.groupings || []).length}, колонок {(currentConfig.columns || []).length || 'все'}.
      </div>
    </Modal>
  );
}
