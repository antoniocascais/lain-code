const state = {
  selectedProjects: new Set(),
  source: 'all',
  sourceEpoch: 0,
  statsSeq: 0,
  datePreset: 'today',
  customStart: '',
  customEnd: '',
  customStartTime: '00:00',
  customEndTime: '23:59',
  sortColumn: 'date',
  sortDirection: 'desc',
  projectsData: {},
  statsData: null,
  chart: null,
  selectedSessions: new Set(),
  analyzeAvailable: false,
};

const CHART_COLORS = ['#00ff41', '#e63946', '#ffa500', '#00d4ff', '#ff00ff', '#ffff00', '#7b68ee', '#ff6b6b'];

function esc(s) {
  // Pure implementation in format.js so node tests can cover attribute safety.
  return escapeHtml(s);
}

// formatNumber/formatCost/normalizeSource/sourceLabel live in format.js (pure, node-testable).
function sourceBadgeHtml(source) {
  const src = normalizeSource(source);
  return `<span class="src-badge src-${src}">${sourceLabel(src)}</span>`;
}

function localToUTC(dateStr, timeStr) {
  const dt = new Date(`${dateStr}T${timeStr}:00`);
  return dt.toISOString().slice(0, 16);
}

function computeDateRange(preset) {
  const today = new Date();
  const fmt = d => d.toISOString().slice(0, 10);

  switch (preset) {
    case 'today': return { start: fmt(today), end: fmt(today) };
    case 'yesterday': {
      const y = new Date(today);
      y.setDate(y.getDate() - 1);
      return { start: fmt(y), end: fmt(y) };
    }
    case '7d': {
      const d = new Date(today);
      d.setDate(d.getDate() - 6);
      return { start: fmt(d), end: fmt(today) };
    }
    case '30d': {
      const d = new Date(today);
      d.setDate(d.getDate() - 29);
      return { start: fmt(d), end: fmt(today) };
    }
    case 'custom': {
      let start = state.customStart;
      let end = state.customEnd;
      if (start && state.customStartTime) {
        start = localToUTC(start, state.customStartTime);
      }
      if (end && state.customEndTime) {
        end = localToUTC(end, state.customEndTime);
      }
      return { start, end };
    }
    default:
      return { start: '', end: '' };
  }
}

async function fetchProjects(epoch = state.sourceEpoch, retryMs = 0) {
  let res, data;
  try {
    res = await fetch('/api/projects?source=' + encodeURIComponent(state.source));
    if (!res.ok) throw new Error('Projects request failed');
    data = await res.json();
    if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('Invalid projects');
  } catch {
    if (epoch !== state.sourceEpoch) return;
    document.getElementById('project-list').textContent = 'Projects unavailable. Retrying…';
    const delay = retryDelay(retryMs || 1250, res?.headers.get('Retry-After'));
    setTimeout(() => {
      if (epoch === state.sourceEpoch) fetchProjects(epoch, delay);
    }, delay);
    return;
  }
  // Late response from an older source switch must not reset selections or render.
  if (epoch !== state.sourceEpoch) return;
  state.projectsData = data;
  const list = document.getElementById('project-list');
  const entries = Object.values(state.projectsData).sort((a, b) => a.name.localeCompare(b.name));

  document.getElementById('project-count').textContent = entries.length;
  state.selectedProjects = new Set();

  list.innerHTML = entries.map(p => `
    <label class="project-item" data-folder="${esc(p.folder)}">
      <input type="checkbox">
      <span class="name" title="${esc(p.folder)}">${esc(p.name)}</span>
      ${sourceBadgeHtml(p.source)}
      <span class="count">${p.sessions}</span>
    </label>
  `).join('');

  list.querySelectorAll('.project-item').forEach(item => {
    const cb = item.querySelector('input');
    const folder = item.dataset.folder;
    cb.addEventListener('change', () => {
      if (cb.checked) {
        state.selectedProjects.add(folder);
        item.classList.add('active');
      } else {
        state.selectedProjects.delete(folder);
        item.classList.remove('active');
      }
      fetchStats();
    });
  });

  applyClaudeToggle(localStorage.getItem('lain-hide-claude') === '1');
}

