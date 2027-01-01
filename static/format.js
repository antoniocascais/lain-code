// Shared display formatters and pure helpers. Loaded as a plain script (browser global) and
// require()-able from node tests via the module guard below. Keep this file free of DOM
// side effects so node --test can import it directly.
function shortModelName(m) {
  // Keep full family+version so opus-4-8 doesn't collapse to "opus-4".
  const parts = m.replace(/^claude-/, '').replace(/\[[^\]]*\]$/, '').split('-');
  if (/^\d{6,}$/.test(parts[parts.length - 1])) parts.pop();
  return parts.join('-');
}

function formatNumber(n) {
  if (n == null) return '-';
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + 'M';
  if (n >= 1_000) return (n / 1_000).toFixed(1) + 'K';
  return n.toLocaleString();
}

function formatCost(n) {
  if (n == null) return '-';
  return '$' + n.toFixed(2);
}

// Reported Vibe input includes cached tokens; never present the uncached subset as the total.
function tokenCardPresentation(stats) {
  const presentation = { label: 'Uncached Input', detail: '' };
  if (!stats || stats.source !== 'vibe') return presentation;
  const uncached = stats.input_tokens;
  const reported = stats.reported_input_tokens;
  const cached = stats.cached_input_tokens;
  if (![uncached, reported, cached].every(v => Number.isFinite(v) && v >= 0)) return presentation;
  if (reported !== uncached + cached) return presentation;
  presentation.detail = `Reported ${formatNumber(reported)} · Cached ${formatNumber(cached)}`;
  return presentation;
}

