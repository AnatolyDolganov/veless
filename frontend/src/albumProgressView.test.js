import test from 'node:test';
import assert from 'node:assert/strict';
import { saveSummaryColumns, sourceValues, summaryColumns } from './albumProgressView.js';

test('saved source columns stay hidden and survive changes to the summary layout', () => {
  const original = [
    { source: 'name', title: 'Работы' }, { source: 'excel', title: 'Старая подпись' },
    { source: 'total', title: 'Итого' }, { source: 'web', title: 'Веб' },
  ];
  assert.deepEqual(summaryColumns(original).map((c) => c.source), ['name', 'total']);
  const edited = [{ source: 'name', title: 'Работы' }, { source: 'balance', title: 'Остаток' }];
  const saved = saveSummaryColumns(edited, original);
  assert.deepEqual(summaryColumns(saved), edited);
  assert.deepEqual(saved.slice(2), [original[1], original[3]]);
});

test('details use the correct row and do not infer missing sources', () => {
  const stats = { concrete_fact: 10, concrete_fact_overlap: 2, concrete_fact_web: 4,
    concrete_fact_without_plan: 1, rebar_install: 999 };
  assert.deepEqual(sourceValues({ id: 'concrete_fact' }, stats, false),
    { excel: 10, overlap: 2, web: 4, unplanned: 1 });
  assert.deepEqual(sourceValues({ id: 'work:1', web_only: true, web: 4 }, stats, false),
    { excel: undefined, overlap: undefined, web: 4, unplanned: undefined });
  assert.deepEqual(sourceValues({ id: 'work:2', excel: 3, overlap: 2, web: 4 }, stats, true),
    { excel: 3, overlap: 2, web: 4, unplanned: undefined });
  assert.deepEqual(sourceValues({ id: 'unlinked:1', excel: 5, web: 1 }, stats, true),
    { excel: 5, overlap: undefined, web: 1, unplanned: undefined });
});
