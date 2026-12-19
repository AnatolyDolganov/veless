import { Translate } from '../i18n';
import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { errText, get, nf, patch, upload } from '../api';
import { useApp, useLoad, useToast } from '../store';
import { Btn, Card, Check, Field, Input, Modal, Notice, Num, Select, Table } from '../components/ui';

const BOOKS = [{ id: 'concrete', title: 'Бетон' }, { id: 'rebar', title: 'Арматура' }];
const UNMAPPED = {
  missing: 'Нет в дереве объекта', ambiguous: 'Шифр указан у нескольких альбомов',
  inactive: 'Нет действующей секции или ветки',
};
const STREAMS = {
  concrete_plan: 'Бетон: объём работ по РД',
  concrete_fact: 'Бетон: уложено по РД',
  rebar_plan: 'Арматура: объём работ по РД',
  rebar_install: 'Арматура: смонтировано',
  rebar_shop: 'Арматура: изготовлено',
};
const source = (r) => `«${r.sheet}», строка ${r.row_no}`;
const rowKey = (r) => `${r.stream}:${r.row_no}`;
const volume = (val, stream) => val == null ? '—'
  : `${nf(val, 3)} ${stream.startsWith('concrete') ? 'м³' : 'кг'}`;
const ISSUE_COLUMNS = [
  { key: 'sheet', title: 'Лист и строка', render: source },
  { key: 'code', title: 'Шифр из книги' },
  { key: 'position', title: 'Позиция' },
  { key: 'message', title: 'Причина' },
];

function List({ title, rows, columns, keyFor }) {
  const [page, setPage] = useState(0);
  const max = Math.ceil(rows.length / 50);
  if (!rows.length) return null;
  return <Card title={title} flat>
    <Table compact rows={rows.slice(page * 50, page * 50 + 50)} columns={columns} rowKey={keyFor} />
    {max > 1 && <Pages page={page} pages={max} setPage={setPage} />}
  </Card>;
}

function Pages({ page, pages, setPage }) {
  return <div className="btn-row">
    <Btn sm disabled={page === 0} onClick={() => setPage(page - 1)}><Translate id="common.back" /></Btn>
    <span>Страница {page + 1} из {pages}</span>
    <Btn sm disabled={page + 1 >= pages} onClick={() => setPage(page + 1)}>Далее</Btn>
  </div>;
}

