import React, { useState } from 'react';
import { errText, put } from '../api';
import { Btn, Field, Input, Modal, Notice, Select } from './ui';
import { saveSummaryColumns, summaryColumns } from '../albumProgressView';

export default function AlbumProgressSettings({ albumId, progress, onSave, onClose }) {
  const [columns, setColumns] = useState(() => summaryColumns(progress.columns));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const available = summaryColumns(progress.sources).filter((s) => !columns.some((c) => c.source === s.source));
  const change = (source, title) => setColumns((prev) => prev.map((c) => c.source === source ? { ...c, title } : c));
  const move = (index, step) => setColumns((prev) => {
    const next = [...prev];
    [next[index], next[index + step]] = [next[index + step], next[index]];
    return next;
  });
  return <Modal open title="Настройка прогресса альбома" onClose={busy ? undefined : onClose}
    footer={<Btn kind="primary" busy={busy} disabled={columns.some((c) => !c.title.trim())} onClick={async () => {
      setBusy(true);
      setError('');
      try {
        const saved = await put(`/api/work-places/albums/${albumId}/progress`, {
          columns: saveSummaryColumns(columns, progress.columns),
        });
        onSave(saved.columns);
      } catch (e) {
        setError(errText(e));
      } finally {
        setBusy(false);
      }
    }}>Сохранить столбцы</Btn>}>
    {error && <Notice kind="err">{error}</Notice>}
    <p className="muted">Выберите итоговые показатели, подписи и порядок столбцов. Источники факта доступны при раскрытии строки. Настройка общая для этого альбома.</p>
    {columns.map(({ source, title }, index) => {
      const label = progress.sources.find((s) => s.source === source)?.title;
      return <div key={source} className="spread" style={{ gap: 8, alignItems: 'center' }}>
        <Field label={`Название: ${label}`} className="grow"><Input value={title}
          maxLength={80} disabled={busy} onChange={(e) => change(source, e.target.value)} /></Field>
        <div className="btn-row">
          <Btn sm disabled={busy || !index} aria-label={`Выше: ${label}`} onClick={() => move(index, -1)}>↑</Btn>
          <Btn sm disabled={busy || index === columns.length - 1} aria-label={`Ниже: ${label}`} onClick={() => move(index, 1)}>↓</Btn>
          {source !== 'name' && <Btn sm disabled={busy} aria-label={`Убрать: ${label}`}
            onClick={() => setColumns((prev) => prev.filter((c) => c.source !== source))}>Убрать</Btn>}
        </div>
      </div>;
    })}
    {available.length > 0 && <Field label="Добавить столбец из данных альбома">
      <Select value="" disabled={busy} placeholder="Выберите источник…" onChange={(e) => {
        const match = available.find((s) => s.source === e.target.value);
        if (match) setColumns((prev) => [...prev, match]);
      }}>{available.map((s) => <option key={s.source} value={s.source}>{s.title}</option>)}</Select>
    </Field>}
    <Btn sm disabled={busy} onClick={() => setColumns(summaryColumns(progress.sources))}>Вернуть исходные столбцы</Btn>
  </Modal>;
}
