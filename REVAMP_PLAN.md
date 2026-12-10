# WorkerXY Monitor Mission Visibility Revamp

## Implementation status

Last updated: 2026-10-25

| Phase | Status | Delivered |
| --- | --- | --- |
| Phase 0 — Baseline and guardrails | Partial | Existing trace UI/API preserved; additive migrations and representative backend fixtures added. Broader visual/accessibility baselines remain part of the UI phase. |
| Phase 1 — Telemetry correctness and provenance | Complete | Additive schema migration, native/imported/derived provenance, source references, completeness scores, quality flags, stale-run detection, non-destructive anomaly quarantine, ingest lineage, source health, idempotent imports, and absolute imported token aggregates. |
| Phase 2 — Mission projection and operational summary | Complete | Durable mission/run projection tables, session-based grouping, attention lifecycle, current step, active agents, resource/severity/verification derivation, totals, facets, pagination, filtering, and detail contracts. |
| Phase 3 — Mission-first UI shell | Complete | Mission Control is now the default view, with attention-first inbox, health and quality signals, filtering, pagination, responsive mission detail, outcome/activity/message/execution/quality sections, shareable selection/filter state, and trace drill-down. The existing Trace & Replay view remains intact. |
| Phase 4 — Investigation timeline and execution drill-down | Complete | Durable normalized events, action/evidence projections, semantic tool cards, filters, narrative timeline, parallel lanes, derived critical path, partial-data warnings, execution playback, and bidirectional mission/span drill-down. |
| Phase 5 — Evidence, change, and state visibility | Complete | Durable findings, artifacts, changes, explainable risk signals, authorization/policy/verification chains, snapshot-backed state diffs, explicit unavailable-state handling, Evidence/Changes views, and forensic mission search. |
| Phase 6 — Quality, analytics, and automated detection | Complete | Saved investigations, configurable rules, durable detection review, mission-risk trends, review aging, rule effectiveness, recurrence analysis, evidence-quality reporting, workflow drill-downs, correlated control outcomes, and session timing/bottleneck analysis. |
| Phase 7 | Not started | Live operation and hardening. |

### Phase 1–5 API contract

- `GET /api/telemetry/health` — provenance, completeness, stale/incomplete counts, orphan spans, and ingest-source status.
- `GET /api/missions` — filterable, paginated mission summaries and facets with attention, latest-run, oldest-run, and longest-session ordering.
- `GET /api/missions/{mission_id}` — mission detail with ordered run projections and trace references.
- `GET /api/missions/{mission_id}/timeline` — normalized, filterable investigation events with linked actions and evidence.
- `GET /api/missions/{mission_id}/timing` — wall-clock session/run timing, active/idle/parallel coverage, and inclusive/exclusive step duration.
- `GET /api/missions/{mission_id}/forensics` — findings, artifacts, mutations, authorization/policy/verification chains, state availability, and explainable risk signals.
- `POST /api/missions/refresh` — explicit rebuild of derived mission/run/investigation/forensic projections without changing source telemetry.
- `GET/POST /api/mission-searches` and `PUT/DELETE /api/mission-searches/{search_id}` — durable built-in and operator-defined mission investigations.
- `GET/POST /api/risk-rules`, `PUT/DELETE /api/risk-rules/{rule_id}`, and `POST /api/risk-rules/evaluate` — configurable detection rules backed by Phase 6.1 saved investigations.
- `GET /api/risk-detections`, `GET /api/risk-detections/{detection_id}`, and `POST /api/risk-detections/{detection_id}/reviews` — active/historical detections and append-only operator review decisions.
- `GET /api/analytics/mission-risk?days={1..365}` — time-bucketed detection/review trends, backlog aging, rule effectiveness, recurring signals/resources/tools, and evidence-quality coverage.
- Existing trace, evaluation, analytics, benchmark, CLI, and static UI contracts are unchanged.

Mission projections are derived and rebuildable. Source traces and spans remain authoritative. Trace status is never rewritten merely because a run is stale; staleness is exposed as a quality flag and mission lifecycle instead.

