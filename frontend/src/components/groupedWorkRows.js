/**
 * Чистая логика группировки и подытогов работ для GroupedWorkTable.
 * Без JSX — тестируется напрямую через `node --test`.
 */

function num(v, fallback = 0) {
  const n = Number(v);
  return Number.isFinite(n) ? n : fallback;
}

export function normalizeWorkRow(row, categoryByWorkType) {
  const hasRdVolume = row.rd_volume !== undefined;
  const rawConstruction = row.construction;
  const mark = typeof rawConstruction === 'object' && rawConstruction !== null
    ? (rawConstruction.designation || rawConstruction.name || null)
    : (rawConstruction || row.mark || null);
  const constructionId = row.construction_id
    ?? (typeof rawConstruction === 'object' && rawConstruction ? rawConstruction.id : null)
    ?? null;

  const rawType = row.construction_type;
  const typeName = typeof rawType === 'object' && rawType !== null
    ? rawType.name
    : (rawType || null);
  const constructionTypeId = row.construction_type_id
    ?? (typeof rawType === 'object' && rawType ? rawType.id : null)
    ?? null;

  const catEntry = categoryByWorkType && row.work_type_id != null
    ? categoryByWorkType[row.work_type_id] : null;
  const catFromMap = typeof catEntry === 'string' ? catEntry : catEntry?.category_name;
  const categoryId = row.work_type_category_id ?? catEntry?.category_id ?? null;
  const categoryName = row.work_type_category || catFromMap || 'Без категории';

  const plan = num(hasRdVolume ? row.rd_volume : (row.planned_volume ?? row.plan));
  const fact = num(row.actual !== undefined ? row.actual : (row.fact_volume ?? row.fact));
  const unit = row.unit || '';

  return {
    key: `${row.work_item_id ?? row.id ?? 'row'}-${row.work_type_id ?? ''}-${constructionId ?? 'x'}-${unit}`,
    id: row.id ?? row.work_item_id ?? null,
    workItemId: row.work_item_id ?? (hasRdVolume ? null : row.id ?? null),
    workTypeId: row.work_type_id ?? null,
    workType: row.work_type || '—',
    unit,
    categoryId,
    categoryName,
    constructionId,
    typeId: constructionTypeId,
    typeName: typeName || 'Без типа',
    familyKey: row.family_key || mark || 'Без марки',
    mark: mark || '—',
    hasConstruction: constructionId != null || !!mark,
    plan,
    fact,
    remaining: row.remaining != null ? num(row.remaining) : plan - fact,
    locationId: row.location_id ?? null,
    locationLabel: row.location_label || null,
    sectionId: row.section_id ?? null,
    section: row.section || null,
    albumId: row.album_id ?? null,
    album: row.album || null,
    origin: row.origin || null,
    readOnly: !!row.read_only,
    raw: row,
  };
}

export function normalizeWorkRows(rows, categoryByWorkType) {
  return (rows || []).map((r) => normalizeWorkRow(r, categoryByWorkType));
}

function fmtNum(v) {
  return Number(v || 0).toLocaleString('ru-RU', { maximumFractionDigits: 2 });
}

/** Подытоги группы: суммируем строго раздельно по каждой единице измерения. */
export function groupTotals(rows) {
  const byUnit = {};
  (rows || []).forEach((r) => {
    const u = r.unit || '';
    if (!byUnit[u]) byUnit[u] = { unit: u, plan: 0, fact: 0, remaining: 0 };
    byUnit[u].plan += num(r.plan);
    byUnit[u].fact += num(r.fact);
  });
  const list = Object.values(byUnit).sort((a, b) => a.unit.localeCompare(b.unit, 'ru'));
  list.forEach((t) => {
    t.remaining = t.plan - t.fact;
    t.percent = t.plan > 0 ? Math.round((t.fact / t.plan) * 1000) / 10 : null;
  });
  const singleUnit = list.length === 1 ? list[0] : null;
  const suffix = (t) => (t.unit ? ` ${t.unit}` : '');
  return {
    byUnit: list,
    singleUnit: !!singleUnit,
    planText: list.map((t) => `${fmtNum(t.plan)}${suffix(t)}`).join(' · ') || '—',
    factText: list.map((t) => `${fmtNum(t.fact)}${suffix(t)}`).join(' · ') || '—',
    remainingText: list.map((t) => `${fmtNum(t.remaining)}${suffix(t)}`).join(' · ') || '—',
    percent: singleUnit ? singleUnit.percent : null,
  };
}

function makeGroup(key, title, level, extra = {}) {
  return { type: 'group', key, title, level, groups: [], rows: [], allRows: [], ...extra };
}

function finalizeGroup(g) {
  g.groups.sort((a, b) => a.title.localeCompare(b.title, 'ru'));
  const childRows = g.groups.flatMap((sub) => { finalizeGroup(sub); return sub.allRows; });
  g.allRows = [...childRows, ...(g.rows || [])];
  g.totals = groupTotals(g.allRows);
  g.isLeafGroup = (g.groups || []).length === 0;
  return g;
}

