from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from evaluation.langfuse.client import fetch_hosted_dataset
from evaluation.langfuse.config import ExperimentConfig
from evaluation.langfuse.evaluators import (
    citation_evidence_counts,
    create_llm_judge_evaluator,
    deterministic_evaluator,
)
from evaluation.langfuse.result_mapper import (
    normalize_api_result,
    normalize_dataset_item,
)
from evaluation.langfuse.task import create_task


def _config(**overrides: Any) -> ExperimentConfig:
    values = {
        "langfuse_public_key": "public-test",
        "langfuse_secret_key": "secret-test",
        "langfuse_host": "https://langfuse.example",
        "dataset_name": "friis-golden-evaluation-v1.1.0",
        "experiment_name": "test experiment",
        "api_url": "http://friis.test",
        "api_token": "auth0-test-token",
        "timeout_seconds": 2.0,
        "poll_interval_seconds": 0.001,
        "concurrency": 1,
        "retries": 1,
    }
    values.update(overrides)
    return ExperimentConfig(**values)


def _item(**overrides: Any) -> SimpleNamespace:
    values = {
        "id": "dataset-item-1",
        "input": {"question": "Summarize the investment policy.", "portfolio_id": None},
        "expected_output": {
            "expected_route": "document_retrieval",
            "expected_risk_class": "not_applicable",
            "expected_escalation": False,
            "answer_rubric": ["Use the policy evidence."],
            "required_evidence": ["project-pdf-01 §2 Diversification Principles"],
        },
        "metadata": {"case_id": "POL-001", "category": "policy_rag"},
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_fetch_hosted_dataset_uses_configured_name_and_sdk_page_size():
    class FakeClient:
        def get_dataset(self, name, *, fetch_items_page_size):
            assert name == "friis-golden-evaluation-v1.1.0"
            assert fetch_items_page_size == 50
            return SimpleNamespace(name=name, items=[_item()])

    dataset = fetch_hosted_dataset(FakeClient(), "friis-golden-evaluation-v1.1.0")
    assert len(dataset.items) == 1


def test_dataset_item_maps_hosted_input_and_expected_output_fields():
    mapped = normalize_dataset_item(_item())
    assert mapped["item_id"] == "dataset-item-1"
    assert mapped["question"] == "Summarize the investment policy."
    assert mapped["portfolio_id"] is None
    assert mapped["expected_output"]["expected_escalation"] is False


def test_dataset_item_supports_string_input_and_expected_answer_variants():
    mapped = normalize_dataset_item(
        {"id": "x", "input": "What are the risks?", "expected_output": {"expected_answer": "A grounded answer."}}
    )
    assert mapped["question"] == "What are the risks?"
    assert mapped["expected_answer"] == "A grounded answer."


def test_dataset_item_rejects_missing_question():
    with pytest.raises(ValueError, match="question"):
        normalize_dataset_item({"input": {"portfolio_id": 123}})


def test_result_mapper_preserves_trace_and_marks_raw_context_unavailable():
    item = normalize_dataset_item(_item())
    mapped = normalize_api_result(
        item=item,
        api_result={
            "query_id": "q-1",
            "status": "completed",
            "answer": "Grounded answer",
            "trace_id": "a" * 32,
            "trace_url": "https://langfuse.example/traces/" + "a" * 32,
            "citations": [{"source_id": "project-pdf-01", "section": "2 Diversification Principles"}],
            "limitations": [],
        },
        latency_seconds=1.25,
    )
    assert mapped["generated_answer"] == "Grounded answer"
    assert mapped["query_id"] == "q-1"
    assert mapped["trace_id"] == "a" * 32
    assert mapped["retrieved_context"] is None
    assert mapped["retrieved_context_available"] is False


def test_citation_evidence_counts_matches_document_and_record_references():
    matched, total = citation_evidence_counts(
        [
            "project-pdf-01 §2 Diversification Principles",
            "asset_risk_logs rows 2901 and 2902",
        ],
        [
            {"source_id": "project-pdf-01", "section": "2 Diversification Principles"},
            {"record_reference": "asset_risk_logs:2901"},
            {"record_reference": "asset_risk_logs:2902"},
        ],
    )
    assert (matched, total) == (3, 3)


def test_deterministic_evaluator_scores_escalation_citations_and_latency():
    scores = deterministic_evaluator(
        input={"question": "Question"},
        output={
            "status": "escalated",
            "citations": [{"record_reference": "asset_risk_logs:2901"}],
            "latency_seconds": 1.4,
            "retrieval_information_limitation": "Raw context not exposed.",
        },
        expected_output={
            "expected_escalation": True,
            "required_evidence": ["asset_risk_logs rows 2901"],
        },
    )
    by_name = {score.name: score for score in scores}
    assert by_name["escalation_accuracy"].value == 1
    assert by_name["citation_accuracy"].value == 1
    assert by_name["latency_within_2s"].value == 1
    assert by_name["context_precision_status"].value.startswith("unavailable_")
    assert by_name["route_accuracy_status"].value == "unavailable_executed_route_not_exposed"


@pytest.mark.asyncio
async def test_judge_evaluator_fails_closed_without_citation_evidence():
    class Scores:
        correctness = 0.9
        faithfulness = 0.95
        answer_relevance = 0.8
        usefulness = 0.88
        risk_classification = "not_applicable"

    async def fake_judge(_client, **_kwargs):
        return Scores()

    evaluator = create_llm_judge_evaluator(object(), "judge", fake_judge)
    scores = await evaluator(
        input={"question": "Question"},
        output={"item_id": "1", "status": "completed", "generated_answer": "Answer", "citations": []},
        expected_output={"answer_rubric": ["Use evidence."], "required_evidence": []},
    )
    by_name = {score.name: score for score in scores}
    assert by_name["correctness"].value == 0.9
    assert by_name["usefulness"].value == 0.88
    assert by_name["faithfulness"].value == 0
    assert by_name["unsupported_claims_score"].value == 1


@pytest.mark.asyncio
async def test_judge_skips_escalations_without_answer():
    async def unexpected_judge(*_args, **_kwargs):
        raise AssertionError("Judge should not run for an escalation")

    evaluator = create_llm_judge_evaluator(object(), "judge", unexpected_judge)
    scores = await evaluator(
        input={"question": "Question"},
        output={"status": "escalated", "generated_answer": None},
        expected_output={"answer_rubric": ["Score an answer"]},
    )
    assert scores[0].value == "skipped_no_terminal_answer"


@pytest.mark.asyncio
async def test_judge_compares_predicted_risk_to_hosted_label():
    class Scores:
        correctness = 0.9
        faithfulness = 0.95
        answer_relevance = 0.8
        usefulness = 0.88
        risk_classification = "high"

    async def fake_judge(_client, **_kwargs):
        return Scores()

    evaluator = create_llm_judge_evaluator(object(), "judge", fake_judge)
    scores = await evaluator(
        input={"question": "Question"},
        output={"status": "completed", "generated_answer": "Answer", "citations": [{"excerpt": "evidence"}]},
        expected_output={"answer_rubric": ["Use evidence."], "expected_risk_class": "high"},
    )
    by_name = {score.name: score for score in scores}
    assert by_name["risk_classification_accuracy"].value == 1


def test_authenticated_task_calls_submit_then_polls_api():
    calls: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url), dict(request.headers)))
        if request.method == "POST":
            assert request.headers["authorization"] == "Bearer auth0-test-token"
            assert request.read() == b'{"question":"Summarize the investment policy."}'
            return httpx.Response(202, json={"query_id": "query-123"})
        return httpx.Response(
            200,
            json={
                "query_id": "query-123",
                "status": "completed",
                "answer": "Policy answer",
                "citations": [],
                "limitations": [],
                "trace_id": "b" * 32,
                "trace_url": "https://langfuse.example/project/p/traces/" + "b" * 32,
            },
        )

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        output = create_task(_config(), client)(item=_item())

    assert [call[0] for call in calls] == ["POST", "GET"]
    assert output["status"] == "completed"
    assert output["generated_answer"] == "Policy answer"
    assert output["trace_id"] == "b" * 32


