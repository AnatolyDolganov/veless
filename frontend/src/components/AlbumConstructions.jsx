import { Translate } from '../i18n';
import { RecordPages, useMobileWorkflow } from './mobileWorkflow';
import React, { useMemo, useState } from 'react';
import { useI18n } from '../i18n';
import { errText, get, nf } from '../api';
import { useLoad } from '../store';
import { Badge, Btn, Check, Field, Input, Modal, Notice, Select, Table } from './ui';
import LocationSelect from './LocationSelect';

export const constructionLabel = (row, group = 'группа') => row ? `${row.designation} · ${row.name}${row.is_group ? ` (${group})` : ''}` : '';

const typeNameOf = (row) => {
  const t = row?.construction_type;
  if (!t) return 'Без типа';
  return typeof t === 'object' ? (t.name || 'Без типа') : String(t);
};

export function ConstructionSelect({ rows, value, onChange, allowEmpty = false, label = "Конструкция или группа" }) {
  const { t } = useI18n();
  return <Field label={label}>
    <Select value={value} onChange={(e) => onChange(e.target.value)}
      placeholder={allowEmpty ? t('place.unlinked') : t('common.select')}>
      {rows.map((row) => <option key={row.id} value={row.id}>{constructionLabel(row, t('daily.group'))}</option>)}
    </Select>
  </Field>;
}

/** Каскад «Тип конструкции → Семейство марки → Марка» с поиском по чистой марке. */
export function ConstructionCascader({ rows = [], value, onChange, label = 'Конструкция', allowEmpty = true, required = false }) {
  const leaves = useMemo(() => rows.filter((r) => !r.is_group), [rows]);
  const selected = leaves.find((r) => String(r.id) === String(value));
  const [pickedType, setPickedType] = useState('');
  const [pickedFamily, setPickedFamily] = useState('');
  const [q, setQ] = useState('');

  const activeType = pickedType || (selected ? typeNameOf(selected) : '');
  const activeFamily = pickedFamily || (selected ? (selected.family_key || selected.designation) : '');

  const types = useMemo(() => Array.from(new Set(leaves.map(typeNameOf))).sort((a, b) => a.localeCompare(b, 'ru')), [leaves]);
  const inType = useMemo(() => leaves.filter((r) => typeNameOf(r) === activeType), [leaves, activeType]);
  const families = useMemo(() => Array.from(new Set(inType.map((r) => r.family_key || r.designation))).sort((a, b) => a.localeCompare(b, 'ru')), [inType]);
  const marks = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return inType.filter((r) => {
      if (activeFamily && !q && (r.family_key || r.designation) !== activeFamily) return false;
      if (needle && !`${r.designation} ${r.name || ''}`.toLowerCase().includes(needle)) return false;
      return true;
    }).sort((a, b) => String(a.designation).localeCompare(String(b.designation), 'ru', { numeric: true }));
  }, [inType, activeFamily, q]);

  const pickMark = (id) => {
    const row = leaves.find((r) => String(r.id) === String(id)) || null;
    onChange(row ? row.id : null, row);
  };

  return (
    <div className="construction-cascader">
      {label && <div className="small muted" style={{ marginBottom: 4 }}>
        {label}{required ? ' *' : ' (необязательно)'}
      </div>}
      <div className="grid cols-3" style={{ gap: 8 }}>
        <Field label="Тип конструкции">
          <Select value={activeType} placeholder={allowEmpty ? '—' : 'Выберите тип'}
            onChange={(e) => { setPickedType(e.target.value); setPickedFamily(''); }}>
            {types.map((t) => <option key={t} value={t}>{t}</option>)}
          </Select>
        </Field>
        <Field label="Семейство">
          <Select value={activeFamily} placeholder="Все семейства"
            onChange={(e) => setPickedFamily(e.target.value)}>
            {families.map((f) => <option key={f} value={f}>{f}</option>)}
          </Select>
        </Field>
        <Field label="Марка">
          <Select value={selected && activeType === typeNameOf(selected) ? selected.id : ''} placeholder="Выберите марку"
            onChange={(e) => pickMark(e.target.value)}>
            {marks.map((r) => (
              <option key={r.id} value={r.id}>
                {r.designation}{r.name && r.name !== r.designation ? ` — ${String(r.name).slice(0, 40)}` : ''}
              </option>
            ))}
          </Select>
        </Field>
      </div>
      <div className="row" style={{ marginTop: 4, alignItems: 'center' }}>
        <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Поиск по марке (например Км1.1)" style={{ maxWidth: 260 }} />
        {selected && (
          <span className="small">Выбрано: <b>{selected.designation}</b>{' '}
            {allowEmpty && <Btn sm kind="ghost" type="button" onClick={() => { setPickedType(''); setPickedFamily(''); setQ(''); onChange(null, null); }}>✕</Btn>}
          </span>
        )}
      </div>
    </div>
  );
}

