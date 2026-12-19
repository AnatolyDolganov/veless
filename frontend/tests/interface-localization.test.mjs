import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import translations from '../src/interfaceLocale.json' with { type: 'json' };

const languages = ['ru', 'sr', 'kk', 'uz', 'tg', 'ky'];

test('interface messages exist in all languages and preserve interpolation variables', () => {
  const variables = (text) => [...text.matchAll(/\{([^}]+)\}/g)].map((m) => m[1]).sort();
  const keys = Object.keys(translations.ru);
  for (const lang of languages) {
    assert.deepEqual(Object.keys(translations[lang]).sort(), [...keys].sort(), lang);
    for (const key of keys) {
      assert.ok(translations[lang][key]?.trim(), `${lang}: ${key}`);
      assert.deepEqual(variables(translations[lang][key]), variables(translations.ru[key]), `${lang}: ${key}`);
    }
  }
});

test('shared controls render the selected language and preserve caller overrides', async () => {
  const vite = await createServer({
    configFile: false,
    appType: 'custom',
    server: { middlewareMode: true },
    logLevel: 'silent',
  });
  try {
    const { I18nProvider, Translate } = await vite.ssrLoadModule('/src/i18n.jsx');
    const { Loading, Empty, Modal, Pager } = await vite.ssrLoadModule('/src/components/ui.jsx');
    const close = { ru: 'Закрыть', sr: 'Затвори', kk: 'Жабу', uz: 'Yopish', tg: 'Пӯшидан', ky: 'Жабуу' };
    for (const lang of languages) {
      const render = (child) => renderToStaticMarkup(React.createElement(I18nProvider, { lang }, child));
      const output = render(React.createElement(React.Fragment, null,
        React.createElement(Loading), React.createElement(Empty),
        React.createElement(Pager, { page: 2, pages: 4, total: 12 }),
        React.createElement(Modal, { open: true, title: 'Test' })));
      assert.ok(output.includes(translations[lang]['common.page'].replace('{page}', '2').replace('{pages}', '4')), lang);
      assert.ok(output.includes(translations[lang]['common.pagerTotal'].replace('{count}', '12')), lang);
      assert.ok(output.includes(`aria-label="${close[lang]}"`), lang);
      const custom = render(React.createElement(React.Fragment, null,
        React.createElement(Loading, { text: 'custom loading' }),
        React.createElement(Empty, null, 'custom empty'),
        React.createElement(Modal, { open: true, title: 'Test', closeLabel: 'custom close' })));
      assert.match(custom, /custom loading/);
      assert.match(custom, /custom empty/);
      assert.match(custom, /aria-label="custom close"/);
      const emptyOverrides = render(React.createElement(React.Fragment, null,
        React.createElement(Loading, { text: null }),
        React.createElement(Empty, null, null),
        React.createElement(Modal, { open: true, title: 'Test', closeLabel: null })));
      assert.doesNotMatch(emptyOverrides, /aria-label=/);
      assert.equal(render(React.createElement(Translate, { id: 'nav.dailyHeadcount' })), translations[lang]['nav.dailyHeadcount']);
    }
  } finally {
    await vite.close();
  }
});