The standalone monitor currently declares `local_offline` access mode and reports that authorization is not enforced. It is intended for a trusted host. A future connected/multi-user deployment must consume WorkerXY's authorized telemetry boundary rather than expose the local database directly.

### Phase 1–2 verification

- Full suite: `50 passed`.
- Repeated WorkerXY database ingestion is tested as a no-op and does not double token/cost aggregates.
- Migration is tested against a legacy trace schema and preserves the existing record.
- Projection is tested for multiple runs in one mission, owner, affected resource, severity, verification, and ordered trace references.
- Mission and telemetry-health HTTP contracts are covered.
- A disposable copy of the current telemetry database migrated and projected successfully: 2,114 traces into 487 missions and 2,114 runs. The first projection-backed read took approximately 1.3 seconds and a cached read approximately 0.014 seconds on this environment.

### Phase 3 delivered

- Mission Control is the default landing view; the legacy trace, analytics, and benchmark views remain available from the same navigation.
- The attention-first inbox supports lifecycle/owner/search filters, pagination, empty/error/loading states, and telemetry-health indicators.
- Mission detail progressively exposes outcome, current operational context, activity, structured messages, source traces, and provenance/quality.
- Mission and selected section/filter state are encoded in the URL hash for shareable/reload-safe views.
- The structured message renderer handles plain text, JSON message envelopes, content-block arrays, tool calls, fenced code, and bounded large payloads. Content is escaped before limited Markdown formatting and external links are restricted to HTTP(S).
- A source trace can be opened in the pre-existing Trace & Replay inspector without changing its API or interaction model.
- The new UI lives in isolated `mission-view.js` and `mission-view.css` modules, reducing risk to the existing monolithic interface.

Phase 3 verification uses focused backend/UI contract tests, a direct JavaScript injection-safety check, and browser checks against a disposable copy of the current telemetry database. The desktop view was reviewed at 1600×1000; the responsive view was checked at 390×844 with no document-level horizontal overflow.

### Phase 4 delivered

- Additive `investigation_events`, `investigation_actions`, and `investigation_evidence` projections retain trace/span source identities and provenance; source telemetry is never rewritten.
- Span semantics normalize planning, stages, subagents/parallel work, memory, approvals, clarifications, waits/resumes, routing, retries, tools, reasoning, lifecycle, and errors. Event names and metadata are used as a best-effort adapter because WorkerXY's trace listener does not yet persist every native event-bus type.
- Tool activity exposes bounded intent/result summaries, normalized target, read/write/unknown mutation classification, approval, verification, and rollback status. Tool and agent outputs become linked evidence with confidence and source references.
- The Investigation tab provides activity/status/agent-lane filtering, narrative event cards, semantic payload drill-down, parallel-lane execution playback, and a derived longest-chain critical path.
- Timeline-to-span and span-to-timeline controls preserve exact context across Mission Control and the existing trace inspector.
- Partial/inferred stories are labeled, and execution playback is explicitly distinguished from state replay. True state replay remains Phase 5 work and will only be enabled where snapshots exist.

Phase 4 verification covers deterministic rebuilds, normalized tool actions, evidence provenance, parallel detection, critical-path derivation, API filters and missing missions, concurrent first-load migration, UI contracts, and existing mission/ingestion behavior. The full suite passes with `57 passed`. Browser acceptance is performed against a disposable database copy so the operator's telemetry store is not modified.

### Phase 5 delivered