// Pure escaping for text + attribute contexts: DOM textContent->innerHTML leaves
// quotes raw (breaks title="..."). Null/undefined -> "" deliberately, verified in
// headless Chromium to match textContent=null (yields "", not the string "null").
function escapeHtml(s) {
  if (s == null) return '';
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

// Sessions from older backends have no source field; default to claude so the
// combined UI never mislabels a Claude session.
function normalizeSource(source) {
  return source === 'vibe' ? 'vibe' : 'claude';
}

function sourceLabel(source) {
  return normalizeSource(source) === 'vibe' ? 'Vibe' : 'Claude';
}

// Vibe reports input with cached input already included; the normalized fields
// split them apart. Surface the raw reported values so nothing is lost.
function vibeTokenSummary(session) {
  if (!session || normalizeSource(session.source) !== 'vibe') return '';
  const parts = [];
  if (session.reported_input_tokens != null) parts.push(`reported in: ${formatNumber(session.reported_input_tokens)}`);
  if (session.cached_input_tokens != null) parts.push(`cached in: ${formatNumber(session.cached_input_tokens)}`);
  if (session.total_tokens != null) parts.push(`total: ${formatNumber(session.total_tokens)}`);
  return parts.join(' · ');
}

// Workflow analysis is Claude-only: Vibe transcripts must never be transmitted
// to the Claude SDK or any external service, so mixed selections are blocked.
function analyzeSelectionState(sessions) {
  const list = (sessions || []).filter(Boolean);
  if (list.length === 0) {
    return { disabled: true, reason: 'Select sessions to analyze' };
  }
  const vibeCount = list.filter(s => normalizeSource(s.source) === 'vibe').length;
  if (vibeCount > 0) {
    return {
      disabled: true,
      reason: 'Workflow analysis is Claude-only — remove the Vibe session(s) from the selection; Vibe transcripts are never sent to external services',
    };
  }
  if (list.length > 20) {
    return { disabled: true, reason: 'Select at most 20 sessions to analyze' };
  }
  return {
    disabled: false,
    reason: `Analyze ${list.length} session${list.length > 1 ? 's' : ''}`,
  };
}

function retryDelay(previous, retryAfter) {
  const delay = Math.min(30000, previous * 2);
  if (!retryAfter) return delay;
  const requested = /^\d+$/.test(retryAfter) ? Number(retryAfter) * 1000 : Date.parse(retryAfter) - Date.now();
  return Number.isFinite(requested) ? Math.min(2147483647, Math.max(delay, requested)) : delay;
}

function priceLabel(stats) {
  if (stats.cost == null) return 'API Value';
  if (stats.pricing_complete === false) return 'API Value (partial)';
  if (stats.usage_provisional) return 'API Value (updating)';
  return stats.pricing_estimated ? 'API Value (estimated)' : 'API Value';
}

function callsTooltip(stats) {
  const sessions = stats.sessions_list || [];
  if (!(stats.sessions ?? sessions.length)) return '';
  if (stats.vibe_sessions || sessions.some(s => s?.source === 'vibe')) {
    return 'Vibe does not save a complete API call count. Select Claude to see Claude calls.';
  }
  if (stats.api_calls == null || stats.api_calls_available === false ||
      stats.api_calls_complete === false || sessions.some(s => s?.api_calls == null)) {
    return 'API call counts are incomplete for this selection.';
  }
  return '';
}

function fallbackDetail(stats) {
  const n = stats.pricing_fallback_sessions;
  if (!n) return '';
  return `${formatCost(stats.pricing_fallback_cost)} estimated for ${n} subagent${n === 1 ? '' : 's'} at root rates`;
}

function extractWarnings(stats) {
  if (!stats) return [];
  const warnings = [];
  const sessions = Array.isArray(stats.sessions_list) ? stats.sessions_list.filter(Boolean) : [];
  const backendWarnings = Array.isArray(stats.warnings)
    ? stats.warnings.filter(w => typeof w === 'string' && w)
    : [];

  let unpriced = typeof stats.unpriced_sessions === 'number' ? stats.unpriced_sessions : 0;
  if (!unpriced) {
    unpriced = sessions.filter(s =>
      s.unpriced === true || s.pricing_available === false ||
      (normalizeSource(s.source) === 'vibe' && s.cost == null)).length;
  }
  if (unpriced > 0) {
    const models = Array.isArray(stats.unpriced_models)
      ? stats.unpriced_models.filter(m => typeof m === 'string' && m)
      : [];
    const modelNote = models.length ? ` (models: ${models.join(', ')})` : '';
    // Rate URLs come from the backend when provided (mixed sources list several).
    let rateUrls = Array.isArray(stats.pricing_sources)
      ? stats.pricing_sources.filter(u => typeof u === 'string' && u)
      : [];
    if (!rateUrls.length && typeof stats.pricing_source === 'string' && stats.pricing_source) {
      rateUrls = [stats.pricing_source];
    }
    const rates = rateUrls.length ? [...new Set(rateUrls)].join(', ') : 'https://docs.mistral.ai/inference/pricing';
    // Cost partiality only: unpriced sessions are excluded from the subtotal.
    // Token-total completeness is separate — only skipped/overlap gaps affect it.
    const costNote = stats.cost != null
      ? 'excluded from API Value; it is a partial subtotal covering priced sessions only'
      : 'excluded from API Value, which shows -';
    const missingChildModels = sessions.filter(s => s.child_session && !s.model && s.cost == null).length;
    if (missingChildModels === unpriced) {
      const subject = unpriced === 1 ? '1 Vibe subagent has' : `${unpriced} Vibe subagents have`;
      warnings.push(`${subject} no recorded model. Tokens included, cost ${costNote}.`);
    } else {
      warnings.push(`${unpriced} session${unpriced > 1 ? 's' : ''} used models without pricing${modelNote} — ${costNote} (rates: ${rates})`);
    }
  }

  // stats_complete=false with skipped sessions or uncertain parent/child overlap
  // means the numeric cards are partial. The backend usually explains this in its
  // own warnings; only add a generic note when nothing already does. Pricing-only
  // incompleteness (unpriced models) is not a data gap — token totals stay complete.
  const skippedTotal = (typeof stats.skipped_sessions === 'number' ? stats.skipped_sessions : 0)
    + (typeof stats.skipped_child_sessions === 'number' ? stats.skipped_child_sessions : 0);
  const overlapUncertain = stats.double_counting_uncertain === true;
  if (stats.stats_complete === false && (skippedTotal > 0 || overlapUncertain)) {
    const gapExplained = warnings.concat(backendWarnings)
      .some(w => /skip|overlap|unverified|uncertain|partial|incomplete|double|not be read/i.test(w));
    if (!gapExplained) {
      const parts = [];
      if (skippedTotal > 0) parts.push(`${skippedTotal} skipped session${skippedTotal > 1 ? 's' : ''}`);
      if (overlapUncertain) parts.push('parent/child overlap uncertain');
      warnings.push(`Totals may be partial (${parts.join(', ')}) — numeric cards may not include all sessions`);
    }
  }

  warnings.push(...backendWarnings);
  return warnings;
}

// stats.models holds Claude per-model call counts only; when call counts are
// unavailable (vibe/all sources) fall back to per-model session counts so the
// chart is neither empty nor silently Claude-only.
function chartModelData(stats) {
  if (!stats) return { entries: [], metric: 'calls' };
  const callsAvailable = stats.model_call_counts_available !== false;
  const models = stats.models && typeof stats.models === 'object' ? stats.models : {};
  const modelSessions = stats.model_sessions && typeof stats.model_sessions === 'object' ? stats.model_sessions : {};
  const pick = callsAvailable || !Object.keys(modelSessions).length ? models : modelSessions;
  const entries = Object.entries(pick).filter(([, v]) => typeof v === 'number');
  return { entries, metric: pick === models ? 'calls' : 'sessions' };
}

function chartMetricLabel(metric) {
  if (metric === 'sessions') return 'Sessions by model';
  if (metric === 'calls') return 'API calls by model';
  return 'Model usage';
}

if (typeof module !== 'undefined' && module.exports) module.exports = {
  shortModelName,
  formatNumber,
  formatCost,
  escapeHtml,
  normalizeSource,
  sourceLabel,
  vibeTokenSummary,
  analyzeSelectionState,
  retryDelay,
  priceLabel,
  callsTooltip,
  fallbackDetail,
  extractWarnings,
  chartModelData,
  tokenCardPresentation,
  chartMetricLabel,
};