async function fetchStats(epoch = state.sourceEpoch, retryMs = 0) {
  // Monotonic sequence: only the latest-started stats request may render, even
  // within one sourceEpoch (rapid date/project clicks must not render stale data).
  const seq = ++state.statsSeq;
  const { start, end } = computeDateRange(state.datePreset);
  const projects = [...state.selectedProjects].join(',');
  const params = new URLSearchParams();
  params.set('source', state.source);
  if (projects) params.set('projects', projects);
  if (start) params.set('start', start);
  if (end) params.set('end', end);

  const error = document.getElementById('stats-error');
  let res, data;
  try {
    res = await fetch('/api/stats?' + params);
    if (!res.ok) throw new Error('Stats request failed');
    data = await res.json();
    if (!Array.isArray(data?.sessions_list)) throw new Error('Missing sessions');
  } catch {
    if (epoch !== state.sourceEpoch || seq !== state.statsSeq) return;
    const transient = !res || res.ok || res.status === 429 || res.status >= 500;
    const delay = retryDelay(retryMs || 1250, res?.headers.get('Retry-After'));
    error.hidden = false;
    error.textContent = 'Stats unavailable. ' + (state.statsData ? 'Showing previous results. ' : '')
      + (transient ? `Retrying in ${Math.ceil(delay / 1000)}s.` : 'Check the selected filters.');
    if (transient) scheduleUsageRefresh(epoch, seq, delay);
    return;
  }
  if (epoch !== state.sourceEpoch || seq !== state.statsSeq) return;
  if (retryMs && state.selectedSessions.size) {
    scheduleUsageRefresh(epoch, seq, retryMs, 2500);
    return;
  }
  error.hidden = true;
  state.statsData = data;

  renderCards(data);
  renderChart(data);
  renderTable(data.sessions_list);
  if (data.vibe_updating_sessions) scheduleUsageRefresh(epoch, seq);
}

function scheduleUsageRefresh(epoch, seq, delay = 2500, wait = delay) {
  setTimeout(() => {
    if (epoch !== state.sourceEpoch || seq !== state.statsSeq) return;
    // Rendering the table resets checkbox selections.
    if (state.selectedSessions.size || document.hidden) {
      scheduleUsageRefresh(epoch, seq, delay, 2500);
      return;
    }
    fetchStats(epoch, delay);
  }, wait);
}

function renderCards(stats) {
  const calls = document.getElementById('stat-calls');
  calls.textContent = formatNumber(stats.api_calls);
  const tip = callsTooltip(stats);
  calls.parentElement.title = tip;
  const info = document.getElementById('calls-info');
  info.hidden = !tip;
  info.setAttribute('aria-label', tip);
  const updating = document.getElementById('stat-updating');
  const pending = stats.vibe_updating_sessions;
  updating.hidden = !pending;
  updating.textContent = pending ? `Usage updating for ${pending} session${pending === 1 ? '' : 's'}` : '';
  const detail = document.getElementById('stat-cost-detail');
  detail.textContent = fallbackDetail(stats);
  detail.hidden = !detail.textContent;
  document.getElementById('stat-sessions').textContent = formatNumber(stats.sessions);
  const inputCard = tokenCardPresentation(stats);
  document.getElementById('stat-input-label').textContent = inputCard.label;
  document.getElementById('stat-input-detail').textContent = inputCard.detail;
  document.getElementById('stat-input').textContent = formatNumber(stats.input_tokens);
  document.getElementById('stat-output').textContent = formatNumber(stats.output_tokens);
  document.getElementById('stat-cost').textContent = formatCost(stats.cost);
  document.getElementById('stat-cost-label').textContent = priceLabel(stats);

  const warnings = extractWarnings(stats);
  const warnEl = document.getElementById('stats-warnings');
  if (warnings.length) {
    warnEl.style.display = '';
    warnEl.innerHTML = warnings.map(w => `<div class="stats-warning">&#9888; ${esc(w)}</div>`).join('');
  } else {
    warnEl.style.display = 'none';
    warnEl.innerHTML = '';
  }
}

