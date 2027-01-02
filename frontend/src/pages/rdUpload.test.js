import test from 'node:test';
import assert from 'node:assert/strict';
import { uploadPdf } from './rdUpload.js';

const MiB = 1024 * 1024;
const pdf = (size) => new File([new Uint8Array(size)], 'test.pdf', { type: 'application/pdf' });
const fail = (status) => Object.assign(new Error(`HTTP ${status}`), { status });

test('a normal direct upload keeps the existing request and comparison option', async () => {
  const file = pdf(20);
  const result = await uploadPdf(file, () => {}, {
    upload: async (path, actual, params) => {
      assert.equal(path, '/api/rd/documents');
      assert.equal(actual, file);
      assert.deepEqual(params, { compare: true });
      return { revision_id: 7 };
    },
  });
  assert.equal(result.revision_id, 7);
});

test('proxy 413 retries as smaller chunks with exact offsets', async () => {
  const file = pdf(2 * MiB + 123);
  const attempts = [], progress = [];
  let received = 0;
  const result = await uploadPdf(file, (percent) => progress.push(percent), {
    upload: async () => { throw fail(413); },
    post: async (path, payload) => {
      assert.deepEqual(payload, { filename: 'test.pdf', size: file.size });
      return { upload_id: 'token' };
    },
    request: async (path, { params, body }) => {
      const size = body.get('file').size;
      attempts.push({ offset: params.offset, size });
      assert.equal(path, '/api/rd/uploads/token');
      assert.equal(params.compare, true);
      assert.equal(params.offset, received);
      if (size > 768 * 1024) throw fail(413);
      received += size;
      return received === file.size ? { received, revision_id: 9 } : { received };
    },
    del: async () => assert.fail('successful uploads must not be cancelled'),
  });
  assert.equal(result.revision_id, 9);
  assert.equal(received, file.size);
  assert.ok(attempts.some((attempt) => attempt.size > 768 * 1024));
  assert.equal(progress.at(-1), 100);
});

test('persistent 413 cancels the session and hides the proxy HTML', async () => {
  let cancelled = false;
  await assert.rejects(uploadPdf(pdf(MiB), () => {}, {
    upload: async () => { throw fail(413); },
    post: async () => ({ upload_id: 'token' }),
    request: async () => { throw Object.assign(fail(413), { message: '<html>413</html>' }); },
    del: async (path) => { cancelled = path === '/api/rd/uploads/token'; },
  }), (error) => error.status === 413 && error.message.includes('администратору') && !error.message.includes('<html>'));
  assert.equal(cancelled, true);
});

test('other errors are not retried and chunk sessions are cancelled', async () => {
  const error = fail(500);
  let cancelled = false;
  await assert.rejects(uploadPdf({ size: 51 * MiB, name: 'test.pdf', slice: () => new Blob(['part']) }, () => {}, {
    post: async () => ({ upload_id: 'token' }),
    request: async () => { throw error; },
    del: async () => { cancelled = true; },
  }), (actual) => actual === error);
  assert.equal(cancelled, true);
  await assert.rejects(uploadPdf(pdf(1), () => {}, { upload: async () => { throw error; } }), (actual) => actual === error);
});

test('session creation preserves the PDF size limit and hides a proxy HTML response', async () => {
  const file = { size: 513 * MiB, name: 'large.pdf' };
  const limit = Object.assign(fail(413), { detail: 'Максимальный размер PDF — 512 МБ.' });
  await assert.rejects(uploadPdf(file, () => {}, { post: async () => { throw limit; } }), (error) => error === limit);
  const proxy = Object.assign(fail(413), { detail: '<html><h1>413 Request Entity Too Large</h1></html>' });
  await assert.rejects(uploadPdf(file, () => {}, { post: async () => { throw proxy; } }),
    (error) => error.status === 413 && error.message.includes('администратору') && !error.message.includes('<html>'));
});

test('audit upload options pass purpose=audit and disable repeat comparison', async () => {
  let seenDirect = null;
  await uploadPdf(pdf(1), () => {}, { upload: async (path, file, params) => {
    seenDirect = params; return { revision_id: 11, status: 'queued', duplicate: false };
  } }, { compare: false, purpose: 'audit' });
  assert.deepEqual(seenDirect, { compare: false, purpose: 'audit' });

  let seenChunk = null;
  await uploadPdf({ size: 51 * MiB, name: 'test.pdf', slice: (a, b) => new Blob([new Uint8Array(b - a)]) }, () => {}, {
    post: async () => ({ upload_id: 'token-audit' }),
    request: async (path, opts) => {
      seenChunk = opts.params;
      return { received: 51 * MiB, revision_id: 11, status: 'queued' };
    },
  }, { compare: false, purpose: 'audit' });
  assert.equal(seenChunk.purpose, 'audit');
  assert.equal(seenChunk.compare, false);
});
