import React, { useState } from 'react';
import { useCatalogText } from '../catalogTranslations';
import { rankWorkChoices } from '../workPicker';
import { Input } from './ui';

export function MobileWorkPicker({ entries = [], albumId, scopeId, value, currentLabel, recentIds = [], onSelect }) {
  const localize = useCatalogText();
  const nameOf = (item) => localize('work', item.id, item.name);
  const unitOf = (item) => localize('unit', item.unit_id, item.unit) || item.unit || '';
  const [query, setQuery] = useState('');
  const [showAll, setShowAll] = useState(false);
  const [changing, setChanging] = useState(false);

  const selected = entries.find((item) => String(item.id) === String(value));
  if (value && !changing) {
    return (
      <div className="mobile-work-picker">
        <div className="field"><span>Вид работ</span></div>
        <div className="mobile-selected-work">
          <div className="mobile-selected-work-text">
            <b>{selected ? nameOf(selected) : (currentLabel || `Работа #${value}`)}</b>
            {(selected?.code || selected?.unit || currentLabel) && (
              <small className="muted">
                {[selected?.code, unitOf(selected)].filter(Boolean).join(' · ')}
              </small>
            )}
          </div>
          <button type="button" className="btn sm ghost" onClick={() => setChanging(true)}>Изменить</button>
        </div>
      </div>
    );
  }

  const result = rankWorkChoices(entries, {
    query, albumId, scopeId, recentIds, labelOf: nameOf, limit: showAll ? 24 : 4,
  });
  const tagsOf = (item) => {
    if (scopeId && item.scopes?.some((s) => Number(s.construction_id) === Number(scopeId))) return 'Для этой конструкции';
    if (Number(albumId) > 0 && item.album_ids?.includes(Number(albumId))) return 'Из плана альбома';
    if (item.on_site) return 'На объекте';
    if (recentIds.some((id) => Number(id) === Number(item.id))) return 'Вы уже делали';
    return '';
  };

  return (
    <div className="mobile-work-picker">
      <div className="field mobile-work-search">
        <span>Вид работ *</span>
        <Input type="search" inputMode="search" autoComplete="off" value={query}
          placeholder="Название работы или код…"
          onChange={(e) => { setQuery(e.target.value); setShowAll(false); }} />
      </div>
      {!query.trim() && result.prioritizedCount > 0 && (
        <div className="tiny muted mobile-picker-hint">Сначала — работы для вашего места и недавние позиции</div>
      )}
      <div className="mobile-work-options" role="listbox" aria-label="Выбор вида работ">
        {result.items.map((item) => {
          const tag = tagsOf(item);
          return (
            <button key={item.id} type="button" className="mobile-work-option" role="option" aria-selected={String(item.id) === String(value)}
              onClick={() => { onSelect(item); setQuery(''); setChanging(false); setShowAll(false); }}>
              <span className="mobile-work-option-name">{nameOf(item)}{item.code ? ` · ${item.code}` : ''}</span>
              <span className="mobile-work-option-meta">
                {tag && <em>{tag}</em>}
                {item.unit && <span>{unitOf(item)}</span>}
              </span>
            </button>
          );
        })}
      </div>
      {!result.total && <div className="notice small">По запросу ничего не найдено. Проверьте текст или введите работу вручную.</div>}
      {result.hiddenCount > 0 && (
        <button type="button" className="btn ghost block sm mobile-show-more" onClick={() => setShowAll(true)}>
          {showAll ? 'Уточните запрос в строке поиска' : `Показать ещё (${result.hiddenCount})`}
        </button>
      )}
      {showAll && (
        <button type="button" className="btn ghost block sm mobile-show-more" onClick={() => setShowAll(false)}>Свернуть список</button>
      )}
      {value && (
        <button type="button" className="btn ghost block sm mobile-show-more" onClick={() => setChanging(false)}>Оставить текущую работу</button>
      )}
    </div>
  );
}
