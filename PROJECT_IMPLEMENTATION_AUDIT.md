# FRIIS Project Implementation Audit

**Review date:** 2026-11-27  
**Scope:** Project specification, backend, main React frontend, evaluation assets, and project documentation in the workspace.  
**Purpose:** Evidence-based implementation and readiness review. No source code was modified to prepare this report.

## Executive Summary

FRIIS has a substantial working prototype: a FastAPI backend, Auth0 authentication, portfolio-scoped structured queries, document ingestion and hybrid retrieval, bounded LangGraph orchestration, citations, an escalation workflow, observability hooks, and a connected React workspace. The backend test suite passes. The main React production build also passes.

The evidence does not yet support a production-readiness claim. The project’s SLOs remain targets rather than demonstrated results, the 50-case golden set is marked as requiring domain review, the cost ceiling and confidence threshold have not been approved, and an operational owner for human review is not established. The frontend lint check fails, source-only backend test coverage is below the configured gate, and the deployed worker/data security model needs an operational review.

**Estimated implementation readiness: 67%.** This is a review aid, not a measured SLO or certification. It is calculated from the 23 grouped requirements below: fully implemented = 1 point, partially implemented = 0.5, and not implemented/cannot determine = 0. This represents feature evidence, not production acceptance; unmeasured safety and SLO gates still block a readiness claim.

### Major strengths

- Clear modular backend boundaries and typed API/domain models.
- Safe, allowlisted structured-data query paths with portfolio authorization checks.
- Hybrid semantic and keyword retrieval with rank fusion, deduplication, and optional reranking.
- Bounded workflow execution, citation checks, safe fallback/escalation paths, and persisted query status.
- Relevant setup, architecture, workflow, and evaluation documentation.
- Backend suite: **165 passed**. Main frontend build: **passed**.

### Major weaknesses and deployment risks

- No completed, versioned SLO results report is present. The golden dataset is explicitly draft pending domain review.
- The specification’s numeric cost ceiling and confidence/escalation threshold have not been approved.
- Human-review ownership, response expectations, and operational handoff are unresolved.
- Current financial data is synthetic; the product must not imply that it is live market data. Historical return/benchmark calculations are unavailable.
- Authorization is enforced in application code; the financial schema does not provide database row-level tenant isolation, and document visibility is not independently scoped per user/portfolio.
- Backend source-only coverage is **78%**, below the configured **80%** threshold. The broad `--cov=.` result is inflated by measuring tests themselves.
- Frontend lint currently fails with **4 errors**, and no frontend unit or end-to-end test suite was found.
- Production deployment behavior for the polling query worker must be verified; the backend documents a one-process-per-queue expectation while the configured hosting is serverless.

## 1. Review Scope and Method

Reviewed the master capstone specification, project approach/use cases, architecture and SLO documents, current backend README and implementation, evaluation datasets/scripts, the root React application and its package scripts, and the relevant deployment configuration. The main app is the repository-root React/Vite application; `my-react-app/` is a separate unused starter scaffold.

Validation evidence available during review:

- Backend: `pytest --cov=.` completed with **165 passed**; the measured overall coverage was 84.67% when test modules were included. Re-reporting the same coverage data with `tests/*` omitted gave **78% source coverage**, below `pyproject.toml`’s `fail_under = 80` gate.
- Frontend: `npm run build` passed, with a Vite warning that the main minified bundle is about **504.4 kB** and exceeds its 500 kB warning threshold.
- Frontend: `npm run lint` failed with four ESLint errors in `src/App.tsx` (one caught-error handling rule and three state-update-in-effect rules).

This is a workspace review, not a security penetration test, an independent deployment inspection, or a live SLO run. No `.env` values or credentials were used. “Cannot Determine” means the workspace has no evidence sufficient to validate the requirement; it does not mean the feature necessarily fails in every deployment.

## 2. Architecture and Implementation Overview