export function ConstructionList({ rows, materialsFor, canEdit, onEdit, onDelete, worksFor, locationById }) {
  const mobile = useMobileWorkflow();
  const byId = new Map(rows.map((row) => [row.id, row]));
  return <Table compact rows={rows} empty="В альбоме ещё нет конструкций" columns={[
    { key: 'designation', title: 'Обозначение', render: (r) => <span><b>{r.designation}</b>{r.is_group && <Badge kind="info">группа</Badge>}</span> },
    { key: 'type', title: 'Тип / семейство', render: (r) => <span>{typeNameOf(r)}{r.family_key ? <span className="tiny muted"> · {r.family_key}</span> : null}</span> },
    { key: 'name', title: 'Наименование конструкции' },
    ...(worksFor ? [{ key: 'works', title: 'Работы: план / факт', render: (r) => {
      const w = worksFor(r);
      if (!w || !w.length) return <span className="muted">—</span>;
      const sum = (field) => w.reduce((acc, x) => {
        const k = x.unit || '';
        acc[k] = (acc[k] || 0) + (Number(x[field]) || 0);
        return acc;
      }, {});
      const fmt = (obj) => Object.entries(obj).map(([u, v]) => `${nf(v, 1)} ${u}`).join(' · ');
      return <div className="small"><div>План: {fmt(sum('planned_volume'))}</div><div>Факт: {fmt(sum('fact_volume'))}</div></div>;
    } }] : []),
    { key: 'materials', title: 'Материалы · по РД / расход', render: (r) => {
      const materials = materialsFor(r);
      const amount = (item) => `${item.name}: ${item.planned_quantity == null ? '—' : nf(item.planned_quantity, 3)} / ${nf(item.used_quantity || 0, 3)} ${item.unit}`;
      const members = (r.member_ids || []).map((id) => byId.get(id)?.designation).filter(Boolean);
      const loc = locationById && r.location_id ? locationById[r.location_id] : null;
      return <>
        {members.length > 0 && <div className="tiny muted">Группа: {members.join(', ')}</div>}
        {loc && <div className="tiny muted">Место: {loc}</div>}
        {materials.length ? (mobile ? <RecordPages items={materials} render={(item) => <div>{amount(item)}</div>} />
          : <ul>{materials.map((item) => <li key={item.id}>{amount(item)}</li>)}</ul>) : '—'}
      </>;
    } },
    canEdit && { key: 'actions', title: '', render: (r) => <span className="btn-row">
      <Btn sm onClick={() => onEdit(r)}><Translate id="common.edit" /></Btn>
      <Btn sm kind="ghost" onClick={() => window.confirm(`Удалить «${r.designation}»?`) && onDelete(r)}><Translate id="common.delete" /></Btn>
    </span> },
  ].filter(Boolean)} />;
}

export function ConstructionForm({ item, rows, onClose, onSave }) {
  const [name, setName] = useState(item.name || '');
  const [designation, setDesignation] = useState(item.designation || '');
  const [members, setMembers] = useState(item.member_ids || []);
  const [typeId, setTypeId] = useState(item.construction_type_id || '');
  const [locationId, setLocationId] = useState(item.location_id || null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const types = useLoad(() => get('/api/construction-types', { active: true }), []);
  const typeItems = types.data?.items || [];
  return <Modal open onClose={busy ? undefined : onClose} narrow
    title={item.is_group ? 'Группа конструкций' : 'Конструкция'}
    footer={<Btn kind="primary" busy={busy}
      disabled={!name.trim() || !designation.trim() || (item.is_group && members.length < 2)}
      onClick={async () => {
        setError(''); setBusy(true);
        try { await onSave({ name: name.trim(), designation: designation.trim(),
          is_group: !!item.is_group, member_ids: members,
          construction_type_id: typeId ? Number(typeId) : null,
          location_id: locationId ? Number(locationId) : null }); }
        catch (e) { setError(errText(e)); }
        finally { setBusy(false); }
      }}><Translate id="common.save" /></Btn>}>
    {error && <Notice kind="err">{error}</Notice>}
    <Field label="Тип конструкции">
      <Select value={typeId} placeholder="— авто по марке / без типа" options={typeItems} titleKey="name"
        onChange={(e) => setTypeId(e.target.value)} />
    </Field>
    <Field label="Наименование конструкции"><Input value={name} maxLength={255}
      onChange={(e) => setName(e.target.value)} /></Field>
    <Field label="Обозначение"><Input value={designation} maxLength={64}
      onChange={(e) => setDesignation(e.target.value)} /></Field>
    {!item.is_group && <Field label="Место по умолчанию">
      <LocationSelect value={locationId} onChange={(id) => setLocationId(id)} />
    </Field>}
    {item.is_group && <fieldset><legend>Состав группы (не менее двух конструкций)</legend>
      {rows.filter((r) => !r.is_group).map((r) => <div key={r.id}>
        <Check label={constructionLabel(r)} checked={members.includes(r.id)}
          onChange={(e) => setMembers((prev) => e.target.checked ? [...prev, r.id] : prev.filter((id) => id !== r.id))} />
      </div>)}
    </fieldset>}
  </Modal>;
}
