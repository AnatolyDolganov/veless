import React from 'react';
import { nf } from '../api';
import { RecordPages } from './mobileWorkflow';

export default function ShopProductionDetails({ albums }) {
  if (!albums?.length) return null;
  return <div className="small" style={{ marginTop: 6 }}>
    {albums.map((album) => (
      <div key={album.album_id ?? album.album_code ?? 'unlinked'} style={{ marginTop: 6 }}>
        <strong>
          {[album.album_code ? `Альбом РД ${album.album_code}` : 'Без альбома РД',
            album.album_name, `${nf(album.weight, 3)} кг`].filter(Boolean).join(' · ')}
        </strong>
        <RecordPages items={album.records} render={(r) => (
          <div key={r.id}>
            {[
              r.construct, r.element, `поз. ${r.position_no || '—'}`,
              r.diameter ? `Ø${nf(r.diameter, 2)}` : null, r.grade,
              `${nf(r.count, 3)} шт`,
              r.length == null ? null : `${nf(r.length, 3)} м`,
              r.weight_per_meter == null ? null : `${nf(r.weight_per_meter, 3)} кг/м`,
              `${nf(r.weight, 3)} кг`,
            ].filter(Boolean).join(' · ')}
          </div>
        )} />
      </div>
    ))}
  </div>;
}
