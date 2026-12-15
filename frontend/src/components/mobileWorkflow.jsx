import React, { Children, Fragment, isValidElement, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { useApp } from '../store';
import { useI18n } from '../i18n';

const query = '(max-width: 640px)';
const subscribe = (callback) => {
  const media = window.matchMedia(query);
  media.addEventListener('change', callback);
  return () => media.removeEventListener('change', callback);
};
const matches = () => window.matchMedia(query).matches;

const mobileQuery = '(max-width: 1000px)';
const subscribeMobile = (callback) => {
  const media = window.matchMedia(mobileQuery);
  media.addEventListener('change', callback);
  return () => media.removeEventListener('change', callback);
};
const matchesMobile = () => window.matchMedia(mobileQuery).matches;

export function useMobileScreen() {
  return useSyncExternalStore(subscribeMobile, matchesMobile, () => false);
}

export function useMobileWorkflow() {
  const app = useApp();
  const mobile = useSyncExternalStore(subscribe, matches, () => false);
  return !!app?.can.foreman && mobile;
}

const directions = {
  ru: ['Назад', 'Вперёд'], kk: ['Артқа', 'Алға'], sr: ['Назад', 'Напред'],
  uz: ['Orqaga', 'Oldinga'], tg: ['Ба қафо', 'Ба пеш'], ky: ['Артка', 'Алга'],
};

export function StepNav({ index, length, onStep, disabled, className = '', label, previousTitle, nextTitle }) {
  const { lang, t } = useI18n();
  const [back, next] = directions[lang] || directions.ru;
  if (length < 2) return null;
  return (
    <nav className={`workflow-nav ${className}`} aria-label={label || t('workflow.steps')}>
      <button type="button" className="btn" disabled={disabled || index <= 0} onClick={() => onStep(index - 1)}><span>‹ {back}</span>{previousTitle && <small>{previousTitle}</small>}</button>
      <span className="small muted" aria-live="polite">{index + 1} / {length}</span>
      <button type="button" className="btn primary" disabled={disabled || index >= length - 1} onClick={() => onStep(index + 1)}><span>{next} ›</span>{nextTitle && <small>{nextTitle}</small>}</button>
    </nav>
  );
}

// Explicit groups stay together; fragments and form grids can provide individual steps.
function panels(children, splitGrids, prefix = '') {
  return Children.toArray(children).flatMap((child, index) => {
    const key = `${prefix}/${isValidElement(child) ? child.key ?? index : index}`;
    if (isValidElement(child) && (child.type === Fragment ||
      (splitGrids && child.type === 'div' && !child.props['data-workflow-group'] && child.props.className?.split(' ').includes('grid')))) {
      return panels(child.props.children, splitGrids, key);
    }
    return [{ key, child }];
  });
}

export function ActionSteps({ children, splitGrids = false, final, label, active }) {
  const mobile = useMobileWorkflow();
  const [selected, setSelected] = useState(null);
  const focus = useRef(null);
  const moved = useRef(false);
  const steps = mobile ? panels(children, splitGrids) : [];
  if (mobile && final) steps.push({ key: 'finish', child: final });
  const found = steps.findIndex(({ key }) => key === selected);
  const index = active ?? Math.max(0, found);
  useEffect(() => {
    if (moved.current) {
      focus.current?.focus({ preventScroll: true });
      moved.current = false;
    }
  }, [selected]);
  if (!mobile) return children;
  return (
    <div className="workflow-pages">
      <div ref={focus} tabIndex={-1} role="group" aria-label={label} className="workflow-panel">
        {steps.map(({ key, child }, i) => <div key={key} hidden={i !== index}>{child}</div>)}
      </div>
      {active === undefined && <StepNav index={index} length={steps.length} label={label} onStep={(i) => {
        moved.current = true;
        setSelected(steps[i].key);
      }} />}
    </div>
  );
}

export function RecordPages({ items, itemKey = (item) => item.id, render, label, list = false }) {
  const mobile = useMobileWorkflow();
  const [selected, setSelected] = useState(0);
  if (!mobile || list) return items.map(render);
  const index = Math.min(selected, Math.max(0, items.length - 1));
  return (
    <div className="workflow-records">
      {items.length > 0 && <div key={itemKey(items[index])}>{render(items[index], index)}</div>}
      <StepNav index={index} length={items.length} onStep={setSelected} label={label} />
    </div>
  );
}
