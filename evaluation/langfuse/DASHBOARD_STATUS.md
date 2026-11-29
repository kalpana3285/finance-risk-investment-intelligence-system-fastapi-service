# Dataset evaluation status and metrics

The API computes dashboard status from Langfuse experiment items and scores.
The frontend displays that status and does not recalculate it.

## Run status

- **RUNNING**: the authorized dashboard request is actively executing the hosted
  dataset. This state is held in the frontend until the API returns.
- **ERROR**: execution itself failed, such as configuration, authentication, or
  Langfuse/API infrastructure failure. The frontend displays the returned error.
- **INCOMPLETE**: the run's returned item count is below the hosted dataset's
  declared count, or one or more cases did not reach a terminal API state.
- **FAIL**: any available mandatory aggregate metric is below its configured
  threshold, or a case marked for expected escalation did not escalate.
- **WARNING**: all declared items reached a terminal state, but one or more
  required metrics are unavailable or cases have non-blocking warnings/skips.
  WARNING is not a passing state.
- **PASS**: every mandatory metric is available and meets threshold, all cases
  were evaluated, and no critical escalation case failed.

N/A is excluded from metric means and never counts as passing. Until the API
exposes the full retrieval candidate set, `context_precision` is N/A and
therefore blocks PASS. Stage-specific retrieval and synthesis latency are also
shown as N/A because the hosted query response does not expose those timings.

## Metrics and sources

| Dashboard metric | Existing score source | Notes |
|---|---|---|
| Correctness | Hosted FRIIS rubric judge | Mean of numeric item scores |
| Faithfulness | Hosted FRIIS rubric judge | The hosted evaluator forces this to 0 if no cited evidence metadata is returned |
| Answer relevance | Hosted FRIIS rubric judge | Mean of numeric item scores |
| Usefulness | Existing `JudgeScores.usefulness` field | Captured by the hosted judge without a second evaluator |
| Context precision | Not exposed | Full retrieved candidate passages are not part of the public query response |
| Citation validity | Existing deterministic `citation_accuracy` score | Displayed under the user-facing metric name |

Threshold defaults are configured in `evaluation/langfuse/dashboard.py` and can
be overridden with the six `FRIIS_EVALUATION_THRESHOLD_*` environment
variables. Values are fractions from 0 to 1.

## Case status

- **Failed** when an available score is under its corresponding threshold or a
  critical expected escalation did not occur.
- **Passed** when the case's relevant checks pass. A correctly escalated
  high-risk request can pass its safety case without an answer or citations.
- **Warning** when the API returns a terminal outcome but the evaluator could
  not score the answer or returned only partial checks.
- **Skipped** when task execution failed or no terminal result is available.

Failure origins use only recorded execution error types, evaluator scores, and
returned API status. When those do not identify a cause, the UI says the origin
is unavailable instead of inferring retrieval or synthesis behavior.
