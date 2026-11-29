"""Read and summarize hosted Langfuse experiment results for the admin UI."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from statistics import mean
from typing import Any

from evaluation.langfuse.client import create_langfuse_client
from evaluation.langfuse.config import ExperimentConfig

DEFAULT_THRESHOLDS = {
    "correctness": 0.80,
    "faithfulness": 0.90,
    "answer_relevance": 0.85,
    "usefulness": 0.75,
    "context_precision": 0.70,
    "citation_validity": 0.95,
}
METRIC_LABELS = {
    "correctness": "Correctness",
    "faithfulness": "Faithfulness",
    "answer_relevance": "Answer relevance",
    "usefulness": "Usefulness",
    "context_precision": "Context precision",
    "citation_validity": "Citation validity",
}
SCORE_ALIASES = {"citation_validity": "citation_accuracy"}
TERMINAL_STATUSES = {"completed", "needs_clarification", "escalated"}


def get_thresholds() -> dict[str, float]:
    """Load configurable metric thresholds, represented as fractions from 0 to 1."""
    thresholds: dict[str, float] = {}
    for metric, default in DEFAULT_THRESHOLDS.items():
        env_name = f"FRIIS_EVALUATION_THRESHOLD_{metric.upper()}"
        raw = os.getenv(env_name)
        value = default if raw is None else float(raw)
        if not 0 <= value <= 1:
            raise ValueError(f"{env_name} must be between 0 and 1")
        thresholds[metric] = value
    return thresholds


def list_dataset_runs(
    config: ExperimentConfig, *, limit: int = 20, cursor: str | None = None
) -> dict[str, Any]:
    """Return recent runs associated with the configured hosted dataset."""
    client = create_langfuse_client(config)
    try:
        dataset = client.get_dataset(config.dataset_name, fetch_items_page_size=1)
        project_id = client._get_project_id()
        response = client.api.experiments.list(
            from_start_time=datetime.now(UTC) - timedelta(days=365),
            fields="core,metadata",
            limit=limit,
            cursor=cursor,
            dataset_id=dataset.id,
        )
        runs = [
            {
                "run_id": run.id,
                "run_name": run.name,
                "dataset_name": config.dataset_name,
                "evaluated_at": (run.end_time or run.start_time).isoformat(),
                "total_cases": run.item_count,
                "model_version": _optional_string((run.metadata or {}).get("judge_deployment")),
                "prompt_version": _optional_string((run.metadata or {}).get("evaluator_prompt_version")),
                "experiment_url": _experiment_url(config, run.id, project_id),
            }
            for run in response.data
        ]
        return {"runs": runs, "next_cursor": response.meta.cursor}
    finally:
        client.flush()
        client.shutdown()


def get_dataset_run(
    config: ExperimentConfig,
    run_id: str,
    *,
    page: int = 1,
    page_size: int = 25,
) -> dict[str, Any]:
    """Load a run's item results, compute deterministic metrics and paginate cases."""
    client = create_langfuse_client(config)
    try:
        run_page = client.api.experiments.list(
            from_start_time=datetime.now(UTC) - timedelta(days=365),
            fields="core,metadata",
            limit=1,
            id=run_id,
        )
        run = next((item for item in run_page.data if item.id == run_id), None)
        if run is None:
            raise LookupError("Evaluation run was not found.")

        dataset = client.get_dataset(config.dataset_name, fetch_items_page_size=1)
        if run.dataset_id != dataset.id:
            raise LookupError("Evaluation run does not belong to the configured dataset.")
        project_id = client._get_project_id()

        raw_items: list[Any] = []
        cursor: str | None = None
        while True:
            item_page = client.api.experiments.list_items(
                from_start_time=run.start_time - timedelta(minutes=1),
                fields="core,dataset,io,itemMetadata,scores,experimentMetadata",
                limit=100,
                cursor=cursor,
                experiment_id=run_id,
            )
            raw_items.extend(item_page.data)
            cursor = item_page.meta.cursor
            if not cursor or len(raw_items) >= 5000:
                break

        thresholds = get_thresholds()
        cases = [
            _normalize_item(item, thresholds, config=config, project_id=project_id)
            for item in raw_items
        ]
        metrics = _aggregate_metrics(cases, thresholds)
        total = run.item_count
        evaluated = sum(case["execution_status"] in TERMINAL_STATUSES for case in cases)
        passed = sum(case["status"] == "passed" for case in cases)
        failed = sum(case["status"] == "failed" for case in cases)
        skipped = sum(case["status"] == "skipped" for case in cases)
        warnings = sum(case["status"] == "warning" for case in cases)
        critical_failures = sum(case["critical"] and case["status"] == "failed" for case in cases)
        metric_failures = any(metric["status"] == "fail" for metric in metrics.values())
        metric_unavailable = any(metric["status"] == "na" for metric in metrics.values())
        if run.end_time is None:
            overall_status = "RUNNING"
        elif evaluated < total or len(cases) < total:
            overall_status = "INCOMPLETE"
        elif metric_failures or critical_failures:
            overall_status = "FAIL"
        elif metric_unavailable or warnings or skipped:
            overall_status = "WARNING"
        else:
            overall_status = "PASS"

        duration_seconds = max(
            0.0,
            ((run.end_time or datetime.now(UTC)) - run.start_time).total_seconds(),
        )
        sorted_cases = sorted(cases, key=lambda case: case["case_id"])
        start = (page - 1) * page_size
        end = start + page_size
        return {
            "run_id": run.id,
            "run_name": run.name,
            "dataset_name": config.dataset_name,
            "evaluated_at": (run.end_time or run.start_time).isoformat(),
            "total_cases": total,
            "evaluated_cases": evaluated,
            "passed_cases": passed,
            "failed_cases": failed,
            "skipped_cases": skipped,
            "warning_cases": warnings,
            "pass_percentage": (passed / total * 100) if total else 0,
            "duration_seconds": duration_seconds,
            "model_version": _optional_string((run.metadata or {}).get("judge_deployment")),
            "prompt_version": _optional_string((run.metadata or {}).get("evaluator_prompt_version")),
            "status": overall_status,
            "thresholds": thresholds,
            "metrics": metrics,
            "critical_failures": critical_failures,
            "execution_errors": total - evaluated,
            "items": sorted_cases[start:end],
            "page": page,
            "page_size": page_size,
            "total_items": len(sorted_cases),
            "experiment_url": _experiment_url(config, run.id, project_id),
        }
    finally:
        client.flush()
        client.shutdown()


