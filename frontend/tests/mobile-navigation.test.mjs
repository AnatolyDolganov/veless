import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mobileNavigation } from '../src/mobileNavigation.js';

const items = (...paths) => paths.map((to) => ({ to }));
const paths = (groups, options) => mobileNavigation(groups, options).map((item) => item.to);

test('foremen can open the tree without losing their existing mobile links', () => {
  for (const work of [
    ['/daily-report', '/facts', '/reports'],
    ['/daily-report', '/facts', '/shop/my-day', '/reports'],
  ]) {
    const groups = [{ items: items(...work) }, { items: items('/structure') }];
    assert.deepEqual(paths(groups, { foreman: true, hasCustomPages: false }), [...work, '/structure']);
  }
});

test('respects filtered access and does not duplicate the tree', () => {
  assert.deepEqual(paths([{ items: items('/daily-report') }], { foreman: true, hasCustomPages: false }), ['/daily-report']);
  assert.deepEqual(paths([{ items: items('/structure') }], { foreman: true, hasCustomPages: false }), ['/structure']);
  const groups = [{ items: items('/daily-report', '/facts', '/shop/my-day', '/reports') }, { items: items('/structure') }];
  assert.deepEqual(paths(groups, { foreman: true, hasCustomPages: true }),
    ['/daily-report', '/facts', '/shop/my-day', '/structure']);
  assert.deepEqual(paths(groups, { foreman: false, hasCustomPages: false }),
    ['/daily-report', '/facts', '/shop/my-day', '/reports']);
});
