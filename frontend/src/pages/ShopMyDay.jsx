import { Translate } from '../i18n';
import { ActionSteps, useMobileWorkflow } from '../components/mobileWorkflow';
/* «Цех: мой день» — ежедневный ввод мастера арматурного цеха.
 * Выпуск каждой смены автоматически добавляется в её отчёт. */
import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { del, download, get, nf, post, patch, todayIso, errText } from '../api';
import { useApp, useLoad, useToast } from '../store';
import { uid } from '../offline/queue';
import {
  Badge, Btn, Card, DateInput, Field, Input, Kpi, Loading, Modal, Notice, Num,
  PageHeader, Pager, Select, Table,
} from '../components/ui';

const SHIFTS = [{ id: 'day', title: 'День' }, { id: 'night', title: 'Ночь' }];

export default function ShopMyDay() {
  const [date, setDate] = useState(todayIso());
  const [shift, setShift] = useState('day');
  return <ShopDayPanel key={`${date}:${shift}`} date={date} setDate={setDate} shift={shift} setShift={setShift} />;
}

export function ShopDayPanel({ date, setDate, shift = 'day', setShift, onChanged, view }) {
  const { toast } = useToast();
  const [form, setForm] = useState(null);
  const { can, role } = useApp();
  const mobile = useMobileWorkflow();
  const { data, loading, error, reload } = useLoad(() => get('/api/rebar/shop/my-day', { on_date: date, shift }), [date, shift]);

  const afterChange = () => { reload(); onChanged?.(); };
  const shiftTitle = shift === 'night' ? 'Ночная смена' : 'Дневная смена';
  const periodFields = <>
    {setDate && <DateInput value={date} max={todayIso()} onChange={(e) => setDate(e.target.value)} />}
    {setShift && <Select aria-label="Смена" value={shift} options={SHIFTS} onChange={(e) => setShift(e.target.value)} />}
  </>;

  const remove = async (id) => {
    if (!window.confirm('Удалить запись? Изготовленный вес будет пересчитан.')) return;
    try { await del(`/api/rebar/shop/records/${id}`); toast('Запись удалена', 'ok'); afterChange(); }
    catch (e) { toast(errText(e), 'err', 8000); }
  };

  if (loading || error) return <div>
    {(setDate || setShift) && <div className="btn-row">{periodFields}</div>}
    {loading ? <Loading /> : <Notice kind="err">{errText(error)} <Btn onClick={reload}>Повторить</Btn></Notice>}
  </div>;
  if (!data) return null;

  return (
    <div>
      <ActionSteps active={view === 'production' ? 0 : view === 'records' ? 1 : undefined}>
      {!mobile && <PageHeader title="Цех: мой день" subtitle={`${shiftTitle} · ${data.date}`}
        right={(
          <>
            {periodFields}
            <Btn kind="ghost" icon="⟳" onClick={reload}><Translate id="common.refresh" /></Btn>
            <Btn kind="ghost" icon="⬇" onClick={() => download('/api/rebar/shop/progress.xlsx', {}, 'progress-ceh.xlsx')
              .then((n) => toast(`Сохранено: ${n}`, 'ok')).catch((e) => toast(errText(e), 'err'))}>
              Прогресс цеха (XLSX)
            </Btn>
            {(can.admin || can.foreman) && !data.frozen && <Btn kind="primary" icon="+" onClick={() => setForm({})}>Запись изготовления</Btn>}
            {setDate && <Link className="btn" to="/daily-report">Ежедневный отчёт</Link>}
          </>
        )} />}
      <div key="production">
      {mobile && <div className="btn-row">
        {periodFields}
        {(can.admin || can.foreman) && !data.frozen && <Btn kind="primary" icon="+" onClick={() => setForm({})}>Запись изготовления</Btn>}
        {setDate && <Link className="btn" to="/daily-report">Ежедневный отчёт</Link>}
      </div>}
      {(!mobile || data.frozen) && <Notice kind={data.frozen ? 'err' : 'info'}>{data.banner}</Notice>}

      <div className="grid cols-4 workflow-metrics" style={{ marginBottom: 12 }}>
        <Kpi label="Изготовлено за смену" value={`${nf(data.totals.weight, 3)} кг`} kind="ok" />
        <Kpi label="Записей" value={data.totals.records} />
        <Kpi label="Авто-факт в отчёте" value={data.auto_fact ? `${nf(data.auto_fact.volume, 3)} кг` : 'не создан'}
          sub={!mobile ? (data.auto_fact ? `#${data.auto_fact.id} · ${data.auto_fact.work_type}` : data.work_type) : undefined}
          kind={data.auto_fact ? 'ok' : 'warn'} />
        <Kpi label="Отчёт за смену" value={data.frozen ? 'отправлен (заморожен)' : 'черновик'}
          kind={data.frozen ? 'err' : 'warn'}
          sub={data.frozen_report_id ? `#${data.frozen_report_id}` : undefined} />
      </div>

      {mobile && <div className="btn-row">
        <Btn onClick={reload}><Translate id="common.refresh" /></Btn>
        <Btn onClick={() => download('/api/rebar/shop/progress.xlsx', {}, 'progress-ceh.xlsx')
          .then((n) => toast(`Сохранено: ${n}`, 'ok')).catch((e) => toast(errText(e), 'err'))}>Прогресс цеха (XLSX)</Btn>
      </div>}
      </div>
      <Card key="records" title={`Записи журнала · ${shiftTitle} · ${data.date}`}
        right={(can.admin || can.foreman) && !data.frozen && <Btn sm kind="primary" icon="+" onClick={() => setForm({})}><Translate id="common.add" /></Btn>}>
        <Table compact rows={data.records} empty="Записей за эту смену нет" columns={[
          { key: 'work_place_path', title: 'Место работ', render: (r) => r.work_place_path || '—' },
          { key: 'album_code', title: 'Альбом РД' },
          { key: 'construct', title: 'Конструкция' },
          { key: 'element', title: 'Элемент' },
          { key: 'position_no', title: 'Поз.' },
          { key: 'diameter', title: 'Ø', num: true, render: (r) => nf(r.diameter, 0) },
          { key: 'grade', title: 'Класс' },
          { key: 'count', title: 'Шт', num: true, render: (r) => nf(r.count, 0) },
          { key: 'length', title: 'Длина, м', num: true, render: (r) => nf(r.length, 2) },
          { key: 'weight_per_meter', title: 'кг/м', num: true, render: (r) => nf(r.weight_per_meter, 3) },
          { key: 'weight', title: 'Вес, кг', num: true, render: (r) => <b>{nf(r.weight, 3)}</b> },
          { key: 'brigade', title: 'Бригада', render: (r) => r.brigade || '—' },
          { key: 'shift', title: 'Смена', render: (r) => r.shift || '—' },
          { key: 'linked', title: 'Свод', render: (r) => (r.linked ? <Badge kind="ok">привязана</Badge> : <Badge kind="warn">нет</Badge>) },
          (can.admin || can.foreman) && !data.frozen && { key: 'act', title: '', render: (r) => (
            <span className="btn-row">
              <Btn sm onClick={() => setForm({ item: r })}>✎</Btn>
              <Btn sm kind="ghost" onClick={() => remove(r.id)}>✕</Btn>
            </span>
          ) },
        ].filter(Boolean)}
          total={{ album_code: 'Итого', weight: nf(data.totals.weight, 3) }} />
        {!mobile && <div className="tiny muted" style={{ marginTop: 8 }}>
          Работу «{data.work_type}» править вручную нельзя: она создаётся из журнала и попадает
          в форму «Отчёт за смену» автоматически. Офис видит журнал во вкладке «Арматура → Цех».
        </div>}
      </Card>

      </ActionSteps>

      {form && (
        <RecordForm open item={form.item} date={date} shift={shift} requirePlace={role === 'reinforcement'} onClose={() => setForm(null)}
          onSaved={() => { setForm(null); afterChange(); }} />
      )}
    </div>
  );
}

