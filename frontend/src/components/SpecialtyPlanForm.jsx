import { Translate } from '../i18n';
import React, { useState } from 'react';
import { errText, get, post } from '../api';
import { useLoad } from '../store';
import { ConstructionSelect } from './AlbumConstructions';
import { WorkLocation, placeValue } from './WorkLocation';
import { Btn, Check, Field, Input, Modal, Notice, Num, Select } from './ui';

export default function SpecialtyPlanForm({ specialty, initialPlace, onClose, onSaved }) {
  const [place, setPlace] = useState(initialPlace?.album_id ? initialPlace : {});
  const [constructionId, setConstructionId] = useState('');
  const [newConstruction, setNewConstruction] = useState(false);
  const [withMaterial, setWithMaterial] = useState(true);
  const [designation, setDesignation] = useState('');
  const [name, setName] = useState('');
  const [kind, setKind] = useState(specialty);
  const [grade, setGrade] = useState('');
  const [diameter, setDiameter] = useState('');
  const [detail, setDetail] = useState('');
  const [quantity, setQuantity] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const aid = place.album_id;
  const catalog = useLoad(() => get('/api/work-places/constructions', { album_id: aid }), [aid], { skip: !aid });
  const ready = aid && (newConstruction ? name.trim() && designation.trim() : constructionId)
    && (withMaterial ? Number(quantity) > 0 && (
      kind === 'detail' ? detail.trim() : grade.trim() && (kind === 'concrete' || Number(diameter) > 0)
    ) : newConstruction);

  const save = async () => {
    setBusy(true);
    setError('');
    try {
      await post(`/api/work-places/albums/${aid}/specialty-plan`, {
        kind, construction_id: newConstruction ? null : Number(constructionId),
        construction: newConstruction ? { name: name.trim(), designation: designation.trim() } : null,
        ...(withMaterial ? {
          quantity: Number(quantity), grade: kind === 'detail' ? null : grade.trim(),
          diameter: kind === 'rebar' ? Number(diameter) : null, name: kind === 'detail' ? detail.trim() : null,
        } : {}),
      });
      onSaved(aid, withMaterial);
    } catch (e) { setError(errText(e)); }
    finally { setBusy(false); }
  };

  return <Modal open narrow title={specialty === 'concrete' ? 'Добавить конструкцию или бетон' : 'Добавить конструкцию, арматуру или деталь'}
    onClose={busy ? undefined : onClose}
    footer={<Btn kind="primary" busy={busy} disabled={!ready} onClick={save}><Translate id="common.save" /></Btn>}>
    {error && <Notice kind="err">{error}</Notice>}
    <Field label="Альбом РД">
      <WorkLocation albumsOnly value={placeValue(place)} placeholder="Выберите альбом"
        onChange={(ids) => { setPlace(ids); setConstructionId(''); setError(''); }} />
    </Field>
    {aid && <>
      <Check label="Добавить новую конструкцию" checked={newConstruction}
        onChange={(e) => { setNewConstruction(e.target.checked); if (!e.target.checked) setWithMaterial(true); }} />
      {newConstruction ? <>
        <Field label="Наименование конструкции"><Input value={name} maxLength={255} onChange={(e) => setName(e.target.value)} /></Field>
        <Field label="Обозначение конструкции"><Input value={designation} maxLength={64} onChange={(e) => setDesignation(e.target.value)} /></Field>
        <Check label="Добавить материал к конструкции" checked={withMaterial} onChange={(e) => setWithMaterial(e.target.checked)} />
      </> : <ConstructionSelect label="Конструкция" value={constructionId} onChange={setConstructionId}
        rows={catalog.loading ? [] : (catalog.data?.items || []).filter((row) => !row.is_group)} />}
      {catalog.error && !newConstruction && <Notice kind="err">{errText(catalog.error)}</Notice>}
      {withMaterial && <>
        {specialty === 'rebar' && <Field label="Вид материала"><Select value={kind} onChange={(e) => setKind(e.target.value)}
          options={[{ id: 'rebar', title: 'Арматура' }, { id: 'detail', title: 'Арматурная деталь' }]} /></Field>}
        {kind === 'detail'
          ? <Field label="Наименование или обозначение детали"><Input value={detail} maxLength={200} onChange={(e) => setDetail(e.target.value)} /></Field>
          : <Field label={kind === 'concrete' ? 'Марка бетона' : 'Класс арматуры'}><Input value={grade} maxLength={16} onChange={(e) => setGrade(e.target.value)} /></Field>}
        {kind === 'rebar' && <Field label="Диаметр, мм"><Num min="0" max="100" step="any" value={diameter} onChange={(e) => setDiameter(e.target.value)} /></Field>}
        <Field label={kind === 'concrete' ? 'Объём работ по РД (м³)' : 'Масса по РД (кг)'}>
          <Num min="0" step="any" value={quantity} onChange={(e) => setQuantity(e.target.value)} />
        </Field>
        <p className="muted small">Количество по РД сохранится в материалах альбома. Выполнение вносится отдельно в журнале работ или цеха.</p>
      </>}
    </>}
  </Modal>;
}