- Additive `forensic_findings`, `forensic_artifacts`, `forensic_changes`, and `mission_risk_signals` tables retain immutable trace/span/event source references and are rebuildable from source telemetry.
- Findings distinguish supported tool evidence, unverified agent claims, and failures. Artifacts expose commands, tool outputs, errors, and agent outputs without inventing external files.
- Mutating actions show target, intent, authorization, policy/safety status, execution, verification, rollback, and risk. Before/after state is rendered only when both snapshots were captured; otherwise state playback is explicitly unavailable.
- Explainable rules flag authorization denials, unsafe/policy-denied tools, mutations without recorded approval, unverified changes, failed rollbacks, repeated retries, and tool failures.
- Mission search supports risk severity, forensic signal, authorization status, policy status through the API, verification status, and tool name. Risk then lifecycle drives attention ordering after projections are refreshed.
- Mission detail adds Evidence and Changes views, while the inbox shows risk and signal counts.
- Legacy serialized tool calls are normalized into bounded tool names and arguments before projection. Coordination, delegation, memory, and diagnostic read activity are excluded from change classification even when their descriptions mention a future mutation.
- Unknown approval telemetry is reported separately as `mutation_approval_unknown` at medium risk. `mutation_without_approval` is reserved for an explicitly missing, bypassed, or unobtained authorization record; denied authorization remains a distinct high-risk signal.
- An explicit projection refresh reuses the investigation projection it just built instead of rebuilding it during the forensic pass.
- Concurrent mission and health reads share a serialized, short-lived telemetry-quality refresh so a cold Mission Control load does not contend for SQLite writes; filters changed during loading are replayed after the active request finishes.

Phase 5 verification covers additive migration v3, deterministic forensic projections, snapshot availability, source-linked evidence/artifacts, explainable risk rules, indexed search paths, mission filters, HTTP contracts, UI exposure, serialized legacy calls, coordination false positives, diagnostic shell commands, concurrent cold loads, and refresh reuse. The full suite passes with `63 passed`. A disposable rebuild of current telemetry produced 489 missions and 3,084 actions with no serialized, `task`, or memory tool names in the change set; source telemetry was not modified.

### Phase 6.1 delivered — saved investigations and forensic presets

- Additive migration v4 introduces durable `mission_saved_searches` records in the monitor database; saved investigations survive reloads and process restarts without changing source traces or spans.
- Nine maintained built-in presets cover critical risk, unsafe/policy-denied tools, authorization denial, explicit unapproved mutations, missing approval evidence, unverified changes, failed rollbacks, repeated retries, and tool failures.
- Operators can apply a preset, save the current criteria, update or delete their own saved investigation, and retain shareable URL criteria. Built-in presets are protected from modification and deletion.
- Mission criteria now include policy status, affected resource, and mission start-date boundaries in addition to text, lifecycle, owner, risk, signal, authorization, verification, source, and tool.
- Server-side validation rejects unsupported criteria, invalid value types, reversed date ranges, and attempts to alter built-in presets.
- Mission Control exposes saved investigations ahead of ad hoc filters, with a bounded save dialog and responsive advanced-filter controls.

### Phase 6.2 delivered — configurable detection and review

- Additive migration v5 introduces risk-rule, detection, and append-only review tables. Review state is intentionally separate from rebuildable Phase 5 forensic projections, so projection refreshes cannot erase operator decisions.
- Rules reference a Phase 6.1 saved investigation instead of copying its filters or implementing a second query language. Phase 5 remains the sole producer of forensic facts and risk signals.
- Rule evaluation uses the existing mission-search execution path, preserves one durable detection per rule/mission pair, marks matches active or inactive, and never reopens a resolved or dismissed review automatically.
- Mission projection refresh now evaluates enabled rules after rebuilding forensics. Operators can also run rules explicitly from the Risk Center.
- Risk Center provides an active/historical detection inbox, severity and review-state filters, mission drill-down, configurable rule CRUD, and open/acknowledged/investigating/resolved/dismissed workflow with notes.
- Archiving a rule pauses it and retains its detection/review history. Saved investigations referenced by rules are protected from deletion to keep every historical detection explainable.
- Referenced saved investigations are also protected from edits, and a rule cannot switch investigations after its first detection. This prevents historical reviews from silently acquiring different criteria.

Phase 6.2 verification covers additive migration v5, indexed inbox/review paths, saved-investigation reuse, API validation, automated evaluation, active/inactive transitions, review persistence across projection rebuilds, immutable historical criteria, rule archival, UI contracts, and desktop/mobile browser acceptance against a disposable database copy. The full suite passes with `70 passed`; the live telemetry store was not modified.

