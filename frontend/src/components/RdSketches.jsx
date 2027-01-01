import React, { useEffect, useState } from 'react';
import { errText, request } from '../api';

export function RdSketchImage({ id, pos, sheet = false }) {
  const [state, setState] = useState(null);
  useEffect(() => {
    if (!id) return undefined;
    const controller = new AbortController();
    let url;
    request(sheet ? `/api/rd/sheets/${id}/render` : `/api/rd/details/${id}/image`, { raw: true, signal: controller.signal }).then(({ blob }) => {
      if (!controller.signal.aborted) {
        url = URL.createObjectURL(blob);
        setState({ id, url });
      }
    }).catch((error) => {
      if (!controller.signal.aborted) setState({ id, error: errText(error) });
    });
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [id, sheet]);
  if (!id) return null;
  if (state?.id !== id) return <p role="status">Загрузка эскиза…</p>;
  if (state.error) return <p role="alert">{state.error}</p>;
  return <img src={state.url} alt={sheet ? `Лист ${pos}` : `Эскиз детали ${pos}`} style={{ maxWidth: '100%', background: 'white' }} />;
}

export default function RdAlbumSketches({ albumId }) {
  const [rows, setRows] = useState(null);
  const [selected, setSelected] = useState('');
  const [showSheet, setShowSheet] = useState(null);
  const [error, setError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    request(`/api/work-places/albums/${albumId}/rd-sketches`, { signal: controller.signal })
      .then(setRows).catch((e) => { if (!controller.signal.aborted) setError(errText(e)); });
    return () => controller.abort();
  }, [albumId]);
  if (error) return <p role="alert">{error}</p>;
  if (!rows) return <p role="status">Загрузка ведомостей деталей…</p>;
  if (!rows.length) return <p>В утверждённых ревизиях альбома нет ведомости деталей.</p>;
  const current = rows.find((r) => String(r.id) === selected) || rows[0];
  return <section aria-label="Ведомости деталей альбома">
    <label>Лист и позиция{' '}
      <select value={current.id} onChange={(e) => setSelected(e.target.value)}>
        {rows.map((r) => <option key={r.id} value={r.id}>
          Лист {r.sheet_no} · {r.pos} · вариант {r.variant_idx + 1}
        </option>)}
      </select>
    </label>
    {current.has_image ? <RdSketchImage key={current.id} id={current.id} pos={current.pos} /> : <>
      <p>Отдельное изображение эскиза не сохранено. Позицию можно посмотреть на листе.</p>
      {showSheet === current.id
        ? <RdSketchImage key={current.id} id={current.sheet_id} pos={current.sheet_no} sheet />
        : <button type="button" onClick={() => setShowSheet(current.id)}>Показать лист {current.sheet_no}</button>}
    </>}
  </section>;
}
