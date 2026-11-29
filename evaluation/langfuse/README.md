# Hosted Langfuse dataset evaluation

The admin **Dataset Evaluation** workspace reads runs and item-level evaluator
scores from Langfuse. Its API endpoints are restricted to administrators:

- `GET /api/v1/admin/evaluations/langfuse-hosted/runs` lists recent dataset runs.
- `GET /api/v1/admin/evaluations/langfuse-hosted/runs/{run_id}?page=1&page_size=25`
  returns run metrics and a paginated case result page.
- `POST /api/v1/admin/evaluations/langfuse-hosted` runs the configured hosted
  dataset and records an experiment.

Thresholds are fractions in the range 0–1 and can be overridden through
`FRIIS_EVALUATION_THRESHOLD_CORRECTNESS`, `..._FAITHFULNESS`,
`..._ANSWER_RELEVANCE`, `..._USEFULNESS`, `..._CONTEXT_PRECISION`, and
`..._CITATION_VALIDITY`. Defaults are 0.80, 0.90, 0.85, 0.75, 0.70, and 0.95.
The dashboard uses the existing hosted judge scores and citation evaluator.
Context precision stays N/A because the query API does not return the full
retrieved candidate set. Unavailable metrics are not converted to zero or a
pass, and a run with a required N/A metric cannot be marked PASS.

Status logic is shared in the backend response: a run is INCOMPLETE when fewer
than the declared dataset cases reach a terminal API result; FAIL when any
available mandatory aggregate score is below threshold or an expected critical
escalation is missed; WARNING when all cases finish but scores or case checks
remain unavailable/non-blocking; PASS only when every mandatory metric is
available and above threshold with no critical case failure; ERROR is shown
when evaluation execution itself fails. RUNNING is shown while the UI's
authorized run request is in progress. See `DASHBOARD_STATUS.md` for details.

This runner is separate from `evaluation.slo_evaluation` and `evaluation.dataset_evaluation`:

- `dataset_evaluation` uploads the local versioned manifest to Langfuse.
- `slo_evaluation` reads the local JSON, runs offline checks and (when configured) calls the FRIIS API; it publishes SLO/query scores to Langfuse.
- `langfuse.dataset_runner` fetches the hosted Langfuse dataset with the installed Python SDK 5.x and runs every hosted item through the authenticated FRIIS API, creating an SDK experiment linked to those dataset items.

## Flow

```text
Hosted Langfuse dataset item
  input.question + input.portfolio_id
  expected_output.rubric / route / evidence / risk / escalation
        │
        ▼
Langfuse SDK experiment task (concurrency 1; 6-second submit spacing)
        │ Auth0 bearer token
        ▼
POST /api/v1/queries → PostgreSQL queue → QueryWorker
        │                  │
        │                  └─ LangGraph Supervisor → specialists → hybrid retrieval
        │                     → synthesis → citation/guardrail checks
        ▼
GET /api/v1/queries/{query_id} until terminal
        │
        ├─ structured answer, citations, limitations, latency, query/trace IDs
        └─ raw retrieved chunks are not exposed by this API
               │
               ▼
Langfuse item evaluators + FRIIS trace ID in task output → experiment UI
```

No alternate RAG path is implemented here: requests use the same protected API and Supervisor workflow as analyst requests. FRIIS itself creates its own trace. The experiment trace records the dataset item and returned FRIIS `query_id`/`trace_id`/`trace_url`, allowing direct correlation without creating a duplicate FRIIS trace or changing API tracing context.

## Dataset mapping

The uploaded dataset was inspected through the Langfuse SDK. The current dataset has 50 items. Input keys are `question` and `portfolio_id`; expected-output keys include `answer_rubric`, `expected_escalation`, `expected_result`, `expected_risk_class`, `expected_route`, and `required_evidence`. The runner supports `question`, `query`, or `prompt` input aliases and expected answer aliases (`answer`, `expected_answer`, `expected_result`). It requires a question and treats absent expected fields as unavailable rather than reading the local golden JSON.

Current expected outputs do not provide a canonical prose answer. Correctness therefore uses the existing managed FRIIS rubric evaluator with the hosted `answer_rubric`, `expected_result`, expected risk class, and required evidence. Deterministic evaluators compare expected escalation, expected document/record evidence against API-returned citations, API terminal status and latency. The API exposes citations but not the complete retrieved candidate/context set. Therefore full retrieval context precision is explicitly marked unavailable; the runner does not invent context or count citations as all retrieved chunks. Faithfulness is judged only against returned citation excerpts and is forced to 0 when citation evidence is absent. Unsupported-claims score is a clearly labeled inverse-faithfulness proxy, not an independent claim count.

## Prerequisites

1. Install the backend environment: `uv sync --group dev`.
2. Configure the service's existing `.env`: Auth0 (`FRIIS_AUTH0_DOMAIN`, `FRIIS_AUTH0_API_AUDIENCE`), database URL, Azure endpoint/key/API version, embedding deployment, LLM deployment and Langfuse credentials/prompts. Set `FRIIS_QUERY_WORKER_ENABLED=true`.
3. Run the API from this backend directory in one terminal:

   ```bash
   uv run uvicorn main:app --reload
   ```

4. Obtain a valid Auth0 **access token** carrying a supported analyst role and any needed portfolio claims. Set it as `FRIIS_EVALUATION_TOKEN` in the evaluation process. The runner does not disable auth or implement a client-secret grant; it uses the same bearer-token mechanism as the API. Tokens are never printed or added to task metadata.

## Run the experiment

