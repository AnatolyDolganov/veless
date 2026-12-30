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
  requires_construction: 'Требует конструкцию', sort_order: 'Порядок',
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
  'work-type-categories': { text: ['name', 'code'], num: ['sort_order'], bool: ['is_active', 'requires_construction'] },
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
const CUSTOM_SECTIONS = {
  '__construction-types': { title: 'Типы конструкций', subtitle: 'Справочник типов (подготовка, фундамент, колонна, балка, стена, плита и т.д.) — основа связки «Конструкция = Тип + Марка»' },
  '__rd-work-rules': { title: 'Правила переноса РД в работы', subtitle: 'Правила автоматического создания видов работ и привязок к типам конструкций при импорте альбомов РД (PDF / Excel)' },
};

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
  const custom = CUSTOM_SECTIONS[resource] || null;

  const list = useLoad(() => get(`/api/refs/${resource}`, {
    search, limit: PAGE, offset,
    active: active === '' ? undefined : active === 'true',
    staff_kind: resource === 'workers' ? 'worker' : undefined,
    organization_id: staff && orgId ? orgId : undefined,
  }), [resource, search, active, offset, orgId], { skip: !!custom });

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
        right={custom ? null : (
          <>
            <Btn kind="ghost" icon="⟳" onClick={() => { list.reload(); catalog.reload(); if (lookup) related.reload(); }}><Translate id="common.refresh" /></Btn>
            {canEdit && <Btn kind="primary" icon="+" onClick={() => setForm({})}>Добавить запись</Btn>}
          </>
        )} />

      <div className="grid cols-4" style={{ marginBottom: 12 }}>
        <Kpi label="Справочников" value={(catalog.data && catalog.data.items || []).length + 2} />
        <Kpi label="Текущий" value={custom ? custom.title : ((catalog.data && (catalog.data.items.find((c) => c.key === resource) || {}).title) || resource)} />
        <Kpi label="Записей" value={custom ? '—' : (data ? nf(data.total, 0) : '—')} sub={custom ? 'раздел ниже' : `показано ${items.length}`} />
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
              {Object.entries(CUSTOM_SECTIONS).map(([key, sec]) => (
                <button type="button" key={key} className="queue-item"
                  style={{
                    cursor: 'pointer', textAlign: 'left', width: '100%',
                    borderColor: key === resource ? 'var(--brand)' : undefined,
                    background: key === resource ? 'rgba(31,59,87,.10)' : undefined,
                  }}
                  onClick={() => { setResource(key); setOffset(0); setSearch(''); setOrgId(''); }}>
                  <div style={{ flex: 1 }}>
                    <div className="small" style={{ fontWeight: 650 }}>{sec.title}</div>
                    <div className="tiny muted">модель проекта · {key === '__construction-types' ? 'типы' : 'правила'}</div>
                  </div>
                </button>
              ))}
            </div>
          )}
        </Card>

        <div className="stack">
          {resource === '__construction-types' ? <ConstructionTypesPanel /> : resource === '__rd-work-rules' ? <RdWorkRulesPanel /> : (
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
          )}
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

const RULE_SOURCE_LABELS = {
  spec_concrete: 'Спецификация: бетон',
  spec_rebar: 'Спецификация: арматура',
  spec_aux: 'Спецификация: вспомогательные (щебень, гидроизоляция, подготовка)',
  spec_network: 'Спецификация: сети',
  work_quantities: 'Ведомость объёмов работ (ВОР)',
  spec_coupler: 'Муфты',
  spec_embedded: 'Закладные детали',
  spec_anchor: 'Анкеры / выпуски',
};