### Phase 6.3 delivered — mission-risk and quality analytics

- Additive migration v6 adds query indexes for detection time windows, per-rule history, and review outcomes. Analytics are computed from Phase 5 forensic facts and Phase 6.2 workflow records; no parallel signal, rule, or review store was introduced.
- A bounded 7/30/90/180/365-day analytics endpoint reports detection and closure trends, active review backlog, critical exposure, affected missions, review coverage, average closure time, and oldest-open age.
- Detection trend cohorts use `first_detected_at`; repeated rule evaluation updates activity without inflating the count of newly detected risks.
- Rule effectiveness exposes match volume, active backlog, review coverage, resolution and dismissal rates, closure time, and a deliberately advisory noisy-rule indicator when repeated dismissals warrant human inspection.
- Recurrence views aggregate existing forensic signal types, affected resources, and executed tools across detected missions. Evidence quality separates incomplete or flagged telemetry and missing source references from genuinely safe behavior.
- The existing Analytics page now leads with mission-risk intelligence while retaining model-performance and task-prompt benchmark sections unchanged below it.
- Rule rows drill into the existing Phase 6.2 detection inbox, including archived-rule history. Signal, resource, and tool hotspots drill into the existing Mission Control filters.

Phase 6.3 verification covers migration v6 and query-plan index use, time-window validation, trend/review aggregation, aging bands, rule-noise indicators, recurrence, telemetry quality, workflow drill-down contracts, and the existing analytics surface. The full suite passes with `72 passed`. Desktop acceptance at 1600×1000 and mobile acceptance at 390×844 completed without API failures, script errors, or document/panel overflow; all browser work used a disposable seeded database and did not modify the live telemetry store.

### Phase 6.4 delivered — correlated control outcomes

- Authorization, policy/safety, execution, verification, and rollback are evaluated on the same tool event. Combined mission filters can no longer be satisfied by unrelated actions in one mission.
- Mutating actions persist a normalized execution disposition and one primary control outcome, including approved-safe-verified, approved-safe-unverified, unsafe-approved, unsafe-executed, unsafe-blocked, denial-bypassed, policy-block-bypassed, unapproved-executed, and missing-evidence outcomes.
- Compound risk signals distinguish an unsafe attempt that was blocked from an unsafe action that executed, and identify unsafe authorization, approval/policy conflicts, authorization-denial bypass, and policy-block bypass.
- The legacy `unsafe_tool_denied` umbrella remains available for saved-search and rule compatibility, but its presentation now describes policy-restricted activity instead of claiming every event was denied.
- Five maintained presets cover unsafe approval, unsafe execution, authorization-denial bypass, policy-block bypass, and approval/policy conflicts. Operators can also filter directly by a normalized control outcome.
- Changes display the derived outcome and execution disposition next to the original authorization, policy, verification, rollback, and source evidence.

Phase 6.4 verification covers the representative control matrix, contradictory denial/state evidence, action-correlated search semantics, compound signals, migration v7, indexed outcome lookup, saved presets, HTTP filters, and UI contracts. The full suite passes with `74 passed`.

Post-delivery hardening avoids rebuilding completed mission projections solely because their cache age expired, keeps approval/policy/verification/tool filters on authoritative span telemetry without requiring a forensic rebuild, and makes the advanced-filter and native date controls fit cleanly at desktop and mobile widths. The full suite passes with `76 passed`; browser acceptance at 1600×1000 and 390×844 completed without document overflow.

### Phase 6.5 delivered — session timing and bottleneck analysis

