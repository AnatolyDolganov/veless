import React, { useEffect, useRef, useState } from 'react';
import { errText, get } from '../api';
import RdAlbumApply from './RdAlbumApply';

export default function RdProgressWorks({ album, workTypes, onApplied, onReview, onClose }) {
  const [revisions, setRevisions] = useState(null);
  const [selected, setSelected] = useState('');
  const [error, setError] = useState('');
  const section = useRef(null);

  useEffect(() => {
    section.current?.scrollIntoView?.({ block: 'start' });
    section.current?.focus();
    let active = true;
    get(`/api/work-places/albums/${album.id}/rd-import`).then(({ revisions: list, publication }) => {
      if (!active) return;
      const approved = list.filter((revision) => revision.status === 'committed');
      setRevisions(approved);
      const applied = approved.find((item) => item.id === publication?.options?.rd_revision_id);
      setSelected(String((applied || approved[0])?.id ?? ''));
    }).catch((error) => { if (active) setError(errText(error)); });
    return () => { active = false; };
  }, [album.id]);

  const revision = revisions?.find((item) => String(item.id) === selected);
  return <section ref={section} tabIndex={-1} className="rd-review rd-progress-works rd-panel" aria-label="Добавление работ из РД">
    <div className="rd-panel-header">
      <strong>Добавление работ из РД</strong>
      <button type="button" onClick={onClose}>Закрыть форму</button>
    </div>
    <div className="rd-album-body">
      <p>Назначьте виды работ нужным спецификациям, проверьте объёмы и подтвердите перенос.</p>
      {error ? <p role="alert">{error}</p> : !revisions ? <p role="status">Загрузка ревизий…</p>
        : !revisions.length ? <p>Нет утверждённой ревизии для переноса.{' '}
          <button type="button" onClick={onReview}>Открыть проверку РД</button></p>
          : <label>Утверждённая ревизия{' '}
            <select value={selected} onChange={(event) => setSelected(event.target.value)}>
              {revisions.map((item) => <option key={item.id} value={item.id}>{item.filename} · рев. {item.revision}</option>)}
            </select>
          </label>}
    </div>
    {revision && <RdAlbumApply key={revision.id} album={album} revision={revision} workTypes={workTypes}
      onApplied={onApplied} prioritizeUnassigned />}
  </section>;
}
