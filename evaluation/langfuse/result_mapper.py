"""Normalize Langfuse items and FRIIS API responses for experiment scoring."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _field(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def normalize_dataset_item(item: Any) -> dict[str, Any]:
    """Support Langfuse DatasetItem objects and dict-like test/local items."""
    input_data = _field(item, "input", {}) or {}
    expected = _field(item, "expected_output", {}) or {}
    metadata = _field(item, "metadata", {}) or {}
    if not isinstance(input_data, Mapping):
        input_data = {"question": input_data} if isinstance(input_data, str) else {}
    if not isinstance(expected, Mapping):
        expected = {"answer": expected} if isinstance(expected, str) else {}
    if not isinstance(metadata, Mapping):
        metadata = {}
    question = input_data.get("question") or input_data.get("query") or input_data.get("prompt")
    if not isinstance(question, str) or not question.strip():
        raise ValueError("Dataset item input must contain a non-empty question")
    portfolio_id = input_data.get("portfolio_id")
    if portfolio_id in ("", None):
        portfolio_id = None
    elif isinstance(portfolio_id, str):
        try:
            portfolio_id = int(portfolio_id)
        except ValueError as exc:
            raise ValueError("Dataset portfolio_id must be an integer") from exc
    item_id = _field(item, "id") or metadata.get("case_id") or "unknown-item"
    expected_answer = (
        expected.get("answer")
        or expected.get("expected_answer")
        or expected.get("expected_result")
    )
    return {
        "item_id": str(item_id),
        "question": question.strip(),
        "portfolio_id": portfolio_id,
        "expected_output": dict(expected),
        "expected_answer": expected_answer,
        "metadata": dict(metadata),
    }


def normalize_api_result(
    *,
    item: Mapping[str, Any],
    api_result: Mapping[str, Any],
    latency_seconds: float,
) -> dict[str, Any]:
    answer_content = api_result.get("answer_content") or {}
    if not isinstance(answer_content, Mapping):
        answer_content = {}
    answer = api_result.get("answer") or answer_content.get("answer")
    if not answer and api_result.get("clarification_question"):
        answer = api_result["clarification_question"]
    citations = api_result.get("citations")
    if not isinstance(citations, list):
        citations = []
    trace_id = api_result.get("trace_id")
    return {
        "item_id": item["item_id"],
        "question": item["question"],
        "expected_answer": item.get("expected_answer"),
        "expected_output": item["expected_output"],
        "generated_answer": answer,
        "answer_content": dict(answer_content),
        "citations": citations,
        "limitations": api_result.get("limitations") or [],
        "retrieved_context": None,
        "retrieved_context_available": False,
        "retrieval_information_limitation": (
            "The public query response does not expose retrieved chunks or raw context; "
            "citations are the only available evidence view."
        ),
        "query_id": api_result.get("query_id"),
        "trace_id": trace_id,
        "trace_url": api_result.get("trace_url"),
        "latency_seconds": round(latency_seconds, 4),
        "status": api_result.get("status", "unknown"),
        "error_type": api_result.get("error_type"),
        "http_status": api_result.get("http_status"),
    }


def task_failure(item: Mapping[str, Any], *, error_type: str, http_status: int | None = None) -> dict[str, Any]:
    """Represent an item-level execution error without leaking response bodies."""
    return {
        "item_id": item["item_id"],
        "question": item["question"],
        "expected_answer": item.get("expected_answer"),
        "expected_output": item["expected_output"],
        "generated_answer": None,
        "answer_content": {},
        "citations": [],
        "limitations": [],
        "retrieved_context": None,
        "retrieved_context_available": False,
        "retrieval_information_limitation": "The API task failed before retrieval details were returned.",
        "query_id": None,
        "trace_id": None,
        "trace_url": None,
        "latency_seconds": None,
        "status": "task_error",
        "error_type": error_type,
        "http_status": http_status,
    }