| Area | Observed implementation | Assessment |
|---|---|---|
| Frontend | React, TypeScript, Vite, Auth0; research, portfolio, upload, query polling, and escalation screens | Connected to backend API; no frontend automated test suite found |
| API and identity | FastAPI, Pydantic, Auth0/JWT validation, roles and portfolio claims, request limits on selected routes | Good application-level checks; database/document-level isolation remains a boundary to strengthen |
| Structured data | SQLAlchemy schema with portfolios, holdings, risk records, investment decisions, and market indicators; analysts use predefined `select` queries | Safer than model-generated SQL; data is documented as synthetic and supported calculations are limited |
| Documents and retrieval | PDF/DOCX/text loaders, optional LlamaParse, normalization, hashes/metadata, embeddings, semantic + BM25 retrieval, RRF, deduplication, optional reranking | Strong separation of ingestion and retrieval; source visibility/access policy needs explicit validation |
| Orchestration | Typed LangGraph workflow, planner, specialist agents, bounded retries/reflection, synthesis, verification, fallback and escalation | Clear control flow; graph state is per invocation rather than checkpoint-resumable |
| Safety and review | Input/output guardrails, evidence/citation validation, escalation records and reviewer routes | Core mechanisms exist; human operations ownership and full adversarial acceptance are not evidenced |
| Observability/evaluation | Langfuse tracing hooks, workflow events, draft 50-case dataset, SLO runner and adversarial dataset | Instrumentation and runner exist; no completed acceptance report is present |
| Hosting | React GitHub Pages deployment and FastAPI Vercel configuration | Actual production worker lifecycle, database migration state, and live configuration were not inspected |

## 3. Requirements Traceability Matrix

Statuses refer to evidence in this workspace, not a claim about an uninspected remote environment.

| ID | Requirement | Status | Evidence and assessment |
|---|---|---|---|
| R01 | Finance research assistant with no autonomous trade execution/personalized advice | Fully Implemented | API/workflow guardrails and user-facing disclosures; workflow states synthetic educational data and not investment advice. |
| R02 | Modular backend, validated models, REST API, configuration | Fully Implemented | FastAPI routes, Pydantic models, service/agent modules, environment configuration. |
| R03 | Authentication, access control, and scoped portfolio data | Partially Implemented | Auth0/JWT, roles, portfolio grants, query ownership, and reviewer scopes exist. Enforcement is application-side; database RLS/tenant keys and portfolio-specific document visibility are not evidenced. |
| R04 | Restricted, read-only structured-data tools | Fully Implemented | Typed tools and SQLAlchemy `select` paths use bounded, scoped queries; no arbitrary model-generated SQL path was found. |
| R05 | Document ingestion, vector indexing, source/version provenance | Fully Implemented | Loader/ingestion services record hashes and metadata and populate the shared chunk store; multiple supported document formats and optional LlamaParse. |
| R06 | Query routing and hybrid retrieval | Fully Implemented | Planner and semantic/BM25 retrieval are composed with RRF, deduplication, metadata/source checks, and optional reranking. |
| R07 | Portfolio/risk calculations and combined policy/structured analysis | Partially Implemented | Specialists can retrieve holdings and risk records and combine them with policy evidence. The risk analyst checks explicit escalation flags; deterministic exposure/policy threshold calculations are not evidenced. Historical returns/benchmark analytics are explicitly unsupported. |
| R08 | Stateful manager workflow and specialist delegation | Fully Implemented | LangGraph state graph with planner, specialist routing, parallel work, checks, synthesis, and terminal paths. |
| R09 | Bounded execution, reflection, correction, and failure handling | Fully Implemented | Timeouts, capped workflow/synthesis behavior, citation checks, retry/correction, safe fallback, and escalation paths are present. |
| R10 | Short-term conversation memory with user scope/reset | Fully Implemented | Session continuity stores selected portfolio and explicit user questions; owner scoping and a reset/delete path are present. |
| R11 | Structured evidence and citation validation | Fully Implemented | Typed evidence/synthesis results and source allowlisting/validation are in the backend flow. |
| R12 | Confidence and evidence sufficiency thresholds | Partially Implemented | Confidence/evaluation signals and insufficient-evidence escalation exist, but the project docs say the numeric confidence/sufficiency threshold is unapproved. |
| R13 | Human-in-the-loop escalation and review | Partially Implemented | Escalation records, reviewer APIs, status updates, and optional email exist. Named operational owner, response time, and service destination are unresolved. |
| R14 | Structured logs, traces, and workflow audit evidence | Partially Implemented | Langfuse and workflow-event/logging integrations exist. End-to-end operational dashboards, retention/alerting, and cost telemetry are not evidenced. |
| R15 | Define measurable quality, safety, retrieval, latency, and task SLOs | Fully Implemented | SLO targets and measurement definitions are documented. The specification requires measurement as well as definition; see R17/R18. |
| R16 | Golden evaluation data and guardrail evaluation | Partially Implemented | 50-case dataset, runner, and adversarial dataset exist. Golden dataset is marked `draft_requires_domain_review`; prompt-injection case is explicitly unverified end-to-end. |
| R17 | Demonstrate achieved SLOs on a versioned run | Cannot Determine | Runner exists, but no completed SLO report artifact with measured results was found; README describes how to create one. |
| R18 | Verify end-to-end latency/performance targets under stated load | Cannot Determine | A <=2 second target is specified, but no representative load run or p50/p95 result is present. |
| R19 | Approve and measure a numeric cost ceiling | Not Implemented | Master specification requires a cost ceiling; architecture docs state it remains unapproved. No approved value or measurement evidence is present. |
| R20 | Research workspace connected to backend capabilities | Fully Implemented | Root React UI calls query, portfolio, upload, status, and escalation APIs; production build succeeds. |
| R21 | Reproducible production setup and deployment | Partially Implemented | Dependency locks, env examples, migrations, and deployment configuration exist. README requires migration/setup steps; worker topology needs verification. A file named `generate_capstone_sql_data.sql` contains Python rather than SQL, which makes the seed workflow confusing. |
| R22 | Governed, fresh, production-grade financial data | Partially Implemented | Metadata and synthetic data fixtures exist, but no live market feed or comprehensive refresh/freshness process is evidenced. UI copy says “Live from your connected data,” which can overstate the current data. |
| R23 | Automated quality assurance and coverage | Partially Implemented | Backend suite passes; source-only coverage is 78% against an 80% gate. Frontend build passes, but lint fails and frontend tests were not found. |

