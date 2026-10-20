(function (global) {
  'use strict';

  const $ = id => document.getElementById(id);
  const escapeHTML = value => String(value == null ? '' : value).replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  })[char]);
  const label = value => String(value || 'unknown').replace(/_/g, ' ');
  const pct = value => `${Math.round(Number(value || 0) * 100)}%`;
  const number = value => Number(value || 0).toLocaleString();

  function humanDuration(seconds) {
    const value = Math.max(0, Number(seconds || 0));
    if (!value) return '—';
    if (value < 3600) return `${Math.max(1, Math.round(value / 60))}m`;
    if (value < 86400) return `${(value / 3600).toFixed(value < 36000 ? 1 : 0)}h`;
    return `${(value / 86400).toFixed(value < 864000 ? 1 : 0)}d`;
  }

  function setStatus(message, error) {
    const element = $('risk-analytics-status');
    if (!element) return;
    element.textContent = message || '';
    element.classList.toggle('visible', Boolean(message));
    element.classList.toggle('error', Boolean(error));
  }

  function openInbox(options) {
    if (typeof global.openMissionRiskCenter === 'function') {
      global.openMissionRiskCenter(options || {}).catch(error => setStatus(error.message, true));
    }
  }

  function applyMissionFilter(filters) {
    if (typeof global.applyMissionFilters === 'function') {
      global.applyMissionFilters(filters).catch(error => setStatus(error.message, true));
    }
  }

  function renderKpis(summary) {
    const items = [
      { label: 'Needs review', value: number(summary.needs_review), detail: `${number(summary.active)} active matches`, tone: summary.needs_review ? 'warning' : 'good', action: 'review' },
      { label: 'Critical open', value: number(summary.critical_open), detail: 'Active unresolved critical matches', tone: summary.critical_open ? 'critical' : 'good', action: 'critical' },
      { label: 'Affected missions', value: number(summary.affected_missions), detail: 'Distinct missions in this window' },
      { label: 'Review coverage', value: pct(summary.review_coverage), detail: `${number(summary.reviewed)} of ${number(summary.total)} detections reviewed`, tone: summary.review_coverage >= .8 ? 'good' : 'warning' },
      { label: 'Average closure', value: humanDuration(summary.avg_close_seconds), detail: summary.oldest_open_seconds ? `Oldest open ${humanDuration(summary.oldest_open_seconds)}` : 'No unresolved backlog' },
    ];
    $('risk-analytics-kpis').innerHTML = items.map(item => `<div class="risk-analytics-kpi ${item.tone || ''}"${item.action ? ` role="button" tabindex="0" data-kpi-action="${item.action}"` : ''}><span>${escapeHTML(item.label)}</span><strong>${escapeHTML(item.value)}</strong><small>${escapeHTML(item.detail)}</small></div>`).join('');
    $('risk-analytics-kpis').querySelectorAll('[data-kpi-action]').forEach(card => {
      const open = () => openInbox(card.dataset.kpiAction === 'critical' ? { active: true, severity: 'critical' } : { active: true });
      card.addEventListener('click', open);
      card.addEventListener('keydown', event => { if (event.key === 'Enter' || event.key === ' ') open(); });
    });
  }

  function renderTrend(trends) {
    const container = $('risk-trend-chart');
    if (!trends.length) {
      container.innerHTML = '<div class="risk-trend-empty">No detections in this time window.</div>';
      return;
    }
    const maximum = Math.max(1, ...trends.flatMap(item => [item.detected, item.resolved + item.dismissed, item.critical]));
    const height = value => Math.max(value ? 3 : 0, Math.round(Number(value || 0) / maximum * 100));
    container.innerHTML = trends.map(item => {
      const closed = Number(item.resolved || 0) + Number(item.dismissed || 0);
      const title = `${item.bucket}: ${item.detected} detected, ${closed} closed, ${item.critical} critical`;
      return `<div class="risk-trend-column" title="${escapeHTML(title)}"><div class="risk-trend-bars"><i class="risk-trend-bar detected" style="height:${height(item.detected)}%"></i><i class="risk-trend-bar closed" style="height:${height(closed)}%"></i><i class="risk-trend-bar critical" style="height:${height(item.critical)}%"></i></div><label>${escapeHTML(item.bucket.replace(/^\d{4}-/, ''))}</label></div>`;
    }).join('');
  }

  function renderAging(rows) {
    const names = { under_24h: 'Under 24 hours', one_to_three_days: '1–3 days', three_to_seven_days: '3–7 days', over_seven_days: 'Over 7 days' };
    const maximum = Math.max(1, ...rows.map(item => Number(item.count || 0)));
    $('risk-review-aging').innerHTML = rows.map(item => `<div class="risk-aging-row${item.band === 'over_seven_days' && item.count ? ' urgent' : ''}"><span>${escapeHTML(names[item.band] || label(item.band))}</span><div class="risk-aging-track"><i style="width:${Math.round(Number(item.count || 0) / maximum * 100)}%"></i></div><strong>${number(item.count)}</strong></div>`).join('');
  }

  function renderRules(rules) {
    const container = $('risk-analytics-rules');
    if (!rules.length) {
      container.innerHTML = '<tr><td colspan="8">No risk rules are configured. Create one in Mission Control → Risk Center.</td></tr>';
      return;
    }
    container.innerHTML = rules.map(rule => `<tr><td><div class="risk-rule-name"><span class="risk-rule-severity ${escapeHTML(rule.severity)}">${escapeHTML(label(rule.severity))}</span>${escapeHTML(rule.name)}</div>${rule.noisy ? '<span class="risk-rule-noisy"><i class="fa-solid fa-wave-square"></i> High dismissal rate—review criteria</span>' : ''}</td><td>${number(rule.detections)}</td><td>${number(rule.needs_review)}</td><td><span class="risk-progress"><i style="width:${Math.round(rule.review_coverage * 100)}%"></i></span> ${pct(rule.review_coverage)}</td><td>${pct(rule.resolution_rate)}</td><td>${pct(rule.dismissal_rate)}</td><td>${humanDuration(rule.oldest_open_seconds)}</td><td><button type="button" class="risk-rule-open" data-risk-rule="${escapeHTML(rule.rule_id)}">Open</button></td></tr>`).join('');
    container.querySelectorAll('[data-risk-rule]').forEach(button => button.addEventListener('click', () => openInbox({ ruleId: button.dataset.riskRule, active: '' })));
  }

  function renderHotList(id, items, kind) {
    const container = $(id);
    if (!items.length) {
      container.innerHTML = '<span class="risk-trend-empty">No recurring values captured.</span>';
      return;
    }
    container.innerHTML = items.map(item => `<button type="button" class="risk-hot-item" data-hot-kind="${kind}" data-hot-value="${escapeHTML(item.name)}"><span title="${escapeHTML(item.name)}">${escapeHTML(label(item.name))}</span><strong>${number(item.missions)} mission${Number(item.missions) === 1 ? '' : 's'}</strong></button>`).join('');
    container.querySelectorAll('[data-hot-value]').forEach(button => button.addEventListener('click', () => {
      const key = button.dataset.hotKind === 'signals' ? 'signal' : button.dataset.hotKind === 'resources' ? 'resource' : 'tool';
      applyMissionFilter({ [key]: button.dataset.hotValue });
    }));
  }

  function renderQuality(quality) {
    const flags = (quality.flags || []).map(item => `<span title="${number(item.missions)} missions">${escapeHTML(label(item.name))}</span>`).join('');
    $('risk-evidence-quality').innerHTML = `<div class="risk-quality-score">${pct(quality.avg_completeness)}</div><div class="risk-quality-facts"><div><span>Detected missions</span><strong>${number(quality.missions)}</strong></div><div><span>Incomplete telemetry</span><strong>${number(quality.incomplete)}</strong></div><div><span>Quality flagged</span><strong>${number(quality.flagged)}</strong></div><div><span>Source-reference coverage</span><strong>${pct(quality.source_reference_coverage)}</strong></div></div><div class="risk-quality-flags">${flags || '<span>No quality flags</span>'}</div>`;
  }

  function render(data) {
    renderKpis(data.summary || {});
    renderTrend(data.trends || []);
    renderAging(data.review_aging || []);
    renderRules(data.rules || []);
    renderHotList('risk-hot-signals', data.recurring?.signals || [], 'signals');
    renderHotList('risk-hot-resources', data.recurring?.resources || [], 'resources');
    renderHotList('risk-hot-tools', data.recurring?.tools || [], 'tools');
    renderQuality(data.quality || {});
    $('risk-analytics-generated').textContent = `Generated ${new Date(Number(data.generated_at || 0) * 1000).toLocaleString()} · ${label(data.granularity)} buckets · ${data.window_days}-day window`;
    setStatus(data.summary?.total ? '' : 'No Phase 6.2 detections fall inside this time window. Existing benchmark analytics remain available below.', false);
  }

  async function loadMissionRiskAnalytics() {
    const button = $('risk-analytics-refresh');
    if (!button) return;
    button.disabled = true;
    setStatus('Loading mission-risk analytics…', false);
    try {
      const days = $('risk-analytics-window').value || '30';
      const response = await fetch(`/api/analytics/mission-risk?days=${encodeURIComponent(days)}`);
      if (!response.ok) throw new Error(`Risk analytics request failed (${response.status})`);
      render(await response.json());
    } catch (error) {
      setStatus(error.message, true);
    } finally {
      button.disabled = false;
    }
  }

  function bind() {
    $('risk-analytics-refresh')?.addEventListener('click', loadMissionRiskAnalytics);
    $('risk-analytics-window')?.addEventListener('change', loadMissionRiskAnalytics);
    document.querySelectorAll('[data-open-risk-inbox]').forEach(button => button.addEventListener('click', () => openInbox(button.dataset.openRiskInbox === 'all' ? { active: '' } : { active: true })));
  }

  global.loadMissionRiskAnalytics = loadMissionRiskAnalytics;
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind);
  else bind();
})(window);
