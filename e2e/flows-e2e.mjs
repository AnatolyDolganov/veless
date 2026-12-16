/* Сквозной бизнес-цикл в браузере: прораб (перекличка → работа → подпись → отправка)
 * и офис (проверка отчёта). Пользователь flowtester создаётся через API и отключается после.
 * Запуск: node .smoke/flows-e2e.mjs   (бэкенд с DEMO_DATA=1 на :8000)
 */
import puppeteer from 'puppeteer';
import path from 'node:path';

const ROOT = path.resolve(import.meta.dirname, '..');
const BASE = process.env.BASE || 'http://127.0.0.1:8000';
const SHOTS = path.join(ROOT, 'docs/screenshots');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (...a) => console.log(...a);
let exitCode = 0;
const fail = (m) => { exitCode = 1; log(`  ✗ ${m}`); };
const ok = (m) => log(`  ✓ ${m}`);

async function api(p, { token, method = 'GET', body } = {}) {
  const res = await fetch(BASE + p, {
    method,
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(body ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  const ct = res.headers.get('content-type') || '';
  return { status: res.status, json: ct.includes('json') ? await res.json() : null };
}

/* --- подготовка: тестовый прораб --- */
const admin = await api('/api/auth/login', { method: 'POST', body: { username: 'admin', password: 'demo123' } });
const at = admin.json.access_token;
/* каждый прогон — свой прораб, чтобы отчёт за сегодня был чистым черновиком */
const suffix = Date.now().toString(36);
const uname = `flow${suffix}`;
const created = await api('/api/users', {
  token: at, method: 'POST',
  body: { username: uname, password: 'flow123', full_name: `Тестовый прораб ${suffix}`, role: 'foreman' },
});
if (created.status !== 201) { log('не удалось создать прораба:', created.status, JSON.stringify(created.json)); process.exit(2); }
const rec = created.json;
const flow = await api('/api/auth/login', { method: 'POST', body: { username: uname, password: 'flow123' } });
if (flow.status !== 200) { log('flowtester не вошёл:', flow.status); process.exit(2); }
const flowToken = flow.json.access_token;
const flowUser = flow.json.user;
log(`=== подготовлен ${flowUser.username} (id ${flowUser.id}) ===`);

let browser = null;
let page = null;
for (let a = 1; a <= 4 && !page; a++) {
  try {
    browser = await puppeteer.launch({
      headless: 'shell', timeout: 120000, protocolTimeout: 120000,
      args: ['--no-sandbox', '--no-zygote', '--single-process', '--disable-dev-shm-usage', '--disable-gpu', '--lang=ru-RU', '--js-flags=--jitless'],
    });
    page = await browser.newPage();
  } catch (e) {
    log(`запуск (${a}): ${String(e).slice(0, 80)}`);
    try { await browser?.close(); } catch { /* noop */ }
    browser = null; page = null;
    await sleep(3000);
  }
}
if (!page) { log('БРАУЗЕР НЕДОСТУПЕН'); process.exit(2); }
page.setDefaultTimeout(60000);
page.setDefaultNavigationTimeout(60000);
page.on('dialog', (d) => d.accept().catch(() => {}));
const errors = [];
page.on('pageerror', (e) => errors.push(String(e).slice(0, 200)));
page.on('response', (r) => { if (r.url().includes('/api/') && r.status() >= 500) errors.push(`API ${r.status()} ${r.url().replace(BASE, '')}`); });

const clickByText = (re, scope = 'document') => page.evaluate(({ re, scope }) => {
  const rx = new RegExp(re);
  const root = scope === 'modal' ? document.querySelector('.modal') : document;
  const b = [...root.querySelectorAll('button')].find((x) => rx.test((x.innerText || '').trim()));
  if (b && !b.disabled) { b.click(); return (b.innerText || '').trim(); }
  return null;
}, { re, scope });

const toast = async (timeout = 8000) => {
  await page.waitForSelector('.toast', { timeout }).catch(() => {});
  await sleep(250);
  return page.evaluate(() => [...document.querySelectorAll('.toast')]
    .map((n) => n.innerText.replace(/\s+/g, ' ').trim()).join(' | ').slice(0, 160));
};

const setToken = (t, u) => page.evaluate((tk, usr) => {
  localStorage.setItem('veles_token', tk);
  localStorage.setItem('veles_user', JSON.stringify(usr));
}, t, u);

/* ================= ПРОРАБ: цикл отчёта ================= */
await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded' });
await sleep(400);
await setToken(flowToken, flowUser);
await page.goto(`${BASE}/daily-report`, { waitUntil: 'domcontentloaded' });
await page.waitForSelector('h1', { timeout: 20000 });
await sleep(1200);
let st = await page.evaluate(() => document.body.innerText.replace(/\s+/g, ' '));
if (!/черновик/i.test(st)) fail(`новый отчёт не черновик: ${st.slice(0, 120)}`);
else ok('создан черновик отчёта за сегодня');

/* 1. перекличка (разделы — вкладки) */
let clicked = await clickByText('^Перекличка');
if (!clicked) fail('нет вкладки «Перекличка»');
await sleep(500);
clicked = await clickByText('Добавить сотрудника');
if (!clicked) fail('нет кнопки «Добавить сотрудника»');
await page.waitForSelector('.modal input', { timeout: 15000 });
const seed = await api('/api/refs/workers?limit=1', { token: flowToken });
const seedName = (((seed.json && seed.json.items) || [])[0] || {}).full_name || 'Иванов';
const q = seedName.split(' ')[0].slice(0, 6);
await page.type('.modal input', q, { delay: 40 });
/* ждём именно строки с кнопкой «+ в бригаду», а не строку-заглушку «ничего не найдено» */
const found = await page.waitForFunction(
  () => [...document.querySelectorAll('.modal tbody tr button')].some((b) => /в бригаду/.test(b.innerText)),
  { timeout: 15000 },
).then(() => true).catch(() => false);
if (!found) fail('поиск сотрудников в подборе бригады ничего не нашёл');
const rows = await page.evaluate(() => [...document.querySelectorAll('.modal tbody tr')]
  .filter((r) => r.querySelector('button'))
  .map((r) => r.innerText.replace(/\s+/g, ' ').slice(0, 60)));
log(`  найдено сотрудников по «${q}»: ${rows.length}${rows[0] ? ` (${rows[0]})` : ''}`);
if (!rows.length) fail('поиск по ФИО в подборе бригады не нашёл сотрудников');
await page.screenshot({ path: path.join(SHOTS, 'flow-01-rollcall-picker.png') });
clicked = await clickByText('\\+ в бригаду', 'modal');
if (!clicked) fail('в подборе нет кнопки «+ в бригаду»');
await sleep(900);
let t = await toast();
if (!/в бригаде/i.test(t)) fail(`перекличка не добавилась: тост «${t}»`);
else ok(`перекличка: ${t}`);
await clickByText('Готово', 'modal');
await sleep(900);
st = await page.evaluate(() => document.body.innerText.replace(/\s+/g, ' '));
const mBrig = st.match(/Перекличка \((\d+)\)/);
if (!mBrig || mBrig[1] === '0') fail(`после подбора бригада пуста (вкладка: ${mBrig ? mBrig[0] : 'нет'})`);
else ok(`бригада на перекличке: ${mBrig[1]} чел.`);
clicked = await clickByText('^Всем 8 ч$');
if (clicked) { await sleep(800); ok(`табель: ${(await toast()) || 'часы проставлены'}`); }
else fail('нет кнопки «Всем 8 ч» после переклички');

/* 2. работа за смену */
await clickByText('^Работы за смену');
await sleep(400);
clicked = await clickByText('Добавить работу');
if (!clicked) fail('нет кнопки «Добавить работу»');
await page.waitForFunction(() => {
  const s = document.querySelector('.modal .field select');
  return s && s.options.length > 3;
}, { timeout: 20000 }).catch(() => fail('справочник работ в модалке пуст'));
const wtSel = await page.evaluateHandle(() => {
  const f = [...document.querySelectorAll('.modal .field')].find((x) => /Вид работ/.test((x.querySelector('span') || {}).textContent || ''));
  return f.querySelector('select');
});
const opts = await page.evaluate((h) => [...h.options].map((o) => ({ v: o.value, t: o.text })), wtSel);
const pick = opts.find((o) => o.v && !/цех/i.test(o.t));
await wtSel.select(pick.v);
const vol = await page.evaluateHandle(() => {
  const f = [...document.querySelectorAll('.modal .field')].find((x) => /^Объём/.test((x.querySelector('span') || {}).textContent || ''));
  return f.querySelector('input');
});
await vol.type('12.5');
await page.screenshot({ path: path.join(SHOTS, 'flow-02-work-item.png') });
clicked = await clickByText('^Сохранить$', 'modal');
if (!clicked) fail('нет «Сохранить» в форме работы');
await sleep(1200);
t = await toast();
st = await page.evaluate(() => document.body.innerText.replace(/\s+/g, ' '));
if (!new RegExp(pick.t.split(' ·')[0].slice(0, 12)).test(st)) fail(`работа «${pick.t}» не появилась в отчёте`);
else ok(`работа добавлена: ${pick.t} · 12,5 (${t || 'без тоста'})`);

/* 3. подпись и отправка */
await clickByText('Подписать и отправить');   /* вкладка подписи */
await sleep(500);
clicked = await clickByText('^Подписать$');
if (!clicked) fail('нет кнопки «Подписать» на вкладке подписи');
await page.waitForSelector('.modal', { timeout: 10000 });
clicked = await clickByText('^Подписать$', 'modal');
await sleep(1000);
t = await toast();
if (!/подписан/i.test(t)) fail(`подпись не прошла: «${t}»`);
else ok(`подпись: ${t}`);
clicked = await clickByText('Отправить отчёт');
if (!clicked) fail('нет кнопки отправки отчёта');
await sleep(1500);
t = await toast();
st = await page.evaluate(() => document.body.innerText.replace(/\s+/g, ' '));
if (!/отправлен/i.test(st)) fail(`статус не «отправлен»: ${st.slice(0, 160)}`);
else ok(`отчёт отправлен в офис (${t || 'тост не пойман'})`);
if (!/заморожены|заморожен/i.test(st)) fail('после отправки нет признака заморозки фактов дня');
else ok('факты дня заморожены до возврата офисом (409)');
await page.screenshot({ path: path.join(SHOTS, 'flow-03-submitted.png') });

/* ================= ОФИС: проверка ================= */
const eng = await api('/api/auth/login', { method: 'POST', body: { username: 'engineer', password: 'demo123' } });
const rep = await api(`/api/reports?foreman_id=${flowUser.id}&limit=5`, { token: eng.json.access_token });
let rid = ((rep.json && rep.json.items) || [])[0]?.id;
if (!rid) { fail('офис не видит отчёт flowtester'); rid = null; }
if (rid) {
  await setToken(eng.json.access_token, eng.json.user);
  await page.goto(`${BASE}/reports/${rid}`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('h1', { timeout: 20000 });
  await sleep(1200);
  st = await page.evaluate(() => document.body.innerText.replace(/\s+/g, ' '));
  if (!/Проверить/.test(st)) fail('у офиса нет кнопки «Проверить»');
  else {
    clicked = await clickByText('^Проверить$');
    await sleep(1500);
    t = await toast();
    st = await page.evaluate(() => document.body.innerText.replace(/\s+/g, ' '));
    if (!/проверен/i.test(st)) fail(`после проверки статус не «проверен»: ${st.slice(0, 160)}`);
    else ok(`офис проверил отчёт #${rid} (${t || ''})`);
    if (!/Проверено офисом/i.test(st)) fail('нет блока офисной подписи');
    else ok('блок «Проверено офисом» с простой электронной подписью виден');
    await page.screenshot({ path: path.join(SHOTS, 'flow-04-verified.png') });
  }
  /* выгрузки */
  const dl = await page.evaluate(async ({ id, tk }) => {
    const res = await fetch(`/api/reports/${id}/shift.xlsx`, { headers: { Authorization: `Bearer ${tk}` } });
    return { status: res.status, type: res.headers.get('content-type'), cd: res.headers.get('content-disposition') };
  }, { id: rid, tk: eng.json.access_token });
  if (dl.status !== 200 || !/spreadsheet|octet/.test(dl.type || '')) fail(`shift.xlsx не отдаётся: ${dl.status} ${dl.type}`);
  else ok(`форма «Отчёт за смену» выгружается (${(dl.cd || '').slice(0, 60)})`);
}

/* --- уборка: отключить тестового прораба --- */
const off = await api(`/api/users/${flowUser.id}/deactivate`, { token: at, method: 'POST' });
log(`  flowtester отключён: ${off.status}`);

if (errors.length) { exitCode = 1; log(`  ✗ ошибки: ${errors.slice(0, 6).join(' | ')}`); }
await browser.close();
log(`\nцикл прораб→офис завершён · проблем: ${exitCode}`);
process.exit(exitCode);
