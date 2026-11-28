"""Reusable LCEL hybrid retrieval, fusion, and context formatting service."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.documents import Document
from langchain_core.runnables import RunnableLambda, RunnableParallel

from services.fusion_retrieval import reciprocal_rank_fusion
from services.langfuse_tracing import observation

Retriever = Callable[[dict[str, Any]], Sequence[Document]]
Reranker = Callable[[str, list[Document]], Sequence[Document]]
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RankedRetrieval:
    """Multiple query-variant rankings from one retrieval modality."""

    rankings: Sequence[Sequence[Document]]


@dataclass(frozen=True)
class HybridRetrievalResult:
    documents: list[Document]
    semantic_count: int
    keyword_count: int
    fused_count: int
    retrieval_duration_seconds: float
    rerank_duration_seconds: float
    reranker_used: bool
    reranker_failure: str | None = None


class HybridRetrievalPipeline:
    """Run independent retrievers in parallel, deduplicate, fuse, and cap context."""

    def __init__(
        self,
        *,
        semantic_retriever: Retriever,
        keyword_retriever: Retriever,
        top_k: int = 6,
        candidate_k: int | None = None,
        max_context_chars: int = 12_000,
        reranker: Reranker | None = None,
        rank_constant: int = 60,
    ) -> None:
        if top_k < 1:
            raise ValueError("top_k must be positive")
        if max_context_chars < 1:
            raise ValueError("max_context_chars must be positive")
        self.top_k = top_k
        self.candidate_k = (
            max(top_k, top_k * 3) if candidate_k is None else candidate_k
        )
        if self.candidate_k < 1:
            raise ValueError("candidate_k must be positive")
        if self.candidate_k < top_k:
            raise ValueError("candidate_k must be greater than or equal to top_k")
        self.max_context_chars = max_context_chars
        self.reranker = reranker
        self.rank_constant = rank_constant
        self._parallel = RunnableParallel(
            semantic=RunnableLambda(semantic_retriever),
            keyword=RunnableLambda(keyword_retriever),
        )

    def retrieve(self, request: dict[str, Any]) -> HybridRetrievalResult:
        started_at = time.perf_counter()
        ranked = self._parallel.invoke(request)
        semantic = _dedupe_documents(ranked.get("semantic", ()))
        keyword_result = ranked.get("keyword", ())
        keyword_rankings = (
            keyword_result.rankings
            if isinstance(keyword_result, RankedRetrieval)
            else (keyword_result,)
        )
        keyword_rankings = tuple(
            _dedupe_documents(items) for items in keyword_rankings
        )
        keyword = _dedupe_documents(
            [document for ranking in keyword_rankings for document in ranking]
        )
        by_id = {
            str(document.metadata["chunk_id"]): document
            for document in (*semantic, *keyword)
            if document.metadata.get("chunk_id")
        }
        keyword_ids = reciprocal_rank_fusion(
            [
                [str(document.metadata["chunk_id"]) for document in ranking]
                for ranking in keyword_rankings
            ],
            top_k=self.candidate_k,
            rank_constant=self.rank_constant,
        )
        fused_ids = reciprocal_rank_fusion(
            (
                [str(document.metadata["chunk_id"]) for document in semantic],
                keyword_ids,
            ),
            top_k=self.candidate_k,
            rank_constant=self.rank_constant,
        )
        candidates = [by_id[chunk_id] for chunk_id in fused_ids if chunk_id in by_id]
        rerank_duration = 0.0
        reranker_used = False
        reranker_failure = None
        if self.reranker is not None and candidates:
            rerank_started = time.perf_counter()
            try:
                with observation(
                    name="cross-encoder-reranking",
                    as_type="chain",
                    input={"candidate_count": len(candidates), "content_captured": False},
                    metadata={
                        "reranker_enabled": True,
                        "model": getattr(
                            self.reranker,
                            "model_name",
                            type(self.reranker).__name__,
                        ),
                    },
                ) as span:
                    reranked = self.reranker(str(request.get("query", "")), candidates)
                    reranked_documents = _validate_reranker_output(candidates, reranked)
                    if not reranked_documents:
                        raise ValueError("Cross-encoder returned no valid candidates")
                    candidates = reranked_documents
                    reranker_used = True
                    rerank_duration = time.perf_counter() - rerank_started
                    if span is not None:
                        span.update(
                            output={"reranked_count": len(candidates)},
                            metadata={
                                "duration_seconds": round(rerank_duration, 4)
                            },
                        )
            except Exception as exc:  # noqa: BLE001 - keep fused retrieval when optional reranking fails
                reranker_failure = type(exc).__name__
                rerank_duration = time.perf_counter() - rerank_started
                logger.warning(
                    "Cross-encoder reranking failed; using fused ranking",
                    extra={"error_type": reranker_failure},
                )
                with observation(
                    name="cross-encoder-reranking-fallback",
                    as_type="span",
                    metadata={"failure_category": reranker_failure},
                ) as span:
                    if span is not None:
                        span.update(output={"fallback": "reciprocal_rank_fusion"})
        documents = candidates[: self.top_k]
        return HybridRetrievalResult(
            documents=documents,
            semantic_count=len(semantic),
            keyword_count=len(keyword),
            fused_count=len(candidates),
            retrieval_duration_seconds=time.perf_counter() - started_at,
            rerank_duration_seconds=rerank_duration,
            reranker_used=reranker_used,
            reranker_failure=reranker_failure,
        )

    def format_context(self, documents: Sequence[Document]) -> str:
        """Format citation-ready passages within a fixed context-size budget."""
        sections: list[str] = []
        used = 0
        for index, document in enumerate(documents, start=1):
            metadata = document.metadata
            heading = " | ".join(
                str(value)
                for value in (
                    metadata.get("title"),
                    f"Page {metadata['page_start']}"
                    if metadata.get("page_start") is not None
                    else None,
                    metadata.get("section_path"),
                )
                if value
            )
            section = f"[Evidence {index}] {heading}\n{document.page_content}".strip()
            remaining = self.max_context_chars - used
            if remaining <= 0:
                break
            if len(section) > remaining:
                section = section[:remaining].rstrip()
            if section:
                sections.append(section)
                used += len(section) + 2
        return "\n\n".join(sections)


def _dedupe_documents(documents: Sequence[Document]) -> list[Document]:
    unique: dict[str, Document] = {}
    for document in documents:
        chunk_id = document.metadata.get("chunk_id")
        if chunk_id is not None:
            unique.setdefault(str(chunk_id), document)
    return list(unique.values())


def _validate_reranker_output(
    candidates: Sequence[Document], reranked: Sequence[Document]
) -> list[Document]:
    allowed = {str(document.metadata.get("chunk_id")) for document in candidates}
    result: list[Document] = []
    seen: set[str] = set()
    for document in reranked:
        chunk_id = str(document.metadata.get("chunk_id", ""))
        if chunk_id and chunk_id in allowed and chunk_id not in seen:
            result.append(document)
            seen.add(chunk_id)
    return result
