import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mobileNavigation } from '../src/mobileNavigation.js';

const items = (...paths) => paths.map((to) => ({ to }));
const paths = (groups, options) => mobileNavigation(groups, options).map((item) => item.to);

test('foremen get at most 3 bottom links (+ Profile), without forced extra tree icon', () => {
  for (const work of [
    ['/daily-report', '/facts', '/reports'],
    ['/daily-report', '/facts', '/shop/my-day', '/reports'],
  ]) {
    const groups = [{ items: items(...work) }, { items: items('/structure') }];
    const result = paths(groups, { foreman: true, hasCustomPages: false });
    assert.equal(result.length, 3);
    assert.equal(result[0], '/daily-report');
    assert.ok(!result.includes('/structure'));
  }
});

test('mobile links respect access, custom pages reserve a slot and never duplicate', () => {
  assert.deepEqual(paths([{ items: items('/daily-report') }], { foreman: true, hasCustomPages: false }), ['/daily-report']);
  assert.deepEqual(paths([{ items: items('/structure') }], { foreman: true, hasCustomPages: false }), ['/structure']);
  const groups = [{ items: items('/daily-report', '/facts', '/shop/my-day', '/reports') }, { items: items('/structure') }];
  assert.deepEqual(paths(groups, { foreman: true, hasCustomPages: true }),
    ['/daily-report', '/shop/my-day']);
  assert.deepEqual(paths(groups, { foreman: false, hasCustomPages: false }),
    ['/daily-report', '/facts', '/shop/my-day']);
});