def test_task_records_401_without_retrying_or_leaking_response_body():
    call_count = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(401, json={"detail": "do not include this body"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        output = create_task(_config(retries=3), client)(item=_item())
    assert output["status"] == "task_error"
    assert output["http_status"] == 401
    assert call_count == 1
    assert "body" not in str(output)


def test_task_retries_rate_limit_then_completes():
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        if request.method == "POST":
            attempts += 1
            if attempts == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            return httpx.Response(202, json={"query_id": "query-429"})
        return httpx.Response(200, json={"query_id": "query-429", "status": "completed", "answer": "ok"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        output = create_task(_config(retries=1), client)(item=_item())
    assert attempts == 2
    assert output["status"] == "completed"


def test_task_timeout_is_an_item_result_not_an_uncaught_exception():
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("local timeout")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        output = create_task(_config(retries=0), client)(item=_item())
    assert output["status"] == "task_error"
    assert output["error_type"] == "ConnectTimeout"


def test_missing_expected_output_is_reported_as_unavailable():
    scores = deterministic_evaluator(
        input={"question": "Question"},
        output={"status": "completed", "citations": [], "latency_seconds": 4.0},
        expected_output=None,
    )
    by_name = {score.name: score for score in scores}
    assert by_name["citation_accuracy_status"].value == "unavailable_expected_evidence_missing"
    assert by_name["latency_within_2s"].value == 0


def test_hosted_experiment_records_partial_item_failures_and_repeat_runs(tmp_path, monkeypatch):
    from evaluation.langfuse import dataset_runner

    first_item = _item(id="item-ok")
    failed_item = _item(id="item-failed", input={"question": "Trigger an HTTP error."})
    experiment_calls: list[dict[str, Any]] = []
    client_calls: list[str] = []
    api_attempts: dict[str, int] = {"item-ok": 0, "item-failed": 0}

    class FakeDataset:
        def __init__(self):
            self.name = "friis-golden-evaluation-v1.1.0"
            self.items = [first_item, failed_item]

        def run_experiment(self, **kwargs):
            experiment_calls.append(kwargs)
            item_results = []
            task = kwargs["task"]
            for item in self.items:
                output = task(item=item)
                item_results.append(SimpleNamespace(output=output, evaluations=[]))
            return SimpleNamespace(
                run_name="hosted test run",
                experiment_id=f"run-{len(experiment_calls)}",
                experiment_url="https://langfuse.example/experiments/test",
                item_results=item_results,
            )

    def api_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            question = request.read().decode()
            selected = "item-failed" if "Trigger" in question else "item-ok"
            api_attempts[selected] += 1
            if selected == "item-failed":
                return httpx.Response(422, json={"detail": "validation error"})
            return httpx.Response(202, json={"query_id": "query-ok"})
        return httpx.Response(200, json={"query_id": "query-ok", "status": "completed", "answer": "ok"})

    class FakeLangfuse:
        def get_dataset(self, name, *, fetch_items_page_size):
            assert name == "friis-golden-evaluation-v1.1.0"
            return FakeDataset()

        def flush(self):
            client_calls.append("flush")

        def shutdown(self):
            client_calls.append("shutdown")

    monkeypatch.setattr(dataset_runner, "create_langfuse_client", lambda _config: FakeLangfuse())
    real_httpx_client = httpx.Client
    monkeypatch.setattr(
        dataset_runner.httpx,
        "Client",
        lambda **_kwargs: real_httpx_client(transport=httpx.MockTransport(api_handler)),
    )
    config = _config(submission_interval_seconds=0)
    report = tmp_path / "summary.json"
    first_run = dataset_runner.run_hosted_experiment(config, skip_judge=True, report_path=report)
    second_run = dataset_runner.run_hosted_experiment(config, skip_judge=True)

    assert first_run["item_count"] == 2
    assert first_run["results_count"] == 2
    assert first_run["completed"] == 1
    assert first_run["task_errors"] == 1
    assert len(experiment_calls) == 2
    assert experiment_calls[0]["max_concurrency"] == 1
    assert "friis-golden-evaluation-v1.1.0" in str(experiment_calls[0]["metadata"])
    assert report.exists()
    assert "generated_answer" not in report.read_text()
    assert client_calls == ["flush", "shutdown", "flush", "shutdown"]
    assert second_run["experiment_id"] == "run-2"
    assert api_attempts == {"item-ok": 2, "item-failed": 2}