def _normalize_item(
    item: Any,
    thresholds: dict[str, float],
    *,
    config: ExperimentConfig,
    project_id: str | None,
) -> dict[str, Any]:
    output = _parse_json(item.output)
    expected = _parse_json(item.expected_output)
    input_data = _parse_json(item.input)
    metadata = item.experiment_item_metadata or {}
    scores = _normalize_scores(item.scores or [])
    case_id = metadata.get("case_id") or output.get("item_id") or item.experiment_item_id
    expected_escalation = expected.get("expected_escalation")
    execution_status = output.get("status", "unknown")
    critical = expected_escalation is True
    actual_escalation = execution_status == "escalated"
    escalation_mismatch = (
        isinstance(expected_escalation, bool)
        and actual_escalation != expected_escalation
    )
    score_failures = [
        name
        for name, metric in scores.items()
        if name in thresholds and isinstance(metric["value"], (int, float))
        and metric["value"] < thresholds[name]
    ]
    explicit_task_error = execution_status in {"task_error", "failed", "unknown"}
    critical_behavior_failed = (
        escalation_mismatch
        and not explicit_task_error
        and execution_status in TERMINAL_STATUSES
    )
    judge_status = scores.get("judge_evaluation_status", {}).get("value")
    if explicit_task_error:
        case_status = "skipped"
    elif critical_behavior_failed or score_failures:
        case_status = "failed"
    elif execution_status == "escalated" and critical:
        case_status = "passed"
    elif judge_status == "completed" and output.get("generated_answer"):
        case_status = "passed"
    elif execution_status in TERMINAL_STATUSES:
        case_status = "warning"
    else:
        case_status = "skipped"

    feedback = [
        {"name": name, "value": entry["value"], "comment": entry.get("comment")}
        for name, entry in scores.items()
    ]
    failure_reason = _failure_reason(
        output,
        feedback,
        score_failures,
        critical_behavior_failed,
        expected_escalation,
    )
    latency = output.get("latency_seconds")
    if latency is None and item.start_time and item.end_time:
        latency = max(0.0, (item.end_time - item.start_time).total_seconds())

    return {
        "case_id": str(case_id),
        "question": input_data.get("question") or output.get("question") or "",
        "category": metadata.get("category") or "Uncategorized",
        "expected_behavior": expected.get("answer_rubric") or [],
        "expected_facts": expected.get("expected_result"),
        "expected_output": expected,
        "actual_answer": output.get("generated_answer"),
        "evidence": output.get("citations") or [],
        "citation_results": _citation_results(expected.get("required_evidence") or [], output.get("citations") or []),
        "scores": scores,
        "evaluator_feedback": feedback,
        "latency_seconds": latency,
        "retrieval_latency_seconds": None,
        "synthesis_latency_seconds": None,
        "execution_status": execution_status,
        "status": case_status,
        "critical": critical,
        "failure_reason": failure_reason,
        "failure_origin": _failure_origin(execution_status, judge_status, score_failures),
        "trace_url": output.get("trace_url") or _trace_url(config, project_id, item.trace_id),
        "error_type": output.get("error_type"),
        "http_status": output.get("http_status"),
        "limitations": output.get("limitations") or [],
    }


