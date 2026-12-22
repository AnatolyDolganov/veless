/* Справочники (этап 2): каталог, поиск, CRUD. Используемые записи не удаляются,
 * а деактивируются (сервер отвечает 409 с пояснением). Доступ — инженер ПТО и администратор. */
import { Translate } from '../i18n';
import React, { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { del, get, nf, patch, post, errText } from '../api';
import { useApp, useLoad, useToast } from '../store';
import { useRefs } from '../data';
import {
  Badge, Btn, Card, Check, Field, Input, Kpi, Loading, Modal, Notice, Num, PageHeader,
  Pager, Select, Table,
} from '../components/ui';

const LABELS = {
  name: 'Название', code: 'Код', kind: 'Тип', code_prefix: 'Сокращение организации',
  is_active: 'Активна', is_hidden: 'Скрытые работы', is_rebar: 'Арматурные',
  unit_id: 'Единица', material_type_id: 'Тип материала', organization_id: 'Организация',
  machinery_type_id: 'Тип техники', position_id: 'Должность', category_id: 'Категория вида работ',
  diameter: 'Диаметр', grade: 'Класс', weight_per_meter: 'кг/м',
  plate_number: 'Гос. номер', model: 'Марка', full_name: 'ФИО',
};

const STAFF_META = {
  text: ['full_name'], bool: ['is_active'],
  fk: { position_id: 'positions', organization_id: 'organizations' },
};
const POSITION_TYPES = [{ id: 'worker', title: 'Рабочая специальность' },
  { id: 'itr', title: 'ИТР / руководитель' }];
const META = {
  organizations: { text: ['name', 'code_prefix'], bool: ['is_active'] },
  positions: { text: ['name', 'kind'], bool: ['is_active'] },
  specialities: { text: ['name', 'code'], bool: ['is_active'] },
  units: { text: ['name', 'code'], bool: ['is_active'] },
  'work-type-categories': { text: ['name'], bool: ['is_active'] },
  'work-types': {
    text: ['name', 'code'], bool: ['is_hidden', 'is_active'],
    fk: { category_id: 'work-type-categories', unit_id: 'units' },
  },
  'material-types': { text: ['name', 'grade'], num: ['diameter', 'weight_per_meter'], bool: ['is_rebar', 'is_active'] },
  materials: { text: ['name', 'code'], bool: ['is_active'], fk: { material_type_id: 'material-types', unit_id: 'units' } },
  'machinery-types': { text: ['name'], bool: ['is_active'] },
  machinery: {
    text: ['plate_number', 'model'], bool: ['is_active'],
    fk: { machinery_type_id: 'machinery-types' },
  },
  workers: STAFF_META,
  itr: STAFF_META,
};

/* отображаемое имя FK в строке (сервер отдаёт и «человеческое» поле) */
const DISPLAY = {
  unit_id: 'unit', material_type_id: 'material_type', organization_id: 'organization',
  machinery_type_id: 'type', position_id: 'position', category_id: 'category',
};
const PAGE = 100;

export default function Refs() {
  const { toast } = useToast();
  const { can } = useApp();
  const { refs, reload: reloadRefs } = useRefs();
  const catalog = useLoad(() => get('/api/refs/catalog'), []);
  const [resource, setResource] = useState('work-types');
  const [search, setSearch] = useState('');
  const [staffAndCatalogStatus, setStaffAndCatalogStatus] = useState('true');
  const [organizationStatus, setOrganizationStatus] = useState('');
  const isOrganizations = resource === 'organizations';
  const active = isOrganizations ? organizationStatus : staffAndCatalogStatus;
  const setActive = isOrganizations ? setOrganizationStatus : setStaffAndCatalogStatus;
  const [offset, setOffset] = useState(0);
  const [form, setForm] = useState(null);
  const [orgId, setOrgId] = useState('');
  const staff = resource === 'workers' || resource === 'itr';
  const meta = META[resource] || { text: [], bool: [] };

  const list = useLoad(() => get(`/api/refs/${resource}`, {
    search, limit: PAGE, offset,
    active: active === '' ? undefined : active === 'true',
    staff_kind: resource === 'workers' ? 'worker' : undefined,
    organization_id: staff && orgId ? orgId : undefined,
  }), [resource, search, active, offset, orgId]);

  const lookup = resource === 'work-types' ? 'work-type-categories'
    : (resource === 'machinery' ? 'machinery-types' : null);
  const related = useLoad(() => get(`/api/refs/${lookup}`, { limit: 5000 }), [lookup], { skip: !lookup });

  const fkOptions = (r) => {
    if (r === 'units') return (refs && refs.units) || [];
    if (r === 'organizations') return (refs && refs.organizations) || [];
    if (r === 'positions') return ((refs && refs.positions) || [])
      .filter((p) => resource === 'itr' || form?.item || p.kind !== 'itr');
    if (r === 'material-types') return (refs && refs.materialTypes) || [];
    return related.data?.resource === r ? related.data.items : [];
  };
  const data = list.data?.resource === resource ? list.data : null;
  const canEdit = !!data?.can_edit;

  const columns = useMemo(() => {
    const cols = [{ key: 'id', title: 'ID', num: true }];
    (meta.text || []).forEach((f) => cols.push({ key: f, title: LABELS[f] || f, render: (r) => (
      resource === 'positions' && f === 'kind'
        ? (POSITION_TYPES.find((p) => p.id === r.kind)?.title || r.kind)
        : (r[f] ?? '—')
    ) }));
    Object.entries(meta.fk || {}).forEach(([fk]) => cols.push({
      key: DISPLAY[fk] || fk, title: LABELS[fk] || fk, render: (r) => r[DISPLAY[fk] || fk] || '—',
    }));
    (meta.num || []).forEach((f) => cols.push({ key: f, title: LABELS[f] || f, num: true, render: (r) => (r[f] == null ? '—' : nf(r[f], 3)) }));
    (meta.bool || []).forEach((f) => cols.push({
      key: f, title: LABELS[f] || f,
      render: (r) => (r[f] ? <Badge kind={f === 'is_active' ? 'ok' : 'info'}>да</Badge> : <span className="muted">нет</span>),
    }));
    if (staff) {
      cols.push({ key: 'source', title: 'Источник', cls: 'detailed', render: (r) => <Badge>{r.source}</Badge> });
    }
    if (canEdit) {
      cols.push({ key: 'act', title: '', render: (r) => (
        <span className="btn-row">
          <Btn sm onClick={() => setForm({ item: r })}>✎</Btn>
          <Btn sm kind="ghost" onClick={() => remove(r)}>✕</Btn>
        </span>
      ) });
    }
    return cols;
    // eslint-disable-next-line
  }, [meta, resource, staff, canEdit]);

  const remove = async (row) => {
    const name = row.name || row.full_name || row.plate_number || `#${row.id}`;
    if (!window.confirm(`Удалить «${name}»? Если запись используется в данных — она будет деактивирована.`)) return;
    try { await del(`/api/refs/${resource}/${row.id}`); toast('Запись удалена', 'ok'); }
    catch (e) { toast(errText(e), e && e.status === 409 ? 'warn' : 'err', 9000); }
    list.reload(); catalog.reload(); reloadRefs();
  };

  const items = data?.items || [];

  return (
    <div>
      <PageHeader title="Справочники" subtitle="Каталог нормативно-справочной информации объекта"
        right={(
          <>
            <Btn kind="ghost" icon="⟳" onClick={() => { list.reload(); catalog.reload(); if (lookup) related.reload(); }}><Translate id="common.refresh" /></Btn>
            {canEdit && <Btn kind="primary" icon="+" onClick={() => setForm({})}>Добавить запись</Btn>}
          </>
        )} />

      <div className="grid cols-4" style={{ marginBottom: 12 }}>
        <Kpi label="Справочников" value={(catalog.data && catalog.data.items || []).length} />
        <Kpi label="Текущий" value={(catalog.data && (catalog.data.items.find((c) => c.key === resource) || {}).title) || resource} />
        <Kpi label="Записей" value={data ? nf(data.total, 0) : '—'} sub={`показано ${items.length}`} />
        <Kpi label="Права" value={canEdit ? 'редактирование' : 'только просмотр'}
          kind={canEdit ? 'ok' : 'warn'} sub="инженер ПТО и администратор" />
      </div>

      <div className="grid cols-2" style={{ gridTemplateColumns: '300px 1fr' }}>
        <Card title="Каталог" flat>
          {catalog.loading ? <Loading /> : (
            <div className="stack">
              {(catalog.data && catalog.data.items || []).map((c) => (
                <button type="button" key={c.key} className="queue-item"
                  style={{
                    cursor: 'pointer', textAlign: 'left', width: '100%',
                    borderColor: c.key === resource ? 'var(--brand)' : undefined,
                    background: c.key === resource ? 'rgba(31,59,87,.10)' : undefined,
                  }}
                  onClick={() => { setResource(c.key); setOffset(0); setSearch(''); setOrgId(''); }}>
                  <div style={{ flex: 1 }}>
                    <div className="small" style={{ fontWeight: 650 }}>{c.title}</div>
                    <div className="tiny muted">{nf(c.count, 0)} записей · {c.key}</div>
                  </div>
                </button>
              ))}
            </div>
          )}
        </Card>

        <div className="stack">
          <Card title={(catalog.data && (catalog.data.items.find((c) => c.key === resource) || {}).title) || resource}
            subtitle={resource === 'workers'
              ? 'Сотрудники рабочих специальностей и сотрудники без назначенной должности'
              : resource === 'itr'
                ? 'Руководители и инженерно-технические работники. Список можно загрузить из Excel по организациям.'
                : isOrganizations
                  ? 'Неактивные организации остаются в справочнике и сохраняют связь с персоналом'
                  : 'Записи, используемые в фактах, отчётах и модулях'}
            flat>
            {resource === 'itr' && canEdit && <p><Link to="/import?resource=itr">Импортировать сотрудников ИТР из Excel</Link></p>}
            <div className="filters">
              <Field label={<Translate id="common.search" />} className="grow">
                <Input value={search} onChange={(e) => { setSearch(e.target.value); setOffset(0); }}
                  placeholder="Начните вводить название…" />
              </Field>
              <Field label="Статус">
                <Select value={active} onChange={(e) => { setActive(e.target.value); setOffset(0); }}
                  options={[{ id: 'true', title: 'Только активные' }, { id: 'false', title: 'Только неактивные' },
                    { id: '', title: 'Все' }]} />
              </Field>
              {staff && refs && (
                <Field label="Организация">
                  <Select value={orgId} placeholder="Все"
                    onChange={(e) => { setOrgId(e.target.value); setOffset(0); }}>
                    {refs.organizations.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
                  </Select>
                </Field>
              )}
              <Btn onClick={() => list.reload()}><Translate id="common.apply" /></Btn>
            </div>

            {list.loading ? <Loading /> : list.error ? <Notice kind="err">{errText(list.error)}</Notice> : (
              <>
                <Table compact rows={items} columns={columns} empty="Записей нет" />
                <Pager page={Math.floor(offset / PAGE) + 1}
                  pages={Math.max(1, Math.ceil((data?.total || 0) / PAGE))}
                  total={data?.total} onPage={(p) => setOffset((p - 1) * PAGE)} />
              </>
            )}
            {canEdit && (
              <div className="tiny muted" style={{ marginTop: 8 }}>
                Удаление записи, на которую есть данные, заменяется деактивацией (ответ 409 с пояснением) —
                история фактов и отчётов сохраняется.
              </div>
            )}
          </Card>
        </div>
      </div>

      {form && (
        <RefForm open resource={resource} meta={meta} item={form.item} fkOptions={fkOptions} canAdmin={can.admin}
          onClose={() => setForm(null)}
          onSaved={() => { setForm(null); list.reload(); catalog.reload(); reloadRefs(); }} />
      )}
    </div>
  );
}

function RefForm({ open, onClose, onSaved, resource, meta, item, fkOptions, canAdmin }) {
  const { toast } = useToast();
  const initial = useMemo(() => {
    const o = {};
    (meta.text || []).forEach((f) => {
      o[f] = item?.[f] || (resource === 'positions' && f === 'kind' ? 'worker' : '');
    });
    (meta.num || []).forEach((f) => { o[f] = item && item[f] != null ? item[f] : ''; });
    (meta.bool || []).forEach((f) => { o[f] = item ? !!item[f] : f === 'is_active'; });
    Object.keys(meta.fk || {}).forEach((f) => { o[f] = (item && item[f]) || ''; });
    return o;
    // eslint-disable-next-line
  }, [item, resource]);
  const [f, setF] = useState(initial);
  useEffect(() => setF(initial), [initial]);
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));

  const save = async () => {
    const body = {};
    Object.entries(f).forEach(([k, v]) => {
      if (resource === 'organizations' && k === 'code_prefix' && !canAdmin) return;
      if ((meta.bool || []).includes(k)) body[k] = !!v;
      else if ((meta.num || []).includes(k)) body[k] = v === '' ? null : Number(v);
      else if (Object.keys(meta.fk || {}).includes(k)) body[k] = v ? Number(v) : null;
      else body[k] = v === '' ? null : String(v).trim();
    });
    // оптимистичная блокировка: сервер сверит version и вернёт 409,
    // если запись параллельно изменил другой пользователь
    if (item && item.version != null) body.version = item.version;
    try {
      if (item) await patch(`/api/refs/${resource}/${item.id}`, { data: body });
      else await post(`/api/refs/${resource}`, { data: body });
      toast(item ? 'Запись обновлена' : 'Запись создана', 'ok');
      onSaved();
    } catch (e) { toast(errText(e), 'err', 9000); }
  };

  return (
    <Modal open={open} onClose={onClose} title={item ? `Правка: ${item.name || item.full_name || item.plate_number || item.id}` : 'Новая запись'}
      footer={(
        <>
          <Btn kind="ghost" onClick={onClose}><Translate id="common.cancel" /></Btn>
          <Btn kind="primary" onClick={save}><Translate id="common.save" /></Btn>
        </>
      )}>
      <div className="grid cols-2">
        {(meta.text || []).map((k) => (
          <Field key={k} label={LABELS[k] || k}>
            {resource === 'positions' && k === 'kind' ? (
              <Select value={f[k]} options={POSITION_TYPES} onChange={(e) => set(k, e.target.value)} />
            ) : <Input value={f[k] || ''} disabled={resource === 'organizations' && k === 'code_prefix' && !canAdmin} onChange={(e) => set(k, e.target.value)} />}
          </Field>
        ))}
        {Object.entries(meta.fk || {}).map(([k, r]) => (
          <Field key={k} label={LABELS[k] || k}>
            <Select value={f[k] || ''} placeholder="—" onChange={(e) => set(k, e.target.value)}>
              {fkOptions(r).filter((o) => r !== 'work-type-categories' || o.is_active || o.id === item?.[k]).map((o) => (
                <option key={o.id} value={o.id}>{o.name || o.plate_number || o.title || `#${o.id}`}</option>
              ))}
            </Select>
          </Field>
        ))}
        {(meta.num || []).map((k) => (
          <Field key={k} label={LABELS[k] || k}>
            <Num value={f[k]} onChange={(e) => set(k, e.target.value)} />
          </Field>
        ))}
      </div>
      {(meta.bool || []).filter((k) => item || resource !== 'work-types' || k !== 'is_active').map((k) => (
        <Check key={k} label={LABELS[k] || k} checked={!!f[k]} onChange={(e) => set(k, e.target.checked)} />
      ))}
      {resource === 'workers' && !item && (
        <Notice kind="info">
          Сотрудника также можно добавить из переклички при подборе бригады.
        </Notice>
      )}
      {resource === 'workers' && item && fkOptions('positions').some((p) =>
        p.id === Number(f.position_id) && p.kind === 'itr') && (
        <Notice kind="info">После сохранения сотрудник появится во вкладке «Сотрудники ИТР».</Notice>
      )}
    </Modal>
  );
}
