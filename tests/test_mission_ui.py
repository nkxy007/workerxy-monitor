from pathlib import Path


STATIC = Path(__file__).parents[1] / "workerxy_monitor" / "server" / "static"


def test_mission_view_is_additive_and_mission_first():
    html = (STATIC / "index.html").read_text()

    assert 'id="view-missions-container"' in html
    assert 'id="view-traces-container"' in html
    assert 'id="tab-missions"' in html
    assert "let currentView = 'missions'" in html
    assert 'src="/static/mission-view.js?v=20261025-risk-starters"' in html
    assert 'href="/static/mission-view.css?v=20261025-risk-starters"' in html


def test_mission_inbox_sort_selector_is_url_backed_and_server_driven():
    html = (STATIC / "index.html").read_text()
    script = (STATIC / "mission-view.js").read_text()

    assert 'id="mission-sort"' in html
    assert 'value="attention"' in html
    assert 'value="latest_run"' in html
    assert 'value="oldest_run"' in html
    assert 'value="longest_session"' in html
    assert "route.set('sort', state.sort)" in script
    assert "params.set('sort', state.sort)" in script
    assert "Latest run ${escapeHTML(relativeTime(mission.latest_run_started_at" in script
    assert "state.sort = event.target.value;\n      state.selectedId = null;" in script


def test_message_renderer_escapes_payloads_and_supports_structured_messages():
    script = (STATIC / "mission-view.js").read_text()

    assert "global.WorkerXYMessageRenderer = MessageRenderer" in script
    assert "JSON.parse(trimmed)" in script
    assert "value.messages" in script
    assert "value.tool_calls" in script
    assert "&lt;" in script and "&gt;" in script
    assert "javascript:" not in script.lower()
    assert "rel=\"noopener noreferrer\"" in script


def test_mission_detail_keeps_trace_drill_down():
    script = (STATIC / "mission-view.js").read_text()

    assert "global.switchView('traces')" in script
    assert "global.selectTrace(traceId)" in script
    assert "data-trace-id" in script
    assert "/api/telemetry/health" in script
    assert "/api/missions/refresh" in script


def test_investigation_view_links_events_actions_evidence_and_spans():
    script = (STATIC / "mission-view.js").read_text()
    html = (STATIC / "index.html").read_text()

    assert "/timeline" in script
    assert "Execution playback" in script
    assert "Semantic action" in script
    assert "event.parallel_group" in script
    assert "global.openMissionEvent = openMissionEvent" in script
    assert "global.openTraceSpan" in script
    assert "View in investigation" in html
    assert "Replay Step:" not in html


def test_session_timing_view_exposes_bottlenecks_waterfall_and_source_drilldown():
    script = (STATIC / "mission-view.js").read_text()
    css = (STATIC / "mission-view.css").read_text()

    assert "/timing" in script
    assert "renderTiming" in script
    assert "Session elapsed" in script
    assert "Observed activity" in script
    assert "Self time excludes timed child spans" in script
    assert "Session waterfall" in script
    assert "data-timing-metric" in script
    assert "timing-run-filter" in script
    assert "data-span-id" in script
    assert ".timing-bottlenecks" in css
    assert ".timing-scroll" in css
    assert ".timing-bar.critical" in css
    assert "grid-template-columns: repeat(2, minmax(0, 1fr))" in css


def test_forensic_search_evidence_and_change_views_are_exposed():
    script = (STATIC / "mission-view.js").read_text()
    html = (STATIC / "index.html").read_text()

    assert 'id="mission-risk"' in html
    assert 'id="mission-signal"' in html
    assert 'id="mission-approval"' in html
    assert 'id="mission-verification"' in html
    assert 'id="mission-tool"' in html
    assert "/forensics" in script
    assert "unsafe_tool_denied" in script
    assert "mutation_without_approval" in script
    assert "mutation_approval_unknown" in script
    assert "Approval telemetry unavailable" in html
    assert "pendingReload" in script
    assert "State playback unavailable" in script
    assert "renderEvidence" in script and "renderChanges" in script


def test_saved_investigations_support_presets_crud_and_advanced_filters():
    script = (STATIC / "mission-view.js").read_text()
    html = (STATIC / "index.html").read_text()
    css = (STATIC / "mission-view.css").read_text()

    assert 'id="mission-saved-search"' in html
    assert 'id="mission-save-search-dialog"' in html
    assert 'id="mission-policy"' in html
    assert 'id="mission-outcome"' in html
    assert 'id="mission-resource"' in html
    assert 'id="mission-started-after"' in html
    assert 'id="mission-started-before"' in html
    assert 'data-date-picker="mission-started-after"' in html
    assert 'data-date-picker="mission-started-before"' in html
    assert "/api/mission-searches" in script
    assert "unsafe_action_approved" in script
    assert "authorization_denial_bypassed" in script
    assert "control_outcome" in script
    assert "applySavedSearch" in script
    assert "submitSavedSearch" in script
    assert "deleteSavedSearch" in script
    assert ".mission-advanced-filters label { min-width: 0; }" in css
    assert ".mission-advanced-filters input, .mission-advanced-filters select { width: 100%; min-width: 0; max-width: 100%; }" in css
    assert "width: min(38rem, calc(100vw - 2.5rem))" in css
    assert ".mission-advanced-filters[open] { flex: 1 0 100%; min-width: 0; }" in css
    assert "grid-template-columns: repeat(5, minmax(0, 1fr))" in css
    assert "input.showPicker()" in script
    assert "color-scheme: dark" in css


def test_risk_center_reuses_saved_searches_and_exposes_review_workflow():
    script = (STATIC / "mission-view.js").read_text()
    html = (STATIC / "index.html").read_text()

    assert 'id="mission-risk-center"' in html
    assert 'id="mission-risk-dialog"' in html
    assert 'id="mission-risk-rule-search"' in html
    assert 'id="mission-detection-status"' in html
    assert "/api/risk-rules" in script
    assert "/api/risk-detections" in script
    assert "openRiskRuleDialog" in script
    assert "saveDetectionReview" in script
    assert "state.savedSearches.map" in script


def test_operator_ui_does_not_expose_internal_delivery_phase_names():
    files = [STATIC / "index.html", STATIC / "mission-view.js", STATIC / "risk-analytics.js"]
    text = "\n".join(path.read_text() for path in files)

    assert "Phase 6.1" not in text
    assert "Phase 6.2" not in text
    assert "Phase 6.3" not in text
    assert "Risk operations" in text
    assert "Mission risk intelligence" in text


def test_risk_analytics_adds_trends_quality_and_existing_workflow_drilldowns():
    script = (STATIC / "risk-analytics.js").read_text()
    css = (STATIC / "risk-analytics.css").read_text()
    mission_script = (STATIC / "mission-view.js").read_text()
    html = (STATIC / "index.html").read_text()

    assert 'id="risk-analytics-title"' in html
    assert 'id="risk-trend-chart"' in html
    assert 'id="risk-analytics-rules"' in html
    assert 'id="risk-evidence-quality"' in html
    assert 'id="analytics-model-leaderboard"' in html
    assert 'href="/static/risk-analytics.css"' in html
    assert 'src="/static/risk-analytics.js"' in html
    assert "/api/analytics/mission-risk" in script
    assert "openMissionRiskCenter" in script
    assert "applyMissionFilters" in script
    assert "global.openMissionRiskCenter" in mission_script
    assert "global.applyMissionFilters" in mission_script
    assert "@media (max-width: 760px)" in css
