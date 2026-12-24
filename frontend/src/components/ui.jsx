/* Библиотека интерфейсных примитивов (без сторонних UI-библиотек). */
import React, { useEffect, useId, useRef } from 'react';
import { useToast } from '../store';
import { useI18n } from '../i18n';
import { ActionSteps, RecordPages, useMobileWorkflow } from './mobileWorkflow';

export const cx = (...xs) => xs.filter(Boolean).join(' ');

/* --- карточка ------------------------------------------------------------ */
export function Card({ title, subtitle, right, children, flat, className, detail }) {
  return (
    <section className={cx('card', flat && 'flat', className)}>
      {(title || right) && (
        <header className="spread" style={{ marginBottom: 10 }}>
          <div>
            {title && <h3 style={{ margin: 0 }}>{title}</h3>}
            {subtitle && <div className="muted small">{subtitle}</div>}
          </div>
          {right && <div className="btn-row">{right}</div>}
        </header>
      )}
      {children}
      {detail && <div className="detailed muted small" style={{ marginTop: 8 }}>{detail}</div>}
    </section>
  );
}

/* --- кнопки -------------------------------------------------------------- */
export function Btn({ kind, sm, block, icon, busy, children, ...rest }) {
  return (
    <button type="button" className={cx('btn', kind, sm && 'sm', block && 'block')}
      {...rest} disabled={rest.disabled || busy}>
      {busy ? <span className="spinner" /> : icon && <span aria-hidden="true">{icon}</span>}
      {children}
    </button>
  );
}

/* --- поля ---------------------------------------------------------------- */
export function Field({ label, hint, children, className }) {
  return (
    <label className={cx('field', className)}>
      {label && <span>{label}</span>}
      {children}
      {hint && <em className="tiny muted" style={{ display: 'block', fontStyle: 'normal' }}>{hint}</em>}
    </label>
  );
}

export const Input = (props) => <input type="text" {...props} />;
export const Num = ({ step, ...p }) => <input type="number" step={step ?? 'any'} inputMode="decimal" {...p} />;
export const DateInput = (p) => <input type="date" {...p} />;
export const TimeInput = (p) => <input type="time" {...p} />;
export const Area = (p) => <textarea {...p} />;

/* Список можно задать либо массивом `options`, либо детьми (<option>…) — поддерживаем оба способа. */
export function Select({ options, placeholder, valueKey = 'id', titleKey = 'title', children, ...p }) {
  return (
    <select {...p}>
      {placeholder !== undefined && <option value="">{placeholder}</option>}
      {(options || []).map((o) => {
        const v = typeof o === 'object' ? o[valueKey] : o;
        const t = typeof o === 'object' ? (o[titleKey] ?? o.name ?? o.title ?? v) : o;
        return <option key={String(v)} value={v}>{t}</option>;
      })}
      {children}
    </select>
  );
}

export function Check({ label, children, ...p }) {
  return (
    <label className="check">
      <input type="checkbox" {...p} />
      <span>{label || children}</span>
    </label>
  );
}

/* --- индикаторы ---------------------------------------------------------- */
export function Badge({ kind, children }) {
  return <span className={cx('badge', kind)}>{children}</span>;
}

export function Kpi({ label, value, sub, kind, extra }) {
  return (
    <div className={cx('kpi', kind, extra && 'kpi-extra')}>
      <div className="label">{label}</div>
      <div className="value">{value}</div>
      {sub && <div className="sub">{sub}</div>}
    </div>
  );
}

export function Bar({ value, kind }) {
  const v = Math.max(0, Math.min(100, Number(value) || 0));
  return <div className={cx('bar', kind)} title={`${v.toFixed(1)} %`}><i style={{ width: `${v}%` }} /></div>;
}

export const Loading = ({ text }) => {
  const { t } = useI18n();
  return <div className="loading"><span className="spinner" /> <span className="muted">{text === undefined ? t('common.loading') : text}</span></div>;
};

export const Empty = ({ children }) => {
  const { t } = useI18n();
  return <div className="empty">{children === undefined ? t('common.empty') : children}</div>;
};

export function Notice({ kind, title, children }) {
  return (
    <div className={cx('notice', kind)}>
      {title && <b>{title} </b>}
      {children}
    </div>
  );
}