function ConstructionTypesPanel() {
  const { toast } = useToast();
  const [q, setQ] = useState('');
  const [modal, setModal] = useState(null);
  const data = useLoad(() => get('/api/construction-types'), []);
  const rows = (data.data?.items || []).filter((r) => !q || `${r.code} ${r.name}`.toLowerCase().includes(q.toLowerCase()));
  const byId = Object.fromEntries((data.data?.items || []).map((r) => [r.id, r]));

  const save = async (body) => {
    try {
      if (body.id) await patch(`/api/construction-types/${body.id}`, { data: body });
      else await post('/api/construction-types', { data: body });
      toast('Тип конструкции сохранён', 'ok');
      setModal(null); data.reload();
    } catch (e) { toast(errText(e), 'err', 8000); }
  };
  const remove = async (row) => {
    if (!window.confirm(`Удалить тип конструкции «${row.name}»?`)) return;
    try { await del(`/api/construction-types/${row.id}`); toast('Удалено', 'ok'); data.reload(); }
    catch (e) { toast(errText(e), 'warn', 8000); }
  };

  return (
    <Card title="Типы конструкций" subtitle="Справочник типов конструкций — первая ступень иерархии «Тип → Семейство → Марка». Права правки: инженер ПТО и администратор." flat
      right={<Btn kind="primary" sm onClick={() => setModal({ is_active: true, sort_order: 0 })}>+ Тип конструкции</Btn>}>
      <div className="filters" style={{ marginBottom: 10 }}>
        <Field label="Поиск" className="grow"><Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Код или название…" /></Field>
      </div>
      {data.loading ? <Loading /> : (
        <Table compact rows={rows} empty="Типы конструкций не найдены" columns={[
          { key: 'code', title: 'Код' },
          { key: 'name', title: 'Наименование' },
          { key: 'parent_id', title: 'Родительский тип', render: (r) => (r.parent_id && byId[r.parent_id] ? byId[r.parent_id].name : '—') },
          { key: 'sort_order', title: 'Порядок', num: true },
          { key: 'is_active', title: 'Активен', render: (r) => <Badge kind={r.is_active ? 'ok' : 'muted'}>{r.is_active ? 'да' : 'нет'}</Badge> },
          { key: 'act', title: '', render: (r) => (
            <div className="btn-row">
              <Btn sm kind="ghost" onClick={() => setModal(r)}>Изменить</Btn>
              <Btn sm kind="ghost" onClick={() => remove(r)}>Удалить</Btn>
            </div>
          ) },
        ]} />
      )}
      {modal && (
        <SimpleModalForm title={modal.id ? 'Изменить тип конструкции' : 'Новый тип конструкции'} initial={modal}
          onClose={() => setModal(null)} onSubmit={save}
          render={(f, set) => (
            <>
              <Field label="Код *"><Input value={f.code || ''} onChange={(e) => set('code', e.target.value)} placeholder="column" /></Field>
              <Field label="Наименование *"><Input value={f.name || ''} onChange={(e) => set('name', e.target.value)} placeholder="Колонна" /></Field>
              <Field label="Родительский тип">
                <Select value={f.parent_id || ''} onChange={(e) => set('parent_id', e.target.value ? Number(e.target.value) : null)} placeholder="— нет —"
                  options={[{ id: '', title: '— нет —' }, ...(data.data?.items || []).filter((t) => t.id !== modal.id).map((t) => ({ id: t.id, title: `${t.code} — ${t.name}` }))]} />
              </Field>
              <Field label="Порядок сортировки"><Num value={f.sort_order ?? 0} onChange={(e) => set('sort_order', Number(e.target.value || 0))} /></Field>
              <Check label="Активен" checked={!!f.is_active} onChange={(e) => set('is_active', e.target.checked)} />
            </>
          )} canSubmit={(f) => !!(f.code && String(f.code).trim() && f.name && String(f.name).trim())} />
      )}
    </Card>
  );
}

