from contextlib import nullcontext
from types import SimpleNamespace

import httpx
import pytest
from openai import APIConnectionError

from services import embeddings
from services.embeddings import AzureOpenAIEmbedder, EmbeddingProviderError


class FakeEmbeddingClient:
    def __init__(self, response=None, error=None) -> None:
        self.response = response
        self.error = error
        self.calls = []
        self.closed = False
        self.embeddings = SimpleNamespace(create=self.create)

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response

    async def close(self) -> None:
        self.closed = True


def install_fake_client(monkeypatch, fake_client) -> None:
    monkeypatch.setattr(embeddings, "AsyncAzureOpenAI", lambda **_kwargs: fake_client)
    monkeypatch.setattr(embeddings, "observation", lambda **_kwargs: nullcontext(None))


def make_embedder(monkeypatch, client) -> AzureOpenAIEmbedder:
    install_fake_client(monkeypatch, client)
    return AzureOpenAIEmbedder(
        endpoint="https://example.openai.azure.com",
        api_key="test-key",
        api_version="2024-06-01",
        deployment="embeddings",
    )


def test_embedder_validates_configuration_and_fixed_dimensions() -> None:
    required = {
        "endpoint": "https://example.openai.azure.com",
        "api_key": "test-key",
        "api_version": "2024-06-01",
        "deployment": "embeddings",
    }
    with pytest.raises(ValueError, match="settings are required"):
        AzureOpenAIEmbedder(**{**required, "api_key": ""})
    with pytest.raises(ValueError, match="requires 1536-dimensional"):
        AzureOpenAIEmbedder(**required, dimensions=3)


@pytest.mark.asyncio
async def test_embedder_sorts_vectors_and_skips_empty_requests(monkeypatch) -> None:
    vector_a = [0.1] * 1536
    vector_b = [0.2] * 1536
    client = FakeEmbeddingClient(
        SimpleNamespace(
            data=[
                SimpleNamespace(index=1, embedding=vector_b),
                SimpleNamespace(index=0, embedding=vector_a),
            ],
            usage=SimpleNamespace(prompt_tokens=12),
        )
    )
    embedder = make_embedder(monkeypatch, client)

    assert await embedder.embed([]) == []
    assert client.calls == []
    assert await embedder.embed(["first", "second"]) == [vector_a, vector_b]
    assert client.calls == [
        {"model": "embeddings", "input": ["first", "second"], "dimensions": 1536}
    ]
    await embedder.aclose()
    assert client.closed is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("vectors", "expected_count", "message"),
    [
        ([SimpleNamespace(index=0, embedding=[0.1] * 1536)], 2, "unexpected number"),
        ([SimpleNamespace(index=0, embedding=[0.1, 0.2])], 1, "wrong dimensions"),
        ([SimpleNamespace(index=0, embedding=[float("inf")] * 1536)], 1, "non-finite"),
    ],
)
async def test_embedder_rejects_invalid_provider_vectors(
    monkeypatch, vectors, expected_count: int, message: str
) -> None:
    client = FakeEmbeddingClient(SimpleNamespace(data=vectors, usage=None))
    embedder = make_embedder(monkeypatch, client)

    with pytest.raises(EmbeddingProviderError, match=message):
        await embedder.embed(["input"] * expected_count)


@pytest.mark.asyncio
async def test_embedder_wraps_provider_connection_errors(monkeypatch) -> None:
    request = httpx.Request("POST", "https://example.openai.azure.com/embeddings")
    client = FakeEmbeddingClient(error=APIConnectionError(request=request))
    embedder = make_embedder(monkeypatch, client)

    with pytest.raises(EmbeddingProviderError, match="request failed"):
        await embedder.embed(["input"])
