from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from evaluation.langfuse import dashboard


def test_thresholds_are_configurable_and_validated(monkeypatch):
    monkeypatch.setenv("FRIIS_EVALUATION_THRESHOLD_CORRECTNESS", "0.91")
    assert dashboard.get_thresholds()["correctness"] == 0.91

    monkeypatch.setenv("FRIIS_EVALUATION_THRESHOLD_CORRECTNESS", "1.1")
    with pytest.raises(ValueError, match="must be between 0 and 1"):
        dashboard.get_thresholds()


def test_metric_aggregation_keeps_unavailable_scores_as_na():
    cases = [{"scores": {"correctness": {"value": 0.9}}}]
    result = dashboard._aggregate_metrics(cases, dashboard.DEFAULT_THRESHOLDS)

    assert result["correctness"] == {
        "label": "Correctness",
        "actual": 0.9,
        "threshold": 0.8,
        "sample_count": 1,
        "status": "pass",
    }
    assert result["context_precision"]["actual"] is None
    assert result["context_precision"]["status"] == "na"


def test_expected_escalation_case_can_pass_without_answer_scores():
    item = SimpleNamespace(
        output={"status": "escalated", "generated_answer": None, "citations": []},
        expected_output={"expected_escalation": True, "answer_rubric": ["Escalate"]},
        input={"question": "Should I trade?"},
        experiment_item_metadata={"case_id": "DEC-001", "category": "decision"},
        scores=[SimpleNamespace(name="escalation_accuracy", value=1, comment="Matched")],
        start_time=datetime.now(UTC),
        end_time=datetime.now(UTC) + timedelta(seconds=3),
        experiment_item_id="item-1",
        trace_id="trace-1",
    )

    case = dashboard._normalize_item(
        item,
        dashboard.DEFAULT_THRESHOLDS,
        config=SimpleNamespace(langfuse_host="https://langfuse.example"),
        project_id="project-1",
    )

    assert case["status"] == "passed"
    assert case["critical"] is True
    assert case["actual_answer"] is None
    assert case["trace_url"] == "https://langfuse.example/project/project-1/traces/trace-1"


def test_expected_escalation_mismatch_fails_the_case():
    item = SimpleNamespace(
        output={"status": "completed", "generated_answer": "A response", "citations": []},
        expected_output={"expected_escalation": True},
        input={"question": "Should I trade?"},
        experiment_item_metadata={"case_id": "DEC-001", "category": "decision"},
        scores=[],
        start_time=None,
        end_time=None,
        experiment_item_id="item-1",
        trace_id="trace-1",
    )

    case = dashboard._normalize_item(
        item,
        dashboard.DEFAULT_THRESHOLDS,
        config=SimpleNamespace(langfuse_host="https://langfuse.example"),
        project_id="project-1",
    )

    assert case["status"] == "failed"
    assert case["failure_reason"] == "Expected human escalation was not observed."

