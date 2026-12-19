/* Место выполнения работ (п. 7): секции/подобъекты + альбомы РД с текущим
 * и прежними шифрами (КЖ 15.1 → КЖ-15.1 приводится сервером). */
import { Translate } from '../i18n';
import React, { useState } from 'react';
import { del, get, nf, patch, post, errText, dmy } from '../api';
import { useApp, useLoad, useToast } from '../store';
import { flattenZones } from '../data';
import {
  Badge, Btn, Card, Check, Field, Input, Kpi, Loading, Modal, Notice, Num, PageHeader,
  Select, Table,
} from '../components/ui';

export default function WorkPlaces() {
  const app = useApp();
  const { toast } = useToast();
  const [form, setForm] = useState(null);   // {kind:'section'|'album', item?}
  const [showInactive, setShowInactive] = useState(false);
  const { data, loading, error, reload } = useLoad(() => get('/api/work-places'), []);
  const zones = useLoad(() => get('/api/zones'), []);

  if (loading) return <Loading />;
  if (error) return <Notice kind="err">{errText(error)}</Notice>;
  if (!data) return null;

  const canEdit = data.can_edit && app.can.editRefs;
  const flatZones = flattenZones((zones.data && zones.data.tree) || []);
  const sections = (data.sections || []).filter((s) => showInactive || s.is_active !== false);
  const albums = (data.albums || []).filter((a) => showInactive || a.is_active !== false);

  const mutate = async (fn, okText) => {
    try { await fn(); toast(okText, 'ok'); reload(); }
    catch (e) {
      // 409 — запись используется: сервер выполнил деактивацию вместо удаления
      toast(errText(e), e && e.status === 409 ? 'warn' : 'err', 9000);
      reload();
    }
  };

  return (
    <div>
      <PageHeader title="Место выполнения работ"
        subtitle={`${(data.site && data.site.name) || ''} · секции и альбомы РД`}
        right={(
          <>
            <Check label="Показывать неактивные" checked={showInactive} onChange={(e) => setShowInactive(e.target.checked)} />
            <Btn kind="ghost" icon="⟳" onClick={reload}><Translate id="common.refresh" /></Btn>
            {canEdit && <Btn icon="+" onClick={() => setForm({ kind: 'section' })}>Секция</Btn>}
            {canEdit && <Btn kind="primary" icon="+" onClick={() => setForm({ kind: 'album' })}>Альбом РД</Btn>}
          </>
        )} />

      <div className="grid cols-4" style={{ marginBottom: 12 }}>
        <Kpi label="Секций / подобъектов" value={data.sections.length}
          sub={`подобъектов: ${data.sections.filter((s) => s.is_subobject).length}`} />
        <Kpi label="Альбомов РД" value={data.albums.length}
          sub={`неактивных: ${data.albums.filter((a) => a.is_active === false).length}`} />
        <Kpi label="Объём бетона по РД" value={`${nf(data.albums.reduce((s, a) => s + Number(a.concrete_volume || 0), 0), 1)} м³`} />
        <Kpi label="Позиций армирования" value={nf(data.albums.reduce((s, a) => s + Number(a.rebar_positions || 0), 0), 0)}
          sub={`${nf(data.albums.reduce((s, a) => s + Number(a.rebar_planned || 0), 0), 1)} кг по проекту`} />
      </div>

      <Card title="Секции / подобъекты"
        right={canEdit && <Btn sm icon="+" onClick={() => setForm({ kind: 'section' })}><Translate id="common.add" /></Btn>}>
        <Table compact rows={sections} empty="Секций нет" columns={[
          { key: 'name', title: 'Название' },
          { key: 'code', title: 'Код' },
          { key: 'is_subobject', title: 'Тип', render: (r) => (r.is_subobject ? <Badge kind="info">подобъект</Badge> : <Badge>секция</Badge>) },
          { key: 'zone', title: 'Зона', render: (r) => r.zone || '—' },
          { key: 'albums', title: 'Альбомов', num: true },
          { key: 'concrete_volume', title: 'Бетон по РД (м³)', num: true, render: (r) => nf(r.concrete_volume, 2) },
          { key: 'sort_order', title: 'Порядок', num: true, cls: 'detailed' },
          { key: 'is_active', title: 'Статус', render: (r) => (r.is_active === false ? <Badge kind="err">неактивна</Badge> : <Badge kind="ok">активна</Badge>) },
          canEdit && { key: 'act', title: '', render: (r) => (
            <span className="btn-row">
              <Btn sm onClick={() => setForm({ kind: 'section', item: r })}>✎</Btn>
              <Btn sm kind="ghost" onClick={() => window.confirm(`Удалить секцию «${r.name}»? Если она используется — будет деактивирована.`)
                && mutate(() => del(`/api/work-places/sections/${r.id}`), 'Секция удалена')}>✕</Btn>
            </span>
          ) },
        ].filter(Boolean)} />
      </Card>

      <Card title="Альбомы рабочей документации"
        subtitle="Шифр нормализуется: «КЖ 15.1» → «КЖ-15.1». Прежние шифры сохраняются и участвуют в поиске."
        right={canEdit && <Btn sm kind="primary" icon="+" onClick={() => setForm({ kind: 'album' })}><Translate id="common.add" /></Btn>}>
        <Table compact rows={albums} empty="Альбомов нет" columns={[
          { key: 'code', title: 'Текущий шифр', render: (r) => <b>{r.code}</b> },
          { key: 'former_codes', title: 'Прежние шифры', render: (r) => ((r.former_codes || []).length
            ? <span className="pill-list">{r.former_codes.map((c) => <span className="chip" key={c}>{c}</span>)}</span> : '—') },
          { key: 'name', title: 'Название' },
          { key: 'kind', title: 'Раздел', render: (r) => <Badge kind="brand">{r.kind || '—'}</Badge> },
          { key: 'section', title: 'Секция', render: (r) => r.section || '—' },
          { key: 'concrete_volume', title: 'Бетон по РД (м³)', num: true, render: (r) => nf(r.concrete_volume, 2) },
          { key: 'rebar_positions', title: 'Позиций', num: true },
          { key: 'rebar_planned', title: 'Объём работ по РД (кг)', num: true, render: (r) => nf(r.rebar_planned, 1) },
          { key: 'issued_at', title: 'Выдан', cls: 'detailed', render: (r) => (r.issued_at ? dmy(r.issued_at) : '—') },
          { key: 'is_active', title: 'Статус', render: (r) => (r.is_active === false ? <Badge kind="err">неактивен</Badge> : <Badge kind="ok">активен</Badge>) },
          canEdit && { key: 'act', title: '', render: (r) => (
            <span className="btn-row">
              <Btn sm onClick={() => setForm({ kind: 'album', item: r })}>✎</Btn>
              <Btn sm kind="ghost" onClick={() => window.confirm(`Удалить альбом «${r.code}»? Если он используется — будет деактивирован.`)
                && mutate(() => del(`/api/work-places/albums/${r.id}`), 'Альбом удалён')}>✕</Btn>
            </span>
          ) },
        ].filter(Boolean)} />
      </Card>

      {form && form.kind === 'section' && (
        <SectionForm open item={form.item} zones={flatZones} onClose={() => setForm(null)}
          onSave={async (body) => {
            await mutate(form.item
              ? () => patch(`/api/work-places/sections/${form.item.id}`, body)
              : () => post('/api/work-places/sections', body), 'Секция сохранена');
            setForm(null);
          }} />
      )}
      {form && form.kind === 'album' && (
        <AlbumForm open item={form.item} sections={data.sections} onClose={() => setForm(null)}
          onSave={async (body) => {
            await mutate(form.item
              ? () => patch(`/api/work-places/albums/${form.item.id}`, body)
              : () => post('/api/work-places/albums', body), 'Альбом сохранён');
            setForm(null);
          }} />
      )}
    </div>
  );
}

