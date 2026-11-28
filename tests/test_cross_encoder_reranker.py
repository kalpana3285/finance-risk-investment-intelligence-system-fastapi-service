import builtins
import sys
from types import SimpleNamespace

import pytest
from langchain_core.documents import Document

from services.cross_encoder_reranker import CrossEncoderReranker


class FakeCrossEncoder:
    def __init__(self, scores) -> None:
        self.scores = scores
        self.calls = []

    def predict(self, pairs, **kwargs):
        self.calls.append((pairs, kwargs))
        return self.scores


def test_reranker_validates_settings_and_returns_documents_by_score() -> None:
    with pytest.raises(ValueError, match="model name"):
        CrossEncoderReranker("  ")
    with pytest.raises(ValueError, match="batch size"):
        CrossEncoderReranker(batch_size=0)

    documents = [Document(page_content="lower"), Document(page_content="higher")]
    model = FakeCrossEncoder([0.2, 0.9])
    reranker = CrossEncoderReranker(model=model, batch_size=4)

    assert reranker("query", []) == []
    assert reranker("query", documents) == [documents[1], documents[0]]
    assert model.calls == [
        (
            [("query", "lower"), ("query", "higher")],
            {"batch_size": 4, "show_progress_bar": False},
        )
    ]


@pytest.mark.parametrize(
    ("scores", "message"),
    [([1.0], "unexpected number"), ([float("nan"), 1.0], "non-finite")],
)
def test_reranker_rejects_invalid_scores(scores, message: str) -> None:
    with pytest.raises(RuntimeError, match=message):
        CrossEncoderReranker(model=FakeCrossEncoder(scores))(
            "query",
            [Document(page_content="first"), Document(page_content="second")],
        )


def test_lazy_loader_uses_device_and_caches_model(monkeypatch: pytest.MonkeyPatch) -> None:
    created = []

    class FakeModel:
        def __init__(self, name, **kwargs) -> None:
            created.append((name, kwargs))
            self.name = name

    monkeypatch.setitem(
        sys.modules,
        "sentence_transformers",
        SimpleNamespace(CrossEncoder=FakeModel),
    )
    reranker = CrossEncoderReranker("test/model", device="cpu")

    assert reranker._get_model() is reranker._get_model()
    assert created == [("test/model", {"device": "cpu"})]


def test_lazy_loader_reports_missing_optional_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def import_without_sentence_transformers(name, *args, **kwargs):
        if name == "sentence_transformers":
            raise ImportError("not installed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_without_sentence_transformers)
    with pytest.raises(RuntimeError, match="reranking.*extra"):
        CrossEncoderReranker()._get_model()