function renderChart(stats) {
  // Falls back to per-model session counts when call counts are unavailable (Vibe).
  const { entries, metric } = chartModelData(stats);
  const models = entries.sort((a, b) => b[1] - a[1]);
  const total = models.reduce((s, [, c]) => s + c, 0);
  const canvas = document.getElementById('model-chart');
  const legend = document.getElementById('chart-legend');

  if (state.chart) {
    state.chart.destroy();
    state.chart = null;
  }

  if (!models.length) {
    canvas.style.display = 'none';
    legend.innerHTML = '<div class="loading">No data</div>';
    return;
  }
  canvas.style.display = typeof Chart === 'undefined' ? 'none' : 'block';

  if (typeof Chart !== 'undefined') state.chart = new Chart(canvas, {
    type: 'doughnut',
    data: {
      labels: models.map(([m]) => m),
      datasets: [{
        data: models.map(([, c]) => c),
        backgroundColor: models.map((_, i) => CHART_COLORS[i % CHART_COLORS.length]),
        borderWidth: 0,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: true,
      cutout: '65%',
      plugins: {
        legend: { display: false },
        tooltip: {
          backgroundColor: () => getComputedStyle(document.documentElement).getPropertyValue('--tooltip-bg').trim(),
          titleColor: () => getComputedStyle(document.documentElement).getPropertyValue('--text-primary').trim(),
          bodyColor: () => getComputedStyle(document.documentElement).getPropertyValue('--text-primary').trim(),
          titleFont: { family: 'Share Tech Mono' },
          bodyFont: { family: 'Share Tech Mono' },
        },
      },
    },
  });

  const metricNote = metric === 'sessions'
    ? `${chartMetricLabel(metric)} — per-model call counts are unavailable for Vibe`
    : chartMetricLabel(metric);
  legend.innerHTML = `<div class="legend-note">${esc(metricNote)}</div>`
    + models.map(([m, c], i) => {
    const pct = total ? (c / total * 100).toFixed(1) : 0;
    const color = CHART_COLORS[i % CHART_COLORS.length];
    return `<div class="legend-item">
      <span class="legend-color" style="background:${color}"></span>
      <span class="legend-name">${esc(m)}</span>
      <span class="legend-count">${formatNumber(c)}</span>
      <span class="legend-pct">${pct}%</span>
    </div>`;
  }).join('');
}

function renderTable(sessions) {
  const sorted = [...sessions].sort((a, b) => {
    const col = state.sortColumn;
    let va = a[col], vb = b[col];
    if (col === 'models') {
      va = Object.keys(a.models).join(',');
      vb = Object.keys(b.models).join(',');
    }
    if (col === 'source') {
      va = normalizeSource(a.source);
      vb = normalizeSource(b.source);
    }
    if (va == null) va = '';
    if (vb == null) vb = '';
    const cmp = typeof va === 'number' ? va - vb : String(va).localeCompare(String(vb));
    return state.sortDirection === 'asc' ? cmp : -cmp;
  });

  state.sortedSessions = sorted;

  // Clear selection on re-render (sort/filter changes indices)
  state.selectedSessions.clear();
  updateAnalyzeButton();
  const selectAllCb = document.getElementById('select-all-sessions');
  if (selectAllCb) selectAllCb.checked = false;

  const tbody = document.getElementById('sessions-body');
  tbody.innerHTML = sorted.map((s, i) => `<tr class="clickable-row" data-session-idx="${i}">
    <td class="td-select"><input type="checkbox" class="session-select" data-idx="${i}"></td>
    <td>${esc(s.date || '-')}</td>
    <td>${esc(s.project || '-')}</td>
    <td>${sourceBadgeHtml(s.source)}${s.child_session ? ' · subagent' : ''}</td>
    <td class="title-cell" title="${esc(s.title || s.session_id)}">${esc(s.title || s.session_id.slice(0, 8))}</td>
    <td class="models-cell">${Object.keys(s.models).map(m => esc(shortModelName(m))).join(', ') || 'unknown'}</td>
    <td class="num">${formatNumber(s.api_calls)}</td>
    <td class="num">${formatNumber(s.input_tokens)}</td>
    <td class="num">${formatNumber(s.output_tokens)}</td>
    <td class="num">${formatNumber(s.cache_read_tokens)}</td>
    <td class="num">${formatNumber(s.cache_create_tokens)}</td>
    <td class="num cost-cell" title="${s.pricing_fallback ? esc('Estimated at root rates for ' + s.pricing_model) : ''}">${s.pricing_fallback ? '≈' : ''}${formatCost(s.cost)}</td>
  </tr>`).join('');

  // Update sort arrows
  document.querySelectorAll('#sessions-table th[data-col]').forEach(th => {
    const arrow = th.querySelector('.sort-arrow');
    if (th.dataset.col === state.sortColumn) {
      arrow.textContent = state.sortDirection === 'asc' ? ' \u25b2' : ' \u25bc';
    } else {
      arrow.textContent = '';
    }
  });
}

// Event listeners — select/deselect all buttons (user requested split)
function setAllProjects(selected) {
  document.querySelectorAll('.project-item').forEach(item => {
    if (item.classList.contains('hidden')) return;
    const cb = item.querySelector('input');
    cb.checked = selected;
    if (selected) {
      state.selectedProjects.add(item.dataset.folder);
      item.classList.add('active');
    } else {
      state.selectedProjects.delete(item.dataset.folder);
      item.classList.remove('active');
    }
  });
  fetchStats();
}

function updateProjectCount() {
  const visible = document.querySelectorAll('.project-item:not(.hidden)').length;
  document.getElementById('project-count').textContent = visible;
}

function applyClaudeToggle(active) {
  const btn = document.getElementById('hide-claude');
  btn.classList.toggle('active', active);
  document.querySelectorAll('.project-item').forEach(item => {
    const folder = item.dataset.folder;
    if (active && folder.startsWith('-home-') && folder.includes('--claude')) {
      item.querySelector('input').checked = false;
      state.selectedProjects.delete(folder);
      item.classList.remove('active');
    }
  });
  filterProjects();
}

document.getElementById('hide-claude').addEventListener('click', () => {
  const btn = document.getElementById('hide-claude');
  const nowActive = !btn.classList.contains('active');
  applyClaudeToggle(nowActive);
  if (nowActive) {
    localStorage.setItem('lain-hide-claude', '1');
  } else {
    localStorage.removeItem('lain-hide-claude');
  }
  fetchStats();
});

document.getElementById('select-all').addEventListener('click', () => setAllProjects(true));
document.getElementById('deselect-all').addEventListener('click', () => setAllProjects(false));

// Source filter — switching sources invalidates project/session selections and
// any open panel, since folder keys and filepaths are only meaningful per root.
document.querySelectorAll('.source-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    const next = btn.dataset.source;
    if (next === state.source) return;
    state.source = next;
    // Bump the epoch so late projects/stats responses from the previous source
    // are discarded instead of rendering under the newly active button.
    const epoch = ++state.sourceEpoch;
    document.querySelectorAll('.source-btn').forEach(b => b.classList.toggle('active', b === btn));
    state.selectedProjects = new Set();
    state.statsData = null;
    document.getElementById('stats-error').hidden = true;
    renderCards({});
    renderChart({});
    renderTable([]);
    // Clear the old source's project list immediately: its folder keys are only
    // valid for the old root and must not be clickable while the new fetch flies.
    document.getElementById('project-list').innerHTML = '';
    document.getElementById('project-count').textContent = '0';
    if (typeof closeSessionPanel === 'function') closeSessionPanel();
    if (typeof closeAnalyzePanel === 'function') closeAnalyzePanel();
    fetchProjects(epoch);
    fetchStats(epoch);
  });
});