export function isRebarRow(row) {
  return /рматур/i.test(row.categoryName || '') || /рматур/i.test(row.workType || '');
}

/**
 * Дерево групп:
 * - с конструкцией: Категория работ → Тип конструкции → Семейство марки → строки;
 * - без конструкции: «По месту (без конструкции)» → Место → Вид работ (для арматуры — «Без указания марки»).
 */
export function buildWorkGroups(rows) {
  const normalized = Array.isArray(rows) && rows[0] && rows[0].raw ? rows : normalizeWorkRows(rows);
  const catMap = new Map();
  const noConstruction = [];

  normalized.forEach((r) => {
    if (r.hasConstruction) {
      if (!catMap.has(r.categoryName)) {
        catMap.set(r.categoryName, makeGroup(`cat:${r.categoryName}`, r.categoryName, 1, { kind: 'category' }));
      }
      const cat = catMap.get(r.categoryName);
      let type = cat.groups.find((g) => g.title === r.typeName);
      if (!type) {
        type = makeGroup(`${cat.key}|type:${r.typeName}`, r.typeName, 2, { kind: 'type' });
        cat.groups.push(type);
      }
      let fam = type.groups.find((g) => g.title === r.familyKey);
      if (!fam) {
        fam = makeGroup(`${type.key}|fam:${r.familyKey}`, r.familyKey, 3, { kind: 'family' });
        type.groups.push(fam);
      }
      fam.rows.push(r);
    } else {
      noConstruction.push(r);
    }
  });

  const top = Array.from(catMap.values()).map((cat) => {
    cat.groups.forEach((t) => t.groups.forEach((f) => { f.rows.sort((a, b) => a.mark.localeCompare(b.mark, 'ru')); finalizeGroup(f); }));
    return finalizeGroup(cat);
  });

  if (noConstruction.length) {
    const placeRoot = makeGroup('place:root', 'По месту (без конструкции)', 1, { kind: 'places' });
    noConstruction.forEach((r) => {
      const locTitle = r.locationLabel || 'Место не указано';
      let loc = placeRoot.groups.find((g) => g.title === locTitle);
      if (!loc) {
        loc = makeGroup(`${placeRoot.key}|loc:${locTitle}`, locTitle, 2, { kind: 'place' });
        placeRoot.groups.push(loc);
      }
      const wtTitle = isRebarRow(r) ? 'Без указания марки' : r.workType;
      let wt = loc.groups.find((g) => g.title === wtTitle);
      if (!wt) {
        wt = makeGroup(`${loc.key}|wt:${wtTitle}`, wtTitle, 3, { kind: 'workType' });
        loc.groups.push(wt);
      }
      wt.rows.push(r);
    });
    placeRoot.groups.forEach((loc) => {
      loc.groups.forEach((wt) => finalizeGroup(wt));
      finalizeGroup(loc);
    });
    top.push(finalizeGroup(placeRoot));
  }
  return top;
}

export function allGroupKeys(groups) {
  const out = [];
  const walk = (list) => list.forEach((g) => {
    out.push(g.key);
    walk(g.groups || []);
  });
  walk(groups || []);
  return out;
}

/** Плоский список видимых строк с учётом раскрытых ключей групп. */
export function flattenVisibleGroups(groups, expandedKeys) {
  const expanded = expandedKeys instanceof Set ? expandedKeys : new Set(expandedKeys || allGroupKeys(groups));
  const out = [];
  const walk = (g) => {
    const isOpen = expanded.has(g.key);
    out.push({ type: 'group', key: g.key, group: g, open: isOpen });
    if (!isOpen) return;
    (g.groups || []).forEach(walk);
    (g.rows || []).forEach((r) => out.push({ type: 'row', key: `${g.key}|${r.key}`, row: r, group: g }));
  };
  (groups || []).forEach(walk);
  return out;
}

/** KPI по парам (категория работ, единица измерения) — разные единицы не смешиваются. */
export function summarizeByCategoryAndUnit(rows) {
  const map = new Map();
  (rows || []).forEach((n) => {
    const r = n.raw ? n : normalizeWorkRow(n);
    const key = `${r.categoryName}|${r.unit}`;
    if (!map.has(key)) map.set(key, { key, categoryName: r.categoryName, unit: r.unit, plan: 0, fact: 0 });
    const acc = map.get(key);
    acc.plan += r.plan;
    acc.fact += r.fact;
  });
  return Array.from(map.values()).map((k) => ({
    ...k,
    remaining: k.plan - k.fact,
    percent: k.plan > 0 ? Math.round((k.fact / k.plan) * 1000) / 10 : null,
  })).sort((a, b) => a.categoryName.localeCompare(b.categoryName, 'ru') || a.unit.localeCompare(b.unit, 'ru'));
}
