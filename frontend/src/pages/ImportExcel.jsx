/* Импорт из Excel (этап 2 + расширение): шаблон → загрузка файла → предпросмотр
 * с автосопоставлением колонок и подсветкой дублей → применение (skip/update/delete).
 * Покрыты все справочники, сотрудники и структура объекта (секции, альбомы, зоны).
 * Режим delete: неиспользуемые записи удаляются, используемые — деактивируются.
 * Доступ — инженер ПТО и администратор. */
import { Translate } from '../i18n';
import React, { useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { download, get, nf, post, upload, errText } from '../api';
import { useApp, useLoad, useToast } from '../store';
import ExcelHistory from './ExcelHistory';
import {
  Badge, Btn, Card, Field, Input, Kpi, Loading, Notice, PageHeader, Select, Table,
} from '../components/ui';

const MODES = [
  { id: 'skip', title: 'Пропускать дубли (skip) — добавление новых записей' },
  { id: 'update', title: 'Обновлять дубли (update) — добавление и изменение' },
  { id: 'delete', title: 'Удалить строки (delete) — неиспользуемые удаляются, используемые деактивируются' },
];

export default function ImportExcel() {
  const [params, setParams] = useSearchParams();
  const history = params.get('mode') === 'history';
  return <>
    <div className="btn-row" aria-label="Режим импорта">
      <Btn kind={history ? 'ghost' : 'primary'} onClick={() => setParams({})}>Справочники</Btn>
      <Btn kind={history ? 'primary' : 'ghost'} onClick={() => setParams({ mode: 'history' })}>История строительства</Btn>
    </div>
    {history ? <>
      <PageHeader title="Импорт из Excel" subtitle="Проект и датированные журналы бетона и арматуры" />
      <ExcelHistory />
    </> : <ReferenceImport />}
  </>;
}

function ReferenceImport() {
  const { toast } = useToast();
  const { can } = useApp();
  const resources = useLoad(() => get('/api/imports/resources'), []);
  const [params] = useSearchParams();
  const [resource, setResource] = useState(params.get('resource') || '');
  const [file, setFile] = useState(null);
  const [preview, setPreview] = useState(null);
  const [mode, setMode] = useState('skip');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);

  const items = (resources.data && resources.data.items) || [];
  const spec = items.find((r) => r.key === resource);

  const doPreview = async () => {
    if (!file || !resource) return;
    setBusy(true); setResult(null);
    try {
      const d = await upload(`/api/imports/preview?resource=${encodeURIComponent(resource)}`, file);
      setPreview(d);
      toast(`Файл прочитан: ${d.rows_total} строк, лист «${d.sheet}»`, d.ok ? 'ok' : 'warn', 6000);
    } catch (e) { toast(errText(e), 'err', 8000); setPreview(null); }
    finally { setBusy(false); }
  };

  const apply = async () => {
    setBusy(true);
    try {
      const d = await post('/api/imports/apply', {
        resource, mode, mapping: preview.mapping, rows: preview.rows,
      });
      setResult(d);
      toast(d.mode === 'delete'
        ? `Удаление выполнено: удалено ${d.deleted}, деактивировано ${d.deactivated}, не найдено ${d.not_found}`
        : `Импорт выполнен: создано ${d.created}, обновлено ${d.updated}, пропущено ${d.skipped}`,
      d.ok ? 'ok' : 'warn', 8000);
      resources.reload();
    } catch (e) { toast(errText(e), 'err', 9000); }
    finally { setBusy(false); }
  };

  return (
    <div>
      <PageHeader title="Импорт из Excel"
        subtitle="Шаблоны, автосопоставление колонок, контроль дублей, режимы skip/update/delete — справочники, сотрудники и структура объекта"
        right={<Btn kind="ghost" icon="⟳" onClick={() => resources.reload()}><Translate id="common.refresh" /></Btn>} />

      <Card title="1. Выберите справочник" flat>
        {resources.loading ? <Loading /> : (
          <div className="grid cols-3">
            {items.map((r) => (
              <button type="button" key={r.key} className="queue-item"
                style={{
                  cursor: 'pointer', textAlign: 'left',
                  borderColor: r.key === resource ? 'var(--brand)' : undefined,
                  background: r.key === resource ? 'rgba(31,59,87,.10)' : undefined,
                }}
                onClick={() => { setResource(r.key); setPreview(null); setResult(null); setFile(null); }}>
                <div style={{ flex: 1 }}>
                  <div className="small" style={{ fontWeight: 650 }}>{r.title}</div>
                  <div className="tiny muted">
                    в базе: {nf(r.count, 0)} · колонок: {r.columns.length}
                    {r.required.length ? ` · обязательно: ${r.required.join(', ')}` : ''}
                  </div>
                  <div className="tiny muted">уникальность: {r.unique.join(', ') || '—'}</div>
                </div>
              </button>
            ))}
          </div>
        )}
        {spec && (
          <div className="btn-row" style={{ marginTop: 10 }}>
            <Btn icon="⬇" onClick={() => download('/api/imports/template', { resource }, `shablon_${resource}.xlsx`)
              .then((n) => toast(`Шаблон сохранён: ${n}`, 'ok')).catch((e) => toast(errText(e), 'err'))}>
              Скачать шаблон XLSX
            </Btn>
            <span className="tiny muted">
              Ожидаемые колонки: {spec.columns.join(' · ')}{resource === 'itr' ? ' · укажите организацию в каждой строке' : ''}
            </span>
          </div>
        )}
      </Card>

      {can.editRefs && <Card title="2. Загрузите файл">
        <div className="filters">
          <Field label="Файл XLSX (до 25 МБ)" className="grow">
            <Input type="file" accept=".xlsx,.xls" disabled={!resource}
              onChange={(e) => { setFile(e.target.files && e.target.files[0]); setPreview(null); setResult(null); }} />
          </Field>
          <Btn kind="primary" busy={busy} disabled={!file || !resource} onClick={doPreview}>
            Прочитать и показать предпросмотр
          </Btn>
        </div>
        {!resource && <div className="tiny muted">Сначала выберите справочник.</div>}
      </Card>}

      {preview && (
        <Card title={`3. Предпросмотр: ${preview.title}`}
          subtitle={`Лист «${preview.sheet}» · строк в файле: ${preview.rows_total} · показано: ${preview.rows.length}`}
          right={<Badge kind={preview.ok ? 'ok' : 'err'}>{preview.ok ? 'готово к импорту' : 'есть замечания'}</Badge>}>
          <div className="grid cols-4" style={{ marginBottom: 12 }}>
            <Kpi label="Строк прочитано" value={preview.rows_total} />
            <Kpi label="Дублей в файле" value={preview.duplicates.in_file}
              kind={preview.duplicates.in_file ? 'warn' : 'ok'} />
            <Kpi label="Дублей в базе" value={preview.duplicates.in_db}
              kind={preview.duplicates.in_db ? 'warn' : 'ok'} sub="обрабатываются режимом skip/update" />
            <Kpi label="Блокирующих ошибок" value={preview.blocking_errors.length}
              kind={preview.blocking_errors.length ? 'err' : 'ok'} sub={`всего замечаний: ${preview.errors.length}`} />
          </div>

          {!!preview.missing_required.length && (
            <Notice kind="err" title="Не найдены обязательные колонки">
              {preview.missing_required.join(', ')}. Переименуйте заголовки в файле — сопоставление
              выполняется по названиям колонок (поддерживаются синонимы: «ФИО», «Ф.И.О», «Работник» и т. п.).
            </Notice>
          )}
          {preview.rows_total > preview.rows.length && (
            <Notice kind="warn">
              За один проход импортируется не более {preview.rows.length} строк (ограничение предпросмотра).
              Для больших файлов разбейте выгрузку на части — база сотрудников объекта загружается
              скриптом наполнения при первом старте.
            </Notice>
          )}
          {!!preview.blocking_errors.length && (
            <Notice kind="err" title="Исправьте ошибки в файле перед применением">
              {preview.blocking_errors.slice(0, 8).map((e) => `строка ${e.row}: ${e.error}`).join('; ')}
              {preview.blocking_errors.length > 8 ? '; …' : ''}
            </Notice>
          )}

          <Card title="Сопоставление колонок (автоматически)" flat>
            <Table compact rows={Object.entries(preview.mapping).map(([field, header]) => ({ id: field, field, header }))}
              empty="Колонки не распознаны" columns={[
                { key: 'field', title: 'Поле системы' },
                { key: 'header', title: 'Заголовок в файле', render: (r) => <Badge kind="info">{r.header}</Badge> },
                { key: 'fk', title: 'Тип', render: (r) => (preview.fk_fields.includes(r.field)
                  ? <Badge kind="warn">связь со справочником</Badge> : <Badge>значение</Badge>) },
              ]} />
            <div className="tiny muted" style={{ marginTop: 6 }}>
              Заголовки в файле: {preview.headers.join(' · ')}
            </div>
          </Card>

          <Card title={`Строки (${preview.rows.length})`} flat>
            <Table compact rows={preview.rows.map((r, i) => ({ ...r, __id: i }))} rowKey="__id"
              empty="Строк нет" columns={[
                { key: '_row', title: 'Строка', num: true },
                ...Object.keys(preview.mapping).map((f) => ({
                  key: f, title: f, render: (r) => (r[f] === null || r[f] === undefined || r[f] === '' ? '—' : String(r[f])),
                })),
                { key: 'dup', title: 'Дубль', render: (r) => (
                  <>
                    {r._duplicate_in_file && <Badge kind="warn">в файле</Badge>}
                    {r._duplicate_in_db && <Badge kind="err">в базе</Badge>}
                  </>
                ) },
              ]} />
          </Card>

          {mode === 'delete' && (
            <Notice kind="warn" title="Режим удаления">
              Каждая строка файла ищется по точному совпадению уникального поля
              ({spec ? spec.unique.join(', ') : ''}). Неиспользуемые записи будут
              удалены безвозвратно, используемые — деактивированы (останутся в базе
              с пометкой «неактивна», как при ручном удалении). Ненайденные строки
              фиксируются в журнале. Действие затрагивает только строки из файла.
            </Notice>
          )}
          <div className="filters" style={{ marginTop: 10 }}>
            <Field label={mode === 'delete' ? 'Режим импорта' : 'Режим обработки дублей'}>
              <Select value={mode} options={MODES} onChange={(e) => setMode(e.target.value)} />
            </Field>
            <Btn kind={mode === 'delete' ? 'danger' : 'primary'} busy={busy} disabled={!preview.ok}
              onClick={() => {
                if (mode === 'delete'
                  && !window.confirm(`Удалить/деактивировать записи по строкам файла (${preview.rows_total} строк)?`)) return;
                apply();
              }}>
              {mode === 'delete' ? '4. Применить удаление' : '4. Применить импорт'}
            </Btn>
          </div>
          {!preview.ok && <div className="tiny muted">Импорт недоступен, пока есть блокирующие ошибки.</div>}
        </Card>
      )}

      {result && (
        <Card title="Результат импорта"
          right={<Badge kind={result.ok ? 'ok' : 'err'}>{result.ok ? 'без ошибок' : 'есть ошибки'}</Badge>}>
          <div className="grid cols-4" style={{ marginBottom: 10 }}>
            {result.mode === 'delete' ? (<>
              <Kpi label="Удалено" value={result.deleted} kind="err" />
              <Kpi label="Деактивировано" value={result.deactivated} kind="warn"
                sub="использовались в данных" />
              <Kpi label="Не найдено в базе" value={result.not_found} />
            </>) : (<>
              <Kpi label="Создано" value={result.created} kind="ok" />
              <Kpi label="Обновлено" value={result.updated} kind="info" />
              <Kpi label="Пропущено (дубли)" value={result.skipped} kind="warn" />
            </>)}
            <Kpi label="Ошибок" value={result.errors.length} kind={result.errors.length ? 'err' : 'ok'}
              sub={`в базе теперь: ${nf(result.total_in_db, 0)}`} />
          </div>
          <Table compact rows={result.log.map((l, i) => ({ ...l, __id: i }))} rowKey="__id" empty="Журнал пуст"
            columns={[
              { key: 'row', title: 'Строка', num: true },
              { key: 'status', title: 'Результат', render: (r) => (
                <Badge kind={r.status === 'created' ? 'ok'
                  : (r.status === 'updated' ? 'info'
                    : (r.status === 'error' ? 'err'
                      : (r.status === 'deleted' ? 'err'
                        : (r.status === 'deactivated' ? 'warn' : 'info'))))}>
                  {r.status}
                </Badge>
              ) },
              { key: 'key', title: 'Ключ', render: (r) => r.key || '—' },
              { key: 'error', title: 'Комментарий', render: (r) => r.error || '—' },
            ]} />
        </Card>
      )}
    </div>
  );
}