function RdWorkRulesPanel() {
  const { toast } = useToast();
  const { refs } = useRefs();
  const [modal, setModal] = useState(null);
  const data = useLoad(() => get('/api/rd-work-rules'), []);
  const cts = useLoad(() => get('/api/construction-types'), []);
  const rows = data.data?.items || [];
  const workTypes = (refs?.workTypes || []).filter((w) => w.is_active !== false);

  const save = async (f) => {
    const body = {
      name: String(f.name || '').trim(),
      source_kind: f.source_kind,
      work_type_id: Number(f.work_type_id),
      construction_type_id: f.construction_type_id ? Number(f.construction_type_id) : null,
      quantity_factor: Number(f.quantity_factor || 1),
      scope_mode: f.scope_mode || 'auto',
      name_pattern: f.name_pattern ? String(f.name_pattern).trim() : null,
      priority: Number(f.priority ?? 100),
      is_active: !!f.is_active,
    };
    try {
      if (f.id) await patch(`/api/rd-work-rules/${f.id}`, { data: body });
      else await post('/api/rd-work-rules', { data: body });
      toast('Правило сохранено', 'ok');
      setModal(null); data.reload();
    } catch (e) { toast(errText(e), 'err', 9000); }
  };
  const remove = async (row) => {
    if (!window.confirm(`Удалить правило «${row.name}»?`)) return;
    try { await del(`/api/rd-work-rules/${row.id}`); toast('Правило удалено', 'ok'); data.reload(); }
    catch (e) { toast(errText(e), 'warn', 8000); }
  };

  return (
    <Card title="Правила переноса РД в работы"
      subtitle="По этим правилам при импорте PDF/Excel автоматически предзаполняются виды работ: бетон по классу → бетонирование, арматура → монтаж арматуры, spec_aux → подготовка/щебень/гидроизоляция. Коэффициенты вводятся осознанно, без выдуманных значений."
      flat right={<Btn kind="primary" sm onClick={() => setModal({
        is_active: true, priority: 100, source_kind: 'spec_concrete', quantity_factor: 1, scope_mode: 'auto', work_type_id: workTypes[0]?.id || '',
      })}>+ Правило</Btn>}>
      {data.loading ? <Loading /> : (
        <Table compact rows={rows} empty="Правил нет" columns={[
          { key: 'priority', title: 'Приор.', num: true },
          { key: 'name', title: 'Название' },
          { key: 'source_kind', title: 'Источник в РД', render: (r) => RULE_SOURCE_LABELS[r.source_kind] || r.source_kind },
          { key: 'work_type_name', title: 'Вид работ' },
          { key: 'construction_type', title: 'Тип конструкции', render: (r) => r.construction_type?.name || '—' },
          { key: 'quantity_factor', title: 'Коэф.', num: true, render: (r) => nf(r.quantity_factor, 4) },
          { key: 'scope_mode', title: 'Область', render: (r) => (r.scope_mode === 'none' ? 'без области' : 'авто') },
          { key: 'is_active', title: 'Акт.', render: (r) => <Badge kind={r.is_active ? 'ok' : 'muted'}>{r.is_active ? 'да' : 'нет'}</Badge> },
          { key: 'act', title: '', render: (r) => (
            <div className="btn-row">
              <Btn sm kind="ghost" onClick={() => setModal(r)}>Изменить</Btn>
              <Btn sm kind="ghost" onClick={() => remove(r)}>Удалить</Btn>
            </div>
          ) },
        ]} />
      )}
      {modal && (
        <SimpleModalForm title={modal.id ? 'Изменить правило' : 'Новое правило'} initial={modal}
          onClose={() => setModal(null)} onSubmit={save}
          canSubmit={(f) => !!(f.name && String(f.name).trim() && f.work_type_id && f.source_kind && Number(f.quantity_factor) > 0)}
          render={(f, set) => (
            <>
              <Field label="Название правила *"><Input value={f.name || ''} onChange={(e) => set('name', e.target.value)} /></Field>
              <Field label="Тип источника в РД *">
                <Select value={f.source_kind || 'spec_concrete'} onChange={(e) => set('source_kind', e.target.value)}
                  options={Object.entries(RULE_SOURCE_LABELS).map(([id, title]) => ({ id, title }))} />
              </Field>
              <Field label="Вид работ *">
                <Select value={f.work_type_id || ''} onChange={(e) => set('work_type_id', e.target.value)}
                  options={workTypes.map((w) => ({ id: w.id, title: w.name }))} />
              </Field>
              <Field label="Тип конструкции (необязательно)">
                <Select value={f.construction_type_id || ''} onChange={(e) => set('construction_type_id', e.target.value ? Number(e.target.value) : null)}
                  options={[{ id: '', title: '— любой / без типа —' }, ...((cts.data?.items || []).map((t) => ({ id: t.id, title: `${t.code} — ${t.name}` })))]} />
              </Field>
              <Field label="Регулярное выражение по наименованию (name_pattern)">
                <Input value={f.name_pattern || ''} onChange={(e) => set('name_pattern', e.target.value)} placeholder="необязательно" />
              </Field>
              <div className="grid cols-3">
                <Field label="Коэффициент количества (>0)"><Num value={f.quantity_factor ?? 1} step="0.0001" min="0.0001" onChange={(e) => set('quantity_factor', e.target.value)} /></Field>
                <Field label="Приоритет"><Num value={f.priority ?? 100} onChange={(e) => set('priority', e.target.value)} /></Field>
                <Field label="Режим области">
                  <Select value={f.scope_mode || 'auto'} onChange={(e) => set('scope_mode', e.target.value)}
                    options={[{ id: 'auto', title: 'Авто (по месту/конструкции)' }, { id: 'none', title: 'Без области' }]} />
                </Field>
              </div>
              <Check label="Правило активно" checked={!!f.is_active} onChange={(e) => set('is_active', e.target.checked)} />
            </>
          )} />
      )}
    </Card>
  );
}

function SimpleModalForm({ title, initial, onClose, onSubmit, render, canSubmit }) {
  const [f, setF] = useState(initial);
  const [busy, setBusy] = useState(false);
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));
  const ok = canSubmit ? canSubmit(f) : true;
  return (
    <Modal open title={title} onClose={onClose} narrow
      footer={(
        <>
          <Btn kind="ghost" onClick={onClose}>Отмена</Btn>
          <Btn kind="primary" disabled={!ok || busy} busy={busy} onClick={async () => {
            setBusy(true);
            try { await onSubmit(f); } finally { setBusy(false); }
          }}>Сохранить</Btn>
        </>
      )}>
      {render(f, set)}
    </Modal>
  );
}