const POSITION_PAGE_SIZE = 15;

const positionLabel = (p) => [p.position_no, p.element, p.diameter && `Ø${p.diameter}`, p.grade]
  .filter(Boolean).join(' · ') || 'Позиция без обозначения';

function RecordForm({ open, onClose, onSaved, item, date, shift, requirePlace }) {
  const { toast } = useToast();
  const [placeId, setPlaceId] = useState(String(item?.position?.section_id ?? ''));
  const [albumId, setAlbumId] = useState(String(item?.position?.album_id ?? ''));
  const [construct, setConstruct] = useState(item?.position?.album_id ? JSON.stringify(item.position.construct || '') : '');
  const [q, setQ] = useState('');
  const [selected, setSelected] = useState(item?.position || null);
  const [search, setSearch] = useState({ items: [] });
  const [page, setPage] = useState(1);
  const [saving, setSaving] = useState(false);
  const catalog = useLoad(() => get('/api/rebar/shop/position-catalog'));
  const albums = catalog.data?.albums || [];
  const places = Array.from(new Map(albums.filter((a) => a.section_id && a.work_place_path)
    .map((a) => [String(a.section_id), a.work_place_path])).entries())
    .map(([id, title]) => ({ id, title })).sort((a, b) => a.title.localeCompare(b.title, 'ru'));
  const album = albums.find((a) => String(a.id) === albumId);
  const placeMatches = !requirePlace || (!!placeId && String(album?.section_id) === placeId);
  const hasScope = !!album && placeMatches;
  const [f, setF] = useState({
    record_date: item?.record_date || date,
    count: item?.count || '', length: item?.length ?? '',
    weight_per_meter: item?.weight_per_meter ?? '', brigade: item?.brigade || '',
    shift: item?.shift || shift, note: item?.note || '',
  });
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }));

  const clearPosition = () => {
    setSelected(null);
    setPage(1);
    setSearch({ items: [] });
    setF((p) => ({ ...p, length: '', weight_per_meter: '' }));
  };

  useEffect(() => {
    if (!hasScope || selected) return undefined;
    let current = true;
    setSearch({ items: [], loading: true });
    const id = setTimeout(() => {
      const name = construct ? JSON.parse(construct) : null;
      get('/api/rebar/shop/positions-search', {
        album_id: albumId, construct: name || undefined, without_construct: name === '' || undefined,
        q: q.trim(), limit: POSITION_PAGE_SIZE, offset: (page - 1) * POSITION_PAGE_SIZE,
      }).then((d) => { if (current) setSearch({ items: d.items, total: d.total }); })
        .catch((error) => { if (current) setSearch({ items: [], error }); });
    }, q ? 280 : 0);
    return () => { current = false; clearTimeout(id); };
  }, [hasScope, albumId, construct, q, selected, page]);

  const weight = Number(f.count || 0) * Number(f.length || 0) * Number(f.weight_per_meter || 0);

  const save = async () => {
    if (!selected || !placeMatches || saving) return;
    setSaving(true);
    const body = {
      record_date: f.record_date, position_id: selected.id, count: Number(f.count || 0),
      length: f.length === '' ? null : Number(f.length),
      weight_per_meter: f.weight_per_meter === '' ? null : Number(f.weight_per_meter),
      brigade: f.brigade.trim() || null, shift: f.shift || null, note: f.note.trim() || null,
    };
    try {
      if (item) await patch(`/api/rebar/shop/records/${item.id}`, body);
      else await post('/api/rebar/shop/records', { ...body, client_uid: uid() });
      toast(item ? 'Запись обновлена' : 'Запись добавлена — работа в отчёте обновлена', 'ok');
      onSaved();
    } catch (e) { toast(errText(e), 'err', 8000); } finally { setSaving(false); }
  };

  return (
    <Modal steps open={open} onClose={onClose} title={item ? 'Правка записи цеха' : 'Изготовление арматурных деталей'}
      footer={(
        <>
          <Btn kind="ghost" onClick={onClose}><Translate id="common.cancel" /></Btn>
          <Btn kind="primary" busy={saving} disabled={!selected || !placeMatches || !(Number(f.count) > 0)} onClick={save}><Translate id="common.save" /></Btn>
        </>
      )}>
      {catalog.error && <Notice kind="err">{errText(catalog.error)} <Btn sm onClick={catalog.reload}>Повторить</Btn></Notice>}
      {requirePlace && <Field label="Место выполнения работ *">
        <Select value={placeId} disabled={catalog.loading || !!catalog.error || !places.length}
          placeholder={catalog.loading ? 'Загрузка мест работ…' : 'Выберите место работ'}
          options={places}
          onChange={(e) => { setPlaceId(e.target.value); setAlbumId(''); setConstruct(''); setQ(''); clearPosition(); }} />
      </Field>}
      {requirePlace && !catalog.loading && !catalog.error && !places.length &&
        <Notice kind="warn">{albums.length
          ? 'У альбомов с деталями не указано место работ. Попросите инженера привязать альбом к секции в Древе объекта.'
          : 'В каталоге цеха нет деталей. Попросите инженера проверить публикацию штучных позиций в альбоме РД.'}</Notice>}
      <div className="grid cols-2" data-workflow-group>
        <Field label="Альбом РД *">
          <Select value={albumId} disabled={catalog.loading || !!catalog.error || (requirePlace && !placeId)}
            placeholder={catalog.loading ? 'Загрузка альбомов…' : 'Выберите альбом РД'}
            options={albums.filter((a) => !requirePlace || String(a.section_id) === placeId).map((a) => ({ id: a.id, title: [a.code, a.name].filter(Boolean).join(' · ') }))}
            onChange={(e) => { setAlbumId(e.target.value); setConstruct(''); setQ(''); clearPosition(); }} />
        </Field>
        <Field label="Конструкция">
          <Select value={construct} disabled={!album} placeholder="Все конструкции"
            options={(album?.constructs || []).map((name) => ({ id: JSON.stringify(name), title: name || 'Без обозначения' }))}
            onChange={(e) => { setConstruct(e.target.value); setQ(''); clearPosition(); }} />
        </Field>
      </div>
      <div key="position">
      <Field label="Позиция свода *">
        <Input value={selected ? positionLabel(selected) : q} disabled={!hasScope}
          placeholder={hasScope ? 'Введите номер или наименование позиции' : 'Сначала выберите альбом'}
          onChange={(e) => { setQ(e.target.value); clearPosition(); }} />
      </Field>
      {hasScope && !selected && (
        search.loading ? <Loading /> : search.error ? <Notice kind="err">{errText(search.error)}</Notice> : (
          <>
          <Table compact rows={search.items} empty="Позиции не найдены" columns={[
            { key: 'position_no', title: 'Поз.' },
            ...(!construct ? [{ key: 'construct', title: 'Конструкция' }] : []),
            { key: 'element', title: 'Наименование' },
            { key: 'diameter', title: 'Ø', num: true },
            { key: 'grade', title: 'Класс' },
            { key: 'length', title: 'Длина', num: true },
            { key: 'weight_per_meter', title: 'кг/м', num: true },
            { key: 'total_count', title: 'По РД, шт', num: true, render: (p) => p.total_count == null ? '—' : nf(p.total_count, 3) },
            { key: 'act', title: '', render: (p) => (
              <Btn sm aria-label={`Выбрать: ${positionLabel(p)}`} onClick={() => {
                setSelected(p);
                setF((s) => ({ ...s, length: p.length ?? '', weight_per_meter: p.weight_per_meter ?? '' }));
              }}>Выбрать</Btn>
            ) },
          ]} />
          <Pager page={page} pages={Math.ceil((search.total || 0) / POSITION_PAGE_SIZE)}
            total={search.total} onPage={setPage} />
          </>
        )
      )}
      </div>
      {selected && <div className="small muted">
        {[selected.material_type, selected.total_count != null ? `По РД: ${nf(selected.total_count, 3)} шт` : null]
          .filter(Boolean).join(' · ')}
      </div>}
      <div className="grid cols-3">
        <div className="workflow-field-group">
        <Field label="Изготовлено, шт *"><Num value={f.count} min="0" onChange={(e) => set('count', e.target.value)} /></Field>
        <Field label="Длина, м"><Num value={f.length} onChange={(e) => set('length', e.target.value)} /></Field>
        <Field label="кг/м"><Num value={f.weight_per_meter} onChange={(e) => set('weight_per_meter', e.target.value)} /></Field>
        <Field label="Вес (расчёт сервера)"><Input value={`${nf(weight, 3)} кг`} disabled /></Field>
        </div>
        <div className="workflow-field-group">
        <Field label={<Translate id="common.date" />}><DateInput value={f.record_date} disabled={!!shift} onChange={(e) => set('record_date', e.target.value)} /></Field>
        <Field label="Бригада"><Input value={f.brigade} onChange={(e) => set('brigade', e.target.value)} placeholder="Цех-1" /></Field>
        <Field label="Смена">
          <Select value={f.shift} disabled={!!shift && !item} onChange={(e) => set('shift', e.target.value)}
            options={SHIFTS} />
        </Field>
        <Field label="Примечание"><Input value={f.note} onChange={(e) => set('note', e.target.value)} /></Field>
        </div>
      </div>
    </Modal>
  );
}
