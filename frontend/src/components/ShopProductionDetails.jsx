import React from 'react';
import { nf } from '../api';
import { RecordPages } from './mobileWorkflow';

export default function ShopProductionDetails({ records }) {
  if (!records?.length) return null;
  return <div className="small" style={{ marginTop: 6 }}>
    <RecordPages items={records} render={(r) => (
      <div key={r.id}>
        {[
          `Альбом РД: ${r.album_code || '—'}`, r.construct, r.element,
          `поз. ${r.position_no || '—'}`, r.diameter ? `Ø${nf(r.diameter, 2)}` : null,
          r.grade, `${nf(r.count, 3)} шт`, `${nf(r.weight, 3)} кг`,
        ].filter(Boolean).join(' · ')}
      </div>
    )} />
  </div>;
}
