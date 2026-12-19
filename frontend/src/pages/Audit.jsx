/* Журнал аудита (только администратор): кто, что, когда и с какого адреса. */
import { Translate } from '../i18n';
import React, { useState } from 'react';
import { dt, get, shiftIso, errText } from '../api';
import { useLoad } from '../store';
import {
  Badge, Btn, Card, DateInput, Field, Input, Kpi, Loading, Modal, Notice, PageHeader,
  Pager, Select, Table,
} from '../components/ui';

const PAGE = 200;

const GROUPS = {
  вход: ['login', 'login_failed', 'logout'],
  отчёты: ['rollcall_submit', 'rollcall_add', 'rollcall_update', 'rollcall_remove', 'rollcall_copy_yesterday', 'report_update',
    'report_work_item_create', 'report_work_item_update', 'report_work_item_delete',
    'report_timesheet_update', 'report_sign', 'report_submit', 'report_verify', 'report_return',
    'report_delete'],
  факты: ['fact_create', 'fact_update', 'fact_delete', 'fact_sync'],
  цех: ['shop_record_create', 'shop_record_update', 'shop_record_delete', 'shop_reload', 'shop_verify'],
  справочники: ['ref_create', 'ref_update', 'ref_delete', 'ref_deactivate', 'worker_quick_create',
    'excel_import'],
  структура: ['zone_create', 'zone_update', 'zone_delete', 'section_create', 'section_update',
    'section_delete', 'section_deactivate', 'album_create', 'album_update', 'album_delete',
    'album_deactivate'],
  пользователи: ['user_create', 'user_update', 'user_deactivate', 'user_activate', 'password_reset',
    'user_auto_code', 'profile_update', 'password_change'],
  'центр отчётов': ['report_template_create', 'report_template_update', 'report_template_delete',
    'report_schedule_create', 'report_schedule_update', 'report_schedule_delete',
    'report_schedule_run', 'report_run'],
};

export default function Audit() {
  const [action, setAction] = useState('');
  const [entity, setEntity] = useState('');
  const [search, setSearch] = useState('');
  const [from, setFrom] = useState(shiftIso(-7));
  const [to, setTo] = useState(shiftIso(0));
  const [offset, setOffset] = useState(0);
  const [detail, setDetail] = useState(null);

  const { data, loading, error, reload } = useLoad(() => get('/api/audit', {
    action, entity, search, date_from: from, date_to: to, limit: PAGE, offset,
  }), [action, entity, search, from, to, offset]);

  const items = (data && data.items) || [];
  const actions = (data && data.actions) || [];
  const groups = Object.entries(GROUPS).map(([title, list]) => ({
    title, list: list.filter((a) => actions.includes(a)),
  })).filter((g) => g.list.length);

  return (
    <div>
      <PageHeader title="Журнал аудита"
        subtitle={data ? `Записей: ${data.total} · действия: ${actions.length}` : ''}
        right={<Btn kind="ghost" icon="⟳" onClick={reload}><Translate id="common.refresh" /></Btn>} />

      {error && <Notice kind="err">{errText(error)}</Notice>}

      <div className="grid cols-4" style={{ marginBottom: 12 }}>
        <Kpi label="Записей в журнале" value={data ? data.total : '—'} />
        <Kpi label="Видов действий" value={actions.length} />
        <Kpi label="Показано" value={items.length} sub={`страница ${Math.floor(offset / PAGE) + 1}`} />
        <Kpi label={<Translate id="common.period" />} value={`${from.slice(5)} … ${to.slice(5)}`} sub="фильтр по дате" />
      </div>

      <Card title={<Translate id="common.filters" />} flat>
        <div className="filters">
          <Field label="Действие">
            <Select value={action} placeholder="Все" onChange={(e) => { setAction(e.target.value); setOffset(0); }}>
              {actions.map((a) => <option key={a} value={a}>{a}</option>)}
            </Select>
          </Field>
          <Field label="Объект (entity)">
            <Input value={entity} placeholder="shift_report, work_fact, zone…"
              onChange={(e) => { setEntity(e.target.value); setOffset(0); }} />
          </Field>
          <Field label="Дата с"><DateInput value={from} onChange={(e) => { setFrom(e.target.value); setOffset(0); }} /></Field>
          <Field label="по"><DateInput value={to} onChange={(e) => { setTo(e.target.value); setOffset(0); }} /></Field>
          <Field label="Поиск (действие, пользователь, детали)" className="grow">
            <Input value={search} onChange={(e) => { setSearch(e.target.value); setOffset(0); }} />
          </Field>
        </div>
        {!!groups.length && (
          <div className="detailed">
            <div className="tiny muted" style={{ marginBottom: 4 }}>Быстрый выбор по группам:</div>
            <div className="pill-list">
              {groups.map((g) => g.list.map((a) => (
                <button type="button" key={a} className="chip" style={{ cursor: 'pointer' }}
                  onClick={() => { setAction(a === action ? '' : a); setOffset(0); }}>
                  {action === a ? '✓ ' : ''}{a}
                </button>
              )))}
            </div>
          </div>
        )}
      </Card>

      {loading ? <Loading /> : (
        <>
          <Table compact rows={items} empty="Записей по фильтрам нет" columns={[
            { key: 'ts', title: 'Когда', render: (r) => dt(r.ts) },
            { key: 'action', title: 'Действие', render: (r) => <Badge kind={r.action.includes('delete') || r.action.includes('failed') ? 'err' : (r.action.includes('create') || r.action.includes('submit') ? 'ok' : 'info')}>{r.action}</Badge> },
            { key: 'user', title: 'Пользователь', render: (r) => r.user || '—' },
            { key: 'entity', title: 'Объект', render: (r) => r.entity || '—' },
            { key: 'entity_id', title: 'ID', render: (r) => r.entity_id || '—' },
            { key: 'detail', title: 'Детали', render: (r) => (r.detail
              ? <Btn sm kind="ghost" onClick={() => setDetail(r)}>показать</Btn> : '—') },
            { key: 'ip', title: 'IP', cls: 'detailed', render: (r) => r.ip || '—' },
          ]} />
          <Pager page={Math.floor(offset / PAGE) + 1}
            pages={Math.max(1, Math.ceil(((data && data.total) || 0) / PAGE))}
            total={data && data.total} onPage={(p) => setOffset((p - 1) * PAGE)} />
        </>
      )}

      <Modal open={!!detail} onClose={() => setDetail(null)} narrow
        title={detail ? `${detail.action} · ${detail.user || ''}` : ''}
        footer={<Btn kind="ghost" onClick={() => setDetail(null)}><Translate id="common.close" /></Btn>}>
        {detail && (
          <>
            <div className="pill-list" style={{ marginBottom: 10 }}>
              <span className="chip">{dt(detail.ts)}</span>
              <span className="chip">объект: {detail.entity || '—'} #{detail.entity_id || '—'}</span>
              <span className="chip">IP: {detail.ip || '—'}</span>
            </div>
            <pre className="mono tiny" style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
              {JSON.stringify(detail.detail, null, 2)}
            </pre>
            <div className="tiny muted">{detail.user_agent}</div>
          </>
        )}
      </Modal>
    </div>
  );
}
