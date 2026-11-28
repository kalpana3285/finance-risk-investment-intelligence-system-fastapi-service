from pathlib import Path

import pytest
from langchain_core.documents import Document

from services.chunking_service import ChunkingService


def test_chunk_documents_validates_input_and_chunks_with_overrides() -> None:
    service = ChunkingService(chunk_size=100, chunk_overlap=0)

    with pytest.raises(ValueError, match="No documents"):
        service.chunk_documents([])

    chunks = service.chunk_documents(
        [Document(page_content="alpha beta gamma delta", metadata={"page": 2})],
        chunk_size=10,
        chunk_overlap=0,
    )

    assert len(chunks) > 1
    assert all(len(chunk.page_content) <= 10 for chunk in chunks)
    assert all(chunk.metadata["page"] == 2 for chunk in chunks)


def test_splitter_is_cached_and_empty_separator_uses_defaults() -> None:
    service = ChunkingService(chunk_size=50, chunk_overlap=5, separators=[])

    assert service.separators == ChunkingService.DEFAULT_SEPARATORS
    assert service._get_splitter() is service._get_splitter()


def test_chunk_statistics_and_id_injection() -> None:
    service = ChunkingService(chunk_size=100, chunk_overlap=0)
    result = service.chunk_documents_with_stats(
        [Document(page_content="alpha beta", metadata={"source": "policy"})]
    )

    assert result["total_chunks"] == 1
    assert result["total_characters"] == 10
    assert result["average_chunk_length"] == 10
    assert result["min_chunk_length"] == result["max_chunk_length"] == 10
    assert result["processing_time_seconds"] >= 0

    ids = service.inject_chunk_ids(
        result["chunks"], file_path=Path("risk-policy.pdf")
    )
    assert ids == ["risk-policy-chunk-0"]
    assert result["chunks"][0].metadata["id"] == ids[0]
    assert service.inject_chunk_ids(result["chunks"], prefix="ignored") == ids


def test_metadata_merge_filter_and_summary() -> None:
    service = ChunkingService()
    documents = [
        Document(page_content="one", metadata={"portfolio": 1, "tag": "old"}),
        Document(page_content="two", metadata={"portfolio": 2}),
    ]

    service.add_metadata(documents, {"tag": "new", "shared": True})
    assert documents[0].metadata == {
        "portfolio": 1,
        "tag": "old",
        "shared": True,
    }
    service.add_metadata(documents, {"tag": "updated"}, overwrite=True)
    assert documents[0].metadata["tag"] == "updated"
    assert service.filter_by_metadata(documents, {"portfolio": 2}) == [documents[1]]
    assert service.filter_by_metadata(documents, {"missing": "value"}) == []

    summary = service.get_metadata_summary(documents)
    assert summary["total_documents"] == 2
    assert summary["key_frequency"]["portfolio"] == 2
    assert summary["key_frequency"]["tag"] == 2
    assert service.get_metadata_summary([]) == {}


def test_chunk_and_inject_ids_supports_explicit_prefix() -> None:
    service = ChunkingService(chunk_size=100, chunk_overlap=0)
    chunks, chunk_ids = service.chunk_and_inject_ids(
        [Document(page_content="A short chunk.")], prefix="source-7"
    )

    assert len(chunks) == 1
    assert chunk_ids == ["source-7-chunk-0"]
