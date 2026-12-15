import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('a busy button stays disabled even when its validation permits saving', async () => {
  const vite = await createServer({
    configFile: false,
    appType: 'custom',
    server: { middlewareMode: true },
    logLevel: 'silent',
  });
  try {
    const { Btn } = await vite.ssrLoadModule('/src/components/ui.jsx');
    const busy = renderToStaticMarkup(React.createElement(Btn, { busy: true, disabled: false }, 'Save'));
    const invalid = renderToStaticMarkup(React.createElement(Btn, { busy: false, disabled: true }, 'Save'));
    const ready = renderToStaticMarkup(React.createElement(Btn, { busy: false, disabled: false }, 'Save'));
    assert.match(busy, /<button[^>]*\sdisabled=""/);
    assert.match(invalid, /<button[^>]*\sdisabled=""/);
    assert.doesNotMatch(ready, /<button[^>]*\sdisabled/);
  } finally {
    await vite.close();
  }
});