## 4. Code Quality and Best-Practices Review

### Strengths

- Backend responsibilities are separated across routes, services, agents, tools, retrieval, evaluation, and persistence.
- Pydantic models and bounded API inputs provide clear validation boundaries.
- Portfolio scopes are carried through query context, and query ownership is checked for stored results.
- Structured analysis uses predefined SQLAlchemy expressions, row limits, and scoped portfolio filters.
- Retrieval and synthesis are separate components; citations are checked against retrieved evidence.
- Workflow timeouts, retry bounds, escalation, and error persistence are preferable to unbounded agent loops.
- Project documentation records important limits, including synthetic data, no live market source, and unsupported benchmark-return analysis.

### Findings

| Severity | Finding | Evidence / impact | Recommendation |
|---|---|---|---|
| Critical | Acceptance evidence is missing | SLOs are documented as targets; no measured report is present, and the golden set still requires domain review. Safety and quality performance therefore cannot be claimed. | Review labels with finance/risk stakeholders, run the versioned evaluation against the deployed workflow, publish sample sizes and results, and resolve every failed hard gate. |
| Critical | Human review and confidence/cost policy are not operationally approved | Project documents leave the review owner, confidence threshold, and cost ceiling unresolved. A stored escalation alone does not ensure timely review. | Assign an accountable reviewer/queue, permissions, response expectation, disposition process, and escalation monitoring; approve measurable confidence and cost rules. |
| High | Data/authorization boundary is not proven for multi-tenant production | Access checks are in services/routes; financial tables have no visible tenant key/RLS, while document visibility is described as shared. A missed application filter could expose another scope. | Keep deployment explicitly single-tenant until isolation tests cover every endpoint/retrieval path; add tenant/source access metadata enforcement and database-level defense where appropriate. |
| High | Current data and UI wording can be misunderstood | The backend and docs describe synthetic educational records; the UI says “Live from your connected data.” Users may infer real-time market data. | Label demo/synthetic data clearly in the workspace and responses; add source freshness timestamps and a documented refresh owner before connecting real data. |
| High | Risk conclusions are not a deterministic policy comparison | `RiskPolicyAnalystAgent` checks explicit escalation flags; it does not calculate risk tiers or compare all exposures to policy thresholds. | Define approved formulas and policy rules, implement deterministic calculations with provenance, and add boundary/negative tests before presenting policy alignment as measured. |
| High | Backend source coverage misses its configured gate | Excluding tests from the existing coverage data yields 78% source coverage vs `fail_under = 80`. The 84.67% whole-repo number includes tests and should not be presented as source coverage. | Configure coverage to measure application packages only; add tests around low-coverage critical modules and make the CI gate use that same scope. |
| High | Frontend lint gate fails; UI behavior lacks automated tests | Four ESLint errors in `src/App.tsx`; no frontend unit/e2e tests were found. | Fix lint errors, add component/API-state tests, and add an authenticated smoke path for the deployed UI/API. |
| High | Polling worker and serverless deployment compatibility is uncertain | Backend README recommends one process per queue; the Vercel configuration runs the API as a function. A long-lived poller may not have durable execution in that environment. | Run workers as a separately managed persistent process/queue consumer; document ownership and verify restart, duplicate-claim, and shutdown behavior in the actual hosting environment. |
| Medium | Database operation timeouts are not uniform | Statement timeouts appear in `tools/finance_tools.py`; the primary structured analyst runs database work through thread offloading and does not show an equivalent per-query DB timeout. Cancelling an awaited thread does not necessarily stop the database call. | Apply database-side statement and connection timeouts consistently to all query paths; test slow-query cancellation and pool recovery. |
| Medium | Frontend bundle is over the Vite advisory threshold | Build succeeds, but the minified main chunk is approximately 504.4 kB. | Inspect dependency usage and split noncritical routes/components; track bundle size in CI. |
| Medium | UI global font sizing may destabilize layout | Root CSS sets `font-size: 31px`; many controls inherit it. This can cause overflow and poor fit on small screens. | Run visual checks at mobile/tablet/desktop widths and verify WCAG text resizing/reflow before release. |
| Medium | Generator filename and file type disagree | `generate_capstone_sql_data.sql` is Python source, not SQL. This makes setup and regeneration less clear and can lead to incorrect execution instructions. | Rename it to `.py`, document deterministic seed behavior, and test fresh-database reproducibility. |
| Low | Duplicate starter scaffold and stale architecture documents | `my-react-app/` duplicates a starter app; architecture docs contain historical readiness statements that do not reflect later implementation. | Mark canonical app/docs and date historical assessments; remove unused scaffold only after confirming it is not part of deployment. |
| Low | Frontend API contracts are hand-maintained | UI uses local types rather than a generated OpenAPI client, creating drift risk as backend response schemas evolve. | Generate or contract-test client types from the FastAPI OpenAPI schema. |

