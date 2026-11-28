"""Run one hosted dataset item through the authenticated FRIIS query API."""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

import httpx

from evaluation.langfuse.config import ExperimentConfig
from evaluation.langfuse.result_mapper import (
    normalize_api_result,
    normalize_dataset_item,
    task_failure,
)
from schemas.api import QueryRequest

logger = logging.getLogger(__name__)
TERMINAL_STATUSES = {"completed", "needs_clarification", "escalated", "failed"}
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


def create_task(config: ExperimentConfig, client: httpx.Client):
    """Create a Langfuse SDK task callback using a shared HTTP client."""
    submission_lock = threading.Lock()
    last_submission_started = 0.0

    def wait_for_submission_slot() -> None:
        nonlocal last_submission_started
        with submission_lock:
            now = time.monotonic()
            delay = config.submission_interval_seconds - (now - last_submission_started)
            if last_submission_started and delay > 0:
                time.sleep(delay)
            last_submission_started = time.monotonic()

    def task(*, item: Any, **_: Any) -> dict[str, Any]:
        try:
            normalized = normalize_dataset_item(item)
            request_model = QueryRequest.model_validate(
                {
                    "question": normalized["question"],
                    "portfolio_id": normalized["portfolio_id"],
                }
            )
            wait_for_submission_slot()
            result, elapsed = submit_and_poll(
                client=client,
                config=config,
                item=normalized,
                request_body=request_model.model_dump(exclude_none=True),
            )
            return normalize_api_result(
                item=normalized,
                api_result=result,
                latency_seconds=elapsed,
            )
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            logger.warning(
                "Hosted dataset item API request failed",
                extra={"item_id": _item_id(item), "http_status": status_code},
            )
            return task_failure(
                _safe_item(item), error_type="http_status_error", http_status=status_code
            )
        except Exception as exc:  # noqa: BLE001 - isolate every hosted dataset item
            logger.warning(
                "Hosted dataset item evaluation task failed",
                extra={"item_id": _item_id(item), "error_type": type(exc).__name__},
            )
            return task_failure(_safe_item(item), error_type=type(exc).__name__)

    return task


def submit_and_poll(
    *,
    client: httpx.Client,
    config: ExperimentConfig,
    item: Mapping[str, Any],
    request_body: dict[str, Any],
) -> tuple[dict[str, Any], float]:
    started = time.perf_counter()
    deadline = time.monotonic() + config.timeout_seconds
    headers = {"Authorization": f"Bearer {config.api_token}"}
    submitted = _request_with_retries(
        client,
        "POST",
        f"{config.api_url.rstrip('/')}/api/v1/queries",
        headers=headers,
        json=request_body,
        config=config,
        deadline=deadline,
    )
    submitted.raise_for_status()
    query_id = submitted.json().get("query_id")
    if not isinstance(query_id, str) or not query_id:
        raise ValueError("FRIIS query submission did not return a query_id")

    while time.monotonic() < deadline:
        response = _request_with_retries(
            client,
            "GET",
            f"{config.api_url.rstrip('/')}/api/v1/queries/{quote(query_id, safe='')}",
            headers=headers,
            config=config,
            deadline=deadline,
        )
        response.raise_for_status()
        result = response.json()
        status = result.get("status")
        if status in TERMINAL_STATUSES:
            result["query_id"] = query_id
            return result, time.perf_counter() - started
        if status not in {"queued", "processing"}:
            raise ValueError(f"FRIIS returned unrecognized query status {status!r}")
        _sleep_before_retry(config.poll_interval_seconds, deadline)
    raise TimeoutError(f"FRIIS query did not finish within {config.timeout_seconds:g} seconds")


def _request_with_retries(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    config: ExperimentConfig,
    deadline: float,
    **kwargs: Any,
) -> httpx.Response:
    for attempt in range(config.retries + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("FRIIS evaluation request exceeded its deadline")
        try:
            response = client.request(
                method,
                url,
                timeout=min(config.timeout_seconds, remaining),
                **kwargs,
            )
        except httpx.ConnectError:
            if attempt >= config.retries:
                raise
            _backoff(attempt, deadline)
            continue
        except httpx.TimeoutException:
            # A timed-out POST may have been accepted; retrying could duplicate research work.
            if method.upper() == "POST" or attempt >= config.retries:
                raise
            _backoff(attempt, deadline)
            continue

        if response.status_code not in RETRYABLE_STATUS_CODES:
            return response
        if response.status_code != 429 and method.upper() == "POST":
            return response
        if attempt >= config.retries:
            return response
        retry_after = _retry_after(response)
        if retry_after is None:
            _backoff(attempt, deadline)
        else:
            _sleep_before_retry(retry_after, deadline)
    raise RuntimeError("FRIIS retry loop ended unexpectedly")


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    try:
        return max(0.0, float(value)) if value else None
    except ValueError:
        return None


def _backoff(attempt: int, deadline: float) -> None:
    _sleep_before_retry(min(8.0, 0.5 * (2**attempt) + random.random() * 0.2), deadline)


def _sleep_before_retry(delay: float, deadline: float) -> None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("FRIIS evaluation request exceeded its deadline")
    time.sleep(min(max(0.0, delay), remaining))


def _item_id(item: Any) -> str:
    metadata = _field(item, "metadata", {}) or {}
    return str(_field(item, "id") or _field(metadata, "case_id") or "unknown-item")


def _safe_item(item: Any) -> dict[str, Any]:
    try:
        return normalize_dataset_item(item)
    except Exception:  # noqa: BLE001 - malformed items still get an isolated result
        return {
            "item_id": _item_id(item),
            "question": "",
            "expected_answer": None,
            "expected_output": {},
        }


def _field(item: Any, name: str, default: Any = None) -> Any:
    return item.get(name, default) if isinstance(item, Mapping) else getattr(item, name, default)