document.querySelectorAll('.preset-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.preset-btn').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    const custom = btn.dataset.preset === 'custom';
    document.getElementById('date-custom').classList.toggle('visible', custom);
    if (custom) return;
    state.datePreset = btn.dataset.preset;
    fetchStats();
  });
});

document.getElementById('apply-dates').addEventListener('click', () => {
  state.datePreset = 'custom';
  state.customStart = document.getElementById('date-start').value;
  state.customEnd = document.getElementById('date-end').value;
  state.customStartTime = document.getElementById('time-start').value || '00:00';
  state.customEndTime = document.getElementById('time-end').value || '23:59';
  fetchStats();
});

document.querySelectorAll('#sessions-table th[data-col]').forEach(th => {
  th.addEventListener('click', () => {
    const col = th.dataset.col;
    if (state.sortColumn === col) {
      state.sortDirection = state.sortDirection === 'asc' ? 'desc' : 'asc';
    } else {
      state.sortColumn = col;
      state.sortDirection = 'desc';
    }
    if (state.statsData) renderTable(state.statsData.sessions_list);
  });
});

document.getElementById('sidebar-toggle').addEventListener('click', () => {
  document.getElementById('sidebar').classList.toggle('open');
});

// Session panel — event delegation for table row clicks
document.getElementById('sessions-body').addEventListener('click', e => {
  // Don't open session panel when clicking checkboxes
  if (e.target.classList.contains('session-select')) {
    const idx = parseInt(e.target.dataset.idx);
    if (e.target.checked) {
      state.selectedSessions.add(idx);
    } else {
      state.selectedSessions.delete(idx);
    }
    updateAnalyzeButton();
    return;
  }
  const row = e.target.closest('.clickable-row');
  if (!row) return;
  const session = state.sortedSessions?.[parseInt(row.dataset.sessionIdx)];
  if (session) openSessionPanel(session);
});

