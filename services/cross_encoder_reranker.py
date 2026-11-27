"""Optional, lazy-loaded sentence-transformers cross-encoder reranker."""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Sequence
from typing import Any

from langchain_core.documents import Document

logger = logging.getLogger(__name__)


class CrossEncoderReranker:
    """Score fused query/chunk pairs and return original documents by relevance."""

    def __init__(
        self,
        model_name: str = "cross-encoder/ms-marco-MiniLM-L-6-v2",
        *,
        batch_size: int = 16,
        device: str | None = None,
        model: Any | None = None,
    ) -> None:
        if not model_name.strip():
            raise ValueError("Cross-encoder model name cannot be empty")
        if batch_size < 1:
            raise ValueError("Cross-encoder batch size must be positive")
        self.model_name = model_name
        self.batch_size = batch_size
        self.device = device
        self._model = model
        self._load_lock = threading.Lock()

    def __call__(self, query: str, documents: list[Document]) -> Sequence[Document]:
        if not documents:
            return documents
        model = self._get_model()
        pairs = [(query, document.page_content) for document in documents]
        scores = model.predict(pairs, batch_size=self.batch_size, show_progress_bar=False)
        if len(scores) != len(documents):
            raise RuntimeError("Cross-encoder returned an unexpected number of scores")
        scored_documents: list[tuple[float, Document]] = []
        for score, document in zip(scores, documents, strict=True):
            score_value = float(score.item() if hasattr(score, "item") else score)
            if not math.isfinite(score_value):
                raise RuntimeError("Cross-encoder returned a non-finite relevance score")
            scored_documents.append((score_value, document))
        return [
            document
            for _, document in sorted(scored_documents, key=lambda pair: pair[0], reverse=True)
        ]

    def _get_model(self) -> Any:
        if self._model is not None:
            return self._model
        with self._load_lock:
            if self._model is not None:
                return self._model
            try:
                from sentence_transformers import CrossEncoder
            except ImportError as exc:
                raise RuntimeError(
                    "Cross-encoder reranking is enabled but the 'reranking' extra "
                    "is not installed. Install it with `uv sync --extra reranking`."
                ) from exc
            options: dict[str, Any] = {}
            if self.device:
                options["device"] = self.device
            self._model = CrossEncoder(self.model_name, **options)
            logger.info("Loaded cross-encoder reranker", extra={"model": self.model_name})
            return self._model
