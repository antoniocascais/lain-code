const { test } = require('node:test');
const assert = require('node:assert');
const {
  shortModelName,
  formatNumber,
  formatCost,
  escapeHtml,
  normalizeSource,
  sourceLabel,
  vibeTokenSummary,
  analyzeSelectionState,
  callsTooltip,
  fallbackDetail,
  extractWarnings,
  chartModelData,
  tokenCardPresentation,
  chartMetricLabel,
} = require('./format.js');

test('keeps full family+version (no opus-4-8 -> opus-4 collision)', () => {
  assert.equal(shortModelName('claude-opus-4-8'), 'opus-4-8');
  assert.equal(shortModelName('claude-opus-4'), 'opus-4');
  assert.notEqual(shortModelName('claude-opus-4-8'), shortModelName('claude-opus-4'));
  assert.equal(shortModelName('claude-fable-5'), 'fable-5');
  assert.equal(shortModelName('claude-sonnet-4-6'), 'sonnet-4-6');
});

test('strips [1m] context suffix and dated snapshot', () => {
  assert.equal(shortModelName('claude-opus-4-8[1m]'), 'opus-4-8');
  assert.equal(shortModelName('claude-opus-4-5-20251101'), 'opus-4-5');
  assert.equal(shortModelName('claude-sonnet-4-20250514'), 'sonnet-4');
});

test('formatNumber renders null/undefined as - and scales at K/M boundaries', () => {
  assert.equal(formatNumber(null), '-');
  assert.equal(formatNumber(undefined), '-');
  assert.equal(formatNumber(0), '0');
  assert.equal(formatNumber(999), '999');
  assert.equal(formatNumber(1000), '1.0K');
  assert.equal(formatNumber(1500), '1.5K');
  assert.equal(formatNumber(1_000_000), '1.0M');
  assert.equal(formatNumber(2_500_000), '2.5M');
});

test('formatCost renders null/undefined as - and rounds to cents', () => {
  assert.equal(formatCost(null), '-');
  assert.equal(formatCost(undefined), '-');
  assert.equal(formatCost(0), '$0.00');
  assert.equal(formatCost(12.346), '$12.35');
  assert.equal(formatCost(0.004), '$0.00');
});

test('escapeHtml escapes & < > and both quote types', () => {
  assert.equal(
    escapeHtml(`a & b < c > d " e ' f`),
    'a &amp; b &lt; c &gt; d &quot; e &#39; f',
  );
});

test('escapeHtml escapes ampersand first so its own entities are not double-processed', () => {
  assert.equal(escapeHtml('<'), '&lt;');
  assert.equal(escapeHtml('&'), '&amp;');
  // Raw input that merely looks like an entity is escaped as raw text.
  assert.equal(escapeHtml('&lt;'), '&amp;lt;');
});

