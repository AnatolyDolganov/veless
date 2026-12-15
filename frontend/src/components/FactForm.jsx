import { RecordPages } from './mobileWorkflow';
/* Форма факта выполнения: объём, место, отклонение, исполнители, техника,
 * материалы, арматурные позиции. Работает и без связи — запись уходит в
 * офлайн-очередь с client_uid (сервер дедуплицирует при синхронизации). */
import React, { useEffect, useMemo, useState } from 'react';
import { get, isOffline, nf, patch, post, todayIso, errText } from '../api';
import { useToast, useApp } from '../store';
import { useWorkerSearch, flattenZones } from '../data';
import { enqueueOnce, uid } from '../offline/queue';
import { Area, Btn, Check, Field, Input, Modal, Notice, Num, Select, Badge } from './ui';

const STATUSES = [
  { id: 'in_progress', title: 'В работе' }, { id: 'done', title: 'Выполнено' },
  { id: 'accepted', title: 'Принята' }, { id: 'rejected', title: 'Отклонена' },
];

export default function FactForm({ open, onClose, onSaved, fact, refs, defaultDate, defaultShift, prefill }) {
  const { toast } = useToast();
  const app = useApp();
  const search = useWorkerSearch(2);
  const zones = useMemo(() => flattenZones(refs && refs.zones), [refs]);
  const [busy, setBusy] = useState(false);
  const [pq, setPq] = useState('');
  const [pfound, setPfound] = useState([]);
  const empty = {
    work_type_id: '', fact_date: defaultDate || todayIso(), shift: defaultShift || 'day',
    section_id: '', album_id: '', zone_id: '', volume: '', planned_volume: '', percent: '',
    status: 'in_progress', is_hidden: false,
    deviation_reason: '', description: '',
    workers: [], machinery: [], materials: [], rebar_items: [],
  };
  const [f, setF] = useState(empty);
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));

  useEffect(() => {
    if (!open) return;
    if (fact) {
      setF({
        ...empty,
        work_type_id: fact.work_type_id || '', fact_date: fact.fact_date || todayIso(),
        shift: fact.shift || 'day', section_id: fact.section_id || '', album_id: fact.album_id || '',
        zone_id: fact.zone_id || '', volume: fact.volume ?? '', planned_volume: fact.planned_volume ?? '',
        percent: fact.percent ?? '', status: fact.status || 'in_progress', is_hidden: !!fact.is_hidden,
        deviation_reason: fact.deviation_reason || '', description: fact.description || '',
        workers: (fact.workers || []).map((w) => ({ worker_id: w.worker_id, hours: w.hours ?? 0, title: w.full_name })),
        machinery: (fact.machinery || []).map((m) => ({
          machinery_id: m.machinery_id, hours_work: m.hours_work ?? 0, hours_idle: m.hours_idle ?? 0,
          idle_reason: m.idle_reason || '', driver_id: m.driver_id || '', note: m.note || '',
        })),
        materials: (fact.materials || []).map((m) => ({
          material_id: m.material_id || '', quantity: m.quantity ?? 0, unit_id: m.unit_id || '',
        })),
        rebar_items: (fact.rebar_items || []).map((r) => ({
          position_id: r.position_id, count: r.count, length: r.length,
          weight_per_meter: r.weight_per_meter,
          title: r.album_code ? `${r.album_code} · поз. ${r.position_no} · Ø${r.diameter} ${r.grade}` : '',
        })),
      });
    } else setF({ ...empty, ...(prefill || {}), fact_date: (prefill && prefill.fact_date) || defaultDate || todayIso(), shift: (prefill && prefill.shift) || defaultShift || 'day' });
    setPq(''); setPfound([]);
    // eslint-disable-next-line
  }, [open, fact, prefill]);

  const wt = (refs && refs.workTypes || []).find((w) => w.id === Number(f.work_type_id));
  const needDeviation = f.planned_volume !== '' && f.planned_volume !== null
    && Number(f.volume || 0) < Number(f.planned_volume || 0);
  const showRebar = wt && (wt.is_rebar || (wt.category || '').toLowerCase().includes('арматур'));
  const shopType = wt && wt.is_shop;

  useEffect(() => {
    if (!showRebar || pq.trim().length < 2) { setPfound([]); return undefined; }
    const id = setTimeout(() => {
      get('/api/rebar/shop/positions-search', { q: pq.trim(), limit: 12 })
        .then((d) => setPfound(d.items || [])).catch(() => setPfound([]));
    }, 300);
    return () => clearTimeout(id);
  }, [pq, showRebar]);

  const payload = (clientUid) => {
    const num = (v) => (v === '' || v === null || v === undefined ? null : Number(v));
    return {
      work_type_id: Number(f.work_type_id),
      fact_date: f.fact_date, shift: f.shift,
      section_id: f.section_id ? Number(f.section_id) : null,
      album_id: f.album_id ? Number(f.album_id) : null,
      zone_id: f.zone_id ? Number(f.zone_id) : null,
      volume: Number(f.volume || 0),
      planned_volume: num(f.planned_volume),
      percent: num(f.percent),
      status: f.status,
      is_hidden: wt && wt.is_hidden ? true : f.is_hidden,
      deviation_reason: (f.deviation_reason || '').trim() || null,
      description: (f.description || '').trim() || null,
      client_uid: clientUid,
      workers: f.workers.filter((w) => w.worker_id)
        .map((w) => ({ worker_id: Number(w.worker_id), hours: Number(w.hours || 0), attendance: 'present' })),
      machinery: f.machinery.filter((m) => m.machinery_id).map((m) => ({
        machinery_id: Number(m.machinery_id), hours_work: Number(m.hours_work || 0),
        hours_idle: Number(m.hours_idle || 0), idle_reason: (m.idle_reason || '').trim() || null,
        driver_id: m.driver_id ? Number(m.driver_id) : null, note: (m.note || '').trim() || null,
      })),
      materials: f.materials.filter((m) => m.material_id).map((m) => ({
        material_id: Number(m.material_id), quantity: Number(m.quantity || 0),
        unit_id: m.unit_id ? Number(m.unit_id) : null,
      })),
      rebar_items: f.rebar_items.filter((r) => r.position_id).map((r) => ({
        position_id: Number(r.position_id), count: Number(r.count || 0),
        length: r.length === '' || r.length === null ? null : Number(r.length),
        weight_per_meter: r.weight_per_meter === '' || r.weight_per_meter === null
          ? null : Number(r.weight_per_meter),
      })),
    };
  };

  const save = async () => {
    setBusy(true);
    try {
      if (fact && fact.id) {
        const body = payload(null);
        delete body.client_uid;
        if (isOffline()) throw new Error('Правка существующего факта требует связи с сервером');
        await patch(`/api/facts/${fact.id}`, body);
        toast('Факт обновлён', 'ok');
      } else {
        const clientUid = uid();
        const body = payload(clientUid);
        if (isOffline()) {
          await enqueueOnce({
            kind: 'fact', client_uid: clientUid, method: 'POST', path: '/api/facts', body,
            title: `Факт offline: ${(wt && wt.name) || 'работа'} · ${nf(body.volume, 2)} ${body.fact_date}`,
          });
          app.refreshQueue();
          toast('Нет связи — факт сохранён на устройстве и уйдёт на сервер автоматически', 'warn', 6000);
        } else {
          await post('/api/facts', body);
          toast('Факт записан', 'ok');
        }
      }
      onSaved && onSaved();
      onClose();
    } catch (e) {
      toast(errText(e), 'err', 8000);
    } finally { setBusy(false); }
  };

  const upd = (arr, i, k, v) => setF((p) => ({
    ...p, [arr]: p[arr].map((x, j) => (j === i ? { ...x, [k]: v } : x)),
  }));
  const del = (arr, i) => setF((p) => ({ ...p, [arr]: p[arr].filter((x, j) => j !== i) }));

  const rebarKg = f.rebar_items.reduce((s, r) => s + Number(r.count || 0) * Number(r.length || 0)
    * Number(r.weight_per_meter || 0), 0);

  return (
    <Modal steps open={open} onClose={onClose} wide title={fact ? `Факт #${fact.id}: ${fact.work_type}` : 'Новый факт выполнения'}
      footer={(
        <>
          <Btn kind="ghost" onClick={onClose}>Отмена</Btn>
          <Btn kind="primary" busy={busy} disabled={!f.work_type_id || shopType
            || (needDeviation && !(f.deviation_reason || '').trim())} onClick={save}>
            {fact ? 'Сохранить' : 'Записать факт'}
          </Btn>
        </>
      )}>
      {shopType && (
        <Notice kind="err">
          Вид работ помечен как цеховой: факт создаётся автоматически из журнала изготовления
          арматуры, ручной ввод закрыт.
        </Notice>
      )}
      {fact && fact.is_auto && (
        <Notice kind="warn">Это автоматический факт цеха — объём и позиции приходят из журнала изготовления.</Notice>
      )}
      {isOffline() && !fact && (
        <Notice kind="warn">Нет связи. Факт сохранится в офлайн-очередь устройства (дедупликация по client_uid).</Notice>
      )}

      <div className="grid cols-3">
        <Field label="Вид работ *">
          <Select value={f.work_type_id} disabled={!!fact} placeholder="Выберите…"
            onChange={(e) => set('work_type_id', e.target.value)}>
            {(refs ? refs.workTypes : []).filter((w) => w.is_active !== false).map((w) => (
              <option key={w.id} value={w.id}>
                {w.name}{w.unit ? ` · ${w.unit}` : ''}{w.is_hidden ? ' · скрытые' : ''}{w.is_shop ? ' · цех' : ''}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Дата"><Input type="date" value={f.fact_date} disabled={!!fact}
          onChange={(e) => set('fact_date', e.target.value)} /></Field>
        <Field label="Смена">
          <Select value={f.shift} disabled={!!fact} options={[{ id: 'day', title: 'День' }, { id: 'night', title: 'Ночь' }]}
            onChange={(e) => set('shift', e.target.value)} />
        </Field>
        <Field label="Секция / подобъект">
          <Select value={f.section_id} placeholder="—" onChange={(e) => set('section_id', e.target.value)}>
            {(refs ? refs.sections : []).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </Select>
        </Field>
        <Field label="Альбом РД">
          <Select value={f.album_id} placeholder="—" onChange={(e) => set('album_id', e.target.value)}>
            {(refs ? refs.albums : []).map((a) => (
              <option key={a.id} value={a.id}>{a.code}{a.former_codes && a.former_codes.length ? ` (ранее ${a.former_codes.join(', ')})` : ''}</option>
            ))}
          </Select>
        </Field>
        <Field label="Зона">
          <Select value={f.zone_id} placeholder="—" onChange={(e) => set('zone_id', e.target.value)}>
            {zones.map((z) => <option key={z.id} value={z.id}>{z.title}</option>)}
          </Select>
        </Field>
        <Field label={`Объём${wt && wt.unit ? `, ${wt.unit}` : ''}`}>
          <Num value={f.volume} min="0" onChange={(e) => set('volume', e.target.value)} />
        </Field>
        <Field label="Плановый объём"><Num value={f.planned_volume} min="0" onChange={(e) => set('planned_volume', e.target.value)} /></Field>
        <Field label="% выполнения" hint="Пусто — посчитает сервер"><Num value={f.percent} min="0" onChange={(e) => set('percent', e.target.value)} /></Field>
        <Field label="Статус"><Select value={f.status} options={STATUSES} onChange={(e) => set('status', e.target.value)} /></Field>
      </div>
      <Check label="Скрытые работы (акт без фотофиксации невозможен — фото исключено решением заказчика)"
        checked={!!f.is_hidden} onChange={(e) => set('is_hidden', e.target.checked)} />

      {needDeviation && (
        <Notice kind="warn">Объём меньше планового — причина отклонения обязательна (п. 5.7 ТЗ).</Notice>
      )}
      <div className="grid cols-2">
        <Field label="Причина отклонения">
          <Area value={f.deviation_reason} onChange={(e) => set('deviation_reason', e.target.value)} />
        </Field>
        <Field label="Описание">
          <Area value={f.description} onChange={(e) => set('description', e.target.value)} />
        </Field>
      </div>

      {/* исполнители */}
      <div className="card flat" style={{ marginBottom: 12 }}>
        <h4>Исполнители</h4>
        <div className="row">
          <div style={{ flex: 1 }}>
            <Input value={search.q} onChange={(e) => search.setQ(e.target.value)}
              placeholder="Поиск сотрудника по ФИО (от 2 символов)" />
          </div>
        </div>
        <RecordPages items={search.items} render={(w) => (
          <div className="row tight" key={w.id}>
            <div style={{ flex: 1 }} className="small">{w.full_name} <span className="muted tiny">{w.speciality || w.position || ''}</span></div>
            <Btn sm disabled={f.workers.some((x) => Number(x.worker_id) === w.id)}
              onClick={() => set('workers', [...f.workers, { worker_id: w.id, hours: 8, title: w.full_name }])}>
              + добавить
            </Btn>
          </div>
        )} />
        <RecordPages items={f.workers} itemKey={(w) => w.worker_id} render={(w, i) => (
          <div className="row tight" key={`${w.worker_id}-${i}`}>
            <div style={{ flex: 1 }} className="small">{w.title || `#${w.worker_id}`}</div>
            <Num style={{ width: 90 }} value={w.hours} title="часы"
              onChange={(e) => upd('workers', i, 'hours', e.target.value)} />
            <Btn sm kind="ghost" onClick={() => del('workers', i)}>✕</Btn>
          </div>
        )} />
      </div>

      {/* техника */}
      <div className="card flat" style={{ marginBottom: 12 }}>
        <h4>Техника и машино-часы</h4>
        <RecordPages items={f.machinery} render={(m, i) => (
          <div className="row tight" key={i}>
            <Select style={{ flex: 1 }} value={m.machinery_id} placeholder="Техника…"
              onChange={(e) => upd('machinery', i, 'machinery_id', e.target.value)}>
              {(refs ? refs.machinery : []).map((x) => (
                <option key={x.id} value={x.id}>{x.plate_number} · {x.model || ''} ({x.type || ''})</option>
              ))}
            </Select>
            <Num style={{ width: 82 }} value={m.hours_work} title="часы работы"
              onChange={(e) => upd('machinery', i, 'hours_work', e.target.value)} />
            <Num style={{ width: 82 }} value={m.hours_idle} title="простой"
              onChange={(e) => upd('machinery', i, 'hours_idle', e.target.value)} />
            <Input style={{ width: 150 }} value={m.idle_reason} placeholder="причина простоя"
              onChange={(e) => upd('machinery', i, 'idle_reason', e.target.value)} />
            <Btn sm kind="ghost" onClick={() => del('machinery', i)}>✕</Btn>
          </div>
        )} />
        <Btn sm icon="+" onClick={() => set('machinery', [...f.machinery, {
          machinery_id: '', hours_work: 0, hours_idle: 0, idle_reason: '', driver_id: '', note: '',
        }])}>Добавить технику</Btn>
      </div>

      {/* материалы */}
      <div className="card flat" style={{ marginBottom: 12 }}>
        <h4>Материалы</h4>
        <RecordPages items={f.materials} render={(m, i) => (
          <div className="row tight" key={i}>
            <Select style={{ flex: 1 }} value={m.material_id} placeholder="Материал…"
              onChange={(e) => upd('materials', i, 'material_id', e.target.value)}>
              {(refs ? refs.materials : []).map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
            </Select>
            <Num style={{ width: 100 }} value={m.quantity} title="количество"
              onChange={(e) => upd('materials', i, 'quantity', e.target.value)} />
            <Select style={{ width: 110 }} value={m.unit_id} placeholder="ед."
              onChange={(e) => upd('materials', i, 'unit_id', e.target.value)}>
              {(refs ? refs.units : []).map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
            </Select>
            <Btn sm kind="ghost" onClick={() => del('materials', i)}>✕</Btn>
          </div>
        )} />
        <Btn sm icon="+" onClick={() => set('materials', [...f.materials, { material_id: '', quantity: 0, unit_id: '' }])}>
          Добавить материал
        </Btn>
        {!(refs && refs.materials.length) && (
          <div className="tiny muted" style={{ marginTop: 6 }}>Справочник материалов пуст.</div>
        )}
      </div>

      {/* арматура */}
      {showRebar && (
        <div className="card flat">
          <h4>Арматурные позиции (штуки → кг)</h4>
          <Field label="Поиск позиции свода">
            <Input value={pq} onChange={(e) => setPq(e.target.value)} placeholder="Номер позиции, Ø, альбом" />
          </Field>
          {!!pfound.length && (
            <div className="pill-list" style={{ marginBottom: 8 }}>
              <RecordPages items={pfound} render={(p) => (
                <button type="button" className="chip" key={p.id}
                  onClick={() => set('rebar_items', [...f.rebar_items.filter((r) => Number(r.position_id) !== p.id), {
                    position_id: p.id, count: 1, length: p.length, weight_per_meter: p.weight_per_meter,
                    title: `${p.album_code} · поз. ${p.position_no} · Ø${p.diameter} ${p.grade}`,
                  }])}>
                  + {p.album_code} поз.{p.position_no} Ø{p.diameter}
                </button>
              )} />
            </div>
          )}
          <RecordPages items={f.rebar_items} itemKey={(r) => r.position_id} render={(r, i) => (
            <div className="row tight" key={`${r.position_id}-${i}`}>
              <div style={{ flex: 1, minWidth: 150 }} className="small">{r.title || `#${r.position_id}`}</div>
              <Num style={{ width: 78 }} value={r.count} title="шт" onChange={(e) => upd('rebar_items', i, 'count', e.target.value)} />
              <Num style={{ width: 88 }} value={r.length ?? ''} title="м" onChange={(e) => upd('rebar_items', i, 'length', e.target.value)} />
              <Num style={{ width: 96 }} value={r.weight_per_meter ?? ''} title="кг/м" onChange={(e) => upd('rebar_items', i, 'weight_per_meter', e.target.value)} />
              <span className="small mono nowrap">= {nf(Number(r.count || 0) * Number(r.length || 0) * Number(r.weight_per_meter || 0), 1)} кг</span>
              <Btn sm kind="ghost" onClick={() => del('rebar_items', i)}>✕</Btn>
            </div>
          )} />
          {!!f.rebar_items.length && (
            <div className="small muted" style={{ marginTop: 6 }}>
              Итого: <b>{nf(rebarKg, 1)} кг</b> · монтаж позиции увеличит «изготовлено/смонтировано» в своде.
            </div>
          )}
        </div>
      )}
    </Modal>
  );
}
