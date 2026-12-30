import { strict as assert } from 'node:assert';
import { test } from 'node:test';
import {
  normalizeWorkRow, normalizeWorkRows, buildWorkGroups, groupTotals,
  allGroupKeys, flattenVisibleGroups, summarizeByCategoryAndUnit,
} from './groupedWorkRows.js';

test('normalizeWorkRow handles rd_work (string construction/type) and boq (object construction)', () => {
  const rd = normalizeWorkRow({
    work_item_id: 7, work_type_id: 10, work_type: 'Бетонирование', unit: 'м³',
    rd_volume: 100, actual: 40, construction: 'Бм2.10', construction_id: 5,
    construction_type: 'Балка', family_key: 'Бм2', work_type_category: 'Бетонные работы',
  });
  assert.equal(rd.mark, 'Бм2.10');
  assert.equal(rd.typeName, 'Балка');
  assert.equal(rd.plan, 100);
  assert.equal(rd.fact, 40);
  assert.equal(rd.workItemId, 7);
  assert.equal(rd.hasConstruction, true);

  const boq = normalizeWorkRow({
    id: 8, work_type_id: 11, work_type: 'Армирование', unit: 'кг',
    planned_volume: 500, fact_volume: 200,
    construction: { id: 9, designation: 'Км1.1' },
    construction_type: 'Колонна', family_key: 'Км1', origin: 'excel',
  }, { 11: { category_name: 'Армирование', category_id: 3 } });
  assert.equal(boq.mark, 'Км1.1');
  assert.equal(boq.constructionId, 9);
  assert.equal(boq.categoryName, 'Армирование');
  assert.equal(boq.plan, 500);
  assert.equal(boq.fact, 200);
  assert.equal(boq.workItemId, 8);
});

test('groupTotals never sums different units into one number and uses weighted percent', () => {
  const totals = groupTotals([
    { unit: 'м³', plan: 100, fact: 80 },
    { unit: 'м³', plan: 300, fact: 30 },
    { unit: 'кг', plan: 2000, fact: 1000 },
  ]);
  assert.equal(totals.byUnit.length, 2);
  assert.equal(totals.singleUnit, false);
  assert.equal(totals.percent, null);
  const m3 = totals.byUnit.find((t) => t.unit === 'м³');
  assert.equal(m3.plan, 400);
  assert.equal(m3.fact, 110);
  assert.equal(Math.round(m3.percent * 10) / 10, 27.5); // 110/400, а не среднее (80+10)/2
  assert.ok(!Object.hasOwn(totals, 'total'), 'cross-unit numeric total must not exist');
  assert.ok(totals.planText.includes('м³') && totals.planText.includes('кг'));

  const single = groupTotals([{ unit: 'м²', plan: 10, fact: 5 }, { unit: 'м²', plan: 30, fact: 15 }]);
  assert.equal(single.percent, 50);
});

test('buildWorkGroups builds category -> type -> family and place branch after construction', () => {
  const groups = buildWorkGroups([
    { work_type: 'Бетонирование', unit: 'м³', rd_volume: 10, actual: 5, construction: 'Бм2.10', construction_type: 'Балка', family_key: 'Бм2', work_type_category: 'Бетонные работы' },
    { work_type: 'Бетонирование', unit: 'м³', rd_volume: 20, actual: 0, construction: 'Бм2.2', construction_type: 'Балка', family_key: 'Бм2', work_type_category: 'Бетонные работы' },
    { work_type: 'Уход за бетоном', unit: 'м²', rd_volume: 50, actual: 50, location_label: 'Помещение 12', work_type_category: 'Уход за бетоном' },
    { work_type: 'Гидроизоляция', unit: 'м²', rd_volume: 30, actual: 10, location_label: null, work_type_category: 'Подготовка' },
    { work_type: 'Монтаж арматуры', unit: 'кг', rd_volume: 700, actual: 100, location_label: 'Участок А', work_type_category: 'Армирование' },
  ]);
  assert.equal(groups.length, 2); // категория + «По месту»
  assert.equal(groups[0].title, 'Бетонные работы');
  assert.equal(groups[0].groups[0].title, 'Балка');
  assert.equal(groups[0].groups[0].groups[0].title, 'Бм2');
  assert.equal(groups[0].groups[0].groups[0].allRows.length, 2);
  assert.equal(groups[0].totals.percent, 16.7); // 5 / 30 * 100

  const places = groups[1];
  assert.equal(places.title, 'По месту (без конструкции)');
  const titles = places.groups.map((g) => g.title).sort();
  assert.deepEqual(titles, ['Место не указано', 'Помещение 12', 'Участок А'].sort());
  const yard = places.groups.find((g) => g.title === 'Участок А');
  assert.equal(yard.groups[0].title, 'Без указания марки');

  const allKeys = allGroupKeys(groups);
  const flat = flattenVisibleGroups(groups, new Set(allKeys));
  assert.equal(flat.filter((x) => x.type === 'row').length, 5);
  const rootOnly = flattenVisibleGroups(groups, new Set([groups[0].key]));
  assert.equal(rootOnly.length, 3); // открытая категория, её свёрнутый тип, свёрнутая ветка «По месту»
  assert.equal(rootOnly.filter((x) => x.type === 'row').length, 0);
});

test('summarizeByCategoryAndUnit separates units inside same category', () => {
  const kpi = summarizeByCategoryAndUnit([
    { work_type: 'A', work_type_category: 'Подготовка', unit: 'м³', rd_volume: 10, actual: 5 },
    { work_type: 'B', work_type_category: 'Подготовка', unit: 'м²', rd_volume: 20, actual: 10 },
  ]);
  assert.equal(kpi.length, 2);
});
