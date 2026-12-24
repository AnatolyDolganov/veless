import assert from 'node:assert/strict';
import { test } from 'node:test';
import { canOpenPage, rolePageAccess } from '../src/pageAccess.js';

test('open pages show native screens and closed rules cover detail URLs', () => {
  for (const role of ['manager', 'observer']) {
    assert.equal(canOpenPage(role, { '/headcount': 'menu' }, '/Headcount/'), true);
    assert.equal(canOpenPage(role, { '/reports': 'link' }, '/reports/123'), true);
    assert.equal(canOpenPage(role, { '/reports': 'closed' }, '/Reports/123/'), false);
    assert.equal(canOpenPage(role, {}, '/profile'), true);
    assert.equal(canOpenPage(role, { '/structure': 'link' }, '/structure/albums/42'), true);
    assert.equal(canOpenPage(role, { '/structure': 'closed' }, '/structure/albums/42'), false);
    for (const section of ['works', 'materials', 'rd', 'sketches', 'comments']) {
      assert.equal(canOpenPage(role, { '/structure': 'link' }, `/structure/albums/42/${section}`), true);
      assert.equal(canOpenPage(role, { '/structure': 'closed' }, `/structure/albums/42/${section}`), false);
    }
  }
  assert.equal(canOpenPage('observer', {}, '/headcount'), false);
  assert.equal(canOpenPage('observer', {}, '/structure/albums/42'), false);
  assert.equal(canOpenPage('observer', {}, '/structure/albums/42/works'), false);
  assert.equal(canOpenPage('foreman', {}, '/headcount'), false);
});

test('role editor shows the effective access for defaults and existing rules', () => {
  const foreman = { code: 'foreman', builtin: true, page_modes: {} };
  const manager = { code: 'manager', builtin: true, page_modes: {} };
  const custom = { code: 'observer', builtin: false, page_modes: {} };
  assert.equal(rolePageAccess(foreman, '/daily-report'), 'open');
  assert.equal(rolePageAccess(foreman, '/dashboard'), 'closed');
  assert.equal(rolePageAccess(manager, '/dashboard'), 'open');
  assert.equal(rolePageAccess(manager, 'custom:test'), 'closed');
  assert.equal(rolePageAccess(custom, '/daily-report'), 'closed');
  for (const mode of ['menu', 'link']) {
    assert.equal(rolePageAccess({ ...custom, page_modes: { '/dashboard': mode } }, '/dashboard'), 'open');
  }
  assert.equal(rolePageAccess({ ...manager, page_modes: { '/dashboard': 'closed' } }, '/dashboard'), 'closed');
});
