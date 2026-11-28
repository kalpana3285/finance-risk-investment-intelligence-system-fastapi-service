"""Reusable, metadata-preserving loaders for supported FRIIS documents."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from langchain_community.document_loaders import (
    BSHTMLLoader,
    Docx2txtLoader,
    PyPDFLoader,
    TextLoader,
)
from langchain_core.documents import Document

SUPPORTED_DOCUMENT_TYPES = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".txt": "text",
    ".md": "text",
    ".markdown": "text",
    ".html": "html",
    ".htm": "html",
}


@dataclass(frozen=True)
class LoadedDocument:
    documents: list[Document]
    file_type: str
    content_sha256: str


class DocumentLoaderFactory:
    """Load common office and web formats into normalized LangChain Documents.

    LlamaParse is used only for PDFs when `FRIIS_USE_LLAMA_PARSE=true` and an
    explicit `LLAMA_CLOUD_API_KEY` is configured. Standard local loaders remain
    the default.
    """

    def __init__(
        self,
        *,
        llama_parse_enabled: bool | None = None,
        llama_parse_api_key: str | None = None,
    ) -> None:
        self.llama_parse_enabled = (
            _env_flag("FRIIS_USE_LLAMA_PARSE")
            if llama_parse_enabled is None
            else llama_parse_enabled
        )
        self.llama_parse_api_key = (
            llama_parse_api_key or os.getenv("LLAMA_CLOUD_API_KEY")
        )

    def load(self, path: Path, *, filename: str | None = None) -> LoadedDocument:
        path = path.resolve(strict=True)
        if not path.is_file():
            raise ValueError("Document path must point to a file.")
        file_type = SUPPORTED_DOCUMENT_TYPES.get(path.suffix.casefold())
        if file_type is None:
            raise ValueError(f"Unsupported document type: {path.suffix}")

        if file_type == "pdf" and self.llama_parse_enabled:
            documents = self._load_with_llama_parse(path)
        else:
            documents = self._standard_loader(path, file_type)

        content_digest = sha256(path.read_bytes()).hexdigest()
        source_name = Path(filename or path.name).name
        normalized: list[Document] = []
        for page_index, document in enumerate(documents):
            text = clean_document_text(document.page_content)
            if not text:
                continue
            metadata = dict(document.metadata)
            page_number = _page_number(metadata, page_index, file_type)
            metadata.update(
                {
                    "source_file": source_name,
                    "file_type": file_type,
                    "content_sha256": content_digest,
                    "page_number": page_number,
                    "section_path": _section_from_metadata(metadata),
                }
            )
            normalized.append(Document(page_content=text, metadata=metadata))
        if not normalized:
            raise ValueError("The document contains no extractable text.")
        return LoadedDocument(normalized, file_type, content_digest)

    def _standard_loader(self, path: Path, file_type: str) -> list[Document]:
        loaders: dict[str, Callable[[], list[Document]]] = {
            "pdf": lambda: PyPDFLoader(str(path)).load(),
            "docx": lambda: Docx2txtLoader(str(path)).load(),
            "text": lambda: TextLoader(str(path), encoding="utf-8").load(),
            "html": lambda: BSHTMLLoader(str(path)).load(),
        }
        return loaders[file_type]()

    def _load_with_llama_parse(self, path: Path) -> list[Document]:
        if not self.llama_parse_api_key:
            raise RuntimeError(
                "FRIIS_USE_LLAMA_PARSE is enabled but LLAMA_CLOUD_API_KEY is missing."
            )
        try:
            from llama_parse import LlamaParse
        except ImportError as exc:
            raise RuntimeError(
                "LlamaParse is enabled but the optional llama-parse package is not installed."
            ) from exc
        parsed = LlamaParse(
            api_key=self.llama_parse_api_key,
            result_type="markdown",
            verbose=False,
        ).load_data(str(path))
        documents: list[Document] = []
        for item in parsed:
            text = getattr(item, "text", None)
            if isinstance(text, str) and text.strip():
                documents.append(
                    Document(
                        page_content=text,
                        metadata=dict(getattr(item, "metadata", None) or {}),
                    )
                )
        return documents


def clean_document_text(value: str) -> str:
    """Remove extraction control noise while preserving tables and layout."""
    value = value.replace("\x00", "").replace("\u200b", "").replace("\ufeff", "")
    value = value.replace("\u00a0", " ").replace("\u00ad", "")
    return re.sub(r"\n{3,}", "\n\n", "\n".join(line.rstrip() for line in value.splitlines())).strip()


def _env_flag(name: str) -> bool:
    return os.getenv(name, "false").strip().casefold() in {"1", "true", "yes", "on"}


def _page_number(metadata: dict, index: int, file_type: str) -> int | None:
    for key in ("page", "page_number", "page_label"):
        value = metadata.get(key)
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if number > 0:
            return number
    return index + 1 if file_type == "pdf" else None


def _section_from_metadata(metadata: dict) -> str | None:
    for key in ("section_path", "section", "heading"):
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:500]
    return None