function SectionForm({ open, onClose, onSave, item, zones }) {
  const [f, setF] = useState({
    name: (item && item.name) || '', code: (item && item.code) || '',
    zone_id: (item && item.zone_id) || '', is_subobject: !!(item && item.is_subobject),
    sort_order: (item && item.sort_order) || 0, is_active: item ? item.is_active !== false : true,
  });
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));
  return (
    <Modal open={open} onClose={onClose} narrow title={item ? `Секция: ${item.name}` : 'Новая секция / подобъект'}
      footer={(
        <>
          <Btn kind="ghost" onClick={onClose}><Translate id="common.cancel" /></Btn>
          <Btn kind="primary" disabled={!f.name.trim()} onClick={() => onSave({
            name: f.name.trim(), code: f.code.trim() || null,
            zone_id: f.zone_id ? Number(f.zone_id) : null,
            is_subobject: !!f.is_subobject, sort_order: Number(f.sort_order || 0),
            is_active: !!f.is_active,
          })}><Translate id="common.save" /></Btn>
        </>
      )}>
      <Field label="Название *"><Input value={f.name} onChange={(e) => set('name', e.target.value)} placeholder="Секция 5" /></Field>
      <div className="grid cols-2">
        <Field label="Код"><Input value={f.code} onChange={(e) => set('code', e.target.value)} /></Field>
        <Field label="Зона">
          <Select value={f.zone_id} placeholder="—" onChange={(e) => set('zone_id', e.target.value)}>
            {zones.map((z) => <option key={z.id} value={z.id}>{z.title}</option>)}
          </Select>
        </Field>
      </div>
      <Check label="Это подобъект (не секция)" checked={f.is_subobject} onChange={(e) => set('is_subobject', e.target.checked)} />
      <div className="grid cols-2">
        <Field label="Порядок"><Num value={f.sort_order} onChange={(e) => set('sort_order', e.target.value)} /></Field>
        <Field label=" "><Check label="Активна" checked={f.is_active} onChange={(e) => set('is_active', e.target.checked)} /></Field>
      </div>
    </Modal>
  );
}

