import { ActionSteps, RecordPages } from '../components/mobileWorkflow';
import ShopProductionDetails from '../components/ShopProductionDetails';
/* Карточка отчёта за смену: просмотр всеми блоками, проверка/возврат офисом,
 * выгрузки в Excel и печать A4. */
import React, { useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { del, download, dt, get, nf, openPrint, patch, post, errText } from '../api';
import { useApp, useLoad, useToast } from '../store';
import {
  Area, Badge, Bar, Btn, Card, Field, Input, Kpi, Loading, Modal, Notice, PageHeader, Select, Table,
} from '../components/ui';

import { WorkItemModal } from './DailyReport';
import { useRefs } from '../data';
import { useWorkLocations } from '../components/WorkLocation';
import { constructionLabel } from "../components/AlbumConstructions";
import { CatalogReviewBadge } from "../components/Catalog";

const KIND = { draft: 'warn', submitted: 'info', verified: 'ok', returned: 'err' };

/* Лента статусов (этап D): значки событий таймлайна отчёта */
const TL_ICONS = {
  create: '✚', rollcall: '☰', weather: '✎', submit: '➤', verify: '✓', return: '↩',
  sign_foreman: '✍', sign_office: '🖋',
};

export default function ReportDetail() {
  const { rid } = useParams();
  return <ReportDetailForId key={rid} rid={rid} />;
}

function ReportDetailForId({ rid }) {
  const app = useApp();
  const nav = useNavigate();
  const { toast } = useToast();
  const { data, loading, error, reload } = useLoad(() => get(`/api/reports/${rid}`), [rid]);
  const tl = useLoad(() => get(`/api/reports/${rid}/timeline`), [rid]);
  const [review, setReview] = useState(null);
  const [returnOpen, setReturnOpen] = useState(false);
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [draftBusy, setDraftBusy] = useState(false);
  const [editWork, setEditWork] = useState(null);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState('');

  if (loading) return <Loading />;
  if (error) return <Notice kind="err">{errText(error)}</Notice>;
  if (!data) return null;
  if (String(data.id) !== String(rid)) return <Loading />;
  const d = data;

  const act = async (path, body, okText) => {
    setBusy(true);
    try { await post(path, body || {}); toast(okText, 'ok'); reload(); } catch (e) { toast(errText(e), 'err', 8000); }
    finally { setBusy(false); }
  };
  const removeReport = async () => {
    if (String(deleteOpen) !== String(rid) || String(deleteOpen) !== String(d.id)) return;
    setDeleting(true);
    setDeleteError('');
    try {
      await del(`/api/reports/${deleteOpen}`);
      toast('Отчёт удалён', 'ok');
      nav('/reports', { replace: true });
    } catch (e) {
      setDeleteError(errText(e));
    } finally {
      setDeleting(false);
    }
  };
  const file = (kind, name) => download(`/api/reports/${rid}/${kind}`, {}, name)
    .then((n) => toast(`Сохранено: ${n}`, 'ok')).catch((e) => toast(errText(e), 'err'));
  const printReport = () => openPrint(`/api/reports/${rid}/print`).catch((e) => toast(errText(e), 'err'));

  const pending = [
    ...d.work_items.filter((row) => row.review_status === 'pending').map((row) => ({
      kind: 'works', row, label: row.work_type, unitId: row.manual_unit_id, place: row.work_place_path,
    })),
    ...d.material_items.filter((row) => row.review_status === 'pending').map((row) => ({
      kind: 'materials', row, label: row.material, unitId: row.unit_id,
      place: d.work_items.find((item) => item.id === row.work_item_id)?.work_place_path || d.work_place_path,
    })),
  ];

  return (
    <div>
      <PageHeader
        title={`Отчёт за смену · ${d.report_date} (${d.shift === 'night' ? 'ночь' : 'день'})`}
        subtitle={`${d.site || ''} · ${d.foreman || ''}${d.foreman_code ? ` · ${d.foreman_code}` : ''}`}
        right={(
          <>
            <Badge kind={KIND[d.status]}>{d.status_title}</Badge>
            <Btn kind="ghost" icon="⟳" onClick={reload}>Обновить</Btn>
            <Btn icon="⬇" onClick={() => file('shift.xlsx', 'otchet-za-smenu.xlsx')}>Отчёт за смену (XLSX)</Btn>
            <Btn kind="ghost" onClick={printReport}>Печать A4</Btn>
            {d.can_edit && (
              <Btn kind="primary" onClick={() => nav(`/daily-report?date=${d.report_date}&shift=${d.shift}`)}>
                Редактировать
              </Btn>
            )}
            {d.can_verify && <Btn kind="primary" busy={busy} onClick={() => act(`/api/reports/${rid}/verify`, {}, 'Отчёт проверен')}>Проверить</Btn>}
            {d.can_return && <Btn kind="danger" onClick={() => setReturnOpen(true)}>Вернуть на доработку</Btn>}
            {d.can_delete && <Btn kind="danger" disabled={busy} onClick={() => {
              setDeleteError('');
              setDeleteOpen(d.id);
            }}>Удалить отчёт</Btn>}
          </>
        )}
      />
      <ActionSteps splitGrids>

      {d.status === 'returned' && (
        <Notice kind="err" title="Возвращён на доработку">
          {d.return_reason} · {dt(d.returned_at)} · возвратов: {d.return_count}
        </Notice>
      )}
      {d.frozen && (
        <Notice kind="warn">
          Прораб может изменять данные за {d.report_date} после возврата отчёта.
          Инженер может исправить существующие строки работ в этой карточке.
        </Notice>
      )}
      {d.late && <Notice kind="err">Отчёт отправлен после дедлайна ({d.deadline}).</Notice>}

      {d.can_review_catalog && !!pending.length && <Card title="Ручные позиции на проверке">
        {pending.map((entry) => <div className="spread" key={`${entry.kind}:${entry.row.id}`}>
          <span>{entry.kind === 'works' ? 'Работа' : 'Материал'}: {entry.label} ·
            {' '}{entry.row.unit || 'без единицы'}{entry.place ? ` · ${entry.place}` : ''}
            {entry.row.construction && ` · ${constructionLabel(entry.row.construction)}`}</span>
          <Btn sm onClick={() => setReview(entry)}>Проверить позицию</Btn>
        </div>)}
      </Card>}
      {review && <CatalogDecisionModal entry={review} onClose={() => setReview(null)}
        onSave={async (body) => {
          await post(`/api/reports/${rid}/catalog/${review.kind}/${review.row.id}/review`, body);
          toast('Решение сохранено', 'ok');
          setReview(null);
          reload();
        }} />}

      <div className="grid cols-6 workflow-metrics" data-workflow-group style={{ marginBottom: 12 }}>
        <Kpi label="Бригада" value={`${d.totals.brigade_present} / ${d.totals.brigade_total}`} sub="явка / в перекличке" />
        <Kpi label="Работ" value={d.totals.works} sub={`скрытых: ${d.totals.hidden_works}`} />
        <Kpi label="Часы табеля" value={nf(d.totals.timesheet_hours, 1)} sub={`матрица: ${nf(d.totals.matrix_hours, 1)}`} />
        <Kpi label="Машино-часы" value={nf(d.totals.machinery_hours, 1)} sub={`простой: ${nf(d.totals.idle_hours, 1)}`} />
        <Kpi label="Арматура" value={`${nf(d.totals.rebar_kg, 1)} кг`} sub="по позициям свода" />
        <Kpi label="Отклонения" value={d.totals.deviations} kind={d.totals.deviations ? 'warn' : 'ok'} sub="с причиной" />
      </div>

      <Card title="Смена" flat>
        <div className="pill-list">
          <span className="chip">Смена: {d.shift === 'night' ? 'ночь' : 'день'}</span>
          <span className="chip">Проект: {d.project || '—'}</span>
          <span className="chip">Договор: {d.contract || '—'}</span>
          <span className="chip">Дедлайн: {d.deadline}</span>
          <span className="chip">Перекличка: {d.rollcall_at ? dt(d.rollcall_at) : 'не подана'}</span>
          <span className="chip">Отправлен: {d.submitted_at ? dt(d.submitted_at) : '—'}</span>
          <span className="chip">Проверил: {d.verified_by || '—'} {d.verified_at ? dt(d.verified_at) : ''}</span>
        </div>
        {d.note && <div className="small" style={{ marginTop: 8 }}>Примечание: {d.note}</div>}
      </Card>

      <Card title="Лента статусов и подписи"
        subtitle="Хронология событий отчёта: аудит + записи электронной подписи"
        right={tl.data && tl.data.chain ? (
          <Badge kind={tl.data.chain.ok ? 'ok' : 'err'}>
            {tl.data.chain.ok
              ? `Хеш-цепочка цела (${tl.data.chain.checked})`
              : 'Целостность цепочки подписей нарушена!'}
          </Badge>
        ) : null}>
        {tl.loading ? <Loading /> : (
          <div>
            <RecordPages items={tl.data?.items || []} render={(x, i) => (
              <div key={i} style={{
                display: 'flex', gap: 10, padding: '7px 0', alignItems: 'flex-start',
                borderBottom: '1px dashed rgba(120,130,150,.25)',
              }}>
                <span style={{ width: 22, textAlign: 'center' }}>{TL_ICONS[x.kind] || '•'}</span>
                <div style={{ flex: 1 }}>
                  <b>{x.kind === 'weather' ? 'Данные смены обновлены' : x.title}</b>
                  {x.actor && <span className="small muted"> · {x.actor}</span>}
                  {x.detail && <div className="small">{x.detail}</div>}
                  {x.data_hash && (
                    <div className="tiny muted" style={{ fontFamily: 'monospace' }}>
                      хэш: {String(x.data_hash).slice(0, 12)}… → цепочка: {String(x.chain_hash).slice(0, 12)}…
                      {x.provider ? ` · ${x.provider}` : ''}
                    </div>
                  )}
                </div>
                <span className="tiny muted" style={{ whiteSpace: 'nowrap' }}>{dt(x.ts)}</span>
              </div>
            )} />
            {tl.data && tl.data.count === 0 && <div className="muted">Событий пока нет</div>}
          </div>
        )}
      </Card>

      <div className="grid cols-2">
        <Card title="Подписи">
          {d.signature ? (
            <div className="signature">
              <b>{d.signature.name}</b> · {dt(d.signature.at)}
              <div className="tiny muted">{d.signature.role || ''} · простая электронная подпись</div>
              {d.signature.note && <div className="small">{d.signature.note}</div>}
            </div>
          ) : <Notice kind="warn">Отчёт не подписан.</Notice>}
          {d.office_signature && (
            <div className="signature" style={{ borderLeftColor: 'var(--info)', marginTop: 8 }}>
              Проверено офисом: <b>{d.office_signature.name}</b> · {dt(d.office_signature.at)}
            </div>
          )}
        </Card>
        <Card title="Выгрузки" flat>
          <div className="btn-row">
            <Btn onClick={() => file('shift.xlsx', 'otchet-za-smenu.xlsx')}>Форма «Отчёт за смену»</Btn>
            <Btn kind="ghost" onClick={() => file('full.xlsx', 'otchet-polnyy.xlsx')}>Полный отчёт</Btn>
            <Btn kind="ghost" onClick={() => file('machinery.xlsx', 'mashino-chasy.xlsx')}>Машино-часы</Btn>
            <Btn kind="ghost" onClick={() => file('timesheet.xlsx', 'tabel.xlsx')}>Табель</Btn>
            <Btn kind="ghost" onClick={printReport}>Печать</Btn>
          </div>
          <div className="tiny muted" style={{ marginTop: 8 }}>
            Форма «Отчёт за смену» — мастер-шаблон заказчика: сквозная нумерация, субпозиции в кг,
            матрица «профессия × работы», машино-часы, подписи.
          </div>
        </Card>
      </div>

      <Card title={`Работы за смену (${d.totals.works})`}>
        <Table compact rows={d.work_items} empty="Работ нет" columns={[
          { key: 'no', title: '№', num: true },
          { key: 'work_type', title: 'Вид работ', render: (r) => (
            <>{r.work_type} <CatalogReviewBadge item={r} />
              {r.construction && <div className="tiny muted">{constructionLabel(r.construction)}</div>}{r.is_hidden && <Badge kind="info">скрытые</Badge>}{r.is_auto && <Badge kind="brand">цех</Badge>}<ShopProductionDetails albums={r.shop_albums} /></>
          ) },
          { key: 'work_place_path', title: 'Место выполнения' },
          { key: 'volume', title: 'Объём', num: true, render: (r) => `${nf(r.volume, r.is_shop ? 3 : 2)} ${r.unit || ''}` },
          { key: 'planned_volume', title: 'План', num: true, render: (r) => (r.planned_volume ? nf(r.planned_volume, 2) : '—') },
          { key: 'percent', title: '%', num: true, render: (r) => (
            <div style={{ minWidth: 74 }}>
              <div>{nf(r.percent, 0)} %</div>
              <Bar value={r.percent} kind={r.percent >= 100 ? 'ok' : 'warn'} />
            </div>
          ) },
          { key: 'status', title: 'Статус', render: (r) => <Badge>{r.status}</Badge> },
          { key: 'hours_total', title: 'Часы исполнителей', num: true, render: (r) => nf(r.hours_total, 1) },
          { key: 'workers', title: 'Исполнители', render: (r) => (r.workers.length
            ? <span className="tiny">{r.workers.map((w) => `${w.full_name} (${nf(w.hours, 1)}ч)`).join(', ')}</span> : '—') },
          { key: 'rebar_total_kg', title: 'Арматура, кг', num: true, render: (r) => (r.rebar_total_kg ? nf(r.rebar_total_kg, 1) : '—') },
          { key: 'deviation_reason', title: 'Причина отклонения', render: (r) => r.deviation_reason
            ? <span className="tiny" style={{ color: 'var(--warn)' }}>{r.deviation_reason}</span> : '—' },
          { key: 'description', title: 'Описание', cls: 'detailed', render: (r) => r.description || '—' },
          { key: 'fact_id', title: 'Факт', render: (r) => (r.fact_id ? <Link to={`/facts/${r.fact_id}`}>#{r.fact_id}</Link> : '—') },
          ...(d.can_correct_work ? [{ key: 'edit', title: 'Действия', render: (r) => !r.is_auto && !r.is_shop &&
            <Btn sm onClick={() => setEditWork(r)}>Исправить работу {r.no}</Btn> }] : []),
        ]} />
      </Card>

      <div className="grid cols-2">
        <Card title={`Перекличка и табель (${d.rollcall.length})`}>
          <Table compact rows={d.rollcall} empty="Бригада пуста" columns={[
            { key: 'full_name', title: 'Сотрудник' },
            { key: 'speciality', title: 'Специальность' },
            { key: 'organization', title: 'Организация', cls: 'detailed' },
            { key: 'work_place_path', title: 'Место работ' },
            { key: 'present', title: 'Явка', render: (r) => (r.present
              ? <Badge kind="ok">на смене</Badge> : <Badge kind="err">{r.absence_reason || 'не вышел'}</Badge>) },
            { key: 'hours', title: 'Часы', num: true, render: (r) => nf(r.hours, 1) },
          ]} />
        </Card>
        <Card title={`Техника (${d.machinery_items.length})`}>
          <Table compact rows={d.machinery_items} empty="Техника не заполнена" columns={[
            { key: 'plate_number', title: 'Гос. номер' },
            { key: 'model', title: 'Марка' },
            { key: 'type', title: 'Тип' },
            { key: 'driver', title: 'Машинист', render: (r) => r.driver || '—' },
            { key: 'hours_work', title: 'Работа, ч', num: true, render: (r) => nf(r.hours_work, 1) },
            { key: 'hours_idle', title: 'Простой, ч', num: true, render: (r) => nf(r.hours_idle, 1) },
            { key: 'idle_reason', title: 'Причина', render: (r) => r.idle_reason || '—' },
          ]} />
        </Card>
      </div>

      <Card title={`Материалы (${d.material_items.length})`}>
        <Table compact rows={d.material_items} empty="Материалы не указаны" columns={[
          { key: 'material', title: 'Материал', render: (r) => (
            <>
              {r.material}
              <CatalogReviewBadge item={r} />
              {r.construction && <div className="tiny muted">{constructionLabel(r.construction)}</div>}
            </>
          ) },
          { key: 'material_type', title: 'Тип' },
          { key: 'quantity', title: 'Количество', num: true, render: (r) => nf(r.quantity, 2) },
          { key: 'unit', title: 'Ед.' },
          { key: 'note', title: 'Примечание', render: (r) => r.note || '—' },
        ]} />
        {!!d.material_summary.length && (
          <div className="pill-list" style={{ marginTop: 8 }}>
            {d.material_summary.map((m, i) => (
              <span className="chip" key={i}>{m.material_type}: {nf(m.quantity, 2)} {m.unit}</span>
            ))}
          </div>
        )}
      </Card>

      </ActionSteps>
      {editWork && <ReportWorkCorrection report={d} item={editWork} onClose={() => setEditWork(null)}
        onSaved={() => { setEditWork(null); reload(); tl.reload(); }} />}

      <Modal open={!!deleteOpen} onClose={deleting ? undefined : () => setDeleteOpen(false)}
        narrow title="Удаление отчёта за смену" footer={<>
          <Btn kind="ghost" disabled={deleting} onClick={() => setDeleteOpen(false)}>Отмена</Btn>
          <Btn kind="danger" busy={deleting} onClick={removeReport}>Удалить</Btn>
        </>}>
        <p>Удалить отчёт за {d.report_date} ({d.shift === 'night' ? 'ночь' : 'день'}) прораба {d.foreman}?</p>
        <p>Перекличка, табель и факты выполнения из этого отчёта будут удалены. Самостоятельные факты и записи журнала цеха сохранятся.</p>
        {deleteError && <Notice kind="err">{deleteError}</Notice>}
      </Modal>

      <Modal open={returnOpen} onClose={() => setReturnOpen(false)} narrow title="Возврат отчёта на доработку"
        footer={(
          <>
            <Btn kind="ghost" onClick={() => setReturnOpen(false)}>Отмена</Btn>
            <Btn kind="danger" busy={busy} disabled={reason.trim().length < 3} onClick={async () => {
              await act(`/api/reports/${rid}/return`, { reason: reason.trim() }, 'Отчёт возвращён прорабу');
              setReturnOpen(false);
            }}>Вернуть</Btn>
          </>
        )}>
        <Notice>
          Возврат размораживает день: прораб сможет править работы и факты, затем снова подписать
          и отправить отчёт.
        </Notice>
        <Field label="Причина возврата *">
          <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
            <div style={{ flex: 1 }}>
              <Area value={reason} onChange={(e) => setReason(e.target.value)} />
            </div>
            <Btn kind="ghost" busy={draftBusy} onClick={async () => {
              setDraftBusy(true);
              try {
                const d = await post('/api/assistant/draft',
                  { kind: 'return_reason', report_id: rid });
                setReason(d.draft);
              } catch { /* помощник деградирует молча */ }
              finally { setDraftBusy(false); }
            }}>✨ Черновик</Btn>
          </div>
        </Field>
      </Modal>
    </div>
  );
}


function ReportWorkCorrection({ report, item, onClose, onSaved }) {
  const catalog = useLoad(() => get(`/api/reports/${report.id}/catalog`), [report.id]);
  const refs = useRefs();
  const tree = useWorkLocations(report.site_id);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const { toast } = useToast();

  if (!catalog.data || !refs.refs) return (
    <Modal open onClose={onClose} title="Исправление работы">
      {catalog.error || refs.error ? <Notice kind="err">{errText(catalog.error || refs.error)}</Notice> : <Loading />}
    </Modal>
  );
  return <>
    {error && <Notice kind="err">{error}</Notice>}
    <WorkItemModal open item={item} refs={refs.refs} brigade={report.rollcall.filter((r) => r.present)}
      reportId={report.id} reportAlbumId={report.album_id} locationTree={tree} entries={catalog.data.works}
      constructions={catalog.data.constructions} saving={saving} onClose={saving ? undefined : onClose}
      onSave={async (body) => {
        if (saving) return;
        setSaving(true);
        setError('');
        try {
          await patch(`/api/reports/${report.id}/work-items/${item.id}`, body);
          toast('Работа исправлена', 'ok');
          onSaved();
        } catch (e) {
          const message = errText(e);
          setError(message);
          toast(message, 'err');
        } finally {
          setSaving(false);
        }
      }} />
  </>;
}

function CatalogDecisionModal({ entry, onClose, onSave }) {
  const [action, setAction] = useState('link');
  const [unitId, setUnitId] = useState(entry.unitId || '');
  const [name, setName] = useState(entry.label);
  const [refId, setRefId] = useState('');
  const [search, setSearch] = useState(entry.label);
  const [query, setQuery] = useState(entry.label);
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const units = useLoad(() => get('/api/refs/units', { limit: 300 }), [], { skip: !!entry.unitId });
  const path = entry.kind === 'works' ? 'work-types' : 'materials';
  const refs = useLoad(() => get(`/api/refs/${path}`, { search, active: true, limit: 100 }),
    [search, action], { skip: action !== 'link' });
  const matches = (refs.data?.items || []).filter((r) => !r.is_shop && r.unit_id === Number(unitId));
  return <Modal open narrow onClose={busy ? () => {} : onClose} title={`Проверка: ${entry.label}`}
    footer={<>
      <Btn disabled={busy} onClick={onClose}>Отмена</Btn>
      <Btn kind="primary" busy={busy} disabled={action === 'reject' ? !reason.trim() :
        !unitId || (action === 'link' ? !matches.some((r) => r.id === Number(refId)) : !name.trim())}
        onClick={async () => {
          setBusy(true); setError('');
          try { await onSave({ action, name, reference_id: Number(refId) || null,
            unit_id: Number(unitId) || null, reason: reason.trim() }); }
          catch (e) { setError(errText(e)); }
          finally { setBusy(false); }
        }}>Сохранить решение</Btn>
    </>}>
    {entry.place && <p>{entry.place}</p>}
    {error && <Notice kind="err">{error}</Notice>}
    <Field label="Решение"><Select value={action} onChange={(e) => setAction(e.target.value)}>
      <option value="link">Связать с существующей</option>
      <option value="create">Добавить новую позицию</option>
      <option value="reject">Не добавлять в базу</option>
    </Select></Field>
    {action !== 'reject' && (entry.unitId ? <p>Единица из отчёта: {entry.row.unit}</p>
      : <Field label="Единица"><Select options={units.data?.items || []} titleKey="name" placeholder="Выберите…"
        value={unitId} onChange={(e) => { setUnitId(e.target.value); setRefId(''); }} /></Field>)}
    {action === 'link' && <>
      <Field label="Поиск по справочнику"><Input value={query} onChange={(e) => setQuery(e.target.value)} />
        <Btn sm onClick={() => { setRefId(''); setSearch(query.trim()); }}>Найти</Btn>
      </Field>
      {refs.error && <Notice kind="err">{errText(refs.error)}</Notice>}
      <Field label="Позиция справочника"><Select value={refId} placeholder="Выберите…"
        disabled={refs.loading} options={matches} titleKey="name" onChange={(e) => setRefId(e.target.value)} /></Field>
    </>}
    {action === 'create' && <Field label="Название"><Input value={name} maxLength={255}
      onChange={(e) => setName(e.target.value)} /></Field>}
    {action === 'reject' && <Field label="Причина"><Area value={reason} maxLength={2000}
      onChange={(e) => setReason(e.target.value)} /></Field>}
  </Modal>;
}