- Mission Control includes a dedicated Timing tab that makes session elapsed time, observed activity, unobserved/idle time, overlapping sibling work, and timing coverage visible at a glance.
- A ranked bottleneck view toggles between inclusive span duration and exclusive self-time. Self-time subtracts the union of direct child intervals, avoiding double-counting nested operations.
- The session waterfall shows exact total and self duration beside every step, preserves nested context, identifies critical/parallel/error/running work, and supports per-run filtering.
- Timing remains a derived read model over authoritative investigation events; it does not introduce another telemetry store. Incomplete and running spans are labeled, and every step links back to its source trace/span.
- Large sessions are bounded to 250 visible waterfall rows while ranking still considers the full selected scope. Run filters expose narrower views without changing the underlying measurements.
- The Mission inbox includes a URL-backed sort selector for attention-first, latest run, oldest run, and longest session. Latest/oldest ordering uses each mission's newest run start rather than approximating recency from lifecycle or last activity.
- Risk Center seeds eight conservative starter rules in a paused state, preserving operator enable/archive choices across restarts. Operator-facing labels describe workflows rather than internal delivery phases.

Phase 6.5 verification covers wall-clock/active/idle math, overlapping sibling time, nested exclusive self-time, run summaries, missing missions, sort semantics, starter-rule durability, timing/API contracts, UI exposure, and source-span drill-down. The full suite passes with `80 passed`. Desktop acceptance at 1600×1000 and mobile acceptance at 390×844 completed against disposable seeded databases with no API failures, script errors, or document-level overflow.

Phase 6.1 verification covers migration and index use, preset seeding, durable CRUD, built-in protection, filter validation, resource/date filtering, URL preservation, and browser create/update/delete flows. The full suite passes with `67 passed`. A disposable copy of current telemetry migrated with database integrity intact; all nine presets and a custom saved investigation persisted after reopening the database. Desktop and 390×844 mobile browser checks completed without API failures, script errors, or document-level overflow.

## Product goal

Make the monitor answer, in this order:

1. What missions has WorkerXY been working on?
2. What is happening now, what needs attention, and what is the operational risk?
3. What did the agent conclude, change, and use as evidence?
4. How did the agents, models, and tools arrive there?
5. Was the outcome correct, safe, efficient, and improving over time?

The primary navigation object should be a **mission**, not an individual trace. A mission contains one or more runs; a run can contain one or more traces; traces contain spans and events.

## Current-state findings

### What is already valuable

- WorkerXY persists hierarchical task, agent, LLM, tool, context, and routing spans.
- Trace records include session, owner, task input/output, status, timing, token, cost, error, model, agent, and payload fields.
- WorkerXY exposes bounded, redacted, owner-scoped telemetry APIs.
- The NOC UI already models durable missions, runs, active agents, current steps, approvals, clarifications, waits, findings, artifacts, and trace links.
- The monitor already provides a waterfall, span inspector, token/model breakdowns, evaluations, task grouping, model comparisons, and a benchmark subsystem.

### Main gaps

1. **The information architecture is trace-first.** It cannot show a complete mission across multiple turns, retries, waits, resumptions, or related traces.
2. **Historical imports are presented as equivalent to native traces.** Synthetic records from accuracy, efficiency, and CSV stores can look as authoritative as runtime spans.
3. **Data trust is not visible.** The current local store contains stale running records, zero-span traces, orphan spans, duplicated prompt groups, and token-bearing records with no cost.
4. **The replay control is not a true state replay.** It reveals spans in chronological order but does not reconstruct mission state, findings, decisions, approvals, or device deltas at each point.
5. **The UI prioritizes raw execution internals.** IDs, tokens, and serialized payloads are prominent; outcome, current hypothesis, evidence, changes, risk, and next action are not.
6. **Important WorkerXY events are not persisted by the trace listener.** Pauses, stage changes, memory activity, approvals, planning, subagent spawning, and general mission activity are available on the event bus but absent from the monitor trace story.
7. **The monitor bypasses WorkerXY's scoped telemetry contract.** It reads local SQLite directly and has no equivalent owner/RBAC boundary.
8. **The frontend is one 3,000+ line HTML file using CDN-loaded dependencies.** This makes testing, state management, accessibility, and incremental UI work unnecessarily difficult.
9. **Analytics can compare unlike data.** Imported synthetic traces, incomplete traces, native runtime traces, and repeated ingestions can enter the same aggregate.