test('escapeHtml leaves no raw quotes, closing attribute breakout', () => {
  const out = escapeHtml(`x" onmouseover="alert(1)`);
  assert.equal(out, 'x&quot; onmouseover=&quot;alert(1)');
  assert.ok(!/["']/.test(out));
  assert.equal(escapeHtml(`it's`), 'it&#39;s');
  // Single-quoted attribute contexts are covered too.
  assert.ok(!/["']/.test(escapeHtml(`a' b" c`)));
});

test('escapeHtml returns empty string for null/undefined and preserves falsy scalars', () => {
  // Deliberate contract of this helper (verified against headless Chromium:
  // textContent=null also yields "", so behavior matches the DOM either way).
  assert.equal(escapeHtml(null), '');
  assert.equal(escapeHtml(undefined), '');
  assert.equal(escapeHtml(0), '0');
  assert.equal(escapeHtml(''), '');
});

test('escapeHtml leaves plain text unchanged', () => {
  assert.equal(escapeHtml('plain text 123'), 'plain text 123');
});

test('normalizeSource defaults anything but vibe to claude (backward compat)', () => {
  assert.equal(normalizeSource('vibe'), 'vibe');
  assert.equal(normalizeSource('claude'), 'claude');
  assert.equal(normalizeSource(undefined), 'claude');
  assert.equal(normalizeSource(null), 'claude');
  assert.equal(normalizeSource(''), 'claude');
  // 'all' is a filter value, never a session source; must not leak into badges.
  assert.equal(normalizeSource('all'), 'claude');
});

test('sourceLabel maps normalized sources to display names', () => {
  assert.equal(sourceLabel('vibe'), 'Vibe');
  assert.equal(sourceLabel('claude'), 'Claude');
  assert.equal(sourceLabel(undefined), 'Claude');
});

test('vibeTokenSummary is empty for non-vibe or field-less sessions', () => {
  assert.equal(vibeTokenSummary(null), '');
  assert.equal(vibeTokenSummary({ source: 'claude', reported_input_tokens: 5 }), '');
  // Missing source means legacy Claude — additive Vibe fields must not appear.
  assert.equal(vibeTokenSummary({ reported_input_tokens: 5 }), '');
  assert.equal(vibeTokenSummary({ source: 'vibe' }), '');
});

test('vibeTokenSummary surfaces reported/cached/total for vibe sessions', () => {
  const s = {
    source: 'vibe',
    reported_input_tokens: 15000,
    cached_input_tokens: 3000,
    total_tokens: 18000,
  };
  assert.equal(vibeTokenSummary(s), 'reported in: 15.0K · cached in: 3.0K · total: 18.0K');
});

test('vibeTokenSummary includes zero values and omits absent fields', () => {
  assert.equal(
    vibeTokenSummary({ source: 'vibe', reported_input_tokens: 0, cached_input_tokens: 0, total_tokens: 0 }),
    'reported in: 0 · cached in: 0 · total: 0',
  );
  assert.equal(vibeTokenSummary({ source: 'vibe', total_tokens: 18000 }), 'total: 18.0K');
  assert.equal(
    vibeTokenSummary({ source: 'vibe', reported_input_tokens: 15000, total_tokens: 18000 }),
    'reported in: 15.0K · total: 18.0K',
  );
});

test('analyzeSelectionState requires a non-empty selection', () => {
  assert.deepEqual(analyzeSelectionState([]), { disabled: true, reason: 'Select sessions to analyze' });
  assert.deepEqual(analyzeSelectionState(null), { disabled: true, reason: 'Select sessions to analyze' });
  assert.deepEqual(analyzeSelectionState([null, undefined]), { disabled: true, reason: 'Select sessions to analyze' });
});

test('analyzeSelectionState enables claude-only selections', () => {
  const claude = { source: 'claude', filepath: 'a.jsonl' };
  const legacy = { filepath: 'b.jsonl' }; // no source field — older backend
  assert.deepEqual(analyzeSelectionState([claude]), { disabled: false, reason: 'Analyze 1 session' });
  assert.deepEqual(analyzeSelectionState([claude, legacy]), { disabled: false, reason: 'Analyze 2 sessions' });
});

test('analyzeSelectionState blocks any selection containing vibe', () => {
  const claude = { source: 'claude', filepath: 'a.jsonl' };
  const vibe = { source: 'vibe', filepath: 'vibe-abc/meta.json' };
  for (const sel of [[vibe], [claude, vibe], [vibe, vibe]]) {
    const { disabled, reason } = analyzeSelectionState(sel);
    assert.equal(disabled, true);
    assert.match(reason, /Claude-only/);
    assert.match(reason, /never sent/);
  }
});

test('extractWarnings handles empty and null stats', () => {
  assert.deepEqual(extractWarnings(null), []);
  assert.deepEqual(extractWarnings({}), []);
  assert.deepEqual(extractWarnings({ unpriced_sessions: 0, api_calls: 10, sessions: 5 }), []);
});

test('extractWarnings surfaces unpriced session counts with singular/plural', () => {
  const one = extractWarnings({ unpriced_sessions: 1 });
  assert.equal(one.length, 1);
  assert.match(one[0], /1 session used models without pricing/);
  const three = extractWarnings({ unpriced_sessions: 3 });
  assert.equal(three.length, 1);
  assert.match(three[0], /3 sessions used models without pricing/);
  assert.match(three[0], /docs\.mistral\.ai\/inference\/pricing/);
});

test('Vibe call availability is explained on the card without a warning', () => {
  const stats = { api_calls: null, sessions: 5, vibe_sessions: 3 };
  assert.match(callsTooltip(stats), /Vibe.*Select Claude/);
  assert.deepEqual(extractWarnings(stats), []);
  assert.equal(callsTooltip({ sessions: 0, api_calls_available: false }), '');
  assert.equal(callsTooltip({ api_calls: 42, sessions: 5 }), '');
});

test('estimated subagent subtotal is distinct from unpriced usage', () => {
  const stats = { pricing_fallback_sessions: 4, pricing_fallback_cost: 1.8 };
  assert.equal(fallbackDetail(stats), '$1.80 estimated for 4 subagents at root rates');
  assert.equal(fallbackDetail({}), '');
  assert.deepEqual(extractWarnings(stats), []);
});

test('extractWarnings includes backend-provided warning strings, filtering junk', () => {
  assert.deepEqual(extractWarnings({ warnings: ['a', '', 42, null, 'b'] }), ['a', 'b']);
  const combined = extractWarnings({ unpriced_sessions: 2, warnings: ['extra'] });
  assert.equal(combined.length, 2);
  assert.match(combined[0], /2 sessions/);
  assert.equal(combined[1], 'extra');
});

test('extractWarnings derives unpriced count and missing calls from sessions_list flags', () => {
  const stats = {
    sessions: 2,
    api_calls: 10,
    sessions_list: [
      { source: 'claude', cost: 1.5, api_calls: 3 },
      { source: 'vibe', cost: null, api_calls: null, pricing_available: false, unpriced: true },
    ],
  };
  const w = extractWarnings(stats);
  assert.equal(w.length, 1);
  assert.match(w[0], /1 session used models without pricing/);
  assert.match(callsTooltip(stats), /Vibe/);
});

test('extractWarnings prefers stats-level unpriced count over deriving', () => {
  const stats = {
    unpriced_sessions: 2,
    api_calls: 7,
    sessions_list: [
      { source: 'vibe', cost: null, api_calls: 1, unpriced: true },
      { source: 'vibe', cost: null, api_calls: 1, unpriced: true },
    ],
  };
  const w = extractWarnings(stats);
  assert.equal(w.length, 1);
  assert.match(w[0], /2 sessions used models without pricing/);
});

test('callsTooltip respects explicit stats-level api call availability flags', () => {
  assert.match(callsTooltip({ api_calls: 5, sessions: 2, api_calls_available: false }), /incomplete/);
  assert.match(callsTooltip({ api_calls: 5, sessions: 2, api_calls_complete: false }), /incomplete/);
  assert.deepEqual(extractWarnings({ api_calls: 5, sessions: 2, api_calls_available: true }), []);
});

test('extractWarnings stays quiet for pure claude stats', () => {
  const stats = {
    sessions: 1,
    api_calls: 4,
    sessions_list: [{ source: 'claude', cost: 0.5, api_calls: 4 }],
  };
  assert.deepEqual(extractWarnings(stats), []);
});

test('extractWarnings names unpriced models when provided', () => {
  const w = extractWarnings({ unpriced_sessions: 2, unpriced_models: ['mistral-9-0-ultra', ''] });
  assert.equal(w.length, 1);
  assert.match(w[0], /models: mistral-9-0-ultra/);
});

test('chartModelData uses call counts when available (claude, legacy)', () => {
  assert.deepEqual(chartModelData(null), { entries: [], metric: 'calls' });
  // Legacy backend: no availability flag — keep existing behavior.
  assert.deepEqual(
    chartModelData({ models: { 'claude-opus-4-8': 5 } }),
    { entries: [['claude-opus-4-8', 5]], metric: 'calls' },
  );
  assert.deepEqual(
    chartModelData({
      models: { 'claude-opus-4-8': 5 },
      model_sessions: { 'claude-opus-4-8': 2 },
      model_call_counts_available: true,
    }),
    { entries: [['claude-opus-4-8', 5]], metric: 'calls' },
  );
});

test('chartModelData falls back to session counts when call counts unavailable', () => {
  // Vibe-only: models is empty, model_sessions carries the distribution.
  assert.deepEqual(
    chartModelData({
      models: {},
      model_sessions: { 'mistral-5-0-flash': 3 },
      model_call_counts_available: false,
    }),
    { entries: [['mistral-5-0-flash', 3]], metric: 'sessions' },
  );
  // All sources: prefer combined session counts over Claude-only call counts.
  assert.deepEqual(
    chartModelData({
      models: { 'claude-opus-4-8': 5 },
      model_sessions: { 'claude-opus-4-8': 2, 'mistral-5-0-flash': 3 },
      model_call_counts_available: false,
    }),
    { entries: [['claude-opus-4-8', 2], ['mistral-5-0-flash', 3]], metric: 'sessions' },
  );
});

test('chartModelData filters non-numeric values and handles empty fallbacks', () => {
  assert.deepEqual(
    chartModelData({ models: { a: 5, b: null }, model_call_counts_available: true }),
    { entries: [['a', 5]], metric: 'calls' },
  );
  // No session counts to fall back to — keep (possibly empty) call counts.
  assert.deepEqual(
    chartModelData({ models: {}, model_sessions: {}, model_call_counts_available: false }),
    { entries: [], metric: 'calls' },
  );
});

test('extractWarnings surfaces stats_complete=false with skipped sessions as partial totals', () => {
  const w = extractWarnings({ stats_complete: false, sessions: 3, api_calls: 10, skipped_sessions: 2 });
  assert.equal(w.length, 1);
  assert.match(w[0], /Totals may be partial \(2 skipped sessions\)/);
  assert.match(w[0], /numeric cards may not include all sessions/);
});

test('extractWarnings partial warning mentions uncertain parent/child overlap', () => {
  const w = extractWarnings({ stats_complete: false, sessions: 4, api_calls: 10, double_counting_uncertain: true });
  assert.equal(w.length, 1);
  assert.match(w[0], /Totals may be partial \(parent\/child overlap uncertain\)/);
  const both = extractWarnings({
    stats_complete: false, sessions: 4, api_calls: 10,
    skipped_sessions: 1, skipped_child_sessions: 1, double_counting_uncertain: true,
  });
  assert.equal(both.length, 1);
  assert.match(both[0], /\(2 skipped sessions, parent\/child overlap uncertain\)/);
});

test('extractWarnings does not duplicate backend gap warnings', () => {
  const w = extractWarnings({
    stats_complete: false,
    sessions: 3,
    api_calls: 10,
    skipped_sessions: 1,
    skipped_child_sessions: 1,
    warnings: ['Skipped child-abc: independent meta.json is missing'],
  });
  assert.deepEqual(w, ['Skipped child-abc: independent meta.json is missing']);
  const overlapNoted = extractWarnings({
    stats_complete: false,
    sessions: 3,
    api_calls: 10,
    double_counting_uncertain: true,
    warnings: ['Included child-abc from independent metadata; parent overlap is unverified'],
  });
  assert.deepEqual(overlapNoted, ['Included child-abc from independent metadata; parent overlap is unverified']);
});

test('extractWarnings makes cost partiality explicit without claiming token totals are partial', () => {
  // Mixed priced/unpriced under the current contract: numeric priced-session
  // subtotal with pricing_complete=false. Cost partiality must be explicit...
  const w = extractWarnings({
    stats_complete: false, sessions: 3, api_calls: 10,
    cost: 1.25, pricing_complete: false, pricing_status: 'partial',
    unpriced_sessions: 1, unpriced_models: ['zai-glm-5-3-max'],
  });
  assert.equal(w.length, 1);
  assert.match(w[0], /1 session used models without pricing/);
  assert.match(w[0], /models: zai-glm-5-3-max/);
  assert.match(w[0], /excluded from API Value/);
  assert.match(w[0], /partial subtotal covering priced sessions only/);
  // ...while token totals must not be called partial (no skipped/overlap gap).
  assert.ok(!w.some(x => /Totals may be partial/.test(x)), 'token totals must not be called partial');
});

test('extractWarnings describes all-unpriced selections as API Value showing -', () => {
  const w = extractWarnings({
    sessions: 2, api_calls: null, cost: null,
    unpriced_sessions: 2, unpriced_models: ['unknown-model'],
  });
  assert.equal(w.length, 1);
  assert.match(w[0], /2 sessions used models without pricing/);
  assert.match(w[0], /excluded from API Value, which shows -/);
  assert.ok(!/partial subtotal/.test(w[0]), 'no subtotal exists when all sessions are unpriced');
});

test('extractWarnings shows backend-provided rate URLs for unpriced sessions', () => {
  const w = extractWarnings({
    cost: 0.5, unpriced_sessions: 1,
    pricing_sources: [
      'https://platform.claude.com/docs/en/about-claude/pricing',
      'https://docs.mistral.ai/inference/pricing',
    ],
  });
  assert.equal(w.length, 1);
  assert.match(w[0], /partial subtotal covering priced sessions only/);
  assert.match(w[0], /rates: https:\/\/platform\.claude\.com\/docs\/en\/about-claude\/pricing, https:\/\/docs\.mistral\.ai\/inference\/pricing/);
  // Single pricing_source string is used when pricing_sources is absent.
  const single = extractWarnings({ cost: 0.5, unpriced_sessions: 1, pricing_source: 'https://example.com/rates' });
  assert.match(single[0], /rates: https:\/\/example\.com\/rates/);
});

test('extractWarnings stays quiet when stats_complete is true', () => {
  assert.deepEqual(extractWarnings({ stats_complete: true, sessions: 2, api_calls: 10, skipped_sessions: 0 }), []);
  assert.deepEqual(extractWarnings({ stats_complete: true, sessions: 0, api_calls: null, api_calls_available: false }), []);
});

test('tokenCardPresentation labels uncached input and exposes reported/cached totals', () => {
  assert.deepEqual(tokenCardPresentation({
    source: 'vibe',
    input_tokens: 1_502_345,
    reported_input_tokens: 45_195_209,
    cached_input_tokens: 43_692_864,
  }), {
    label: 'Uncached Input',
    detail: 'Reported 45.2M · Cached 43.7M',
  });
});

test('tokenCardPresentation includes zero values instead of dropping them', () => {
  assert.deepEqual(tokenCardPresentation({
    source: 'vibe',
    input_tokens: 0,
    reported_input_tokens: 0,
    cached_input_tokens: 0,
  }), {
    label: 'Uncached Input',
    detail: 'Reported 0 · Cached 0',
  });
});

test('tokenCardPresentation does not invent details for legacy or combined scopes', () => {
  assert.deepEqual(tokenCardPresentation({ source: 'claude', input_tokens: 1000 }), {
    label: 'Uncached Input', detail: '',
  });
  assert.deepEqual(tokenCardPresentation({
    source: 'all',
    input_tokens: 100,
    reported_input_tokens: 150,
    cached_input_tokens: 50,
  }), {
    label: 'Uncached Input', detail: '',
  });
  assert.deepEqual(tokenCardPresentation(null), { label: 'Uncached Input', detail: '' });
});

test('tokenCardPresentation rejects inconsistent token data rather than displaying it', () => {
  assert.deepEqual(tokenCardPresentation({
    source: 'vibe',
    input_tokens: 100,
    reported_input_tokens: 999,
    cached_input_tokens: 50,
  }), { label: 'Uncached Input', detail: '' });
  assert.deepEqual(tokenCardPresentation({
    source: 'vibe',
    input_tokens: -1,
    reported_input_tokens: 100,
    cached_input_tokens: 101,
  }), { label: 'Uncached Input', detail: '' });
});

test('chartMetricLabel names the metric instead of generic model usage', () => {
  assert.equal(chartMetricLabel('sessions'), 'Sessions by model');
  assert.equal(chartMetricLabel('calls'), 'API calls by model');
});

test('chartMetricLabel uses a safe fallback for unknown metrics', () => {
  assert.equal(chartMetricLabel(null), 'Model usage');
  assert.equal(chartMetricLabel(undefined), 'Model usage');
  assert.equal(chartMetricLabel('tokens'), 'Model usage');
});

test('analysis caps Claude selections at the API limit', () => {
  const sessions = Array(20).fill({ source: 'claude' });
  assert.equal(analyzeSelectionState(sessions).disabled, false);
  assert.equal(analyzeSelectionState([...sessions, sessions[0]]).disabled, true);
});

test('subagents without models contribute tokens but no cost', () => {
  const warnings = extractWarnings({
    cost: 1, unpriced_sessions: 1, sessions: 1,
    sessions_list: [{ source: 'vibe', child_session: true, model: null, cost: null }],
  });
  assert.match(warnings[0], /1 Vibe subagent has no recorded model/);
  assert.match(warnings[0], /Tokens included/);
});

test('pricing labels distinguish coverage, freshness and inferred rates', () => {
  const { priceLabel } = require('./format.js');
  const estimated = { cost: 5, pricing_estimated: true };
  assert.equal(priceLabel(estimated), 'API Value (estimated)');
  assert.equal(priceLabel({ ...estimated, usage_provisional: true }), 'API Value (updating)');
  assert.equal(priceLabel({ ...estimated, pricing_complete: false }), 'API Value (partial)');
  assert.equal(priceLabel({ cost: 0 }), 'API Value');
});