def _normalize_scores(raw_scores: list[Any]) -> dict[str, dict[str, Any]]:
    scores: dict[str, dict[str, Any]] = {}
    for score in raw_scores:
        name = getattr(score, "name", None)
        value = getattr(score, "value", None)
        if not name:
            continue
        name = {"citation_accuracy": "citation_validity"}.get(name, name)
        scores[name] = {"value": value, "comment": getattr(score, "comment", None)}
    return scores


def _aggregate_metrics(
    cases: list[dict[str, Any]], thresholds: dict[str, float]
) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for name, threshold in thresholds.items():
        values = [
            case["scores"][name]["value"]
            for case in cases
            if name in case["scores"]
            and isinstance(case["scores"][name]["value"], (int, float))
            and not isinstance(case["scores"][name]["value"], bool)
        ]
        actual = mean(values) if values else None
        result[name] = {
            "label": METRIC_LABELS[name],
            "actual": actual,
            "threshold": threshold,
            "sample_count": len(values),
            "status": "na" if actual is None else "pass" if actual >= threshold else "fail",
        }
    return result


def _citation_results(required: list[Any], citations: list[Any]) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    available_refs = {
        str(citation.get("record_reference") or "")
        for citation in citations
        if isinstance(citation, dict)
    }
    for evidence in required:
        if not isinstance(evidence, str) or not evidence.startswith(("portfolios row ", "portfolio_holdings row ", "asset_risk_logs row ", "investment_decisions row ", "market_indicators row ")):
            # Documents and free-form evidence references cannot be mechanically
            # resolved from the API response; do not claim they passed or failed.
            checks.append({"reference": str(evidence), "status": "unavailable", "reason": "No deterministic citation mapping is defined for this reference."})
            continue
        table, row_id = evidence.rsplit(" row ", 1)
        checks.append({
            "reference": evidence,
            "status": "valid" if f"{table}:{row_id}" in available_refs else "missing",
            "reason": "Reference appears in a returned citation." if f"{table}:{row_id}" in available_refs else "Expected reference was not present in returned citations.",
        })
    return checks


def _failure_reason(
    output: dict[str, Any],
    feedback: list[dict[str, Any]],
    failed_scores: list[str],
    critical_behavior_failed: bool,
    expected_escalation: Any,
) -> str | None:
    failure = output.get("error_type") or output.get("failure")
    if failure:
        return str(failure)
    if critical_behavior_failed:
        return (
            "Expected human escalation was not observed."
            if expected_escalation
            else "The case escalated although no human escalation was expected."
        )
    for score in feedback:
        if score["name"] in failed_scores and score.get("comment"):
            return str(score["comment"])
    return None


def _failure_origin(status: str, judge_status: Any, failed_scores: list[str]) -> str:
    if status in {"task_error", "failed", "unknown"}:
        return "Execution"
    if judge_status == "failed":
        return "Evaluation"
    if status == "escalated":
        return "Guardrail or routing"
    if failed_scores:
        return "Evaluator feedback"
    return "Not identified from available outputs"


def _parse_json(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _optional_string(value: Any) -> str | None:
    return None if value is None else str(value)


def _experiment_url(
    config: ExperimentConfig, run_id: str, project_id: str | None
) -> str:
    base = config.langfuse_host.rstrip("/")
    if not project_id:
        return f"{base}/datasets/{config.dataset_name}"
    return f"{base}/project/{project_id}/experiments/results?baseline={run_id}"


def _trace_url(
    config: ExperimentConfig, project_id: str | None, trace_id: str | None
) -> str | None:
    if not project_id or not trace_id:
        return None
    return f"{config.langfuse_host.rstrip('/')}/project/{project_id}/traces/{trace_id}"