## Proposed information architecture

### 1. Mission overview

A fleet-level screen for operators and engineering leads:

- mission title and objective
- owner, source/channel, environment, and affected resources
- lifecycle: active, waiting, needs input, awaiting approval, failed, completed, stale
- current step and active agent
- elapsed time and last meaningful activity
- severity/risk and blast radius
- outcome confidence and verification status
- pending action or operator decision
- compact cost/token/tool/error totals
- filters for time, owner, lifecycle, severity, resource, agent, model, and source

Default sorting should be attention-first: approval/input required, failed, active, stale, then completed.

### 2. Mission detail

Use a summary-first layout:

- **Outcome:** conclusion, current status, confidence, final answer, and verification.
- **Activity:** chronological narrative of plans, delegations, tool calls, approvals, waits, findings, changes, and failures.
- **Evidence:** commands/results, source traces, artifacts, files, and findings with provenance.
- **Changes:** before/after state, configuration diffs, affected resources, approval, rollback, and verification.
- **Execution:** run/trace/span waterfall for engineering drill-down.
- **Quality:** human review, automated evaluation, safety, efficiency, and regression comparisons.

### 3. Run and trace detail

Keep the current waterfall, but add:

- critical-path and parallel-lane views
- collapsed LLM chatter by default
- tool intent, normalized target/resource, result summary, and mutation flag
- routing decisions and retry/escalation markers
- semantic payload tabs: summary, input, output, metadata, raw
- deep links between a timeline event, its trace, and its span

### 4. Analytics and benchmarks

Separate operational analytics from controlled benchmarks:

- operations: mission success, intervention rate, time to first useful action, time to diagnosis, time to resolution, verification rate, stale/abandoned rate, error and retry hotspots
- resources: impacted devices/services, tool success, mutation/rollback outcomes
- agents/models: delegation success, latency, cost, token use, routing/escalation, quality
- benchmarks: pass@k, score distributions, regressions, baseline comparisons, and configuration snapshots

## Canonical data model

Introduce durable identities and provenance without requiring changes to the sibling repositories:

- `missions`: monitor-owned projection keyed primarily by WorkerXY/NOC `session_id`
- `runs`: one invocation/continuation within a mission, linked by `run_id`, parent run, and continuation/wait lineage
- `traces`: runtime trace identity linked to mission and run
- `spans`: hierarchical execution records
- `events`: normalized lifecycle/activity records with `event_type`, timestamp, actor, resource, trace/span link, summary, and payload
- `findings`: claim, confidence, status, supporting/contradicting evidence, and provenance
- `actions`: tool intent, target, mutating/read-only classification, approval, result, rollback, and verification
- `artifacts`: bounded metadata and source links
- `evaluations`: evaluator/version/rubric/config snapshot and scores
- `ingest_sources`: source identity, cursor/checkpoint, observed schema, last success/error, and record lineage

Every projected record should carry `data_origin` (`native`, `imported`, `derived`), `completeness`, `quality_flags`, and an immutable source reference.

## Phased delivery plan

### Phase 0 — Baseline and guardrails

- Preserve the current UI as a legacy route while the new shell is built.
- Add representative fixture snapshots for native traces, imported traces, failures, waits, approvals, multi-run missions, and long payloads.
- Add a schema/version migration framework and backup guidance.
- Establish UI accessibility and performance budgets.

Exit criteria:

- repeatable test dataset
- documented migration/rollback path
- existing trace detail remains usable throughout the revamp

### Phase 1 — Telemetry correctness and provenance

- Make ingestion idempotent with source checkpoints and content/source identities.
- Prevent session token usage from being accumulated again on repeated imports.
- Reconcile or quarantine orphan spans.
- mark stale `running` traces using heartbeat/terminal-event rules
- distinguish native, synthetic, incomplete, and reconstructed traces
- calculate completeness and quality flags
- expose ingestion health, lag, source counts, and last errors
- use WorkerXY's authorized telemetry service boundary when connected; retain explicit local/offline mode

Exit criteria:

