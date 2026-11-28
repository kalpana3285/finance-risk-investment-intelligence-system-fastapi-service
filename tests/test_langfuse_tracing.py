import pytest

from services import langfuse_tracing


def test_record_scores_attaches_numeric_scores_to_trace(monkeypatch):
    class FakeLangfuseClient:
        def __init__(self) -> None:
            self.scores = []

        def create_score(self, **kwargs) -> None:
            self.scores.append(kwargs)

    client = FakeLangfuseClient()
    monkeypatch.setattr(langfuse_tracing, "_get_client", lambda: client)

    langfuse_tracing.record_scores(
        trace_id="a" * 32,
        scores={
            "faithfulness": 0.9,
            "answer_relevance": 0.8,
            "confidence": 0.7,
        },
        metadata={"query_id": "query-1"},
    )

    assert [score["name"] for score in client.scores] == [
        "faithfulness",
        "answer_relevance",
        "confidence",
    ]
    assert all(score["trace_id"] == "a" * 32 for score in client.scores)
    assert all(score["data_type"] == "NUMERIC" for score in client.scores)
    assert [score["value"] for score in client.scores] == [0.9, 0.8, 0.7]


@pytest.mark.parametrize(
    "base_url",
    ["https://cloud.langfuse.com", "https://observe.example.org"],
)
def test_trace_url_uses_the_configured_langfuse_deployment(monkeypatch, base_url):
    from langfuse import Langfuse

    trace_id = "a" * 32
    client = Langfuse(
        public_key="pk-lf-test",
        secret_key="sk-lf-test",
        base_url=base_url,
        tracing_enabled=False,
    )
    client._project_id = "project-123"
    monkeypatch.setattr(langfuse_tracing, "_get_client", lambda: client)
    assert langfuse_tracing.get_trace_url(trace_id) == (
        f"{base_url}/project/project-123/traces/{trace_id}"
    )


def test_trace_url_is_unavailable_without_tracing(monkeypatch):
    monkeypatch.setattr(langfuse_tracing, "_get_client", lambda: None)
    assert langfuse_tracing.get_trace_url("a" * 32) is None
    assert langfuse_tracing.get_current_trace_id() is None


def test_current_trace_id_is_read_from_active_sdk_context(monkeypatch):
    class FakeLangfuseClient:
        def get_current_trace_id(self):
            return "b" * 32

    monkeypatch.setattr(langfuse_tracing, "_get_client", lambda: FakeLangfuseClient())
    assert langfuse_tracing.get_current_trace_id() == "b" * 32
