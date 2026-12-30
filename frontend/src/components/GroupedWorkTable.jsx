import React, { useMemo, useState } from 'react';
import { nf } from '../api';
import { Btn, Empty } from './ui';
import { useMobileWorkflow } from './mobileWorkflow';
import {
  normalizeWorkRows, buildWorkGroups, allGroupKeys, flattenVisibleGroups,
} from './groupedWorkRows';

function RowPercent({ plan, fact }) {
  if (!plan) return <span className="muted">—</span>;
  const p = Math.round((fact / plan) * 1000) / 10;
  return <span>{nf(p, 1)} %</span>;
}

export default function GroupedWorkTable({
  rows = [], categoryByWorkType, showPlace = true, showAlbum = false,
  renderActions, empty = 'Позиций работ нет',
}) {
  const mobile = useMobileWorkflow();
  const normalized = useMemo(() => normalizeWorkRows(rows, categoryByWorkType), [rows, categoryByWorkType]);
  const groups = useMemo(() => buildWorkGroups(normalized), [normalized]);
  const allKeys = useMemo(() => allGroupKeys(groups), [groups]);
  const [collapsed, setCollapsed] = useState(() => new Set());
  const expanded = useMemo(
    () => new Set(allKeys.filter((k) => !collapsed.has(k))),
    [allKeys, collapsed],
  );

  const toggle = (key) => {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key); else next.add(key);
      return next;
    });
  };
  const collapseAll = () => setCollapsed(new Set(allKeys));
  const expandAll = () => setCollapsed(new Set());

  if (!normalized.length) return <Empty>{empty}</Empty>;
  const items = flattenVisibleGroups(groups, expanded);
  const toolbar = (
    <div className="btn-row" style={{ marginBottom: 6, justifyContent: 'flex-end' }}>
      <Btn sm kind="ghost" onClick={expandAll}>Развернуть все</Btn>
      <Btn sm kind="ghost" onClick={collapseAll}>Свернуть все</Btn>
    </div>
  );

  if (mobile) {
    return (
      <div>
        {toolbar}
        <ul className="daily-record-list" style={{ listStyle: 'none', padding: 0, margin: 0 }}>
          {items.map((it) => {
            if (it.type === 'group') {
              const g = it.group;
              return (
                <li key={it.key} className="queue-item" style={{ display: 'block', marginLeft: (g.level - 1) * 8, background: g.level === 1 ? 'rgba(31,59,87,.06)' : undefined }}>
                  <button type="button" aria-expanded={it.open} onClick={() => toggle(g.key)}
                    style={{ background: 'none', border: 0, width: '100%', textAlign: 'left', cursor: 'pointer', padding: 0 }}>
                    <strong>{it.open ? '▾' : '▸'} {g.title}</strong>
                    {g.allRows.length > 0 && (
                      <div className="tiny muted">
                        план: {g.totals.planText} · факт: {g.totals.factText}
                        {g.totals.percent != null ? ` (${nf(g.totals.percent, 1)} %)` : ''}
                      </div>
                    )}
                  </button>
                </li>
              );
            }
            const r = it.row;
            return (
              <li key={it.key} className="queue-item" style={{ display: 'block', marginLeft: 24 }}>
                <div style={{ fontWeight: 600 }}>{r.mark !== '—' ? `${r.mark} · ` : ''}{r.workType}</div>
                <div className="tiny muted">
                  {showPlace && r.locationLabel ? `Место: ${r.locationLabel} · ` : ''}
                  план {nf(r.plan, 3)} {r.unit} · факт {nf(r.fact, 3)} {r.unit} · остаток {nf(r.remaining, 3)} {r.unit}
                </div>
                {renderActions && <div style={{ marginTop: 4 }}>{renderActions(r.raw, r)}</div>}
              </li>
            );
          })}
        </ul>
      </div>
    );
  }

  const colCount = 7 + (showAlbum ? 1 : 0) + (renderActions ? 1 : 0);
  return (
    <div>
      {toolbar}
      <div className="table-wrap">
        <table className="data compact grouped-work-table">
          <thead>
            <tr>
              <th style={{ minWidth: 240 }}>Категория / Тип / Марка / Вид работ</th>
              {showAlbum && <th>Альбом РД</th>}
              {showPlace && <th>Место</th>}
              <th>Ед.</th>
              <th className="num">План</th>
              <th className="num">Факт</th>
              <th className="num">Остаток</th>
              <th className="num">%</th>
              {renderActions && <th />}
            </tr>
          </thead>
          <tbody>
            {items.map((it) => {
              if (it.type === 'group') {
                const g = it.group;
                return (
                  <tr key={it.key} style={{ background: g.level === 1 ? 'rgba(31,59,87,.07)' : g.level === 2 ? 'rgba(31,59,87,.035)' : undefined, fontWeight: g.level <= 2 ? 650 : 600 }}>
                    <td style={{ paddingLeft: 8 + (g.level - 1) * 16 }}>
                      <button type="button" aria-expanded={it.open} onClick={() => toggle(g.key)}
                        style={{ background: 'none', border: 0, cursor: 'pointer', font: 'inherit', textAlign: 'left', padding: 0 }}>
                        {it.open ? '▾' : '▸'} {g.title}
                        <span className="muted tiny"> ({g.allRows.length})</span>
                      </button>
                    </td>
                    {showAlbum && <td className="muted">—</td>}
                    {showPlace && <td className="muted">—</td>}
                    <td>{g.totals.byUnit.map((u) => u.unit).filter(Boolean).join(', ') || '—'}</td>
                    <td className="num">{g.totals.planText}</td>
                    <td className="num">{g.totals.factText}</td>
                    <td className="num">{g.totals.remainingText}</td>
                    <td className="num">{g.totals.percent != null ? `${nf(g.totals.percent, 1)} %` : '—'}</td>
                    {renderActions && <td />}
                  </tr>
                );
              }
              const r = it.row;
              const place = [r.section, r.locationLabel].filter(Boolean).join(' / ') || '—';
              return (
                <tr key={it.key}>
                  <td style={{ paddingLeft: 24 + 3 * 16 }}>
                    {r.mark !== '—' && <strong style={{ marginRight: 6 }}>{r.mark}</strong>}
                    <span>{r.workType}</span>
                  </td>
                  {showAlbum && <td>{r.album || '—'}</td>}
                  {showPlace && <td>{place}</td>}
                  <td>{r.unit || '—'}</td>
                  <td className="num">{nf(r.plan, 3)}</td>
                  <td className="num">{nf(r.fact, 3)}</td>
                  <td className="num">{nf(r.remaining, 3)}</td>
                  <td className="num"><RowPercent plan={r.plan} fact={r.fact} /></td>
                  {renderActions && <td>{renderActions(r.raw, r)}</td>}
                </tr>
              );
            })}
            {!items.length && <tr><td colSpan={colCount}><Empty>{empty}</Empty></td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}