Administrators can also start the same hosted experiment from the FRIIS UI
sidebar. The UI calls the protected
`POST /api/v1/admin/evaluations/langfuse-hosted` endpoint with the signed-in
administrator's Auth0 access token. The endpoint reads Langfuse and Azure judge
configuration from the backend environment and uses the caller's token for
query API authorization.

The endpoint runs synchronously and can take several minutes. The Vercel
function is configured for up to 30 minutes; Vercel Pro or Enterprise with
Fluid Compute is needed for that maximum. Keep the browser page open until the
response arrives. For local development or deployments with shorter function
limits, use the CLI command below instead.

Set `FRIIS_EVALUATION_API_URL` to the canonical HTTPS origin of the deployed
query API. The endpoint requires this explicit setting and uses it rather than
trusting the inbound Host header when forwarding the user's bearer token.
The query API also needs a continuously running query worker; a Vercel
serverless invocation is not a durable worker process, so deploy the worker as
a persistent service if it is not already hosted separately.

The default hosted dataset name matches the current uploader (`friis-golden-evaluation-v1.1.0`). Override it if your Langfuse dataset has a different name:

```bash
FRIIS_EVALUATION_TOKEN='<Auth0 access token>' \
uv run python -m evaluation.langfuse.dataset_runner \
  --dataset-name friis-golden-evaluation-v1.1.0 \
  --api-url http://127.0.0.1:8000 \
  --report evaluation/reports/langfuse-hosted-run.json
```

Required environment variables are `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `FRIIS_EVALUATION_TOKEN`, `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_API_VERSION`, and `AZURE_OPENAI_JUDGE_DEPLOYMENT` (falls back to `AZURE_OPENAI_LLM_DEPLOYMENT`). The runner loads `.env` from the backend root. Optional settings:

| Variable | Default | Meaning |
|---|---:|---|
| `LANGFUSE_HOST` | `https://cloud.langfuse.com` | Existing Langfuse uploader setting; `LANGFUSE_BASE_URL` is accepted as fallback |
| `LANGFUSE_DATASET_NAME` | `friis-golden-evaluation-v1.1.0` | Hosted dataset name |
| `LANGFUSE_EXPERIMENT_NAME` | `FRIIS hosted golden dataset` | Experiment display name |
| `FRIIS_EVALUATION_API_URL` | `http://127.0.0.1:8000` | API origin |
| `FRIIS_EVALUATION_TIMEOUT_SECONDS` | `180` | Per-item submit-to-terminal timeout |
| `FRIIS_EVALUATION_POLL_INTERVAL_SECONDS` | `1` | Poll delay |
| `FRIIS_EVALUATION_CONCURRENCY` | `1` | SDK experiment concurrency |
| `FRIIS_EVALUATION_SUBMISSION_INTERVAL_SECONDS` | `6` | Minimum spacing between submissions for the API's 10/minute limit |
| `FRIIS_EVALUATION_RETRIES` | `3` | Bounded retries for safe transient failures |

Use `--skip-judge` for deterministic-only scoring (API status, escalation, citation evidence matches and latency). `--timeout-seconds`, `--concurrency`, `--api-url`, `--dataset-name`, `--experiment-name` and `--report` are CLI overrides. Keep concurrency at 1 unless the API rate limit is intentionally changed. Transient 429/GET failures use bounded backoff; authentication/validation errors are not retried. Timed-out POST requests are not blindly repeated because the API may already have accepted the query.

Example content-safe summary (values illustrative, not an evaluation result):

```json
{
  "dataset_name": "friis-golden-evaluation-v1.1.0",
  "experiment_name": "FRIIS hosted golden dataset-2026-11-28T...",
  "experiment_id": "...",
  "experiment_url": "https://...",
  "item_count": 50,
  "results_count": 50,
  "completed": 50,
  "task_errors": 0,
  "api_failed": 0,
  "evaluator_failures": 0,
  "skip_judge": false
}
```

The report file contains summary identifiers/counts only, not answer text, tokens or secrets. Full task outputs and evaluator scores are stored in Langfuse experiment traces as requested. That includes financial test questions, generated answers, citations and query/trace IDs; confirm Langfuse access/retention policy before running on non-synthetic data.

## Inspect results

In Langfuse, open **Datasets → `friis-golden-evaluation-v1.1.0` → Experiments**, select the newest run, and compare individual dataset items and evaluator scores. Each task output contains the FRIIS `query_id`, `trace_id` and `trace_url`; open the trace URL to inspect the existing Supervisor/retrieval/synthesis trace. The SDK experiment trace is separate and carries the dataset-item association plus evaluator scores.

## Tests

```bash
uv run pytest tests/test_langfuse_hosted_evaluation.py
```

Unit tests mock HTTP and Langfuse calls. For an integration run, start the API as above and invoke the runner with staging Auth0, database, model and Langfuse configuration. The integration run creates real query records and model/provider activity; use a non-production environment.

## Limitations

- API citations are the only evidence payload exposed to the evaluator; raw candidate chunks, retrieval ranking, model prompt version and backend token usage are not returned in `QueryResponse`.
- The SDK stores experiment task input/output in Langfuse; backend trace instrumentation otherwise avoids capturing question/answer/document content.
- Rerunning evaluates the hosted dataset again and creates new query work; there is no API idempotency key. SDK run names are timestamped by default so prior runs remain distinguishable.
- The golden dataset is `draft_requires_domain_review`; its labels require finance/risk review before acceptance claims.
- The 2-second latency score is a reference threshold; the query API includes worker queue time and model calls, so the target may not be feasible. The runner reports observed latency rather than implying a pass.
- Context precision cannot be measured against the full retrieved set until the API safely exposes a retrieval-evidence contract.