## 5. Project Scorecard

Scores reflect implementation evidence and known gaps, not certification. “Overall” is the arithmetic mean of the eight categories.

| Category | Score (Out of 10) | Remarks |
|---|---:|---|
| Requirement Coverage | 7 | Most core workflow pieces exist; measured acceptance, cost/confidence policy, and some production controls remain open. |
| Code Quality | 7 | Clear service boundaries and validation; lint failures, uneven timeouts, and a few confusing artifacts remain. |
| Architecture | 8 | Well-separated ingestion, retrieval, orchestration, tools, API, and UI; persistent worker/deployment boundary needs proof. |
| Security | 7 | Auth and application authorization are present; database/document isolation and production threat testing are incomplete. |
| Performance | 6 | Bounded work and retrieval structure exist; latency/load results are absent and the UI bundle is slightly over advisory size. |
| Maintainability | 7 | Good backend modularity and docs; frontend is concentrated in a large component/styles and duplicated scaffold/docs add drift. |
| Documentation | 8 | Extensive implementation and operations guidance; some historical/target docs need clear status labels. |
| Testing | 7 | Backend tests pass; effective source coverage misses gate, frontend lint fails, and UI end-to-end coverage is absent. |
| **Overall Score** | **7.1** | Strong prototype foundation; production acceptance is not yet demonstrated. |

## 6. Gap Analysis Summary

| Requirement ID | Requirement Description | Status | Evidence | Gap Identified | Recommendation |
|---|---|---|---|---|---|
| R03 | Secure scoped access to portfolio and document data | Partially Implemented | Auth0 claims and application checks in API/service paths | No demonstrated database-level tenant isolation; document visibility is not portfolio-specific | Add and test defense-in-depth isolation; retain single-tenant restriction until complete |
| R07 | Calculate and explain portfolio risk/policy alignment | Partially Implemented | Portfolio/risk records and explicit escalation flags | No verified policy-threshold/exposure calculations; historical performance not available | Define supported formulas, implement deterministic calculations, and disclose unsupported analysis |
| R12 | Confidence/sufficiency calibration | Partially Implemented | Evaluation and escalation pathways | Numeric threshold/rubric still unapproved | Approve rubric with domain owners and test calibration/abstention |
| R13 | Operate human escalation | Partially Implemented | Escalation persistence and reviewer endpoints | Owner, destination, response target, and disposition operations are unresolved | Assign ownership and define monitored service expectations |
| R14 | Production observability and cost tracking | Partially Implemented | Langfuse and workflow events | No measured cost ceiling/dashboard/alert acceptance evidence | Capture tokens/cost per request and set operational alerts/retention rules |
| R16 | Validated evaluation set and guardrail cases | Partially Implemented | 50-case draft and adversarial dataset | Requires domain approval; injection case remains unverified end-to-end | Review labels and run model-facing adversarial tests before using scores for acceptance |
| R17 | Achieve documented SLOs | Cannot Determine | SLO runner and targets exist | No completed result artifact | Run and publish versioned results with dataset, model, corpus, workload, and sample counts |
| R18 | Meet latency/load targets | Cannot Determine | <=2 sec target documented | No representative p50/p95 or load report | Benchmark queue wait and end-to-end response under expected concurrency |
| R19 | Cost ceiling | Not Implemented | Specification and architecture notes | Numeric ceiling and measurement approval absent | Approve per-request/evaluation-run ceiling and enforce/alert on it |
| R21 | Reproducible deployment | Partially Implemented | Lockfiles, migrations, README, Vercel config | Worker lifecycle and schema migration at deployment need verification; generator extension is misleading | Define API/worker deployment separately and rehearse clean environment setup |
| R22 | Fresh, governed production finance data | Partially Implemented | Synthetic fixture and provenance metadata | No live provider/freshness SLA; UI language overstates live data | Clearly label synthetic content; implement source ownership, refresh, timestamps, and stale-data behavior |
| R23 | Reliable automated quality checks | Partially Implemented | Backend suite passes; root frontend build succeeds | 78% source coverage; frontend lint fails; no UI tests found | Align coverage scope/gate, fix lint, and add frontend integration coverage |

