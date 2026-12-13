const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

// Exercise the actual TypeScript modules without a browser or new test dependencies.
function loadModule(file, globals = {}, mocks = {}, useMocks = false) {
  const source = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8')
    .replaceAll("import.meta.env.VITE_USE_MOCKS", JSON.stringify(String(useMocks)))
    .replaceAll("import.meta.env.VITE_API_BASE_URL", "undefined");
  const js = ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText;
  const exports = {};
  vm.runInNewContext(js, {
    exports,
    require: (name) => {
      assert.ok(name in mocks, `Unexpected dependency ${name}`);
      return mocks[name];
    },
    console,
    ...globals,
  });
  return exports;
}

test('certificate urgency boundaries and pending status remain distinct', () => {
  const { expiryTone, toneForStatus } = loadModule('lib/status.ts');
  for (const days of [-2, 0, 7]) assert.equal(expiryTone(days), 'danger');
  for (const days of [8, 30]) assert.equal(expiryTone(days), 'warning');
  assert.equal(expiryTone(31), 'success');
  assert.equal(expiryTone(null), 'neutral');
  assert.equal(toneForStatus('pending'), 'neutral');
  assert.equal(toneForStatus('failed'), 'danger');
  assert.equal(toneForStatus('unknown'), 'neutral');
});

test('HTTP clipboard fallback removes temporary node and restores focus even on failure', async () => {
  let removed = 0;
  let restored = 0;
  class Element { focus() { restored++; } }
  const document = {
    activeElement: new Element(),
    createElement: () => ({ style: {}, setAttribute() {}, focus() {}, select() {}, setSelectionRange() {} }),
    body: { appendChild() {}, removeChild() { removed++; } },
    execCommand: () => { throw new Error('copy denied'); },
  };
  const { copyText } = loadModule('lib/clipboard.ts', {
    document, navigator: {}, window: { isSecureContext: false }, HTMLElement: Element,
  });
  await assert.rejects(copyText('fingerprint'), /copy denied/);
  assert.equal(removed, 1);
  assert.equal(restored, 1);
});

test('secure clipboard uses async API instead of DOM fallback', async () => {
  let copied;
  const { copyText } = loadModule('lib/clipboard.ts', {
    navigator: { clipboard: { writeText: async (text) => { copied = text; } } },
    window: { isSecureContext: true },
  });
  await copyText('certificate fingerprint');
  assert.equal(copied, 'certificate fingerprint');
});

test('event stream authenticates in the header and cannot reconnect after close', async () => {
  const requests = [];
  const retries = [];
  const localStorage = { getItem: () => 'test-token' };
  const window = {
    setTimeout: fn => { retries.push(fn); return retries.length; },
    clearTimeout() {},
  };
  const api = loadModule('lib/api.ts', {
    localStorage, window,
    fetch: async (url, options) => {
      requests.push([url, options]);
      const encoder = new TextEncoder();
      return new Response(new ReadableStream({
        start(controller) {
          controller.enqueue(encoder.encode(': keepalive\r\n\r\ndata: {"id":'));
          controller.enqueue(encoder.encode('"event-1"}\r\n\r\n'));
          controller.close();
        },
      }));
    },
  });
  const { createEventStream } = loadModule('lib/sse.ts', {
    AbortController, TextDecoderStream, localStorage, window,
  }, { './api': api });
  const events = [];
  const stream = createEventStream();
  stream.onMessage(event => events.push(event.id));
  await new Promise(setImmediate);
  assert.equal(requests[0][0], '/api/admin/events/stream');
  assert.equal(requests[0][1].headers.Authorization, 'Bearer test-token');
  assert.deepEqual(events, ['event-1']);
  assert.equal(retries.length, 1);
  stream.close();
  assert.equal(requests[0][1].signal.aborted, true);
  await retries[0]();
  assert.equal(requests.length, 1);
});

test('API keeps the active session on password and validation errors', async () => {
  let nextResponse;
  let loggedOut = 0;
  const { api } = loadModule('lib/api.ts', {
    Event,
    localStorage: { getItem: () => 'test-token', removeItem: () => loggedOut++ },
    window: { dispatchEvent: () => {} },
    fetch: async () => nextResponse,
  });
  nextResponse = Response.json({ error: 'Invalid credentials' }, { status: 401 });
  await assert.rejects(api.post('/auth/login', {}), /Invalid credentials/);
  nextResponse = Response.json({ error: 'Current password is incorrect' }, { status: 400 });
  await assert.rejects(api.patch('/auth/account', {}), /Current password is incorrect/);
  nextResponse = Response.json({ detail: [{ loc: ['body', 'domain'], msg: 'Enter a valid domain' }] }, { status: 422 });
  await assert.rejects(api.post('/admin/domains', {}), /domain: Enter a valid domain/);
  assert.equal(loggedOut, 0);
  nextResponse = new Response('', { status: 401 });
  await assert.rejects(api.get('/admin/overview'), /HTTP 401/);
  assert.equal(loggedOut, 1);
});

test('an unauthorized event stream stops reconnecting', async () => {
  let attempts = 0;
  const api = loadModule('lib/api.ts', {
    localStorage: { getItem: () => 'expired', removeItem() {} },
    window: { dispatchEvent() {} }, Event,
    fetch: async () => { attempts++; return new Response('', { status: 401 }); },
  });
  const { createEventStream } = loadModule('lib/sse.ts', {
    AbortController, localStorage: { getItem: () => 'expired' },
    window: { setTimeout: () => assert.fail('unexpected SSE retry'), clearTimeout() {} },
  }, { './api': api });
  const stream = createEventStream();
  await new Promise(setImmediate);
  stream.close();
  assert.equal(attempts, 1);
});

test('mock event subscriptions are removed and cannot attach after unmount', async () => {
  const subscribers = [];
  const { createEventStream } = loadModule('lib/sse.ts', {}, {
    './api': { API_BASE_URL: '/api' },
    './mock': { eventStreamSubscribers: subscribers },
  }, true);
  const earlyClosed = createEventStream();
  earlyClosed.close();
  await new Promise(setImmediate);
  assert.equal(subscribers.length, 0);
  const stream = createEventStream();
  await new Promise(setImmediate);
  assert.equal(subscribers.length, 1);
  stream.close();
  assert.equal(subscribers.length, 0);
});

test('expiry windows match the chart across midnight and exclude inactive or expired certificates', () => {
  const dates = require('date-fns');
  const { buildForecast } = loadModule('lib/forecast.ts', {}, { 'date-fns': dates });
  const now = new Date(2026, 11, 12, 23, 55);
  const valid = [0, 1, 7, 7, 8, 30, 31, 90, 91].map((day, i) => ({
    id: String(i), domain: 'domain' + i, enabled: true,
    expiresAt: dates.addMinutes(dates.addDays(now, day), 1).toISOString(),
  }));
  const { ranges, totals, daily } = buildForecast([...valid,
    { ...valid[0], id: 'disabled', enabled: false },
    { ...valid[0], id: 'old', expiresAt: dates.subMinutes(now, 1).toISOString() },
    { ...valid[0], id: 'missing', expiresAt: null },
    { ...valid[0], id: 'invalid', expiresAt: 'invalid' },
  ], now.getTime());
  assert.deepEqual(Array.from(ranges, r => r.count), [4, 2, 2]);
  assert.equal(daily[7].length, 2);
  assert.equal(totals[90], 8);
  for (const r of ranges) assert.equal(valid.filter(c => r.includes(c.id)).length, r.count);
  assert.equal(buildForecast([], now.getTime()).totals[90], 0);
});
