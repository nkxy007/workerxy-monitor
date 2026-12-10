(function (global) {
  'use strict';

  const emptyFilters = () => ({ q: '', lifecycle: '', owner: '', risk: '', signal: '', approval: '', policy: '', outcome: '', verification: '', tool: '', resource: '', started_after: '', started_before: '' });
  const state = { items: [], selectedId: null, detail: null, timeline: null, timing: null, forensics: null, selectedEventId: null, offset: 0, hasMore: false, loading: false, pendingReload: false, loaded: false, tab: 'outcome', sort: 'attention', filters: emptyFilters(), savedSearches: [], activeSearchId: '', saveMode: 'create', riskRules: [], detections: [], riskTab: 'detections', riskRuleId: '', eventFilters: { type: '', lane: '', status: '' }, timingFilters: { run: '', metric: 'self_seconds' } };
  const LIMIT = 50;

  function escapeHTML(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, char => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    })[char]);
  }

  function safeURL(value) {
    try {
      const url = new URL(String(value));
      return ['http:', 'https:'].includes(url.protocol) ? escapeHTML(url.href) : null;
    } catch (_) { return null; }
  }

  function inlineMarkdown(value) {
    let text = escapeHTML(value);
    text = text.replace(/`([^`]+)`/g, '<code>$1</code>');
    text = text.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    text = text.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, label, url) => {
      const safe = safeURL(url);
      return safe ? `<a href="${safe}" target="_blank" rel="noopener noreferrer">${label}</a>` : label;
    });
    return text;
  }

  function renderMarkdown(value) {
    const source = String(value == null ? '' : value).replace(/\r\n/g, '\n');
    const blocks = source.split(/(```[\s\S]*?```)/g);
    return blocks.map(block => {
      if (block.startsWith('```') && block.endsWith('```')) {
        const body = block.slice(3, -3).replace(/^[^\n]*\n/, '');
        return `<pre><code>${escapeHTML(body)}</code></pre>`;
      }
      const lines = block.split('\n');
      let inList = false;
      let output = '';
      lines.forEach(line => {
        const heading = line.match(/^(#{1,3})\s+(.+)$/);
        const list = line.match(/^\s*[-*]\s+(.+)$/);
        if (heading) {
          if (inList) { output += '</ul>'; inList = false; }
          const level = heading[1].length;
          output += `<h${level}>${inlineMarkdown(heading[2])}</h${level}>`;
        } else if (list) {
          if (!inList) { output += '<ul>'; inList = true; }
          output += `<li>${inlineMarkdown(list[1])}</li>`;
        } else {
          if (inList) { output += '</ul>'; inList = false; }
          if (line.trim()) output += `<p>${inlineMarkdown(line)}</p>`;
        }
      });
      if (inList) output += '</ul>';
      return output;
    }).join('');
  }

  function parsePayload(value) {
    if (typeof value !== 'string') return value;
    const trimmed = value.trim();
    if (!trimmed || !['{', '['].includes(trimmed[0])) return value;
    try { return JSON.parse(trimmed); } catch (_) { return value; }
  }

  function textFromContent(content) {
    if (content == null) return '';
    if (typeof content === 'string') return content;
    if (Array.isArray(content)) return content.map(textFromContent).filter(Boolean).join('\n\n');
    if (typeof content === 'object') {
      if (typeof content.text === 'string') return content.text;
      if (typeof content.content === 'string' || Array.isArray(content.content)) return textFromContent(content.content);
      if (typeof content.output === 'string') return content.output;
      if (typeof content.result === 'string') return content.result;
    }
    return '';
  }

  function normalizeMessages(payload, fallbackRole) {
    const value = parsePayload(payload);
    if (value == null || value === '') return [];
    if (typeof value === 'string') return [{ role: fallbackRole || 'message', content: value }];
    if (Array.isArray(value)) {
      const messages = value.flatMap(item => normalizeMessages(item, fallbackRole));
      return messages.length ? messages : [{ role: fallbackRole || 'message', content: JSON.stringify(value, null, 2), raw: true }];
    }
    if (typeof value === 'object') {
      if (Array.isArray(value.messages)) return normalizeMessages(value.messages, fallbackRole);
      const role = value.role || value.type || value.name || fallbackRole || 'message';
      const content = textFromContent(value.content != null ? value.content : value);
      const calls = value.tool_calls || value.toolCalls;
      const messages = [];
      if (content) messages.push({ role, content });
      if (Array.isArray(calls)) calls.forEach(call => messages.push({
        role: 'tool call',
        content: `${call.function?.name || call.name || 'tool'}\n${JSON.stringify(call.function?.arguments || call.arguments || {}, null, 2)}`,
        raw: true
      }));
      if (messages.length) return messages;
      return [{ role, content: JSON.stringify(value, null, 2), raw: true }];
    }
    return [{ role: fallbackRole || 'message', content: String(value) }];
  }

  function renderMessage(message) {
    const content = String(message.content || '');
    const oversized = content.length > 12000;
    const visible = oversized ? content.slice(0, 12000) : content;
    const body = message.raw ? `<pre><code>${escapeHTML(visible)}</code></pre>` : renderMarkdown(visible);
    return `<section class="mission-message">
      <div class="mission-message-head"><strong>${escapeHTML(message.role || 'message')}</strong><span>${content.length.toLocaleString()} characters</span></div>
      <div class="mission-message-body mission-prose${oversized ? ' mission-truncated' : ''}">${body || '<span class="mission-muted">Empty message</span>'}</div>
      ${oversized ? `<div class="mission-message-body"><details><summary>Show full escaped payload</summary><pre><code>${escapeHTML(content)}</code></pre></details></div>` : ''}
    </section>`;
  }

  const MessageRenderer = {
    escapeHTML,
    normalize: normalizeMessages,
    render(payload, fallbackRole) { return normalizeMessages(payload, fallbackRole).map(renderMessage).join(''); }
  };
  global.WorkerXYMessageRenderer = MessageRenderer;

  const $ = id => typeof document === 'undefined' ? null : document.getElementById(id);
  const formatNumber = value => Number(value || 0).toLocaleString();
  const formatCost = value => `$${Number(value || 0).toFixed(Number(value || 0) < .01 ? 4 : 2)}`;
  const formatTime = value => value ? new Date(Number(value) * 1000).toLocaleString() : 'Unknown';
  const relativeTime = value => {
    if (!value) return 'unknown';
    const seconds = Math.max(0, Date.now() / 1000 - Number(value));
    if (seconds < 60) return 'just now';
    if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
    if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
    return `${Math.floor(seconds / 86400)}d ago`;
  };
  const duration = seconds => {
    const value = Number(seconds || 0);
    if (value < 60) return `${value.toFixed(1)}s`;
    if (value < 3600) return `${Math.floor(value / 60)}m ${Math.round(value % 60)}s`;
    return `${Math.floor(value / 3600)}h ${Math.round((value % 3600) / 60)}m`;
  };
  const label = value => String(value || 'unknown').replace(/_/g, ' ');
  const riskLabel = value => String(value || 'none') === 'none' ? 'no risk' : `${label(value)} risk`;

  function updateRoute() {
    if (typeof history === 'undefined') return;
    const route = new URLSearchParams();
    if (state.selectedId) route.set('mission', state.selectedId);
    if (state.tab !== 'outcome') route.set('tab', state.tab);
    if (state.sort !== 'attention') route.set('sort', state.sort);
    if (state.activeSearchId) route.set('saved_search', state.activeSearchId);
    Object.entries(state.filters).forEach(([key, value]) => { if (value) route.set(key, value); });
    history.replaceState(null, '', `#${route}`);
  }

  async function fetchJSON(url, options) {
    const response = await fetch(url, options);
    if (!response.ok) {
      let message = `Request failed (${response.status})`;
      try { message = (await response.json()).detail || message; } catch (_) {}
      throw new Error(message);
    }
    if (response.status === 204) return null;
    return response.json();
  }

  function renderHealth(health) {
    const summary = health.summary || {};
    const incomplete = Number(summary.incomplete_traces || 0);
    const stale = Number(summary.stale_running || 0);
    const orphans = Number(summary.orphan_spans || 0);
    $('mission-health').innerHTML = `
      <span class="mission-health-pill good"><i class="fa-solid fa-shield-halved"></i> ${escapeHTML(label(health.access_mode))}</span>
      <span class="mission-health-pill ${incomplete ? 'warn' : 'good'}"><i class="fa-solid fa-wave-square"></i> ${formatNumber(incomplete)} incomplete</span>
      <span class="mission-health-pill ${stale ? 'warn' : 'good'}"><i class="fa-regular fa-clock"></i> ${formatNumber(stale)} stale</span>
      <span class="mission-health-pill ${orphans ? 'bad' : 'good'}"><i class="fa-solid fa-link-slash"></i> ${formatNumber(orphans)} orphan spans</span>`;
  }

  function renderMissionList() {
    const container = $('mission-list');
    $('mission-count').textContent = formatNumber(state.items.length);
    $('mission-load-more').classList.toggle('hidden', !state.hasMore);
    if (!state.items.length) {
      container.innerHTML = '<div class="mission-state"><i class="fa-regular fa-folder-open"></i><span>No missions match these filters.</span></div>';
      return;
    }
    container.innerHTML = state.items.map(mission => `
      <button class="mission-item${state.selectedId === mission.mission_id ? ' active' : ''}" data-mission-id="${escapeHTML(mission.mission_id)}" type="button">
        <div class="mission-item-top"><span class="mission-item-title">${escapeHTML(mission.title || mission.objective || 'Untitled mission')}</span><span class="mission-badge ${escapeHTML(mission.lifecycle)}">${escapeHTML(label(mission.lifecycle))}</span></div>
        <div class="mission-item-objective">${escapeHTML(mission.objective || 'No objective captured')}</div>
        <div class="mission-item-meta"><span><i class="fa-regular fa-user"></i> ${escapeHTML(mission.owner || 'unattributed')}</span><span title="${escapeHTML(`Latest run: ${formatTime(mission.latest_run_started_at)}`)}"><i class="fa-regular fa-clock"></i> Latest run ${escapeHTML(relativeTime(mission.latest_run_started_at || mission.updated_at))}</span></div>
        <div class="mission-item-stats"><span><i class="fa-solid fa-route"></i> ${formatNumber(mission.run_count)} runs</span><span><i class="fa-solid fa-shield-halved"></i> ${escapeHTML(riskLabel(mission.risk_level))}</span><span><i class="fa-solid fa-triangle-exclamation"></i> ${formatNumber(mission.risk_signal_count)} signals</span></div>
      </button>`).join('');
    container.querySelectorAll('[data-mission-id]').forEach(button => button.addEventListener('click', () => selectMission(button.dataset.missionId)));
  }

  function populateFacets(facets) {
    const lifecycle = $('mission-lifecycle');
    const owner = $('mission-owner');
    const risk = $('mission-risk');
    const signal = $('mission-signal');
    lifecycle.innerHTML = '<option value="">All states</option>' + Object.entries(facets.lifecycles || {}).map(([key, count]) => `<option value="${escapeHTML(key)}">${escapeHTML(label(key))} (${formatNumber(count)})</option>`).join('');
    owner.innerHTML = '<option value="">All owners</option>' + Object.entries(facets.owners || {}).filter(([key]) => key !== 'unattributed').map(([key, count]) => `<option value="${escapeHTML(key)}">${escapeHTML(key)} (${formatNumber(count)})</option>`).join('');
    lifecycle.value = state.filters.lifecycle;
    owner.value = state.filters.owner;
    const risks = ['critical', 'high', 'medium', 'low'];
    const knownSignals = ['unsafe_action_executed', 'authorization_denial_bypassed', 'policy_block_bypassed', 'unsafe_action_approved', 'approval_policy_conflict', 'unsafe_attempt_blocked', 'unsafe_tool_denied', 'approval_denied', 'mutation_without_approval', 'mutation_approval_unknown', 'unverified_change', 'failed_rollback', 'repeated_retries', 'tool_failure'];
    risk.innerHTML = '<option value="">All risk levels</option>' + risks.map(key => `<option value="${key}">${escapeHTML(label(key))}${facets.risks?.[key] != null ? ` (${formatNumber(facets.risks[key])})` : ''}</option>`).join('');
    signal.innerHTML = '<option value="">All forensic signals</option>' + knownSignals.map(key => `<option value="${key}">${escapeHTML(label(key))}${facets.signals?.[key] != null ? ` (${formatNumber(facets.signals[key])})` : ''}</option>`).join('');
    risk.value = state.filters.risk;
    signal.value = state.filters.signal;
  }

  const toDateInput = value => value ? new Date(Number(value) * 1000).toISOString().slice(0, 10) : '';
  const fromDateInput = (value, endOfDay) => value ? Math.floor(new Date(`${value}T${endOfDay ? '23:59:59' : '00:00:00'}`).getTime() / 1000) : '';

  function syncFilterControls() {
    const controls = {
      'mission-search': 'q', 'mission-lifecycle': 'lifecycle', 'mission-owner': 'owner',
      'mission-risk': 'risk', 'mission-signal': 'signal', 'mission-approval': 'approval',
      'mission-policy': 'policy', 'mission-outcome': 'outcome', 'mission-verification': 'verification',
      'mission-tool': 'tool', 'mission-resource': 'resource'
    };
    Object.entries(controls).forEach(([id, key]) => { if ($(id)) $(id).value = state.filters[key] || ''; });
    if ($('mission-started-after')) $('mission-started-after').value = toDateInput(state.filters.started_after);
    if ($('mission-started-before')) $('mission-started-before').value = toDateInput(state.filters.started_before);
  }

  function currentSavedSearch() {
    return state.savedSearches.find(item => item.search_id === state.activeSearchId) || null;
  }

  function renderSavedSearches() {
    const select = $('mission-saved-search');
    if (!select) return;
    const builtins = state.savedSearches.filter(item => item.builtin);
    const custom = state.savedSearches.filter(item => !item.builtin);
    const options = items => items.map(item => `<option value="${escapeHTML(item.search_id)}">${escapeHTML(item.name)}</option>`).join('');
    select.innerHTML = '<option value="">Saved investigations and presets</option>' +
      (builtins.length ? `<optgroup label="Forensic presets">${options(builtins)}</optgroup>` : '') +
      (custom.length ? `<optgroup label="Operator searches">${options(custom)}</optgroup>` : '');
    select.value = state.activeSearchId;
    const active = currentSavedSearch();
    $('mission-update-search').disabled = !active || active.builtin;
    $('mission-delete-search').disabled = !active || active.builtin;
    $('mission-saved-search-description').textContent = active?.description || 'Reusable forensic investigations stay on this monitor.';
  }

  async function loadSavedSearches(selectId) {
    const result = await fetchJSON('/api/mission-searches');
    state.savedSearches = result.items || [];
    if (selectId !== undefined) state.activeSearchId = selectId;
    if (state.activeSearchId && !currentSavedSearch()) state.activeSearchId = '';
    renderSavedSearches();
  }

  async function applySavedSearch(searchId) {
    const item = state.savedSearches.find(search => search.search_id === searchId);
    if (!item) return;
    state.activeSearchId = item.search_id;
    state.filters = { ...emptyFilters(), ...(item.filters || {}) };
    state.selectedId = null;
    syncFilterControls();
    renderSavedSearches();
    updateRoute();
    await loadMissions(true);
  }

  function criteriaMarkup() {
    const entries = Object.entries(state.filters).filter(([, value]) => value !== '' && value != null);
    return entries.length
      ? entries.map(([key, value]) => `<span>${escapeHTML(label(key))}: ${escapeHTML(key.startsWith('started_') ? toDateInput(value) : value)}</span>`).join('')
      : '<span>All missions</span>';
  }

  function openSavedSearchDialog(mode) {
    const active = currentSavedSearch();
    state.saveMode = mode;
    $('mission-save-search-title').textContent = mode === 'update' ? 'Update saved investigation' : 'Save investigation';
    $('mission-saved-search-name').value = mode === 'update' && active ? active.name : '';
    $('mission-saved-search-description-input').value = mode === 'update' && active ? active.description : '';
    $('mission-saved-search-criteria').innerHTML = criteriaMarkup();
    $('mission-save-search-dialog').showModal();
    $('mission-saved-search-name').focus();
  }

  async function submitSavedSearch(event) {
    event.preventDefault();
    const active = currentSavedSearch();
    const updating = state.saveMode === 'update' && active && !active.builtin;
    const payload = {
      name: $('mission-saved-search-name').value.trim(),
      description: $('mission-saved-search-description-input').value.trim(),
      filters: Object.fromEntries(Object.entries(state.filters).filter(([, value]) => value !== '' && value != null))
    };
    const item = await fetchJSON(updating ? `/api/mission-searches/${encodeURIComponent(active.search_id)}` : '/api/mission-searches', {
      method: updating ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
    });
    $('mission-save-search-dialog').close();
    await loadSavedSearches(item.search_id);
    updateRoute();
  }

  async function deleteSavedSearch() {
    const active = currentSavedSearch();
    if (!active || active.builtin || !global.confirm(`Delete saved investigation “${active.name}”?`)) return;
    await fetchJSON(`/api/mission-searches/${encodeURIComponent(active.search_id)}`, { method: 'DELETE' });
    state.activeSearchId = '';
    await loadSavedSearches('');
    updateRoute();
  }

  function filterChips(filters) {
    const entries = Object.entries(filters || {});
    return entries.length ? entries.map(([key, value]) =>
      `<span class="risk-filter-chip"><strong>${escapeHTML(label(key))}</strong>${escapeHTML(key.startsWith('started_') ? toDateInput(value) : value)}</span>`
    ).join('') : '<span class="risk-filter-chip">All missions</span>';
  }

  function setRiskTab(tab) {
    state.riskTab = tab;
    $('mission-risk-detections-tab').classList.toggle('active', tab === 'detections');
    $('mission-risk-rules-tab').classList.toggle('active', tab === 'rules');
    $('mission-risk-detections-panel').classList.toggle('hidden', tab !== 'detections');
    $('mission-risk-rules-panel').classList.toggle('hidden', tab !== 'rules');
  }

  function renderRiskSummary() {
    const active = state.detections.filter(item => item.active);
    const open = active.filter(item => ['open', 'acknowledged', 'investigating'].includes(item.status));
    const critical = open.filter(item => item.severity === 'critical');
    $('mission-risk-summary').innerHTML = `
      <div><span>Enabled rules</span><strong>${formatNumber(state.riskRules.filter(item => item.enabled).length)}</strong></div>
      <div><span>Active matches</span><strong>${formatNumber(active.length)}</strong></div>
      <div><span>Needs review</span><strong>${formatNumber(open.length)}</strong></div>
      <div><span>Critical open</span><strong class="critical-count">${formatNumber(critical.length)}</strong></div>`;
  }

  function renderDetections() {
    const container = $('mission-detection-list');
    if (!state.detections.length) {
      container.innerHTML = '<div class="mission-state"><i class="fa-regular fa-circle-check"></i><span>No detections match this inbox view. Run enabled rules after configuring one.</span></div>';
      renderRiskSummary();
      return;
    }
    const statusOptions = ['open', 'acknowledged', 'investigating', 'resolved', 'dismissed'];
    container.innerHTML = state.detections.map(item => `<article class="risk-detection-card ${escapeHTML(item.severity)}${item.active ? '' : ' inactive'}" data-detection-id="${escapeHTML(item.detection_id)}">
      <header><div><span class="mission-risk ${escapeHTML(item.severity)}">${escapeHTML(label(item.severity))}</span> <span class="detection-status ${escapeHTML(item.status)}">${escapeHTML(label(item.status))}</span>${item.active ? '' : ' <span class="detection-inactive">No longer matching</span>'}<h4>${escapeHTML(item.mission_title)}</h4></div><time>${escapeHTML(relativeTime(item.last_detected_at))}</time></header>
      <p>${escapeHTML(item.mission_objective || 'No mission objective captured.')}</p>
      <div class="risk-detection-rule"><strong>${escapeHTML(item.rule_name)}</strong><span>via ${escapeHTML(item.search_name)}</span></div>
      <div class="risk-filter-chips">${filterChips(item.filters)}</div>
      <small>${formatNumber(item.risk_signal_count)} forensic signals${item.source_refs.length ? ` · ${formatNumber(item.source_refs.length)} source references` : ''}</small>
      <div class="risk-review-row">
        <button type="button" class="mission-button" data-open-mission="${escapeHTML(item.mission_id)}"><i class="fa-solid fa-arrow-up-right-from-square"></i> Open mission</button>
        <select data-review-status aria-label="Review status">${statusOptions.map(value => `<option value="${value}"${item.status === value ? ' selected' : ''}>${escapeHTML(label(value))}</option>`).join('')}</select>
        <input data-review-note maxlength="1000" placeholder="Review note (optional)">
        <button type="button" class="mission-button primary" data-save-review>Save review</button>
      </div>
    </article>`).join('');
    container.querySelectorAll('[data-open-mission]').forEach(button => button.addEventListener('click', async () => {
      $('mission-risk-dialog').close();
      await selectMission(button.dataset.openMission, true);
    }));
    container.querySelectorAll('[data-save-review]').forEach(button => button.addEventListener('click', () => saveDetectionReview(button.closest('[data-detection-id]'))));
    renderRiskSummary();
  }

  function renderRiskRules() {
    const container = $('mission-risk-rule-list');
    const visibleRules = state.riskRules.filter(rule => !rule.archived);
    if (!visibleRules.length) {
      container.innerHTML = '<div class="mission-state"><i class="fa-solid fa-shield"></i><span>No active rules are available. Create a rule from a saved investigation.</span></div>';
      renderRiskSummary();
      return;
    }
    container.innerHTML = visibleRules.map(rule => `<article class="risk-rule-card" data-rule-id="${escapeHTML(rule.rule_id)}">
      <header><div><span class="mission-risk ${escapeHTML(rule.severity)}">${escapeHTML(label(rule.severity))}</span><h4>${escapeHTML(rule.name)}</h4></div><span class="rule-state ${rule.enabled ? 'enabled' : ''}">${rule.enabled ? 'Enabled' : 'Paused'}</span></header>
      <p>${escapeHTML(rule.description || 'No description.')}</p>
      <div class="risk-detection-rule"><strong>${escapeHTML(rule.search_name)}</strong><span>Saved investigation criteria</span></div>
      <div class="risk-filter-chips">${filterChips(rule.filters)}</div>
      <footer><small>${rule.last_evaluated_at ? `Last evaluated ${escapeHTML(relativeTime(rule.last_evaluated_at))}` : 'Not evaluated yet'}</small><div><button type="button" class="mission-button" data-edit-rule>Edit</button><button type="button" class="mission-button danger" data-archive-rule>Archive</button></div></footer>
    </article>`).join('');
    container.querySelectorAll('[data-edit-rule]').forEach(button => button.addEventListener('click', () => openRiskRuleDialog(state.riskRules.find(rule => rule.rule_id === button.closest('[data-rule-id]').dataset.ruleId))));
    container.querySelectorAll('[data-archive-rule]').forEach(button => button.addEventListener('click', () => archiveRiskRule(button.closest('[data-rule-id]').dataset.ruleId)));
    renderRiskSummary();
  }

  async function loadRiskCenter() {
    const params = new URLSearchParams();
    const active = $('mission-detection-active').value;
    if (active) params.set('active', active);
    if ($('mission-detection-status').value) params.set('status', $('mission-detection-status').value);
    if ($('mission-detection-severity').value) params.set('severity', $('mission-detection-severity').value);
    if (state.riskRuleId) params.set('rule_id', state.riskRuleId);
    const [rules, detections] = await Promise.all([
      fetchJSON('/api/risk-rules?include_archived=true'), fetchJSON(`/api/risk-detections?${params}`)
    ]);
    state.riskRules = rules.items || [];
    state.detections = detections.items || [];
    $('mission-detection-rule').innerHTML = '<option value="">All rules</option>' + state.riskRules.map(rule => `<option value="${escapeHTML(rule.rule_id)}">${escapeHTML(rule.name)}${rule.archived ? ' · archived' : ''}</option>`).join('');
    if (state.riskRuleId && !state.riskRules.some(rule => rule.rule_id === state.riskRuleId)) state.riskRuleId = '';
    $('mission-detection-rule').value = state.riskRuleId;
    renderRiskRules();
    renderDetections();
  }

  function openRiskCenter(options) {
    const filters = options || {};
    state.riskRuleId = filters.ruleId || '';
    if (filters.active !== undefined) $('mission-detection-active').value = filters.active === '' ? '' : String(filters.active);
    if (filters.status !== undefined) $('mission-detection-status').value = filters.status || '';
    if (filters.severity !== undefined) $('mission-detection-severity').value = filters.severity || '';
    setRiskTab('detections');
    if (typeof global.switchView === 'function') global.switchView('missions');
    $('mission-risk-dialog').showModal();
    return loadRiskCenter();
  }

  async function applyMissionFilters(filters) {
    state.activeSearchId = '';
    state.filters = { ...emptyFilters(), ...(filters || {}) };
    state.selectedId = null;
    syncFilterControls();
    renderSavedSearches();
    updateRoute();
    if (typeof global.switchView === 'function') global.switchView('missions');
    await loadMissions(true);
  }

  async function evaluateRiskRules() {
    const button = $('mission-risk-evaluate');
    button.disabled = true;
    button.innerHTML = '<i class="fa-solid fa-circle-notch fa-spin"></i> Running';
    try {
      const result = await fetchJSON('/api/risk-rules/evaluate', { method: 'POST' });
      await loadRiskCenter();
      button.title = `${result.active_detections} active, ${result.new_detections} new`;
    } finally {
      button.disabled = false;
      button.innerHTML = '<i class="fa-solid fa-play"></i> Run rules';
    }
  }

  function openRiskRuleDialog(rule) {
    const options = state.savedSearches.map(search => `<option value="${escapeHTML(search.search_id)}">${escapeHTML(search.name)}${search.builtin ? ' · preset' : ''}</option>`).join('');
    $('mission-risk-rule-search').innerHTML = options || '<option value="">Create a saved investigation first</option>';
    $('mission-risk-rule-id').value = rule?.rule_id || '';
    $('mission-risk-rule-title').textContent = rule ? 'Edit risk rule' : 'New risk rule';
    $('mission-risk-rule-name').value = rule?.name || '';
    $('mission-risk-rule-search').value = rule?.search_id || state.activeSearchId || state.savedSearches[0]?.search_id || '';
    $('mission-risk-rule-search').disabled = Boolean(rule?.detection_count);
    $('mission-risk-rule-severity').value = rule?.severity || 'medium';
    $('mission-risk-rule-description').value = rule?.description || '';
    $('mission-risk-rule-enabled').checked = rule ? rule.enabled : true;
    $('mission-risk-rule-error').textContent = '';
    $('mission-risk-rule-dialog').showModal();
    $('mission-risk-rule-name').focus();
  }

  async function submitRiskRule(event) {
    event.preventDefault();
    const ruleId = $('mission-risk-rule-id').value;
    const payload = {
      name: $('mission-risk-rule-name').value.trim(), search_id: $('mission-risk-rule-search').value,
      severity: $('mission-risk-rule-severity').value,
      description: $('mission-risk-rule-description').value.trim(), enabled: $('mission-risk-rule-enabled').checked
    };
    await fetchJSON(ruleId ? `/api/risk-rules/${encodeURIComponent(ruleId)}` : '/api/risk-rules', {
      method: ruleId ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
    });
    $('mission-risk-rule-dialog').close();
    await loadRiskCenter();
  }

  async function archiveRiskRule(ruleId) {
    const rule = state.riskRules.find(item => item.rule_id === ruleId);
    if (!rule || !global.confirm(`Archive risk rule “${rule.name}”? Its review history will be retained.`)) return;
    await fetchJSON(`/api/risk-rules/${encodeURIComponent(ruleId)}`, { method: 'DELETE' });
    await loadRiskCenter();
  }

  async function saveDetectionReview(card) {
    const button = card.querySelector('[data-save-review]');
    button.disabled = true;
    try {
      await fetchJSON(`/api/risk-detections/${encodeURIComponent(card.dataset.detectionId)}/reviews`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({
          status: card.querySelector('[data-review-status]').value,
          note: card.querySelector('[data-review-note]').value.trim(), reviewer: 'operator'
        })
      });
      await loadRiskCenter();
    } finally { button.disabled = false; }
  }

  async function loadMissions(reset) {
    if (state.loading) {
      if (reset === true) state.pendingReload = true;
      return;
    }
    if (state.loaded && !reset && state.items.length) return;
    state.loading = true;
    if (reset === true) { state.offset = 0; state.items = []; state.detail = null; state.timeline = null; state.timing = null; state.forensics = null; }
    try {
      const params = new URLSearchParams({ limit: LIMIT, offset: state.offset });
      params.set('sort', state.sort);
      Object.entries(state.filters).forEach(([key, value]) => { if (value) params.set(key === 'q' ? 'q' : key, value); });
      // A cold mission read can rebuild derived SQLite projections. Read health
      // after it completes so the first UI load does not contend with that write.
      const page = await fetchJSON(`/api/missions?${params}`);
      const health = await fetchJSON('/api/telemetry/health').catch(() => null);
      state.items = reset === true ? page.items : state.items.concat(page.items);
      state.hasMore = page.has_more;
      state.offset = page.next_offset || state.offset;
      state.loaded = true;
      populateFacets(page.facets || {});
      renderMissionList();
      if (health) renderHealth(health);
      if (!state.selectedId && state.items.length) await selectMission(state.items[0].mission_id, false);
      else if (state.selectedId && !state.detail) await selectMission(state.selectedId, false);
    } catch (error) {
      $('mission-list').innerHTML = `<div class="mission-state"><i class="fa-solid fa-triangle-exclamation"></i><span>${escapeHTML(error.message)}</span><button class="mission-button" onclick="loadMissions(true)">Try again</button></div>`;
      $('mission-health').innerHTML = '<span class="mission-health-pill bad"><i class="fa-solid fa-plug-circle-xmark"></i> Telemetry unavailable</span>';
    } finally {
      state.loading = false;
      if (state.pendingReload) {
        state.pendingReload = false;
        void loadMissions(true);
      }
    }
  }

  function renderHero(mission) {
    const resources = (mission.affected_resources || []).slice(0, 4).join(', ') || 'None identified';
    return `<header class="mission-hero">
      <div class="mission-hero-top"><div><span class="mission-badge ${escapeHTML(mission.lifecycle)}">${escapeHTML(label(mission.lifecycle))}</span> <span class="mission-risk ${escapeHTML(mission.risk_level || 'none')}">${escapeHTML(riskLabel(mission.risk_level))} · ${formatNumber(mission.risk_signal_count)} signals</span><h2>${escapeHTML(mission.title || 'Untitled mission')}</h2><p class="mission-hero-objective">${escapeHTML(mission.objective || 'No objective captured')}</p></div><span class="mission-id" title="Mission identity">${escapeHTML(mission.mission_id)}</span></div>
      <div class="mission-hero-meta"><span><i class="fa-regular fa-user"></i>${escapeHTML(mission.owner || 'Unattributed')}</span><span><i class="fa-solid fa-robot"></i>${escapeHTML((mission.active_agents || []).join(', ') || 'No active agent')}</span><span><i class="fa-solid fa-crosshairs"></i>${escapeHTML(resources)}</span><span><i class="fa-regular fa-clock"></i>Updated ${escapeHTML(relativeTime(mission.last_activity_at || mission.updated_at))}</span></div>
      <div class="mission-kpis">
        <div class="mission-kpi"><span>Current step</span><strong title="${escapeHTML(mission.current_step || '')}">${escapeHTML(mission.current_step || 'No step captured')}</strong></div>
        <div class="mission-kpi"><span>Verification</span><strong>${escapeHTML(label(mission.verification_status))}</strong></div>
        <div class="mission-kpi"><span>Runs / traces</span><strong>${formatNumber(mission.run_count)} / ${formatNumber(mission.trace_count)}</strong></div>
        <div class="mission-kpi"><span>Tokens / cost</span><strong>${formatNumber(mission.total_tokens)} · ${formatCost(mission.total_cost_usd)}</strong></div>
        <div class="mission-kpi"><span>Telemetry quality</span><strong>${Math.round(Number(mission.completeness || 0) * 100)}% complete</strong></div>
      </div>
    </header>`;
  }

  function latestOutput(mission) {
    const traces = (mission.traces || []).slice().reverse();
    return traces.find(trace => trace.task_output)?.task_output || mission.outcome_summary || '';
  }

  function renderOutcome(mission) {
    const output = latestOutput(mission);
    return `<div class="mission-panel"><section class="mission-section"><div class="mission-section-label">Latest outcome</div><h3>Agent conclusion</h3><div class="mission-prose">${output ? MessageRenderer.render(output, 'assistant') : '<p class="mission-muted">No outcome has been captured yet.</p>'}</div></section><section class="mission-section"><div class="mission-section-label">Operational context</div><h3>What matters now</h3><div class="mission-chip-list">${(mission.affected_resources || []).map(item => `<span class="mission-chip"><i class="fa-solid fa-server"></i> ${escapeHTML(item)}</span>`).join('') || '<span class="mission-muted">No affected resources identified.</span>'}</div>${mission.pending_action ? `<p class="mission-prose" style="margin-top:.7rem"><strong>Pending action:</strong> ${escapeHTML(mission.pending_action)}</p>` : ''}</section></div>`;
  }

  function eventIcon(event) {
    return ({ lifecycle: 'fa-flag-checkered', coordination: 'fa-code-branch', decision: 'fa-diamond-turn-right', execution: 'fa-terminal', evidence: 'fa-magnifying-glass-chart', error: 'fa-triangle-exclamation' })[event.category] || 'fa-circle';
  }

  function renderEventInspector(event) {
    if (!event) return '<aside class="investigation-inspector"><div class="mission-state"><i class="fa-solid fa-arrow-pointer"></i><span>Select an activity to inspect its meaning and source.</span></div></aside>';
    const action = event.action;
    const sourceButton = event.trace_id ? `<button class="mission-button" data-trace-id="${escapeHTML(event.trace_id)}" data-span-id="${escapeHTML(event.span_id || '')}"><i class="fa-solid fa-wave-square"></i> Open source ${event.span_id ? 'span' : 'trace'}</button>` : '';
    return `<aside class="investigation-inspector">
      <div class="investigation-inspector-head"><div><span class="mission-section-label">${escapeHTML(label(event.category))} · ${escapeHTML(label(event.event_type))}</span><h3>${escapeHTML(event.title)}</h3></div><span class="mission-badge ${event.status === 'error' ? 'failed' : event.status === 'running' ? 'active' : 'completed'}">${escapeHTML(label(event.status))}</span></div>
      <p class="investigation-summary">${escapeHTML(event.summary || 'No semantic summary was available.')}</p>
      <dl class="investigation-facts"><div><dt>Actor / lane</dt><dd>${escapeHTML(event.actor || 'Unattributed')} · ${escapeHTML(event.lane)}</dd></div><div><dt>When</dt><dd>${escapeHTML(formatTime(event.occurred_at))}${event.duration_seconds != null ? ` · ${escapeHTML(duration(event.duration_seconds))}` : ''}</dd></div><div><dt>Resource</dt><dd>${escapeHTML(event.resource || 'Not identified')}</dd></div><div><dt>Provenance</dt><dd>${escapeHTML(label(event.data_origin))} · ${Math.round(Number(event.completeness || 0) * 100)}%</dd></div></dl>
      ${action ? `<section class="semantic-action"><span class="mission-section-label">Semantic action</span><h4>${escapeHTML(action.tool_name)}</h4><dl class="investigation-facts"><div><dt>Intent</dt><dd>${escapeHTML(action.intent)}</dd></div><div><dt>Target</dt><dd>${escapeHTML(action.target || 'Not identified')}</dd></div><div><dt>Mode</dt><dd><span class="action-mode ${escapeHTML(action.mutation_kind)}">${escapeHTML(label(action.mutation_kind))}</span></dd></div><div><dt>Approval</dt><dd>${escapeHTML(label(action.approval_status))}</dd></div><div><dt>Result</dt><dd>${escapeHTML(action.result_summary || label(action.status))}</dd></div><div><dt>Verification / rollback</dt><dd>${escapeHTML(label(action.verification_status))} · ${escapeHTML(label(action.rollback_status))}</dd></div></dl></section>` : ''}
      ${(event.evidence || []).length ? `<section class="investigation-evidence"><span class="mission-section-label">Evidence</span>${event.evidence.map(item => `<article><strong>${escapeHTML(item.title)}</strong><span>${escapeHTML(item.summary)}</span><small>${Math.round(Number(item.confidence || 0) * 100)}% confidence · ${escapeHTML(label(item.status))}</small></article>`).join('')}</section>` : ''}
      ${event.input_payload != null ? `<details class="investigation-payload"><summary>Input payload</summary>${MessageRenderer.render(event.input_payload, 'user')}</details>` : ''}
      ${event.output_payload != null ? `<details class="investigation-payload"><summary>Output payload</summary>${MessageRenderer.render(event.output_payload, 'assistant')}</details>` : ''}
      ${Object.keys(event.metadata || {}).length ? `<details class="investigation-payload"><summary>Metadata</summary>${MessageRenderer.render(event.metadata, 'tool')}</details>` : ''}
      <div class="investigation-source">${sourceButton}</div>
    </aside>`;
  }

  function renderActivity() {
    const timeline = state.timeline;
    if (!timeline) return '<div class="mission-panel"><div class="mission-state"><i class="fa-solid fa-circle-notch fa-spin"></i><span>Building investigation timeline…</span></div></div>';
    const allEvents = timeline.events || [];
    const types = [...new Set(allEvents.map(event => event.event_type))].sort();
    const statuses = [...new Set(allEvents.map(event => event.status))].sort();
    const visible = allEvents.filter(event => (!state.eventFilters.type || event.event_type === state.eventFilters.type) && (!state.eventFilters.lane || event.lane === state.eventFilters.lane) && (!state.eventFilters.status || event.status === state.eventFilters.status));
    if (!visible.some(event => event.event_id === state.selectedEventId)) state.selectedEventId = visible[0]?.event_id || null;
    const selected = allEvents.find(event => event.event_id === state.selectedEventId);
    const start = allEvents.length ? Math.min(...allEvents.map(event => Number(event.occurred_at || 0))) : 0;
    const end = Math.max(...allEvents.map(event => Number(event.ended_at || event.occurred_at || 0)), start + 1);
    const span = Math.max(1, end - start);
    const waterfall = (timeline.lanes || []).map(laneName => {
      const bars = allEvents.filter(event => event.lane === laneName && event.span_id).map(event => {
        const left = Math.max(0, ((Number(event.occurred_at) - start) / span) * 100);
        const width = Math.max(1.5, ((Number(event.ended_at || event.occurred_at) - Number(event.occurred_at)) / span) * 100);
        return `<button title="${escapeHTML(event.title)}" data-event-id="${escapeHTML(event.event_id)}" class="waterfall-bar ${event.parallel_group ? 'parallel' : ''} ${event.metadata?.critical_path ? 'critical' : ''} ${event.status === 'error' ? 'error' : ''}" style="left:${left.toFixed(2)}%;width:${Math.min(100 - left, width).toFixed(2)}%"></button>`;
      }).join('');
      return `<div class="waterfall-lane"><span>${escapeHTML(laneName)}</span><div>${bars}</div></div>`;
    }).join('');
    const count = type => Number(timeline.counts?.[type] || 0);
    const interventions = count('approval') + count('clarification');
    return `<div class="mission-panel investigation-panel">
      ${timeline.partial ? '<div class="investigation-warning"><i class="fa-solid fa-circle-info"></i><span>This story includes inferred or incomplete telemetry. Source links and quality flags remain visible.</span></div>' : ''}
      <section class="mission-section investigation-overview"><div class="investigation-stat"><span>Activities</span><strong>${formatNumber(allEvents.length)}</strong></div><div class="investigation-stat"><span>Parallel</span><strong>${formatNumber(allEvents.filter(event => event.parallel_group).length)}</strong></div><div class="investigation-stat"><span>Retries</span><strong>${formatNumber(count('retry'))}</strong></div><div class="investigation-stat"><span>Waits</span><strong>${formatNumber(count('wait'))}</strong></div><div class="investigation-stat"><span>Interventions</span><strong>${formatNumber(interventions)}</strong></div><div class="investigation-stat"><span>Errors</span><strong>${formatNumber(allEvents.filter(event => event.status === 'error' || event.event_type === 'task_failed').length)}</strong></div></section>
      <section class="mission-section"><div class="investigation-section-head"><div><span class="mission-section-label">Execution playback</span><h3>Agents and tools over time</h3></div><span class="mission-muted"><i class="fa-solid fa-diamond"></i> critical path · purple parallel · derived from spans, not reconstructed state</span></div><div class="investigation-waterfall">${waterfall || '<p class="mission-muted">No timed spans are available.</p>'}</div></section>
      <section class="investigation-controls"><select id="event-type-filter"><option value="">All activity types</option>${types.map(value => `<option value="${escapeHTML(value)}" ${state.eventFilters.type === value ? 'selected' : ''}>${escapeHTML(label(value))}</option>`).join('')}</select><select id="event-lane-filter"><option value="">All lanes</option>${(timeline.lanes || []).map(value => `<option value="${escapeHTML(value)}" ${state.eventFilters.lane === value ? 'selected' : ''}>${escapeHTML(value)}</option>`).join('')}</select><select id="event-status-filter"><option value="">All statuses</option>${statuses.map(value => `<option value="${escapeHTML(value)}" ${state.eventFilters.status === value ? 'selected' : ''}>${escapeHTML(label(value))}</option>`).join('')}</select><span>${formatNumber(visible.length)} shown</span></section>
      <div class="investigation-workspace"><div class="investigation-events">${visible.map(event => `<button type="button" class="investigation-event ${state.selectedEventId === event.event_id ? 'active' : ''} ${event.category === 'error' ? 'error' : ''}" data-event-id="${escapeHTML(event.event_id)}"><span class="investigation-event-icon"><i class="fa-solid ${eventIcon(event)}"></i></span><span class="investigation-event-copy"><span><strong>${escapeHTML(event.title)}</strong><time>${escapeHTML(formatTime(event.occurred_at))}</time></span><small>${escapeHTML(event.actor || event.lane)} · ${escapeHTML(label(event.event_type))}${event.parallel_group ? ' · parallel' : ''}${event.metadata?.critical_path ? ' · critical path' : ''}${event.action ? ` · ${escapeHTML(event.action.mutation_kind)}` : ''}</small><em>${escapeHTML(event.summary || 'No summary captured')}</em></span></button>`).join('') || '<div class="mission-state"><span>No activities match these filters.</span></div>'}</div>${renderEventInspector(selected)}</div>
    </div>`;
  }

  function timingDepth(step, byId) {
    let depth = 0;
    let parent = step.parent_event_id;
    const seen = new Set([step.event_id]);
    while (parent && byId.has(parent) && !seen.has(parent) && depth < 5) {
      seen.add(parent);
      depth += 1;
      parent = byId.get(parent).parent_event_id;
    }
    return depth;
  }

  function renderTiming() {
    const timing = state.timing;
    if (!timing) return '<div class="mission-panel"><div class="mission-state"><i class="fa-solid fa-circle-notch fa-spin"></i><span>Analyzing session timing…</span></div></div>';
    const allSteps = timing.steps || [];
    const runId = state.timingFilters.run;
    const steps = allSteps.filter(step => !runId || step.run_id === runId);
    const timed = steps.filter(step => Number(step.duration_seconds) > 0);
    const run = (timing.runs || []).find(item => item.run_id === runId);
    const scopeStart = run ? Number(run.started_at) : Number(timing.started_at || 0);
    const scopeElapsed = Math.max(.001, run ? Number(run.elapsed_seconds) : Number(timing.elapsed_seconds));
    const metric = state.timingFilters.metric === 'duration_seconds' ? 'duration_seconds' : 'self_seconds';
    const byId = new Map(allSteps.map(step => [step.event_id, step]));
    const ranked = timed.slice().sort((a, b) => Number(b[metric]) - Number(a[metric])).slice(0, 6);
    const displayed = timed.slice().sort((a, b) => Number(a.started_at) - Number(b.started_at)).slice(0, 250);
    const coverage = timing.elapsed_seconds ? Math.min(100, Number(timing.active_seconds) / Number(timing.elapsed_seconds) * 100) : 0;
    const axis = [0, .25, .5, .75, 1].map(point => `<span style="left:${point * 100}%">${escapeHTML(duration(scopeElapsed * point))}</span>`).join('');
    const rows = displayed.map(step => {
      const left = Math.max(0, (Number(step.started_at) - scopeStart) / scopeElapsed * 100);
      const width = Math.max(.35, Number(step.duration_seconds) / scopeElapsed * 100);
      const clippedWidth = Math.max(.35, Math.min(100 - Math.min(left, 99.65), width));
      const depth = timingDepth(step, byId);
      const classes = [step.status === 'error' ? 'error' : '', step.is_critical ? 'critical' : '', step.is_parallel ? 'parallel' : '', !step.timing_complete ? 'running' : ''].filter(Boolean).join(' ');
      const detail = `${duration(step.duration_seconds)} total · ${duration(step.self_seconds)} self · ${Number(step.duration_percent || 0).toFixed(1)}% of session`;
      return `<div class="timing-row">
        <button type="button" class="timing-step-label" data-trace-id="${escapeHTML(step.trace_id)}" data-span-id="${escapeHTML(step.span_id)}" style="--timing-depth:${depth}" title="Open source span: ${escapeHTML(step.title)}"><i class="fa-solid ${eventIcon(step)}"></i><span><strong>${escapeHTML(step.title)}</strong><small>${escapeHTML(step.actor || step.lane)} · ${escapeHTML(label(step.category))}</small></span></button>
        <div class="timing-track" title="${escapeHTML(detail)}"><button type="button" class="timing-bar ${classes}" data-trace-id="${escapeHTML(step.trace_id)}" data-span-id="${escapeHTML(step.span_id)}" aria-label="${escapeHTML(`${step.title}, ${detail}`)}" style="left:${Math.min(left, 99.65).toFixed(3)}%;width:${clippedWidth.toFixed(3)}%"><span>${width >= 10 ? escapeHTML(duration(step.duration_seconds)) : ''}</span></button></div>
        <div class="timing-values"><strong>${escapeHTML(duration(step.duration_seconds))}</strong><span>${escapeHTML(duration(step.self_seconds))} self</span></div>
      </div>`;
    }).join('');
    const bottlenecks = ranked.map((step, index) => {
      const value = Number(step[metric]);
      const max = Math.max(.001, Number(ranked[0]?.[metric] || 0));
      return `<button type="button" class="timing-bottleneck" data-trace-id="${escapeHTML(step.trace_id)}" data-span-id="${escapeHTML(step.span_id)}"><span class="timing-rank">${index + 1}</span><span><strong>${escapeHTML(step.title)}</strong><small>${escapeHTML(step.actor || step.lane)} · ${escapeHTML(label(step.category))}</small></span><span class="timing-bottleneck-value"><strong>${escapeHTML(duration(value))}</strong><i style="--timing-width:${(value / max * 100).toFixed(2)}%"></i></span></button>`;
    }).join('');
    return `<div class="mission-panel timing-panel">
      ${timing.partial ? '<div class="investigation-warning"><i class="fa-solid fa-circle-info"></i><span>Some timing is incomplete or inferred. Running steps show elapsed time so far; source spans remain authoritative.</span></div>' : ''}
      <section class="mission-section timing-summary">
        <div class="timing-summary-card primary"><span>Session elapsed</span><strong>${escapeHTML(duration(timing.elapsed_seconds))}</strong><small>First event to last event</small></div>
        <div class="timing-summary-card"><span>Observed activity</span><strong>${escapeHTML(duration(timing.active_seconds))}</strong><small>${coverage.toFixed(1)}% wall-clock coverage</small></div>
        <div class="timing-summary-card"><span>Unobserved / idle</span><strong>${escapeHTML(duration(timing.idle_seconds))}</strong><small>No timed span was active</small></div>
        <div class="timing-summary-card"><span>Parallel work</span><strong>${escapeHTML(duration(timing.parallel_seconds))}</strong><small>Overlapping sibling steps</small></div>
        <div class="timing-summary-card"><span>Timed steps</span><strong>${formatNumber(timing.timed_step_count)}</strong><small>${formatNumber(timing.untimed_step_count)} without timing</small></div>
      </section>
      <section class="mission-section">
        <div class="timing-heading"><div><span class="mission-section-label">Bottleneck ranking</span><h3>Where the session spent time</h3></div><div class="timing-segmented" role="group" aria-label="Bottleneck metric"><button type="button" data-timing-metric="self_seconds" class="${metric === 'self_seconds' ? 'active' : ''}">Self time</button><button type="button" data-timing-metric="duration_seconds" class="${metric === 'duration_seconds' ? 'active' : ''}">Total time</button></div></div>
        <p class="timing-help">Self time excludes timed child spans, preventing nested operations from being counted twice. Total time shows the full span envelope.</p>
        <div class="timing-bottlenecks">${bottlenecks || '<p class="mission-muted">No timed steps are available for this scope.</p>'}</div>
      </section>
      <section class="mission-section timing-chart-section">
        <div class="timing-heading"><div><span class="mission-section-label">Session waterfall</span><h3>Every step on the wall clock</h3></div><label class="timing-run-filter"><span>Run</span><select id="timing-run-filter"><option value="">Entire session</option>${(timing.runs || []).map(item => `<option value="${escapeHTML(item.run_id)}" ${runId === item.run_id ? 'selected' : ''}>${escapeHTML(item.run_id)} · ${escapeHTML(duration(item.elapsed_seconds))}</option>`).join('')}</select></label></div>
        <div class="timing-legend"><span><i class="critical"></i> Critical path</span><span><i class="parallel"></i> Parallel</span><span><i class="error"></i> Error</span><span>Total and self time stay visible at every width</span></div>
        <div class="timing-scroll"><div class="timing-chart"><div class="timing-axis"><span></span><div>${axis}</div><span>total / self</span></div>${rows || '<div class="mission-state"><span>No timed spans are available.</span></div>'}</div></div>
        ${timed.length > displayed.length ? `<p class="timing-limit">Showing the first ${formatNumber(displayed.length)} of ${formatNumber(timed.length)} timed steps. Use a run filter to narrow the view.</p>` : ''}
      </section>
    </div>`;
  }

  function renderMessages(mission) {
    const messages = (mission.traces || []).map(trace => `<section class="mission-section"><div class="mission-section-label">${escapeHTML(trace.run_id || trace.trace_id)} · ${escapeHTML(formatTime(trace.start_time))}</div><h3>Input</h3>${MessageRenderer.render(trace.task_input, 'user') || '<p class="mission-muted">No input captured.</p>'}<h3 style="margin-top:1rem">Output</h3>${MessageRenderer.render(trace.task_output, 'assistant') || '<p class="mission-muted">No output captured.</p>'}</section>`).join('');
    return `<div class="mission-panel">${messages || '<section class="mission-section"><p class="mission-muted">No messages are available.</p></section>'}</div>`;
  }

  function renderEvidence() {
    const data = state.forensics;
    if (!data) return '<div class="mission-panel"><div class="mission-state">Loading forensic evidence…</div></div>';
    return `<div class="mission-panel forensic-panel">
      <section class="mission-section forensic-summary"><div><span>Risk</span><strong class="risk-text ${escapeHTML(data.risk_level)}">${escapeHTML(riskLabel(data.risk_level))}</strong></div><div><span>Signals</span><strong>${formatNumber(data.summary.risk_signals)}</strong></div><div><span>Findings</span><strong>${formatNumber(data.summary.findings)}</strong></div><div><span>Artifacts</span><strong>${formatNumber(data.summary.artifacts)}</strong></div></section>
      <section class="mission-section"><div class="mission-section-label">Explainable risk signals</div><h3>What deserves investigation</h3><div class="risk-signal-grid">${(data.risk_signals || []).map(item => `<article class="risk-signal ${escapeHTML(item.severity)}"><div><span>${escapeHTML(label(item.signal_type))}</span><strong>${escapeHTML(label(item.severity))}</strong></div><h4>${escapeHTML(item.title)}</h4><p>${escapeHTML(item.summary)}</p></article>`).join('') || '<p class="mission-muted">No forensic risk signals were derived.</p>'}</div></section>
      <section class="mission-section"><div class="mission-section-label">Claims linked to source evidence</div><h3>Findings</h3><div class="forensic-list">${(data.findings || []).map(item => `<article><div><strong>${escapeHTML(item.title)}</strong><span class="finding-status ${escapeHTML(item.status)}">${escapeHTML(label(item.status))}</span></div><p>${escapeHTML(item.claim)}</p><small>${Math.round(Number(item.confidence || 0) * 100)}% confidence · ${escapeHTML(item.resource || 'no resource')} · ${escapeHTML(item.source_ref || 'no source')}</small></article>`).join('') || '<p class="mission-muted">No findings were captured.</p>'}</div></section>
      <section class="mission-section"><div class="mission-section-label">Commands, tool outputs, files, and agent outputs</div><h3>Artifacts</h3><div class="artifact-grid">${(data.artifacts || []).map(item => `<article><i class="fa-solid ${item.kind === 'command' ? 'fa-terminal' : item.kind === 'error' ? 'fa-triangle-exclamation' : 'fa-file-lines'}"></i><div><strong>${escapeHTML(item.name)}</strong><span>${escapeHTML(label(item.kind))} · ${escapeHTML(item.resource || 'unscoped')}</span><p>${escapeHTML(item.summary)}</p></div></article>`).join('') || '<p class="mission-muted">No artifacts were captured.</p>'}</div></section>
    </div>`;
  }

  function renderChanges() {
    const data = state.forensics;
    if (!data) return '<div class="mission-panel"><div class="mission-state">Loading changes…</div></div>';
    return `<div class="mission-panel forensic-panel"><section class="mission-section"><div class="mission-section-label">Mutating tool activity only</div><h3>Changes and state evidence</h3>${(data.changes || []).map(change => `<article class="change-card ${escapeHTML(change.risk_level)}"><header><div><span class="mission-section-label">${escapeHTML(change.tool_name)}</span><h4>${escapeHTML(change.intent)}</h4></div><div class="change-verdict"><span class="control-outcome">${escapeHTML(label(change.control_outcome))}</span><span class="mission-risk ${escapeHTML(change.risk_level)}">${escapeHTML(label(change.risk_level))} risk</span></div></header><div class="change-chain"><div><span>Authorization</span><strong>${escapeHTML(label(change.approval_status))}</strong></div><i class="fa-solid fa-chevron-right"></i><div><span>Policy</span><strong>${escapeHTML(label(change.policy_status))}</strong></div><i class="fa-solid fa-chevron-right"></i><div><span>Execution</span><strong>${escapeHTML(label(change.execution_disposition))}</strong></div><i class="fa-solid fa-chevron-right"></i><div><span>Verification</span><strong>${escapeHTML(label(change.verification_status))}</strong></div><i class="fa-solid fa-chevron-right"></i><div><span>Rollback</span><strong>${escapeHTML(label(change.rollback_status))}</strong></div></div><div class="change-target"><strong>${escapeHTML(change.target || 'Target not identified')}</strong><span>${escapeHTML(change.delta_summary || 'No explicit delta summary captured')}</span></div>${change.state_replay_available ? `<div class="state-diff"><section><span>Before</span>${MessageRenderer.render(change.before_state, 'state')}</section><i class="fa-solid fa-arrow-right"></i><section><span>After</span>${MessageRenderer.render(change.after_state, 'state')}</section></div>` : '<div class="state-unavailable"><i class="fa-solid fa-camera"></i><span>State playback unavailable: both before and after snapshots were not captured.</span></div>'}<footer>${escapeHTML(change.source_ref || '')}</footer></article>`).join('') || '<div class="mission-state"><i class="fa-solid fa-shield"></i><span>No mutating actions were identified for this mission.</span></div>'}</section></div>`;
  }

  function renderExecution(mission) {
    return `<div class="mission-panel"><section class="mission-section"><h3>Runs and source traces</h3>${(mission.traces || []).map(trace => `<div class="mission-trace-row"><span class="mission-trace-title" title="${escapeHTML(trace.task_input || trace.trace_id)}">${escapeHTML(trace.task_input || trace.trace_id)}</span><span>${escapeHTML(label(trace.status))}</span><span>${formatNumber(trace.total_spans)} spans</span><span>${formatNumber(trace.total_tokens)} tokens</span><span>${formatCost(trace.total_cost_usd)}</span><button class="mission-trace-open" data-trace-id="${escapeHTML(trace.trace_id)}">Inspect trace <i class="fa-solid fa-arrow-right"></i></button></div>`).join('') || '<p class="mission-muted">No source traces are linked.</p>'}</section></div>`;
  }

  function renderQuality(mission) {
    return `<div class="mission-panel"><section class="mission-section"><h3>Mission telemetry quality</h3><div class="mission-kpis"><div class="mission-kpi"><span>Completeness</span><strong>${Math.round(Number(mission.completeness || 0) * 100)}%</strong></div><div class="mission-kpi"><span>Origin</span><strong>${escapeHTML(label(mission.data_origin))}</strong></div><div class="mission-kpi"><span>Errors</span><strong>${formatNumber(mission.error_count)}</strong></div></div><div class="mission-chip-list" style="margin-top:.8rem">${(mission.quality_flags || []).map(flag => `<span class="mission-chip"><i class="fa-solid fa-triangle-exclamation"></i> ${escapeHTML(label(flag))}</span>`).join('') || '<span class="mission-muted">No mission-level quality warnings.</span>'}</div></section><section class="mission-section"><h3>Trace provenance</h3>${(mission.traces || []).map(trace => `<div class="mission-quality-row"><span class="mission-trace-title">${escapeHTML(trace.trace_id)}</span><span>${escapeHTML(label(trace.data_origin))}</span><span>${Math.round(Number(trace.completeness || 0) * 100)}%</span><span>${escapeHTML((trace.quality_flags || []).map(label).join(', ') || 'No flags')}</span><span>${escapeHTML(trace.source || 'unknown')}</span><span></span></div>`).join('') || '<p class="mission-muted">No trace provenance available.</p>'}</section></div>`;
  }

  function renderDetail() {
    const mission = state.detail;
    if (!mission) return;
    const tabs = [['outcome', 'Outcome'], ['activity', 'Investigation'], ['timing', 'Timing'], ['evidence', 'Evidence'], ['changes', 'Changes'], ['messages', 'Messages'], ['execution', 'Runs & traces'], ['quality', 'Quality']];
    const content = { outcome: renderOutcome, activity: renderActivity, timing: renderTiming, evidence: renderEvidence, changes: renderChanges, messages: renderMessages, execution: renderExecution, quality: renderQuality }[state.tab](mission);
    $('mission-detail').innerHTML = `${renderHero(mission)}<nav class="mission-tabs" aria-label="Mission detail sections">${tabs.map(([key, text]) => `<button type="button" class="mission-tab${state.tab === key ? ' active' : ''}" data-mission-tab="${key}">${text}</button>`).join('')}</nav><div id="mission-panel-content">${content}</div>`;
    $('mission-detail').querySelectorAll('[data-mission-tab]').forEach(button => button.addEventListener('click', () => {
      state.tab = button.dataset.missionTab;
      updateRoute();
      renderDetail();
    }));
    $('mission-detail').querySelectorAll('[data-trace-id]').forEach(button => button.addEventListener('click', () => openTrace(button.dataset.traceId, button.dataset.spanId)));
    $('mission-detail').querySelectorAll('[data-event-id]').forEach(button => button.addEventListener('click', () => { state.selectedEventId = button.dataset.eventId; renderDetail(); }));
    [['event-type-filter', 'type'], ['event-lane-filter', 'lane'], ['event-status-filter', 'status']].forEach(([id, key]) => $(id)?.addEventListener('change', event => { state.eventFilters[key] = event.target.value; renderDetail(); }));
    $('timing-run-filter')?.addEventListener('change', event => { state.timingFilters.run = event.target.value; renderDetail(); });
    $('mission-detail').querySelectorAll('[data-timing-metric]').forEach(button => button.addEventListener('click', () => { state.timingFilters.metric = button.dataset.timingMetric; renderDetail(); }));
  }

  async function selectMission(id, scroll) {
    if (state.selectedId !== id) state.timingFilters.run = '';
    state.selectedId = id;
    state.tab = scroll === false ? state.tab : 'outcome';
    updateRoute();
    renderMissionList();
    $('mission-detail').innerHTML = '<div class="mission-state"><i class="fa-solid fa-circle-notch fa-spin"></i><span>Loading mission detail…</span></div>';
    try {
      [state.detail, state.timeline, state.timing, state.forensics] = await Promise.all([
        fetchJSON(`/api/missions/${encodeURIComponent(id)}`),
        fetchJSON(`/api/missions/${encodeURIComponent(id)}/timeline`),
        fetchJSON(`/api/missions/${encodeURIComponent(id)}/timing`),
        fetchJSON(`/api/missions/${encodeURIComponent(id)}/forensics`)
      ]);
      state.detail.risk_level = state.forensics.risk_level;
      state.detail.risk_signal_count = state.forensics.summary.risk_signals;
      state.detail.finding_count = state.forensics.summary.findings;
      state.detail.change_count = state.forensics.summary.changes;
      state.selectedEventId = state.timeline.events?.[0]?.event_id || null;
      renderDetail();
      if (scroll !== false && innerWidth < 761) $('mission-detail').scrollIntoView({ behavior: 'smooth' });
    } catch (error) {
      $('mission-detail').innerHTML = `<div class="mission-state"><i class="fa-solid fa-triangle-exclamation"></i><span>${escapeHTML(error.message)}</span></div>`;
    }
  }

  function openTrace(traceId, spanId) {
    if (typeof global.switchView === 'function') global.switchView('traces');
    if (spanId && typeof global.openTraceSpan === 'function') global.openTraceSpan(traceId, spanId);
    else if (typeof global.selectTrace === 'function') global.selectTrace(traceId);
  }

  async function openMissionEvent(missionId, eventId) {
    state.tab = 'activity';
    await selectMission(missionId, false);
    if ((state.timeline?.events || []).some(item => item.event_id === eventId)) {
      state.selectedEventId = eventId;
    }
    state.tab = 'activity';
    updateRoute();
    renderDetail();
  }

  function debounce(callback, delay) {
    let timer;
    return (...args) => { clearTimeout(timer); timer = setTimeout(() => callback(...args), delay); };
  }

  function bindUI() {
    const route = new URLSearchParams(global.location?.hash?.replace(/^#/, '') || '');
    state.selectedId = route.get('mission');
    state.activeSearchId = route.get('saved_search') || '';
    if (['attention', 'latest_run', 'oldest_run', 'longest_session'].includes(route.get('sort'))) state.sort = route.get('sort');
    if (['outcome', 'activity', 'timing', 'evidence', 'changes', 'messages', 'execution', 'quality'].includes(route.get('tab'))) state.tab = route.get('tab');
    Object.keys(state.filters).forEach(key => { state.filters[key] = route.get(key) || ''; });
    for (const key of ['started_after', 'started_before']) {
      if (state.filters[key]) state.filters[key] = Number(state.filters[key]);
    }
    syncFilterControls();
    if ($('mission-sort')) $('mission-sort').value = state.sort;
    const changeFilter = (key, value) => { state.filters[key] = value; state.selectedId = null; updateRoute(); loadMissions(true); };
    $('mission-search')?.addEventListener('input', debounce(event => { state.filters.q = event.target.value.trim(); state.selectedId = null; updateRoute(); loadMissions(true); }, 250));
    [['mission-lifecycle', 'lifecycle'], ['mission-owner', 'owner'], ['mission-risk', 'risk'], ['mission-signal', 'signal'], ['mission-approval', 'approval'], ['mission-policy', 'policy'], ['mission-outcome', 'outcome'], ['mission-verification', 'verification']].forEach(([id, key]) => $(id)?.addEventListener('change', event => changeFilter(key, event.target.value)));
    $('mission-tool')?.addEventListener('input', debounce(event => { state.filters.tool = event.target.value.trim(); state.selectedId = null; updateRoute(); loadMissions(true); }, 300));
    $('mission-resource')?.addEventListener('input', debounce(event => changeFilter('resource', event.target.value.trim()), 300));
    $('mission-started-after')?.addEventListener('change', event => changeFilter('started_after', fromDateInput(event.target.value, false)));
    $('mission-started-before')?.addEventListener('change', event => changeFilter('started_before', fromDateInput(event.target.value, true)));
    $('mission-sort')?.addEventListener('change', event => {
      state.sort = event.target.value;
      state.selectedId = null;
      updateRoute();
      loadMissions(true);
    });
    document.querySelectorAll('[data-date-picker]').forEach(button => button.addEventListener('click', () => {
      const input = $(button.dataset.datePicker);
      input?.focus();
      if (typeof input?.showPicker === 'function') {
        try { input.showPicker(); } catch (_) { /* Browser keeps the focused native date control as fallback. */ }
      }
    }));
    $('mission-saved-search')?.addEventListener('change', event => { if (event.target.value) applySavedSearch(event.target.value); else { state.activeSearchId = ''; renderSavedSearches(); updateRoute(); } });
    $('mission-save-search')?.addEventListener('click', () => openSavedSearchDialog('create'));
    $('mission-update-search')?.addEventListener('click', () => openSavedSearchDialog('update'));
    $('mission-delete-search')?.addEventListener('click', () => deleteSavedSearch().catch(error => { $('mission-saved-search-description').textContent = error.message; }));
    $('mission-save-search-close')?.addEventListener('click', () => $('mission-save-search-dialog').close());
    $('mission-save-search-cancel')?.addEventListener('click', () => $('mission-save-search-dialog').close());
    $('mission-save-search-form')?.addEventListener('submit', event => submitSavedSearch(event).catch(error => { $('mission-saved-search-criteria').innerHTML = `<span>${escapeHTML(error.message)}</span>`; }));
    $('mission-risk-center')?.addEventListener('click', () => openRiskCenter().catch(error => { $('mission-detection-list').innerHTML = `<div class="mission-state">${escapeHTML(error.message)}</div>`; }));
    $('mission-risk-close')?.addEventListener('click', () => $('mission-risk-dialog').close());
    $('mission-risk-detections-tab')?.addEventListener('click', () => setRiskTab('detections'));
    $('mission-risk-rules-tab')?.addEventListener('click', () => setRiskTab('rules'));
    ['mission-detection-active', 'mission-detection-status', 'mission-detection-severity'].forEach(id => $(id)?.addEventListener('change', () => loadRiskCenter().catch(error => { $('mission-detection-list').innerHTML = `<div class="mission-state">${escapeHTML(error.message)}</div>`; })));
    $('mission-detection-rule')?.addEventListener('change', event => { state.riskRuleId = event.target.value; loadRiskCenter().catch(error => { $('mission-detection-list').innerHTML = `<div class="mission-state">${escapeHTML(error.message)}</div>`; }); });
    $('mission-risk-evaluate')?.addEventListener('click', () => evaluateRiskRules().catch(error => { $('mission-detection-list').innerHTML = `<div class="mission-state">${escapeHTML(error.message)}</div>`; }));
    $('mission-risk-rule-add')?.addEventListener('click', () => openRiskRuleDialog());
    $('mission-risk-rule-close')?.addEventListener('click', () => $('mission-risk-rule-dialog').close());
    $('mission-risk-rule-cancel')?.addEventListener('click', () => $('mission-risk-rule-dialog').close());
    $('mission-risk-rule-form')?.addEventListener('submit', event => submitRiskRule(event).catch(error => { $('mission-risk-rule-error').textContent = error.message; }));
    $('mission-refresh')?.addEventListener('click', async () => {
      const button = $('mission-refresh');
      button.disabled = true;
      try { await fetchJSON('/api/missions/refresh', { method: 'POST' }); state.loaded = false; await loadMissions(true); if ($('mission-risk-dialog').open) await loadRiskCenter(); }
      catch (error) { $('mission-health').innerHTML = `<span class="mission-health-pill bad">${escapeHTML(error.message)}</span>`; }
      finally { button.disabled = false; }
    });
    $('mission-load-more')?.addEventListener('click', () => loadMissions('more'));
    loadSavedSearches().catch(error => { $('mission-saved-search-description').textContent = error.message; });
    loadMissions(true);
  }

  global.loadMissions = loadMissions;
  global.selectMission = selectMission;
  global.openMissionEvent = openMissionEvent;
  global.openMissionRiskCenter = openRiskCenter;
  global.applyMissionFilters = applyMissionFilters;
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bindUI);
    else bindUI();
  }
})(typeof window !== 'undefined' ? window : globalThis);
