import { ActionSteps } from '../components/mobileWorkflow';
/* Карточка факта (п. 5.6): всё, что ввёл прораб, + признаки заморозки и доступа. */
import React, { useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { del, dt, get, nf, errText } from '../api';
import { useLoad, useToast } from '../store';
import { useRefs } from '../data';
import FactForm from '../components/FactForm';
import {
  Badge, Btn, Card, Kpi, Loading, Notice, PageHeader, Table,
} from '../components/ui';

export default function FactDetail() {
  const { fid } = useParams();
  const nav = useNavigate();
  const { toast } = useToast();
  const { refs } = useRefs();
  const { data, loading, error, reload } = useLoad(() => get(`/api/facts/${fid}`), [fid]);
  const [edit, setEdit] = useState(false);

  if (loading) return <Loading />;
  if (error) return <Notice kind="err">{errText(error)}</Notice>;
  if (!data) return null;
  const f = data;

  const remove = async () => {
    if (!window.confirm('Удалить факт? Объёмы, позиции свода и прогресс бетонирования будут пересчитаны.')) return;
    try { await del(`/api/facts/${fid}`); toast('Факт удалён', 'ok'); nav('/facts'); }
    catch (e) { toast(errText(e), 'err', 8000); }
  };

  return (
    <div>
      <PageHeader title={`Факт #${f.id}: ${f.work_type}`}
        subtitle={`${f.fact_date} · смена ${f.shift === 'night' ? 'ночь' : 'день'} · ${f.work_place || 'место не указано'}`}
        right={(
          <>
            <Btn kind="ghost" onClick={() => nav(-1)}>Назад</Btn>
            <Btn kind="ghost" icon="⟳" onClick={reload}>Обновить</Btn>
            {f.can_edit && <Btn kind="primary" onClick={() => setEdit(true)}>Изменить</Btn>}
            {f.can_edit && <Btn kind="danger" onClick={remove}>Удалить</Btn>}
          </>
        )} />
      <ActionSteps splitGrids>

      {f.frozen && (
        <Notice kind="warn" title="День заморожен">
          Отчёт за эту дату отправлен — факт доступен только для просмотра (409 при попытке правки).
        </Notice>
      )}
      {f.is_auto && (
        <Notice kind="info">
          Автоматический факт цеха: создан из журнала изготовления арматуры, ручной ввод по цеховым
          видам работ закрыт.
        </Notice>
      )}

      <div className="grid cols-4 workflow-metrics" data-workflow-group style={{ marginBottom: 12 }}>
        <Kpi label="Объём" value={`${nf(f.volume, 2)} ${f.unit || ''}`} sub={f.planned_volume ? `план ${nf(f.planned_volume, 2)}` : 'план не задан'} />
        <Kpi label="% выполнения" value={`${nf(f.percent, 0)} %`} kind={f.percent >= 100 ? 'ok' : 'warn'} />
        <Kpi label="Статус" value={f.status} sub={f.is_hidden ? 'скрытые работы' : 'обычные работы'} />
        <Kpi label="Часы исполнителей" value={nf((f.workers || []).reduce((s, w) => s + Number(w.hours || 0), 0), 1)}
          sub={`людей: ${(f.workers || []).length}`} />
      </div>

      <Card title="Реквизиты" flat>
        <div className="pill-list">
          <span className="chip">Прораб: {f.foreman}</span>
          <span className="chip">Секция: {f.section || '—'}</span>
          <span className="chip">Альбом: {f.album || '—'}</span>
          <span className="chip">Зона: {f.zone || '—'}</span>
          <span className="chip">Проект: {f.project || '—'}</span>
          <span className="chip">Источник: {f.source === 'auto' ? 'авто' : 'ручной ввод'}</span>
          <span className="chip">Создан: {dt(f.created_at)}</span>
          {f.client_uid && <span className="chip detailed">client_uid: {f.client_uid}</span>}
          {f.report_id && <span className="chip">Отчёт: <Link to={`/reports/${f.report_id}`}>#{f.report_id}</Link></span>}
        </div>
        {f.deviation_reason && (
          <Notice kind="warn" title="Причина отклонения">{f.deviation_reason}</Notice>
        )}
        {f.description && <div className="small" style={{ marginTop: 8 }}>Описание: {f.description}</div>}
      </Card>

      <div className="grid cols-2">
        <Card title={`Исполнители (${(f.workers || []).length})`}>
          <Table compact rows={f.workers || []} empty="Исполнители не указаны" columns={[
            { key: 'full_name', title: 'Сотрудник' },
            { key: 'speciality', title: 'Специальность', render: (r) => r.speciality || '—' },
            { key: 'hours', title: 'Часы', num: true, render: (r) => nf(r.hours, 1) },
            { key: 'attendance', title: 'Явка', render: (r) => <Badge kind={r.attendance === 'present' ? 'ok' : 'warn'}>{r.attendance}</Badge> },
          ]} />
        </Card>
        <Card title={`Техника (${(f.machinery || []).length})`}>
          <Table compact rows={f.machinery || []} empty="Техника не указана" columns={[
            { key: 'plate_number', title: 'Гос. номер' },
            { key: 'model', title: 'Марка', render: (r) => r.model || '—' },
            { key: 'type', title: 'Тип', render: (r) => r.type || '—' },
            { key: 'driver', title: 'Машинист', render: (r) => r.driver || '—' },
            { key: 'hours_work', title: 'Работа, ч', num: true, render: (r) => nf(r.hours_work, 1) },
            { key: 'hours_idle', title: 'Простой, ч', num: true, render: (r) => nf(r.hours_idle, 1) },
            { key: 'idle_reason', title: 'Причина простоя', render: (r) => r.idle_reason || '—' },
          ]} />
        </Card>
      </div>

      <Card title={`Материалы (${(f.materials || []).length})`}>
        <Table compact rows={f.materials || []} empty="Материалы не указаны" columns={[
          { key: 'material', title: 'Материал', render: (r) => r.material || '—' },
          { key: 'material_type', title: 'Тип', render: (r) => r.material_type || '—' },
          { key: 'quantity', title: 'Количество', num: true, render: (r) => nf(r.quantity, 3) },
          { key: 'unit', title: 'Ед.', render: (r) => r.unit || '—' },
        ]} />
      </Card>

      <Card title={`Арматурные позиции (${(f.rebar_items || []).length})`}
        subtitle="Монтаж позиций увеличивает «смонтировано» в своде и уменьшает остаток на складе">
        <Table compact rows={f.rebar_items || []} empty="Арматурных позиций нет" columns={[
          { key: 'album_code', title: 'Альбом', render: (r) => r.album_code || '—' },
          { key: 'position_no', title: 'Позиция', render: (r) => r.position_no || '—' },
          { key: 'construct', title: 'Конструкция', render: (r) => r.construct || '—' },
          { key: 'element', title: 'Элемент', render: (r) => r.element || '—' },
          { key: 'diameter', title: 'Ø', num: true, render: (r) => (r.diameter ? nf(r.diameter, 0) : '—') },
          { key: 'grade', title: 'Класс', render: (r) => r.grade || '—' },
          { key: 'count', title: 'Шт', num: true, render: (r) => nf(r.count, 0) },
          { key: 'length', title: 'Длина, м', num: true, render: (r) => nf(r.length, 2) },
          { key: 'weight_per_meter', title: 'кг/м', num: true, render: (r) => nf(r.weight_per_meter, 3) },
          { key: 'weight', title: 'Вес, кг', num: true, render: (r) => <b>{nf(r.weight, 1)}</b> },
        ]} total={{ album_code: 'Итого',
          weight: nf((f.rebar_items || []).reduce((s, r) => s + Number(r.weight || 0), 0), 1) }} />
      </Card>

      <Card title="Фотофиксация" flat>
        <Notice>
          Фотофиксация исключена из веб-приложения решением заказчика: в интерфейсе, API и отчётах
          фото не загружаются. Таблица <code>photos_archive</code> сохранена как архив —
          записей: {(f.photos || []).length}. Логика «скрытые работы без фото» осталась в проверках
          (блок скрытых работ помечается, акт формирует офис).
        </Notice>
      </Card>

      </ActionSteps>
      {edit && refs && (
        <FactForm open fact={f} refs={refs} onClose={() => setEdit(false)} onSaved={reload} />
      )}
    </div>
  );
}