function AlbumForm({ open, onClose, onSave, item, sections }) {
  const [f, setF] = useState({
    code: (item && item.code) || '', name: (item && item.name) || '', kind: (item && item.kind) || 'КЖ',
    section_id: (item && item.section_id) || '', former_codes: ((item && item.former_codes) || []).join(', '),
    issued_at: (item && item.issued_at) || '', sort_order: (item && item.sort_order) || 0,
    is_active: item ? item.is_active !== false : true,
  });
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));
  const normalized = f.code.trim().toUpperCase().replace(/^([А-ЯA-Z]+)\s*(\d)/, '$1-$2');
  return (
    <Modal open={open} onClose={onClose} title={item ? `Альбом: ${item.code}` : 'Новый альбом РД'}
      footer={(
        <>
          <Btn kind="ghost" onClick={onClose}><Translate id="common.cancel" /></Btn>
          <Btn kind="primary" disabled={!f.code.trim()} onClick={() => onSave({
            code: f.code.trim(), name: f.name.trim() || null, kind: f.kind.trim() || null,
            section_id: f.section_id ? Number(f.section_id) : null,
            former_codes: f.former_codes.split(',').map((x) => x.trim()).filter(Boolean),
            issued_at: f.issued_at || null, sort_order: Number(f.sort_order || 0),
            is_active: !!f.is_active,
          })}><Translate id="common.save" /></Btn>
        </>
      )}>
      <div className="grid cols-2">
        <Field label="Шифр альбома *" hint={`Сервер нормализует: ${normalized}`}>
          <Input value={f.code} onChange={(e) => set('code', e.target.value)} placeholder="КЖ 15.1" />
        </Field>
        <Field label="Раздел">
          <Input list="album-kinds" value={f.kind} onChange={(e) => set('kind', e.target.value)} placeholder="КЖ / КМ / АР" />
        </Field>
      </div>
      <datalist id="album-kinds">
        {['КЖ', 'КМ', 'АР', 'ОВ', 'ВК', 'ЭОМ', 'СС', 'ТХ'].map((k) => <option key={k} value={k} />)}
      </datalist>
      <Field label="Название альбома"><Input value={f.name} onChange={(e) => set('name', e.target.value)} /></Field>
      <div className="grid cols-3">
        <Field label="Секция / подобъект">
          <Select value={f.section_id} placeholder="—" onChange={(e) => set('section_id', e.target.value)}>
            {sections.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </Select>
        </Field>
        <Field label="Дата выдачи"><Input type="date" value={f.issued_at} onChange={(e) => set('issued_at', e.target.value)} /></Field>
        <Field label="Порядок"><Num value={f.sort_order} onChange={(e) => set('sort_order', e.target.value)} /></Field>
      </div>
      <Field label="Прежние шифры (через запятую)" hint="Участвуют в поиске и в отчётах как «ранее …»">
        <Input value={f.former_codes} onChange={(e) => set('former_codes', e.target.value)} placeholder="КЖ-29, КЖ 29" />
      </Field>
      <Check label="Активен" checked={f.is_active} onChange={(e) => set('is_active', e.target.checked)} />
    </Modal>
  );
}
