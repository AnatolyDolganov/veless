import assert from 'node:assert/strict';
import { test } from 'node:test';
import { rankWorkChoices } from '../src/workPicker.js';

const entries = [
  { id: 1, name: 'Общая отделка', code: 'O1', album_ids: [], scopes: [], on_site: false },
  { id: 2, name: 'Бетонирование колонн', code: 'B2', album_ids: [10], scopes: [{ album_id: 10, construction_id: 7 }], on_site: true },
  { id: 3, name: 'Армирование каркаса', code: 'A3', album_ids: [10], scopes: [], on_site: true },
  { id: 4, name: 'Монтаж опалубки', code: 'M4', album_ids: [], scopes: [], on_site: true },
  { id: 5, name: 'Земляные работы общие', code: 'Z5', album_ids: [], scopes: [], on_site: false },
  { id: 6, name: 'Кровля мембранная', code: 'K6', album_ids: [], scopes: [], on_site: false },
];

test('mobile work picker puts construction, album and site works before global catalog', () => {
  const r = rankWorkChoices(entries, { albumId: 10, scopeId: 7, limit: 4 });
  assert.deepEqual(r.items.slice(0, 3).map((x) => x.id), [2, 3, 4]);
  assert.ok(r.items.slice(0, 3).every((x) => x.album_ids.length || x.on_site));
  assert.equal(r.hiddenCount, 2);
});

test('recent work ids boost relevant entries and search matches every group', () => {
  const r = rankWorkChoices(entries, { albumId: 10, scopeId: 7, recentIds: [6], limit: 6 });
  assert.equal(r.items[0].id, 2);
  assert.ok(r.items.findIndex((x) => x.id === 6) < r.items.findIndex((x) => x.id === 5));
  const searched = rankWorkChoices(entries, { query: 'мембран', limit: 4 });
  assert.deepEqual(searched.items.map((x) => x.id), [6]);
  assert.equal(searched.hiddenCount, 0);
});