## 7. Improvement Recommendations

### Critical

1. Approve the golden set with domain reviewers and run the complete evaluation against a pinned application/model/corpus version. Publish measured results and fix all failed safety gates before production claims.
2. Assign an operational owner and destination for human review. Define reviewer authorization, expected response time, alerting, escalation age tracking, and close-out states.
3. Approve a numeric cost ceiling and confidence/sufficiency rubric. Instrument per-query cost and enforce mandatory escalation independently of model confidence.

### High Priority

1. Establish the data security boundary: document whether deployment is single-tenant; test cross-user, cross-portfolio, and cross-document retrieval; add database-level isolation before multi-tenant production.
2. Separate the persistent query worker from serverless API functions, or otherwise prove durable worker execution and safe queue claiming in the actual hosting platform.
3. Clarify data truth in the UI and answer contract. Mark synthetic/demo information; do not imply live market data; show source/report dates and freshness.
4. Add deterministic, reviewable portfolio calculations and policy comparison rules for supported claims. Keep unsupported performance/benchmark questions as explicit abstentions.
5. Raise source-only backend coverage to the 80% configured gate and fix the four frontend lint errors; add frontend request-state and end-to-end smoke tests.
6. Add consistent database-side timeouts and test cancellation, connection-pool health, and queue recovery under slow dependencies.

### Medium Priority

1. Split the frontend bundle and verify responsive layout after the 31 px root font setting; include keyboard, zoom, and small-screen checks.
2. Make the data-generation script name/type agree and produce deterministic, reproducible fixtures.
3. Add an explicit measured load test for p50/p95 latency, throughput, queue wait, failure/retry rates, and concurrent-user behavior.
4. Track document-level access metadata through ingestion, vector indexing, retrieval filtering, citations, and deletion/version replacement.

### Low Priority

1. Mark the canonical React app and archive/label the unused nested scaffold.
2. Label target architecture and historical readiness documents with dates and implementation status to reduce contradictory guidance.
3. Generate or contract-test frontend API types from OpenAPI.

## 8. Recommended Next Actions

1. **Close governance decisions:** name the human-review owner; approve confidence and cost criteria; confirm the deployment tenancy model.
2. **Validate safety and quality:** domain-review the 50 cases, add cross-scope and end-to-end prompt-injection checks, then publish a complete SLO report.
3. **Harden release gates:** fix frontend lint; add UI tests; measure backend source coverage only and reach the 80% threshold.
4. **Prove production operations:** rehearse migrations and clean deployment; run the worker as a persistent service; test queue recovery, timeout, authorization, and alert behavior.
5. **Make data limits visible:** label synthetic/demo content in the UI; add source dates/freshness; keep unsupported analytics on an abstain path.

## Evidence Pointers

- Specification: [Master Capstone Project Overview.md](./Master%20Capstone%20Project%20Overview.md)
- Current implementation and operating notes: [README.md](./README.md)
- Workflow and specialist logic: [agents/workflow_graph.py](./agents/workflow_graph.py), [agents/control_plane.py](./agents/control_plane.py)
- Hybrid retrieval: [services/retrieval_pipeline.py](./services/retrieval_pipeline.py)
- Auth and API: [security/auth.py](./security/auth.py), [routes/api.py](./routes/api.py)
- Financial and application schema: [services/database.py](./services/database.py)
- SLO runner and draft cases: [evaluation/slo_evaluation.py](./evaluation/slo_evaluation.py), [evaluation/golden_dataset_v1.json](./evaluation/golden_dataset_v1.json)
- Coverage gate: [pyproject.toml](./pyproject.toml)
- Main frontend: `finance-risk-investment-intelligence-system-react/src/App.tsx`, `src/index.css`, and root `package.json`.