// Select-all checkbox for sessions
document.getElementById('select-all-sessions').addEventListener('change', e => {
  const checked = e.target.checked;
  state.selectedSessions.clear();
  document.querySelectorAll('.session-select').forEach(cb => {
    cb.checked = checked;
    if (checked) state.selectedSessions.add(parseInt(cb.dataset.idx));
  });
  updateAnalyzeButton();
});

function updateAnalyzeButton() {
  const btn = document.getElementById('analyze-btn');
  if (!state.analyzeAvailable) return;
  const selected = [...state.selectedSessions]
    .map(idx => state.sortedSessions?.[idx])
    .filter(Boolean);
  // analyzeSelectionState blocks any selection containing Vibe sessions (Claude-only analysis).
  const { disabled, reason } = analyzeSelectionState(selected);
  btn.disabled = disabled;
  btn.textContent = selected.length > 0 ? `Analyze (${selected.length})` : 'Analyze';
  btn.title = reason;
}

// Project search — respects claude toggle
document.getElementById('project-search').addEventListener('input', filterProjects);
function filterProjects() {
  const query = document.getElementById('project-search').value.toLowerCase();
  const claudeHidden = document.getElementById('hide-claude').classList.contains('active');
  document.querySelectorAll('.project-item').forEach(item => {
    const name = item.querySelector('.name').textContent.toLowerCase();
    const folder = item.dataset.folder.toLowerCase();
    const matchesSearch = !query || name.includes(query) || folder.includes(query);
    const isClaude = folder.startsWith('-home-') && folder.includes('--claude');
    item.classList.toggle('hidden', !matchesSearch || (claudeHidden && isClaude));
  });
  updateProjectCount();
}

// Theme toggle — init handled by inline script in <head> to prevent flash
document.getElementById('theme-toggle').addEventListener('click', () => {
  const root = document.documentElement;
  const next = root.getAttribute('data-theme') === 'light' ? '' : 'light';
  if (next) {
    root.setAttribute('data-theme', next);
    localStorage.setItem('lain-theme', next);
  } else {
    root.removeAttribute('data-theme');
    localStorage.removeItem('lain-theme');
  }
  // Re-render chart so tooltip colors pick up new vars
  if (state.statsData) renderChart(state.statsData);
});

// Sidebar resize
(() => {
  const handle = document.getElementById('sidebar-resize');
  const sidebar = document.getElementById('sidebar');
  const main = document.querySelector('.main');
  let dragging = false;

  handle.addEventListener('mousedown', (e) => {
    e.preventDefault();
    dragging = true;
    handle.classList.add('dragging');
    document.body.classList.add('sidebar-resizing');
  });

  document.addEventListener('mousemove', (e) => {
    if (!dragging) return;
    const width = Math.max(200, Math.min(600, e.clientX));
    sidebar.style.width = width + 'px';
    main.style.marginLeft = width + 'px';
  });

  document.addEventListener('mouseup', () => {
    if (!dragging) return;
    dragging = false;
    handle.classList.remove('dragging');
    document.body.classList.remove('sidebar-resizing');
  });
})();

// Check analyze availability
fetch('/api/analyze/status').then(r => r.json()).then(data => {
  state.analyzeAvailable = data.available;
  if (data.available) {
    document.getElementById('analyze-btn').style.display = '';
    updateAnalyzeButton();
  }
}).catch(() => {});

// Init
fetchProjects();
fetchStats();
