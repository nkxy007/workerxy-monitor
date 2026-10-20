from pathlib import Path


STATIC = Path(__file__).parents[1] / "workerxy_monitor" / "server" / "static"


def test_mission_view_is_additive_and_mission_first():
    html = (STATIC / "index.html").read_text()

    assert 'id="view-missions-container"' in html
    assert 'id="view-traces-container"' in html
    assert 'id="tab-missions"' in html
    assert "let currentView = 'missions'" in html
    assert 'src="/static/mission-view.js"' in html
    assert 'href="/static/mission-view.css"' in html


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
