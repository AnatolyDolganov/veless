import { Translate } from '../i18n';
import { RecordPages, useMobileWorkflow } from './mobileWorkflow';
import React, { useState } from 'react';
import { useI18n } from '../i18n';
import { errText, nf } from '../api';
import { Btn, Check, Field, Input, Modal, Notice, Select, Table } from './ui';

export const constructionLabel = (row, group = 'группа') => row ? `${row.designation} · ${row.name}${row.is_group ? ` (${group})` : ''}` : '';

export function ConstructionSelect({ rows, value, onChange, allowEmpty = false, label = "Конструкция или группа" }) {
  const { t } = useI18n();
  return <Field label={label}>
    <Select value={value} onChange={(e) => onChange(e.target.value)}
      placeholder={allowEmpty ? t('place.unlinked') : t('common.select')}>
      {rows.map((row) => <option key={row.id} value={row.id}>{constructionLabel(row, t('daily.group'))}</option>)}
    </Select>
  </Field>;
}

export function ConstructionList({ rows, materialsFor, canEdit, onEdit, onDelete }) {
  const mobile = useMobileWorkflow();
  const byId = new Map(rows.map((row) => [row.id, row]));
  return <Table compact rows={rows} empty="В альбоме ещё нет конструкций" columns={[
    { key: 'designation', title: 'Обозначение' },
    { key: 'name', title: 'Наименование конструкции' },
    { key: 'materials', title: 'Материалы · по РД / расход', render: (r) => {
      const materials = materialsFor(r);
      const amount = (item) => `${item.name}: ${item.planned_quantity == null ? '—' : nf(item.planned_quantity, 3)} / ${nf(item.used_quantity || 0, 3)} ${item.unit}`;
      const members = r.member_ids.map((id) => byId.get(id)?.designation).filter(Boolean);
      return <>
        {members.length > 0 && <div className="tiny muted">Группа: {members.join(', ')}</div>}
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
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  return <Modal open onClose={busy ? undefined : onClose} narrow
    title={item.is_group ? 'Группа конструкций' : 'Конструкция'}
    footer={<Btn kind="primary" busy={busy}
      disabled={!name.trim() || !designation.trim() || (item.is_group && members.length < 2)}
      onClick={async () => {
        setError(''); setBusy(true);
        try { await onSave({ name: name.trim(), designation: designation.trim(),
          is_group: !!item.is_group, member_ids: members }); }
        catch (e) { setError(errText(e)); }
        finally { setBusy(false); }
      }}><Translate id="common.save" /></Btn>}>
    {error && <Notice kind="err">{error}</Notice>}
    <Field label="Наименование конструкции"><Input value={name} maxLength={255}
      onChange={(e) => setName(e.target.value)} /></Field>
    <Field label="Обозначение"><Input value={designation} maxLength={64}
      onChange={(e) => setDesignation(e.target.value)} /></Field>
    {item.is_group && <fieldset><legend>Состав группы (не менее двух конструкций)</legend>
      {rows.filter((r) => !r.is_group).map((r) => <div key={r.id}>
        <Check label={constructionLabel(r)} checked={members.includes(r.id)}
          onChange={(e) => setMembers((prev) => e.target.checked ? [...prev, r.id] : prev.filter((id) => id !== r.id))} />
      </div>)}
    </fieldset>}
  </Modal>;
}
