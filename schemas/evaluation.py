"""Contracts for the admin dataset evaluation dashboard."""

from typing import Any, Literal

from pydantic import Field

from schemas.api import APIModel

CaseStatus = Literal["passed", "failed", "warning", "skipped"]
MetricStatus = Literal["pass", "fail", "na"]
DashboardStatus = Literal["PASS", "FAIL", "WARNING", "RUNNING", "ERROR", "INCOMPLETE"]


class EvaluationMetricResult(APIModel):
    label: str
    actual: float | None
    threshold: float
    sample_count: int
    status: MetricStatus


class EvaluationRunSummary(APIModel):
    run_id: str
    run_name: str
    dataset_name: str
    evaluated_at: str
    total_cases: int
    model_version: str | None = None
    prompt_version: str | None = None
    experiment_url: str | None = None


class EvaluationRunsResponse(APIModel):
    runs: list[EvaluationRunSummary]
    next_cursor: str | None = None


class EvaluationCaseResult(APIModel):
    case_id: str
    question: str
    category: str
    expected_behavior: list[Any] = Field(default_factory=list)
    expected_facts: Any = None
    expected_output: dict[str, Any] = Field(default_factory=dict)
    actual_answer: str | None = None
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    citation_results: list[dict[str, Any]] = Field(default_factory=list)
    scores: dict[str, dict[str, Any]] = Field(default_factory=dict)
    evaluator_feedback: list[dict[str, Any]] = Field(default_factory=list)
    latency_seconds: float | None = None
    retrieval_latency_seconds: float | None = None
    synthesis_latency_seconds: float | None = None
    execution_status: str
    status: CaseStatus
    critical: bool
    failure_reason: str | None = None
    failure_origin: str
    trace_url: str | None = None
    error_type: str | None = None
    http_status: int | None = None
    limitations: list[Any] = Field(default_factory=list)


class EvaluationDashboardResponse(EvaluationRunSummary):
    evaluated_cases: int
    passed_cases: int
    failed_cases: int
    skipped_cases: int
    warning_cases: int
    pass_percentage: float
    duration_seconds: float
    status: DashboardStatus
    thresholds: dict[str, float]
    metrics: dict[str, EvaluationMetricResult]
    critical_failures: int
    execution_errors: int
    items: list[EvaluationCaseResult]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total_items: int
