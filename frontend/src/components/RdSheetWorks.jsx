import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { get, post } from '../api';

export default function RdSheetWorks({ revisionId, sheetId, albumId, onSaved }) {
  const endpoint = `/api/work-places/rd/${revisionId}/sheets/${sheetId}/works`;
  const [open, setOpen] = useState(false);
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [version, setVersion] = useState(0);
  const [workId, setWorkId] = useState('');
  const [constructionId, setConstructionId] = useState('');
  const [quantity, setQuantity] = useState('');
  const [reason, setReason] = useState('');
  const selected = data?.works.find((work) => work.id === Number(workId));

  useEffect(() => {
    if (!open) return;
    let current = true;
    get(endpoint, albumId ? { album_id: albumId } : undefined)
      .then((result) => { if (current) setData(result); })
      .catch((err) => { if (current) setError(err.message); });
    return () => { current = false; };
  }, [open, endpoint, albumId, version]);

  async function save(event) {
    event.preventDefault();
    setBusy(true);
    setError('');
    setSaved(false);
    try {
      await post(endpoint, {
        album_id: data.album.id, work_type_id: Number(workId),
        construction_id: constructionId ? Number(constructionId) : null,
        quantity: quantity.trim().replace(',', '.'), reason: reason.trim(),
      });
      setSaved(true);
      setQuantity('');
      setReason('');
      setVersion((value) => value + 1);
      onSaved?.();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return <details className="rd-panel rd-sheet-works" onToggle={(e) => setOpen(e.currentTarget.open)}>
    <summary>Работы по листу</summary>
    {error && <p role="alert">{error} {!albumId && !data && <Link to="/structure">Открыть «Древо объекта»</Link>}</p>}
    {open && !data && !error && <p>Загрузка работ…</p>}
    {data && <>
      <p>Альбом: <strong>{data.album.code}{data.album.name && ` · ${data.album.name}`}</strong></p>
      {data.rows.length > 0 && <ul>{data.rows.map((row) => <li key={row.id}>
        {row.work_type}{row.construction && ` · ${row.construction.designation}`}
        {': '}{row.quantity} {row.unit} · {row.reason}{!row.active && ' (неактивна)'}
      </li>)}</ul>}
      <p>Объём будет добавлен в план альбома. Укажите только объём, который ещё не учтён в плане.</p>
      {data.works.length ? <form onSubmit={save}>
        <fieldset disabled={busy} className="rd-fields">
          <label>Вид работы<select required value={workId} onChange={(e) => setWorkId(e.target.value)}>
            <option value="">Выберите вид работы</option>
            {data.works.map((work) => <option key={work.id} value={work.id}>{work.name} · {work.unit}</option>)}
          </select></label>
          <label>Конструкция<select value={constructionId} onChange={(e) => setConstructionId(e.target.value)}>
            <option value="">Без привязки к конструкции</option>
            {data.constructions.map((row) => <option key={row.id} value={row.id}>{row.designation} · {row.name}</option>)}
          </select></label>
          <label>Объём по листу{selected && `, ${selected.unit}`}
            <input required inputMode="decimal" value={quantity} onChange={(e) => setQuantity(e.target.value)} />
          </label>
          <label>Основание<input required maxLength={300} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
          <button type="submit" disabled={!workId || !reason.trim()}>Добавить работу по листу</button>
        </fieldset>
      </form> : <p>В справочнике объекта нет доступных видов работ с единицей измерения.</p>}
      {saved && <p role="status">Работа добавлена в план альбома.</p>}
    </>}
  </details>;
}