- repeated ingestion produces no metric changes
- stale/incomplete/synthetic data is visibly labeled
- aggregate totals can be traced back to source records
- owner/RBAC behavior is explicit and tested

### Phase 2 — Mission projection and operational summary

- Build mission/run projections from `session_id`, NOC run identities, trace identities, and continuation metadata.
- Add mission overview APIs with server-side filtering, sorting, pagination, and facets.
- Derive current step, active agent, last activity, pending decision, affected resources, and outcome summary.
- Add mission-level status and KPI calculations.

Exit criteria:

- a multi-turn or resumed investigation appears as one mission
- every mission can enumerate its runs and traces
- operators can identify the items needing attention without opening a trace

### Phase 3 — Mission-first UI shell

- Split the monolithic page into a maintainable component-based frontend.
- Implement mission inbox/overview and mission detail.
- Use progressive disclosure: outcome and evidence first, execution internals second.
- Add shareable routes and preserved filter/selection state.
- Add loading, empty, partial-data, disconnected, and error states.

Exit criteria:

- desktop and responsive layouts pass visual and accessibility tests
- common operator questions are answerable in a few interactions
- no raw IDs or payload walls dominate the default view

### Phase 4 — Investigation timeline and execution drill-down

- Normalize planning, stage, subagent, memory, approval, clarification, wait/resume, routing, retry, tool, and error events.
- Add narrative timeline plus linked waterfall/critical path.
- Add semantic tool cards and payload summaries.
- Replace the current replay label with execution playback until true state snapshots exist.

Exit criteria:

- selecting an activity highlights the corresponding trace/span and vice versa
- parallel work, retries, waits, and operator interventions are obvious
- the timeline remains useful when only partial telemetry is available

### Phase 5 — Evidence, change, and state visibility

- Extract resource identities and evidence references from tool activity.
- Add findings with source provenance and confidence changes over time.
- Add before/after device state snapshots, configuration diffs, approval records, rollback evidence, and verification status.
- Implement actual state replay only for data that has captured snapshots; clearly label unavailable state.

Exit criteria:

- every mutating action shows intent, approval, delta, outcome, and verification
- findings link to supporting evidence
- replay never implies state that was not captured

### Phase 6 — Quality, analytics, and benchmark integration

- Define operational KPIs separately from benchmark KPIs.
- Version evaluation rubrics and retain evaluator/config snapshots.
- Compare like-for-like cohorts only (source quality, task class, environment, agent/model configuration).
- Add regression alerts and links from aggregate anomalies to example missions.
- Make session/run step timing and bottlenecks visible without double-counting nested spans.

Exit criteria:

- dashboard figures reconcile with mission/run records
- regressions link to inspectable evidence
- benchmark data cannot silently contaminate production analytics

### Phase 7 — Live operations and hardening

- Add SSE/WebSocket updates with reconnect and missed-event recovery.
- Add retention, redaction, payload size, and export policies.
- Add database indexes/materialized summaries based on measured queries.
- Add health checks for ingest lag, stale runs, queue depth, database growth, and evaluation backlog.

Exit criteria:

- live updates recover cleanly after disconnects
- large datasets remain within agreed latency targets
- sensitive payloads are redacted consistently in UI, API, and exports

## Recommended first implementation slice

Deliver Phases 0–2 together as the first useful milestone:

1. add provenance/quality fields and idempotent ingestion
2. repair derived aggregates and stale-state handling
3. introduce mission/run projection tables
4. ship `/api/missions`, `/api/missions/{id}`, and mission health endpoints
5. add contract tests using WorkerXY and NOC UI fixture shapes

This creates a trustworthy backend contract for the UI revamp and avoids designing the new interface around unreliable trace-level assumptions.

## Explicit non-goals for the first milestone

- modifying `workerxy` or `workerxy_noc_ui`
- executing or controlling missions from the monitor
- claiming full state replay without captured snapshots
- replacing WorkerXY/NOC authorization with a second independent identity system
- mixing benchmark execution controls into the operator mission overview
