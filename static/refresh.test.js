const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const vm = require('node:vm');

function dashboard() {
  const timers = [];
  const elements = new Map();
  function element(id) {
    if (!elements.has(id)) elements.set(id, {
      addEventListener(name, fn) { this[name] = fn; }, setAttribute() {}, parentElement: {}, style: {},
      querySelectorAll: () => [], classList: { add() {}, remove() {}, contains: () => false, toggle() {} }, value: '',
    });
    return elements.get(id);
  }
  element("custom").dataset = { preset: "custom" };
  const context = vm.createContext({
    document: { getElementById: element, querySelector: element,
      querySelectorAll: selector => selector === ".preset-btn" ? [element("custom")] : [], addEventListener() {} },
    localStorage: { getItem: () => null }, URLSearchParams, fetch: () => new Promise(() => {}),
    setTimeout: (callback, delay) => timers.push({ callback, delay }),
    setInterval: (callback, delay) => timers.push({ callback, delay }), clearInterval() {},
  });
  const run = script => vm.runInContext(script, context);
  for (const file of ['format.js', 'app.js', 'session.js']) {
    run(readFileSync(require.resolve('./' + file), 'utf8'));
  }
  function respond(status, body, retryAfter = null) {
    context.fetch = async () => ({ status, ok: status === 200, headers: { get: () => retryAfter },
      json: async () => body });
  }
  return { run, context, element, timers, respond };
}

test('stats failures preserve the last render and recover with backoff', async () => {
  const { run, context, element, timers, respond } = dashboard();
  respond(200, { sessions: 0, sessions_list: [], cost: 5 });
  await run('fetchStats()');
  context.fetch = async () => { throw new Error('offline'); };
  await run('fetchStats()');
  assert.equal(timers[0].delay, 2500);
  assert.equal(element('stats-error').hidden, false);
  respond(500, { detail: 'error' });
  await run('fetchStats(state.sourceEpoch, 2500)');
  assert.equal(timers[1].delay, 5000);
  respond(200, {});
  await run('fetchStats(state.sourceEpoch, 5000)');
  assert.equal(timers[2].delay, 10000);
  assert.equal(run('state.statsData.cost'), 5);
  assert.equal(element('stat-cost').textContent, '$5.00');
  respond(200, { sessions: 0, sessions_list: [], cost: 6 });
  timers[2].callback();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(element('stats-error').hidden, true);
  assert.equal(element('stat-cost').textContent, '$6.00');
});

test('obsolete request failure cannot schedule a retry for a new selection', async () => {
  const { run, context, timers, respond } = dashboard();
  let reject;
  context.fetch = () => new Promise((_, fail) => { reject = fail; });
  const old = run('fetchStats()');
  respond(200, { sessions: 0, sessions_list: [] });
  await run('fetchStats()');
  reject(new Error('offline'));
  await old;
  assert.equal(timers.length, 0);
});

test('event polling honors Retry-After, retains the timeline and resets on recovery', async () => {
  const { run, timers, element, respond } = dashboard();
  run("sessionPanel.file = 'example.jsonl'");
  element('sp-events').innerHTML = 'existing';
  respond(429, {}, '12');
  await run('spPoll()');
  assert.equal(timers[0].delay, 12000);
  assert.equal(element('sp-error').hidden, false);
  assert.equal(element('sp-events').innerHTML, 'existing');
  respond(503, {});
  await run('spPoll()');
  assert.equal(timers[1].delay, 24000);
  respond(200, { events: [], total: 0 });
  await run('spPoll()');
  assert.equal(element('sp-error').hidden, true);
  assert.equal(timers[2].delay, 4000);
});

test('missing Chart.js leaves the legend, table and refresh available', async () => {
  const { run, timers, element, respond } = dashboard();
  respond(200, {
    sessions: 1, models: { example: 1 }, vibe_updating_sessions: 1,
    sessions_list: [{ session_id: 'sample', models: { example: 1 } }],
  });
  await run('fetchStats()');
  assert.match(element('chart-legend').innerHTML, /example/);
  assert.match(element('sessions-body').innerHTML, /sample/);
  assert.equal(timers[0].delay, 2500);
});

test('malformed entries do not replay valid events', async () => {
  const { run, element, respond } = dashboard();
  run("sessionPanel.file = 'example.jsonl'");
  const timeline = element('sp-events');
  timeline.innerHTML = '';
  timeline.insertAdjacentHTML = (_, html) => { timeline.innerHTML += html; };
  respond(200, { events: [{ type: 'assistant', message: { content: [null, { type: 'text', text: 'once' }] } }, null], total: 2 });
  await run('spPoll()');
  assert.equal(run('sessionPanel.lastCount'), 2);
  assert.equal(run('sessionPanel.allEvents.length'), 1);
  assert.match(timeline.innerHTML, /once/);
});

test('pending refresh retains the applied date until custom dates are submitted', () => {
  const { run, element } = dashboard();
  element('custom').click();
  assert.equal(run('state.datePreset'), 'today');
  element('apply-dates').click();
  assert.equal(run('state.datePreset'), 'custom');
});

test('hidden tab defers the request without resetting error backoff', async () => {
  const { run, timers, respond, context } = dashboard();
  respond(503, {});
  await run('fetchStats(state.sourceEpoch, 5000)');
  assert.equal(timers[0].delay, 10000);
  context.document.hidden = true;
  timers[0].callback();
  context.document.hidden = false;
  timers[1].callback();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(timers[2].delay, 20000);
});