function CorrectRow({ row, fields, action, onClose, onSaved }) {
  const [values, setValues] = useState({});
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const edit = action === 'edit';
  const title = edit ? 'Исправить строку Excel' : action === 'exclude' ? 'Исключить строку Excel' : 'Вернуть строку Excel';
  async function save(event) {
    event.preventDefault();
    if (busy || !reason.trim()) return;
    setBusy(true);
    setError('');
    try {
      await patch(`/api/imports/history/albums/${row.album_id}/rows/${row.id}`, {
        version: row.version, reason,
        ...(edit ? { values: Object.fromEntries(Object.entries(values).map(([key, value]) =>
          [key, fields.find((f) => f.key === key).format === 'number' ? (value === '' ? null : Number(value)) : value])) }
          : { excluded: action === 'exclude' }),
      });
      onSaved();
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  }
  return <Modal open title={title} onClose={busy ? undefined : onClose}>
    <form className="stack" onSubmit={save}>
      <p>{source(row)} · {STREAMS[row.stream]}</p>
      {!edit && <p>{action === 'exclude'
        ? 'Строка останется в журнале, но её объём перестанет учитываться в сводах. Другие строки и веб-факты сохранятся.'
        : 'Строка снова будет учитываться по правилам свода.'}</p>}
      {edit && <div className="grid cols-2">{fields.map(({ key, label, format, required }) => {
        const value = values[key] ?? row.details[key] ?? (key === 'day' ? row.date : '') ?? '';
        const attrs = { value, required, disabled: busy,
          onChange: (e) => setValues((prev) => ({ ...prev, [key]: e.target.value })) };
        return <Field key={key} label={label} hint={row.original && row.original.details[key] !== row.details[key]
          ? `В книге: ${row.original.details[key] ?? '—'}` : undefined}>
          {format === 'number' ? <Num min={0} {...attrs} />
            : <Input {...attrs} type={format === 'date' ? 'date' : 'text'} maxLength={1000} />}
        </Field>;
      })}</div>}
      <Field label="Причина"><Input value={reason} required maxLength={500} disabled={busy}
        onChange={(e) => setReason(e.target.value)} placeholder="Например: дубль позиции из РД" /></Field>
      {error && <Notice kind="err">{error}</Notice>}
      <div className="btn-row">
        <Btn kind="primary" type="submit" busy={busy} disabled={!reason.trim() || (edit && !Object.keys(values).length)}>
          {edit ? 'Сохранить правку' : action === 'exclude' ? 'Исключить из учёта' : 'Вернуть в учёт'}
        </Btn>
        <Btn onClick={onClose} disabled={busy}><Translate id="common.cancel" /></Btn>
      </div>
    </form>
  </Modal>;
}

function Confirmed({ kind, albumId, siteId, onChange }) {
  const [page, setPage] = useState(0);
  const [album, setAlbum] = useState('');
  const [stream, setStream] = useState('');
  const [correction, setCorrection] = useState(null);
  const { can } = useApp();
  const tree = useLoad(() => get('/api/work-places', { with_stats: false }), [], { skip: !!albumId });
  const journal = useLoad(() => get('/api/imports/history', {
    kind, offset: page * 50, album_id: albumId || album || undefined, site_id: siteId, stream: stream || undefined,
  }), [kind, page, album, stream, albumId, siteId]);
  if (journal.error) return <Notice kind="err">{errText(journal.error)}</Notice>;
  if (!journal.data?.batch) return albumId && journal.data ? <Notice>Нет подтверждённой книги этого типа.</Notice> : null;
  const { batch, count, rows } = journal.data;
  return <Card title="Подтверждённая книга" subtitle={`${batch.filename} · версия ${batch.revision}`}>
    <div className="filters">
      {!albumId && <Field label="Альбом РД">
        <Select value={album} placeholder="Все альбомы"
          options={(tree.data?.albums || []).map((a) => ({ id: a.id, title: `${a.code} · ${a.section || 'без секции'}` }))}
          onChange={(e) => { setAlbum(e.target.value); setPage(0); }} />
      </Field>}
      <Field label="Лист книги">
        <Select value={stream} placeholder="Все листы"
          options={Object.keys(STREAMS).filter((s) => s.startsWith(kind)).map((s) => ({ id: s, title: STREAMS[s] }))}
          onChange={(e) => { setStream(e.target.value); setPage(0); }} />
      </Field>
    </div>
    <Table compact rows={rows} rowKey={rowKey} empty="Нет записей по выбранным фильтрам" columns={[
      { key: 'source', title: 'Лист и строка', render: source },
      { key: 'date', title: 'Дата' },
      { key: 'path', title: 'Место в дереве' },
      { key: 'position', title: 'Позиция', render: (r) => r.details.position },
      { key: 'work', title: 'Работа / конструкция', render: (r) => r.details.work || r.details.construct },
      { key: 'amount', title: 'Объём / масса', render: (r) => r.stream.endsWith('_plan') && r.details.plan == null
        ? 'Объём по РД не указан' : volume(r.amount, r.stream) },
      { key: 'delivery', title: 'По накладным', render: (r) => volume(r.details.delivery, r.stream) },
      { key: 'status', title: 'В своде дерева', render: (r) =>
        r.excluded ? 'Исключено вручную' : !r.active ? 'Ветка неактивна' : r.pdf_plan ? 'Для сверки с объёмами по РД'
          : r.web_overlap ? 'Пересечение с веб‑учётом'
          : r.date && r.details.plan_row == null ? 'Учтено без строки «Свода»' : 'Учтено' },
      ...(can.editRefs ? [{ key: 'actions', title: 'Действия', render: (row) => row.active && <span className="btn-row">
        <Btn sm onClick={() => setCorrection({ row, action: 'edit' })}>Исправить</Btn>
        <Btn sm onClick={() => setCorrection({ row, action: row.excluded ? 'restore' : 'exclude' })}>
          {row.excluded ? 'Вернуть' : 'Исключить'}
        </Btn>
      </span> }] : []),
    ]} />
    {correction && <CorrectRow {...correction} fields={journal.data.fields[correction.row.stream]}
      onClose={() => setCorrection(null)} onSaved={() => {
        setCorrection(null);
        journal.reload();
        onChange?.();
      }} />}
    {count > 50 && <Pages page={page} pages={Math.ceil(count / 50)} setPage={setPage} />}
    {!albumId && <List title={`Исключено при загрузке: ${batch.issues.length}`} rows={batch.issues}
      columns={ISSUE_COLUMNS} keyFor={rowKey} />}
  </Card>;
}

export function AlbumExcelHistory({ albumId, siteId, onChange }) {
  const [kind, setKind] = useState('concrete');
  return <>
    <Field label="Тип книги">
      <Select value={kind} options={BOOKS} onChange={(e) => setKind(e.target.value)} />
    </Field>
    <Confirmed key={kind} kind={kind} albumId={albumId} siteId={siteId} onChange={onChange} />
  </>;
}

export default function ExcelHistory() {
  const { can } = useApp();
  const { toast } = useToast();
  const [kind, setKind] = useState('concrete');
  const [file, setFile] = useState(null);
  const [preview, setPreview] = useState(null);
  const [failure, setFailure] = useState(null);
  const [accept, setAccept] = useState(false);
  const [acceptCorrections, setAcceptCorrections] = useState(false);
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const reset = () => { setPreview(null); setAccept(false); setAcceptCorrections(false); setFailure(null); };
  async function run(apply) {
    setBusy(true);
    try {
      const params = { kind };
      if (apply) {
        const result = await upload('/api/imports/history/apply', file,
          { ...params, token: preview.token, accept_issues: accept, confirm_mapping: accept,
            confirm_discard_corrections: acceptCorrections });
        setRefresh((r) => r + 1);
        reset();
        toast(result.unchanged ? 'Эта версия уже загружена' : `Загружена версия ${result.revision}`, 'ok');
      } else {
        reset();
        setPreview(await upload('/api/imports/history/preview', file, params));
      }
    } catch (e) {
      reset();
      setFailure(errText(e));
    } finally {
      setBusy(false);
    }
  }
  return <>
    <Card title="История строительства">
      {can.editRefs && <p>Загрузите полную книгу с объёмами по РД и журналами. Секция определяется по альбому РД в <Link to="/structure">дереве объекта</Link>.
        Если шифр не распознан, сначала добавьте альбом или укажите прежний шифр в его карточке.</p>}
      <div className="filters">
        <Field label="Тип книги">
          <Select disabled={busy} value={kind} options={BOOKS} onChange={(e) => { setKind(e.target.value); reset(); }} />
        </Field>
        {can.editRefs && <><Field label="Книга истории XLSX (до 12 МБ)" className="grow">
          <Input type="file" accept=".xlsx" disabled={busy} onChange={(e) => { setFile(e.target.files[0]); reset(); }} />
        </Field>
        <Btn kind="primary" busy={busy} disabled={!file} onClick={() => run(false)}>Проверить книгу</Btn></>}
      </div>
      {failure && <Notice kind="err" title="Не удалось обработать книгу">{failure}</Notice>}
    </Card>
    {preview && <Card title="Предпросмотр истории" subtitle="На этом шаге данные не записываются">
      {preview.unchanged && <Notice kind="ok">Эта версия уже загружена.</Notice>}
      {!preview.unchanged && preview.previous && <Notice kind="warn" title={`Замена версии ${preview.previous}`}>
        Полная книга заменит только предыдущую загрузку этого типа: новых или изменённых строк {preview.added},
        удалённых или заменённых строк {preview.removed}. Данные веб‑учёта сохранятся.
        {!!preview.carried_corrections && ` Сохранится ручных правок и исключений: ${preview.carried_corrections}.`}
        {!!preview.not_carried_corrections && ` Проверьте ручные правки и исключения для изменившихся строк: ${preview.not_carried_corrections}.`}
      </Notice>}
      {!preview.can_apply && <Notice kind="err" title="В некоторых листах нет строк для загрузки">
        {Object.entries(preview.streams).filter(([stream, st]) => !st.accepted && (st.read || stream.endsWith('_plan')))
          .map(([stream]) => STREAMS[stream]).join('; ')}. Проверьте привязки и причины исключения строк ниже.
      </Notice>}
      <Table compact rows={Object.entries(preview.streams).map(([stream, v]) => ({ stream, ...v }))} rowKey="stream" columns={[
        { key: 'stream', title: 'Данные', render: (r) => STREAMS[r.stream] },
        { key: 'dates', title: 'Период журнала', render: (r) => r.first_day ? `${r.first_day} — ${r.last_day}` : '—' },
        { key: 'counts', title: 'Готово / прочитано', render: (r) => `${r.accepted} / ${r.read}` },
        { key: 'raw_amount', title: 'В файле', render: (r) => volume(r.raw_amount, r.stream) },
        { key: 'declared', title: 'Итог «Свода»', render: (r) => volume(preview.declared[r.stream], r.stream) },
        { key: 'amount', title: 'Готово к загрузке', render: (r) => volume(r.amount, r.stream) },
        { key: 'missing_plan', title: 'Не указан объём по РД', render: (r) => r.missing_plan
          ? `Без объёма: ${r.missing_plan}` : r.without_plan_row ? `Факт без строки «Свода»: ${r.without_plan_row}` : '—' },
        { key: 'overlap', title: 'Пересечения с вебом', render: (r) =>
          r.web_overlap ? `${r.web_overlap} строк · ${volume(r.overlap_amount, r.stream)}` : '—' },
      ]} />
      {preview.unmapped?.length > 0 && <>
        <Notice kind="warn">Добавьте недостающие альбомы в нужные секции <Link to="/structure">дерева объекта</Link>
          или укажите прежний шифр. Затем проверьте книгу снова.</Notice>
        <List key={`${preview.token}-unmapped`} title="Шифры без привязки" rows={preview.unmapped}
          keyFor={(r) => r.code} columns={[
            { key: 'code', title: 'Шифр' },
            { key: 'reason', title: 'Причина', render: (r) => UNMAPPED[r.reason] },
            { key: 'rows', title: 'Строк' },
          ]} />
      </>}
      <List key={`${preview.token}-mapping`} title="Проверьте соответствие шифров альбомам и секциям" rows={preview.mapping}
        keyFor={(r) => `${r.code}:${r.album_id}`} columns={[
          { key: 'code', title: 'Шифр из книги', render: (r) => r.former ? `${r.code} (прежний)` : r.code },
          { key: 'path', title: 'Ветка и текущий шифр' },
          { key: 'name', title: 'Название альбома' },
          { key: 'rows', title: 'Строк' },
        ]} />
      <List key={preview.token} title="Сверка по альбомам и месяцам" rows={preview.groups}
        keyFor={(r) => `${r.album_id}:${r.stream}:${r.month}`} columns={[
          { key: 'path', title: 'Место в дереве' },
          { key: 'month', title: 'Месяц' },
          { key: 'stream', title: 'Данные', render: (r) => STREAMS[r.stream] },
          { key: 'amount', title: 'Готово к загрузке', render: (r) => volume(r.amount, r.stream) },
        ]} />
      <List key={`${preview.token}-issues`} title={`Спорные строки: ${preview.issues.length}`} rows={preview.issues}
        columns={ISSUE_COLUMNS} keyFor={rowKey} />
      {!!preview.not_carried_corrections && <>
        <Notice kind="warn" title="Ручные решения не совпали с новой книгой">
          Эти правки и исключения не будут перенесены. Сверьте строки; прежние значения останутся в журнале аудита.
        </Notice>
        <List title="Ручные решения для сверки" rows={preview.unmatched_corrections}
          keyFor={(r) => r.row_id} columns={[
            { key: 'source', title: 'Лист и строка', render: source },
            { key: 'album', title: 'Альбом', render: (r) => r.effective.details.code },
            { key: 'position', title: 'Позиция', render: (r) => r.effective.details.position },
            { key: 'old', title: 'До правки', render: (r) => r.original
              ? volume(r.original.amount, r.stream) : '—' },
            { key: 'new', title: 'Ручное решение', render: (r) =>
              `${volume(r.effective.amount, r.stream)}${r.effective.excluded ? ' · исключено' : ''}` },
          ]} />
        <Check checked={acceptCorrections} disabled={busy} onChange={(e) => setAcceptCorrections(e.target.checked)}
          label="Сверил несовпавшие ручные решения и подтверждаю замену без них" />
      </>}
      {!preview.unchanged && preview.can_apply && <>
        <Check checked={accept} disabled={busy} onChange={(e) => setAccept(e.target.checked)}
          label={preview.issues.length
            ? 'Сверил альбомы и секции. Подтверждаю загрузку без спорных строк'
            : 'Сверил альбомы и секции. Подтверждаю загрузку книги'} />
        <div className="btn-row">
          <Btn kind="primary" busy={busy} disabled={!accept || (!!preview.not_carried_corrections && !acceptCorrections)} onClick={() => run(true)}>Подтвердить загрузку</Btn>
        </div>
      </>}
      <p className="small muted">При совпадении даты и места в итог дерева попадает веб‑факт.
        Строка Excel остаётся в журнале. После загрузки объём по РД, выполнение и остаток можно посмотреть
        в <Link to="/structure">дереве объекта</Link>, а детализацию — в карточке альбома.</p>
    </Card>}
    <Confirmed key={`${kind}-${refresh}`} kind={kind} />
  </>;
}
