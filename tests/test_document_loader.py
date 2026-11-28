import builtins
import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.documents import Document

from services.document_loader import (
    DocumentLoaderFactory,
    clean_document_text,
)


@pytest.mark.parametrize(
    ("suffix", "file_type", "loader_name"),
    [
        (".pdf", "pdf", "PyPDFLoader"),
        (".docx", "docx", "Docx2txtLoader"),
        (".txt", "text", "TextLoader"),
        (".md", "text", "TextLoader"),
        (".html", "html", "BSHTMLLoader"),
        (".htm", "html", "BSHTMLLoader"),
    ],
)
def test_loader_factory_normalizes_supported_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
    file_type: str,
    loader_name: str,
) -> None:
    source = tmp_path / f"source{suffix}"
    source.write_bytes(b"document bytes")

    class FakeLoader:
        def __init__(self, filename: str, **kwargs) -> None:
            assert filename == str(source)
            if loader_name == "TextLoader":
                assert kwargs == {"encoding": "utf-8"}

        def load(self) -> list[Document]:
            return [
                Document(
                    page_content="  heading\x00\n\n\nbody\u00a0text  ",
                    metadata={"heading": "  Risk Controls  ", "page": "3"},
                )
            ]

    monkeypatch.setattr(
        f"services.document_loader.{loader_name}", FakeLoader
    )
    loaded = DocumentLoaderFactory().load(source, filename="uploaded/source.txt")

    assert loaded.file_type == file_type
    assert loaded.content_sha256 == hashlib.sha256(b"document bytes").hexdigest()
    assert len(loaded.documents) == 1
    document = loaded.documents[0]
    assert document.page_content == "heading\n\nbody text"
    assert document.metadata["source_file"] == "source.txt"
    assert document.metadata["file_type"] == file_type
    assert document.metadata["content_sha256"] == loaded.content_sha256
    assert document.metadata["section_path"] == "Risk Controls"
    assert document.metadata["page_number"] == 3


def test_pdf_page_number_falls_back_to_page_order(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "report.PDF"
    source.write_bytes(b"pdf")

    class FakePdfLoader:
        def __init__(self, _filename: str) -> None: ...

        def load(self) -> list[Document]:
            return [Document(page_content="page one"), Document(page_content="page two")]

    monkeypatch.setattr("services.document_loader.PyPDFLoader", FakePdfLoader)
    loaded = DocumentLoaderFactory().load(source)

    assert [item.metadata["page_number"] for item in loaded.documents] == [1, 2]


def test_loader_rejects_missing_unsupported_and_empty_documents(tmp_path: Path, monkeypatch) -> None:
    factory = DocumentLoaderFactory()
    with pytest.raises(FileNotFoundError):
        factory.load(tmp_path / "missing.txt")

    unsupported = tmp_path / "source.csv"
    unsupported.touch()
    with pytest.raises(ValueError, match="Unsupported document type"):
        factory.load(unsupported)

    with pytest.raises(ValueError, match="must point to a file"):
        factory.load(tmp_path)

    empty = tmp_path / "empty.txt"
    empty.write_text("empty")

    class EmptyLoader:
        def __init__(self, *_args, **_kwargs) -> None: ...

        def load(self) -> list[Document]:
            return [Document(page_content="\x00\u200b\ufeff\u00ad  ")]

    monkeypatch.setattr("services.document_loader.TextLoader", EmptyLoader)
    with pytest.raises(ValueError, match="no extractable text"):
        factory.load(empty)


def test_llama_parse_requires_key_and_normalizes_parsed_documents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "guide.pdf"
    source.write_bytes(b"pdf")
    with pytest.raises(RuntimeError, match="LLAMA_CLOUD_API_KEY is missing"):
        DocumentLoaderFactory(
            llama_parse_enabled=True, llama_parse_api_key=None
        ).load(source)

    class FakeLlamaParse:
        def __init__(self, **kwargs) -> None:
            assert kwargs == {
                "api_key": "test-token",
                "result_type": "markdown",
                "verbose": False,
            }

        def load_data(self, filename: str) -> list[SimpleNamespace]:
            assert filename == str(source)
            return [
                SimpleNamespace(text=" Parsed\n\n\ncontent ", metadata={"section": "Limits"}),
                SimpleNamespace(text="  ", metadata={}),
                SimpleNamespace(text=None, metadata={}),
            ]

    monkeypatch.setitem(
        sys.modules,
        "llama_parse",
        SimpleNamespace(LlamaParse=FakeLlamaParse),
    )
    loaded = DocumentLoaderFactory(
        llama_parse_enabled=True, llama_parse_api_key="test-token"
    ).load(source)

    assert len(loaded.documents) == 1
    assert loaded.documents[0].page_content == "Parsed\n\ncontent"
    assert loaded.documents[0].metadata["section_path"] == "Limits"


def test_llama_parse_reports_missing_optional_dependency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "guide.pdf"
    source.write_bytes(b"pdf")
    real_import = builtins.__import__

    def import_without_llama(name, *args, **kwargs):
        if name == "llama_parse":
            raise ImportError("optional dependency unavailable")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_without_llama)
    factory = DocumentLoaderFactory(
        llama_parse_enabled=True, llama_parse_api_key="test-token"
    )
    with pytest.raises(RuntimeError, match="optional llama-parse package"):
        factory.load(source)


def test_text_cleaning_and_environment_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    assert clean_document_text(" A\u00a0B\u00ad\n\n\n C\ufeff\x00\u200b") == "A B\n\n C"
    for truthy in ("1", "true", "YES", "on"):
        monkeypatch.setenv("FRIIS_USE_LLAMA_PARSE", truthy)
        assert DocumentLoaderFactory().llama_parse_enabled is True
    monkeypatch.setenv("FRIIS_USE_LLAMA_PARSE", "no")
    assert DocumentLoaderFactory().llama_parse_enabled is False