/* --- таблица ------------------------------------------------------------- */
export function Table({ columns, rows, rowKey = 'id', onRow, foot, compact, empty, className, total, mobileList = false, renderExpanded, rowTriggerInCells = false }) {
  const { t } = useI18n();
  const cols = (columns || []).filter((c) => !c.hidden);
  const items = rows || [];
  const mobile = useMobileWorkflow();
  if (mobile) {
    const visible = cols.filter((c) => !c.cls?.split(' ').includes('detailed'));
    const itemKey = (r, i) => typeof rowKey === 'function' ? rowKey(r) : (r[rowKey] ?? i);
    const render = (r, i) => {
      const cells = visible.map((c) => (
        <div key={c.key} className={cx((mobileList ? c.mobileFull ?? !c.title : !c.title) && 'workflow-full', mobileList && c.mobileClass)}>
          {c.title && <div className="tiny muted">{c.title}</div>}
          {c.render ? c.render(r, i) : (r[c.key] ?? '—')}
        </div>
      ));
      return <>
        {onRow && !rowTriggerInCells && <Btn onClick={() => onRow(r)}>{t('common.open')}</Btn>}
        {!mobileList && cells.length > 8 ? <ActionSteps>
          <div key="first" className="workflow-cells">{cells.slice(0, 7)}</div>
          <div key="rest" className="workflow-cells">{cells.slice(7)}</div>
        </ActionSteps> : <div className="workflow-cells" onClick={rowTriggerInCells && onRow ? () => onRow(r) : undefined}>{cells}</div>}
        {renderExpanded?.(r, i)}
      </>;
    };
    return (
      <div>
        {items.length ? (mobileList ? (
          <ul className="daily-record-list">
            {items.map((r, i) => <li key={itemKey(r, i)}>{render(r, i)}</li>)}
          </ul>
        ) : <RecordPages items={items} itemKey={itemKey} render={render} />) : <Empty>{empty}</Empty>}
        {total && <div className="tiny muted">{visible.filter((c) => total[c.key] !== undefined)
          .map((c) => total[c.key]).join(' · ')}</div>}
      </div>
    );
  }
  return (
    <div className={cx('table-wrap', className)}>
      <table className={cx('data', compact && 'compact')}>
        <thead>
          <tr>
            {cols.map((c) => (
              <th key={c.key} className={cx(c.num && 'num', c.cls)} style={c.style}>
                {c.sortable ? (c.title) : c.title}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {items.map((r, i) => {
            const expanded = renderExpanded?.(r, i);
            return (
            <React.Fragment key={typeof rowKey === 'function' ? rowKey(r) : (r[rowKey] ?? i)}>
            <tr
              className={cx(onRow && 'clickable', r.__cls)}
              onClick={onRow ? () => onRow(r) : undefined}>
              {cols.map((c) => (
                <td key={c.key} className={cx(c.num && 'num', c.cls)} style={c.style}>
                  {c.render ? c.render(r, i) : (r[c.key] ?? '—')}
                </td>
              ))}
            </tr>
            {expanded && <tr><td colSpan={cols.length}>{expanded}</td></tr>}
            </React.Fragment>
          ); })}
          {!items.length && (
            <tr><td colSpan={cols.length}><Empty>{empty}</Empty></td></tr>
          )}
        </tbody>
        {(foot || total) && (
          <tfoot>
            <tr>
              {cols.map((c, idx) => (
                <td key={c.key} className={cx(c.num && 'num')}>
                  {total && total[c.key] !== undefined ? total[c.key] : (foot ? foot(c, idx) : '')}
                </td>
              ))}
            </tr>
          </tfoot>
        )}
      </table>
    </div>
  );
}

/* --- вкладки ------------------------------------------------------------- */
export function Tabs({ items, value, onChange }) {
  return (
    <div className="tabs">
      {items.map((it) => (
        <button key={it.id} type="button" className={cx(value === it.id && 'active')}
          onClick={() => onChange(it.id)}>
          {it.title}{it.count !== undefined && it.count !== null ? ` (${it.count})` : ''}
        </button>
      ))}
    </div>
  );
}

/* --- модальное окно ------------------------------------------------------ */
export function Modal({ open, title, onClose, children, footer, wide, narrow, steps = false, mobileScroll = false, closeLabel }) {
  const { t } = useI18n();
  const mobile = useMobileWorkflow();
  const scroll = mobile && mobileScroll;
  const workflow = mobile && (steps || scroll);
  const titleId = useId();
  const dialogRef = useRef(null);
  useEffect(() => {
    if (!open || !workflow) return undefined;
    const dialog = dialogRef.current;
    const previous = document.activeElement;
    dialog.focus({ preventScroll: true });
    const trap = (e) => {
      if (e.key !== 'Tab' || dialog !== [...document.querySelectorAll('[role="dialog"]')].at(-1)) return;
      const controls = [...dialog.querySelectorAll('button, input, select, textarea, a[href], [tabindex="0"]')]
        .filter((control) => !control.disabled && control.getClientRects().length);
      if (!controls.length) { e.preventDefault(); return; }
      const first = controls[0];
      const last = controls.at(-1);
      if (!dialog.contains(document.activeElement) || (e.shiftKey
        ? document.activeElement === first || document.activeElement === dialog
        : document.activeElement === last)) {
        e.preventDefault();
        (e.shiftKey ? last : first).focus();
      }
    };
    window.addEventListener('keydown', trap);
    return () => {
      window.removeEventListener('keydown', trap);
      if (previous?.isConnected) previous.focus({ preventScroll: true });
    };
  }, [open, workflow]);
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === 'Escape' && dialogRef.current === [...document.querySelectorAll('[role="dialog"]')].at(-1)) onClose?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className={cx("modal-backdrop", scroll && "daily-modal-backdrop")} onMouseDown={(e) => { if (e.target === e.currentTarget) onClose && onClose(); }}>
      <div className={cx('modal', wide && 'wide', narrow && 'narrow', workflow && 'workflow-modal')} ref={dialogRef} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={workflow ? -1 : undefined}>
        <header>
          <h2 id={titleId}>{title}</h2>
          <button type="button" className="btn sm ghost x" onClick={onClose} aria-label={closeLabel === undefined ? t('common.close') : closeLabel}>✕</button>
        </header>
        <div className="body">{workflow && !scroll
          ? <ActionSteps splitGrids final={footer && <div className="btn-row">{footer}</div>}>{children}</ActionSteps>
          : children}</div>
        {(!workflow || scroll) && footer && <footer>{footer}</footer>}
      </div>
    </div>
  );
}

/* --- тосты --------------------------------------------------------------- */
export function Toasts() {
  const { items, drop } = useToast() || { items: [], drop: () => {} };
  if (!items.length) return null;
  return (
    <div className="toasts" role="status" aria-live="polite">
      {items.map((t) => (
        <div key={t.id} className={cx('toast', t.kind)} onClick={() => drop(t.id)}>{t.text}</div>
      ))}
    </div>
  );
}

/* --- шапка страницы ------------------------------------------------------ */
export function PageHeader({ title, subtitle, children, right }) {
  return (
    <div className="spread" style={{ marginBottom: 12, flexWrap: 'wrap', gap: 8 }}>
      <div>
        <h1 style={{ margin: 0 }}>{title}</h1>
        {subtitle && <div className="muted small">{subtitle}</div>}
      </div>
      <div className="btn-row">{right || children}</div>
    </div>
  );
}

/* --- пагинация ----------------------------------------------------------- */
export function Pager({ page, pages, total, onPage }) {
  const { t } = useI18n();
  if (!pages || pages <= 1) return total ? <div className="muted tiny">{t('common.totalCount', { count: total })}</div> : null;
  return (
    <div className="row" style={{ gap: 8, marginTop: 8, alignItems: 'center' }}>
      <Btn sm disabled={page <= 1} onClick={() => onPage(page - 1)}>←</Btn>
      <span className="small muted">{t('common.page', { page, pages })}{total ? ` · ${t('common.pagerTotal', { count: total })}` : ''}</span>
      <Btn sm disabled={page >= pages} onClick={() => onPage(page + 1)}>→</Btn>
    </div>
  );
}
