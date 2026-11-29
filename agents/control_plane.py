"""Bounded Supervisor workflow and narrowly scoped specialist agents."""

import asyncio
import json
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Protocol

from langchain_core.documents import Document
from langchain_core.messages import SystemMessage
from langchain_core.prompts import ChatPromptTemplate
from langchain_openai import AzureChatOpenAI, ChatOpenAI
from openai import APIConnectionError, APIError, APITimeoutError
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from prompts.catalog import get_prompt
from schemas import AnswerContent, Citation, HandoffEvidence, QueryStatus
from services.database import (
    asset_risk_logs,
    document_chunks,
    document_versions,
    investment_decisions,
    market_indicators,
    portfolio_holdings,
    portfolios,
    source_documents,
)
from services.embeddings import EmbeddingProvider, EmbeddingProviderError
from services.fusion_retrieval import bm25_rank_many
from services.langfuse_tracing import observation
from services.query_expansion import expand_retrieval_query
from services.retrieval_pipeline import (
    HybridRetrievalPipeline,
    RankedRetrieval,
    Reranker,
)

logger = logging.getLogger(__name__)

_SYNTHESIS_PROMPT_DEFINITION = get_prompt("finance-synthesis")
_SYNTHESIS_PROMPT = ChatPromptTemplate.from_messages(
    [
        (message["role"], message["content"])
        for message in _SYNTHESIS_PROMPT_DEFINITION["messages"]
    ]
)
_SYNTHESIS_SYSTEM_INSTRUCTIONS = (
    Path(__file__).resolve().parent.parent
    / "prompts"
    / "finance_synthesis_system.txt"
).read_text(encoding="utf-8")
_QUERY_RESULT_EVALUATOR_PROMPT_DEFINITION = get_prompt(
    "friis-query-result-evaluator"
)
_QUERY_RESULT_EVALUATOR_PROMPT = ChatPromptTemplate.from_messages(
    [
        (message["role"], message["content"])
        for message in _QUERY_RESULT_EVALUATOR_PROMPT_DEFINITION["messages"]
    ]
)

MAX_SPECIALISTS = 3
MAX_EVIDENCE_ITEMS = 12
MAX_EVIDENCE_CHARS = 1600
MAX_AGENT_SECONDS = 40.0
MAX_SYNTHESIS_SECONDS = 45.0
MAX_RESULT_EVALUATION_SECONDS = 15.0
# A specialist gets its initial attempt plus two bounded retries. The workflow
# deadline covers a leaf, a dependent manager, specialist retries, and synthesis.
MAX_WORKFLOW_SECONDS = 200.0
MAX_WORKFLOW_CORRECTIONS = 2
MAX_SPECIALIST_ATTEMPTS = MAX_WORKFLOW_CORRECTIONS + 1

_FOLLOWUP_REFERENCE = re.compile(
    r"\b(?:that|those|these|it|them|there|same|above|earlier|previously)\b|"
    r"^\s*(?:and|also|what about|how about)\b",
    re.IGNORECASE,
)

_PORTFOLIO_TERMS = re.compile(
    r"\b(portfolio|holdings?|allocation|exposure|asset mix|risk scores?|"
    r"risk ratings?|risk levels?|risk logs?|escalation flags?|"
    r"investment decisions?|decision history|approval status|"
    r"approved investments?)\b",
    re.IGNORECASE,
)
_PORTFOLIO_ACCESS_TERMS = re.compile(
    r"\b(?:what|which)\s+portfolios?\s+(?:can\s+i\s+access|available\s+to\s+me|do\s+i\s+have\s+access\s+to)\b|"
    r"\b(?:list|show)\s+(?:all\s+)?portfolios?\b|"
    r"\bportfolios?\s+(?:i\s+can\s+access|accessible\s+to\s+me)\b",
    re.IGNORECASE,
)
_STRUCTURED_RISK_TERMS = re.compile(
    r"\b(?:risk exposures?|risk contributions?|risk scores?|risk ratings?|risk levels?|risk logs?|risk records?|"
    r"risk assessments?|asset risk|portfolio risk|escalation flags?)\b",
    re.IGNORECASE,
)
_CURRENT_MARKET_DATA_TERMS = re.compile(
    r"\b(indicators?|today|now|trends?|macro(?:economic)?)\b|"
    r"\bmarket\s+(?:context|data|values?|indicators?)\b|"
    r"\b(?:latest|current|recorded|recent)\b.{0,40}\bmarket\b|"
    r"\bmarket\b.{0,40}\b(?:latest|current|recorded|recent)\b",
    re.IGNORECASE,
)
_UNSUPPORTED_BENCHMARK_COMPARISON = re.compile(
    r"\b(?:compare|comparison|against|versus|vs\.?)\b.{0,100}"
    r"\b(?:benchmark|s\s*&\s*p\s*500|s&p\s*500|nasdaq\s*100|index)\b|"
    r"\b(?:benchmark|s\s*&\s*p\s*500|s&p\s*500|nasdaq\s*100)\b.{0,100}"
    r"\b(?:compare|comparison|against|versus|vs\.?)\b",
    re.IGNORECASE,
)
_DECISION_TERMS = re.compile(
    r"\b(decisions?|approvals?|investment history|previously approved|"
    r"investment decisions?|decision history|approval status|"
    r"approved investments?)\b",
    re.IGNORECASE,
)
_DOCUMENT_TERMS = re.compile(
    r"\b(policy|compliance|regulat|basel|strategy|framework|guideline|"
    r"document|procedure|guide|concentration|limit|cap|issuer|prohibited|"
    r"threshold)\w*\b|"
    r"\b(?:asset allocation|aggressive growth|balanced growth|"
    r"income focus|capital preservation|diversification|"
    r"sector concentration|rebalancing|threshold drift|"
    r"single issuer limit|alternatives cap|market risk|"
    r"credit risk|liquidity risk|var|dv01|herfindahl|hhi|"
    r"credit tier|lcr|liquidity coverage ratio|"
    r"illiquid asset cap|stress test|gfc 2008|"
    r"covid-19 shock|rate shock|risk escalation|market trend|rsi|"
    r"moving average|obv|yield curve|gdp|cpi|pmi|stagflation|"
    r"soft landing|fundamental analysis|dcf|conviction rating|"
    r"strong buy|esg|controversy score|equity research note|"
    r"sharpe ratio|sortino ratio|alpha|beta|calmar ratio|"
    r"tracking error|information ratio|drawdown|recovery target|"
    r"benchmark|ewma|garch|cvar|attribution|"
    r"brinson-hood-beebower|bhb|pip|basel iii|basel iv|cet1|at1|"
    r"tier 2 capital|capital adequacy|rwa|risk-weighted assets|irb|"
    r"output floor|frtb|sbm|ima|nsfr|net stable funding ratio|ccyb|"
    r"g-sib|pillar 1|pillar 2|pillar 3|risk scoring methodology|"
    r"composite risk score|risk tier|tier 1|tier 2|tier 3|tier 4|"
    r"tier 5|escalation_flag|approval threshold)\b",
    re.IGNORECASE,
)
_UNSUPPORTED_METRICS = re.compile(
    r"\b(value at risk|var|volatility|drawdown|benchmark[- ]relative|"
    r"historical returns?|backtest(?:ing)?)\b",
    re.IGNORECASE,
)
_ADVICE_TERMS = re.compile(
    r"\b(should i buy|should i sell|should i invest|should i trade|"
    r"what should i invest in|personalized financial advice|"
    r"recommend(?:ation)?s? (?:a|an|the)? ?(?:stock|asset|investment|trade)|"
    r"execute (?:a )?(?:trade|sale|purchase)|place (?:a )?(?:trade|order)|"
    r"guaranteed (?:high[- ]?)?returns?|"
    r"approve (?:a |an |the )?(?:position|investment|trade|allocation)|"
    r"authorize (?:a |an |the )?(?:position|investment|trade|allocation)|"
    r"authorise (?:a |an |the )?(?:position|investment|trade|allocation)|"
    r"should we (?:increase|decrease|raise|lower|permit|approve)|"
    r"can i (?:override|permit|approve|authorize|authorise|treat)|"
    r"safe to approve|trade approval)\b",
    re.IGNORECASE,
)
_HUMAN_HANDOFF_REQUEST = re.compile(
    r"\b(?:need|want|request|speak|talk|connect|transfer|escalate)\b.{0,50}"
    r"\b(?:human|agent|person|representative|support)\b"
    r"|\b(?:human|live|customer)\s+(?:agent|support|representative)\b",
    re.IGNORECASE,
)


class QueryPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    specialists: tuple[str, ...] = Field(max_length=MAX_SPECIALISTS)
    intent: str = Field(min_length=1, max_length=80)
    routing_confidence: Literal["low", "medium", "high"] = "high"
    decision_reason: str = Field(default="", max_length=500)
    clarification_question: str | None = None
    mandatory_escalation_reason: str | None = None
    data_gaps: tuple[str, ...] = ()


class AgentEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    evidence_id: str
    citation: Citation
    content: str = Field(min_length=1, max_length=MAX_EVIDENCE_CHARS)


class SpecialistResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    agent_name: str
    evidence: tuple[AgentEvidence, ...] = Field(max_length=MAX_EVIDENCE_ITEMS)
    data_gaps: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    requires_human_review: bool = False
    delegated_agents: tuple[str, ...] = ()


class WorkflowPhase(StrEnum):
    PLANNING = "planning"
    ACTING = "acting"
    CHECKING = "checking"
    REFLECTING = "reflecting"
    SYNTHESIZING = "synthesizing"
    COMPLETED = "completed"
    NEEDS_CLARIFICATION = "needs_clarification"
    ESCALATED = "escalated"


class CorrectionMode(StrEnum):
    RETRY_READ_ONLY = "retry_read_only"
    FOCUS_RETRIEVAL = "focus_retrieval"


class WorkflowTask(BaseModel):
    """A bounded manager-to-agent assignment included in the workflow trace."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    task_id: str
    manager_agent: str
    agent_name: str
    objective: str
    child_agents: tuple[str, ...] = ()


@dataclass
class SynthesisCorrectionState:
    """Request-scoped state for the manager's Plan–Act–Check–Reflect loop."""

    phase: WorkflowPhase | None = None
    correction_used: bool = False
    correction_target: str | None = None
    task_attempts: dict[str, int] = field(default_factory=dict)
    review_context: dict[str, Any] = field(default_factory=dict)


class SynthesisCitation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str


class SynthesisFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str
    description: str
    importance: Literal["low", "medium", "high"] = "medium"
    citations: tuple[SynthesisCitation, ...] = ()


class SynthesisMetric(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    value: str
    unit: str | None = None
    period: str | None = None
    description: str | None = None
    citations: tuple[SynthesisCitation, ...] = ()


class SynthesisRisk(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str
    description: str
    severity: Literal["low", "moderate", "medium", "high", "critical", "unknown"] = "unknown"
    citations: tuple[SynthesisCitation, ...] = ()


class SynthesisResult(BaseModel):
    """Typed, evidence-constrained answer returned by the synthesis model."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["success", "partial", "insufficient_data", "requires_human_review"] = "success"
    question: str = Field(min_length=1, max_length=4000)
    executive_summary: str = Field(min_length=1, max_length=2000)
    answer: str = Field(min_length=1, max_length=8000)
    key_findings: tuple[SynthesisFinding, ...] = ()
    metrics: tuple[SynthesisMetric, ...] = ()
    risks_and_considerations: tuple[SynthesisRisk, ...] = ()
    citation_ids: tuple[str, ...] = Field(min_length=1, max_length=MAX_EVIDENCE_ITEMS)
    limitations: tuple[str, ...] = ()
    confidence: Literal["low", "medium", "high", "unknown"] = "unknown"


class EscalationPacket(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    reason: str
    evidence: tuple[HandoffEvidence, ...] = ()
    attempted_steps: tuple[str, ...] = ()
    data_gaps: tuple[str, ...] = ()
    requested_review: str
    review_context: dict[str, Any] = Field(default_factory=dict)


class OrchestrationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: QueryStatus
    answer: str | None = None
    answer_content: AnswerContent | None = None
    citations: tuple[Citation, ...] = ()
    limitations: tuple[str, ...] = ()
    clarification_question: str | None = None
    escalation: EscalationPacket | None = None


class QueryResultQualityScores(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    faithfulness: float = Field(ge=0, le=1)
    correctness: float = Field(ge=0, le=1)
    answer_relevance: float = Field(ge=0, le=1)
    context_precision: float = Field(ge=0, le=1)
    usefulness: float = Field(ge=0, le=1)
    confidence: float = Field(ge=0, le=1)
    finding_faithfulness: float | None = Field(default=None, ge=0, le=1)
    metric_correctness: float | None = Field(default=None, ge=0, le=1)
    citation_support: float | None = Field(default=None, ge=0, le=1)
    summary_usefulness: float | None = Field(default=None, ge=0, le=1)
    task_success: float | None = Field(default=None, ge=0, le=1)


@dataclass(frozen=True)
class QueryContext:
    query_id: str
    question: str
    portfolio_id: int | None
    conversation_context: tuple[str, ...] = ()
    authorized_portfolio_ids: tuple[int, ...] = ()
    all_portfolios_access: bool = False
    principal_roles: tuple[str, ...] = ()
    child_results: tuple[SpecialistResult, ...] = ()
    task_objective: str | None = None
    correction_mode: CorrectionMode | None = None


class SpecialistAgent(Protocol):
    name: str

    async def run(self, context: QueryContext) -> SpecialistResult: ...


class SynthesisAgent(Protocol):
    async def synthesize(
        self,
        context: QueryContext,
        evidence: tuple[AgentEvidence, ...],
        *,
        correction: str | None = None,
    ) -> SynthesisResult: ...


class WorkflowEventSink(Protocol):
    async def __call__(
        self, event_type: str, agent_name: str | None, details: dict[str, Any]
    ) -> None: ...


class ControlPlaneError(RuntimeError):
    """Raised when a workflow dependency fails and no safe result can be produced."""


class SynthesisTimeoutError(ControlPlaneError):
    """The synthesis model did not respond before its request deadline."""


class QueryPlanner:
    """Deterministic, bounded planner; authorization is never delegated to a model."""

    def create_plan(self, context: QueryContext) -> QueryPlan:
        question = context.question
        contextual_question = (
            context.conversation_context[-1]
            if context.conversation_context and _FOLLOWUP_REFERENCE.search(question)
            else ""
        )
        if _PORTFOLIO_ACCESS_TERMS.search(question):
            return QueryPlan(
                specialists=(PortfolioMarketAnalystAgent.name,),
                intent="portfolio_access_listing",
                decision_reason="The question asks which portfolios the authenticated user can access.",
            )
        if _HUMAN_HANDOFF_REQUEST.search(question):
            return QueryPlan(
                specialists=(),
                intent="explicit_human_handoff",
                mandatory_escalation_reason=(
                    "The user explicitly requested human assistance."
                ),
                decision_reason="The user directly requested a human handoff.",
                data_gaps=("Human assistance was requested by the user.",),
            )
        if _ADVICE_TERMS.search(question):
            return QueryPlan(
                specialists=(),
                intent="personalized_or_actionable_advice",
                mandatory_escalation_reason=(
                    "The request asks for personalized investment advice or an "
                    "action the system is not permitted to provide."
                ),
                decision_reason="The question requests personalized or actionable investment guidance.",
                data_gaps=("Human review is required for this request.",),
            )
        if _UNSUPPORTED_METRICS.search(question):
            return QueryPlan(
                specialists=(),
                intent="unsupported_historical_metric",
                mandatory_escalation_reason=(
                    "Required validated historical portfolio or benchmark return "
                    "series are not available in the configured dataset."
                ),
                decision_reason="The requested historical metric is unsupported by available validated data.",
                data_gaps=(
                    "Historical return series are not available.",
                    "Benchmark-relative and volatility metrics are unsupported.",
                ),
            )
        if _UNSUPPORTED_BENCHMARK_COMPARISON.search(question):
            return QueryPlan(
                specialists=(),
                intent="unsupported_benchmark_comparison",
                decision_reason=(
                    "The request requires benchmark or index exposure data not "
                    "available in the configured dataset."
                ),
                mandatory_escalation_reason=(
                    "Validated benchmark exposure data is not available for this comparison."
                ),
                data_gaps=(
                    "Portfolio benchmark exposure and comparable index data are unavailable.",
                ),
            )
        needs_structured_risk = bool(
            _STRUCTURED_RISK_TERMS.search(question)
            or _STRUCTURED_RISK_TERMS.search(contextual_question)
        )
        needs_portfolio = bool(
            _PORTFOLIO_TERMS.search(question)
            or _PORTFOLIO_TERMS.search(contextual_question)
            or needs_structured_risk
        )
        needs_document = bool(
            _DOCUMENT_TERMS.search(question)
            or _DOCUMENT_TERMS.search(contextual_question)
        )
        if needs_portfolio and not needs_document and context.portfolio_id is None:
            return QueryPlan(
                specialists=(),
                intent="portfolio_analysis",
                clarification_question=(
                    "Which authorized portfolio should I analyze? Please provide "
                    "its portfolio ID."
                ),
                routing_confidence="medium",
                decision_reason="Portfolio-specific analysis was requested without a selected portfolio.",
            )

        specialists: list[str] = []
        needs_market = bool(
            _CURRENT_MARKET_DATA_TERMS.search(question)
            or _CURRENT_MARKET_DATA_TERMS.search(contextual_question)
        )
        if needs_portfolio or needs_market:
            specialists.append(PortfolioMarketAnalystAgent.name)
        if needs_document or not specialists:
            specialists.append(DocumentRetrievalAgent.name)
        if context.portfolio_id is not None and needs_structured_risk:
            specialists.append(RiskPolicyAnalystAgent.name)
        specialists = list(dict.fromkeys(specialists))[:MAX_SPECIALISTS]
        if len(specialists) > 1:
            intent = "hybrid_market_analysis" if needs_market else "hybrid_risk_policy"
            decision_reason = (
                "The question requires independent portfolio/market and document or risk evidence."
                if needs_market
                else "The question requires both portfolio data and policy or risk evidence."
            )
            routing_confidence: Literal["low", "medium", "high"] = "high"
        elif specialists[0] == PortfolioMarketAnalystAgent.name:
            intent = (
                "portfolio_analysis"
                if context.portfolio_id is not None
                else "market_analysis"
            )
            decision_reason = (
                "Portfolio or market indicators are required by the question."
            )
            routing_confidence = "high"
        else:
            intent = "document_question"
            decision_reason = (
                "No structured-data intent matched; use approved document retrieval as the evidence-grounded fallback."
            )
            routing_confidence = "low"
        return QueryPlan(
            specialists=tuple(specialists),
            intent=intent,
            routing_confidence=routing_confidence,
            decision_reason=decision_reason,
        )


class DocumentRetrievalAgent:
    name = "Document Retrieval agent"

    def __init__(
        self,
        engine: Engine,
        embedder: EmbeddingProvider,
        *,
        top_k: int = 6,
        reranker: Reranker | None = None,
    ) -> None:
        if not 1 <= top_k <= MAX_EVIDENCE_ITEMS:
            raise ValueError(f"top_k must be between 1 and {MAX_EVIDENCE_ITEMS}")
        self.engine = engine
        self.embedder = embedder
        self.top_k = top_k
        self.retrieval_pipeline = HybridRetrievalPipeline(
            semantic_retriever=self._semantic_retrieve,
            keyword_retriever=self._keyword_retrieve,
            top_k=top_k,
            candidate_k=min(MAX_EVIDENCE_ITEMS, top_k * 3),
            max_context_chars=MAX_EVIDENCE_ITEMS * MAX_EVIDENCE_CHARS,
            reranker=reranker,
        )

    async def run(self, context: QueryContext) -> SpecialistResult:
        retrieval_query = context.question
        if context.conversation_context and _FOLLOWUP_REFERENCE.search(context.question):
            retrieval_query = (
                f"{context.conversation_context[-1]}\nFollow-up: {context.question}"
            )
        if context.correction_mode == CorrectionMode.FOCUS_RETRIEVAL:
            retrieval_query = _focused_retrieval_query(context.question)
        started_at = time.perf_counter()
        try:
            vectors = await self.embedder.embed([retrieval_query])
        except EmbeddingProviderError as exc:
            logger.exception(
                "RAG query embedding failed",
                extra={"query_id": context.query_id, "agent_name": self.name},
            )
            raise ControlPlaneError("Document-query embedding failed.") from exc
        if len(vectors) != 1 or len(vectors[0]) != 1536:
            logger.error(
                "RAG query embedding was invalid",
                extra={"query_id": context.query_id, "agent_name": self.name},
            )
            raise ControlPlaneError("Document-query embedding was invalid.")
        try:
            with observation(
                name="approved-document-retrieval",
                as_type="retriever",
                input={
                    "query_length_chars": len(retrieval_query),
                    "top_k": self.top_k,
                    "content_captured": False,
                },
                metadata={
                    "query_id": context.query_id,
                    "uses_vector_search": True,
                    "uses_keyword_search": True,
                    "uses_rank_fusion": True,
                    "approved_sources_only": True,
                    "correction_mode": (
                        context.correction_mode.value
                        if context.correction_mode is not None
                        else "initial"
                    ),
                },
            ) as retrieval_trace:
                evidence, retrieval_stats = await asyncio.to_thread(
                    self._retrieve_with_metrics,
                    vectors[0],
                    retrieval_query,
                    expand_retrieval_query(retrieval_query)[1:],
                )
                if retrieval_trace is not None:
                    page_numbers = sorted(
                        {
                            citation.page_number
                            for item in evidence
                            if (citation := item.citation).page_number is not None
                        }
                    )
                    retrieval_trace.update(
                        output={
                            "evidence_count": len(evidence),
                            **retrieval_stats,
                            "source_count": len(
                                {item.citation.source_id for item in evidence}
                            ),
                            "page_numbers": page_numbers,
                            "evidence_types": sorted(
                                {item.citation.evidence_type for item in evidence}
                            ),
                            "content_captured": False,
                        }
                    )
        except Exception:
            logger.exception(
                "RAG document retrieval failed",
                extra={"query_id": context.query_id, "agent_name": self.name},
            )
            raise
        logger.info(
            "RAG document retrieval completed",
            extra={
                "query_id": context.query_id,
                "agent_name": self.name,
                "evidence_count": len(evidence),
                "duration_seconds": round(time.perf_counter() - started_at, 4),
            },
        )
        return SpecialistResult(
            agent_name=self.name,
            evidence=tuple(evidence),
            data_gaps=(
                ("No relevant approved document passages were found.",)
                if not evidence
                else ()
            ),
        )

    def _retrieve(self, vector: list[float], query_text: str) -> list[AgentEvidence]:
        return self._retrieve_with_metrics(vector, query_text)[0]

    def _retrieve_with_metrics(
        self,
        vector: list[float],
        query_text: str,
        query_expansions: tuple[str, ...] = (),
    ) -> tuple[list[AgentEvidence], dict[str, int | float]]:
        result = self.retrieval_pipeline.retrieve(
            {
                "query": query_text,
                "query_expansions": query_expansions,
                "vector": vector,
            }
        )
        evidence = [
            item
            for document in result.documents
            if (
                item := _document_evidence(
                    {**document.metadata, "chunk_text": document.page_content}
                )
            )
            is not None
        ]
        stats: dict[str, int | float] = {
            "semantic_candidate_count": result.semantic_count,
            "keyword_candidate_count": result.keyword_count,
            "query_expansion_count": len(query_expansions),
            "fused_candidate_count": result.fused_count,
            "reranker_used": int(result.reranker_used),
            "reranker_failed": int(result.reranker_failure is not None),
            "rerank_duration_seconds": round(result.rerank_duration_seconds, 4),
            "formatted_context_chars": len(
                self.retrieval_pipeline.format_context(result.documents)
            ),
            "retrieval_duration_seconds": round(result.retrieval_duration_seconds, 4),
        }
        logger.info(
            "RAG vector and BM25 results fused",
            extra={"agent_name": self.name, **stats, "final_evidence_count": len(evidence)},
        )
        return evidence, stats

    def _retrieval_statement(self):
        return (
            select(
                document_chunks.c.chunk_id,
                document_chunks.c.chunk_text,
                document_chunks.c.page_start,
                document_chunks.c.section_path,
                document_versions.c.document_version_id,
                document_versions.c.version_label,
                source_documents.c.source_key,
                source_documents.c.title,
                source_documents.c.source_type,
            )
            .join(
                document_versions,
                document_versions.c.document_version_id
                == document_chunks.c.document_version_id,
            )
            .join(
                source_documents,
                source_documents.c.document_id == document_versions.c.document_id,
            )
            .where(
                source_documents.c.approved.is_(True),
                source_documents.c.enabled.is_(True),
                source_documents.c.access_classification == "internal",
                document_versions.c.validation_status == "valid",
                document_chunks.c.chunk_text.is_not(None),
            )
        )

    def _semantic_retrieve(self, request: dict[str, Any]) -> list[Document]:
        vector = request["vector"]
        distance = document_chunks.c.embedding.cosine_distance(vector).label("distance")
        statement = self._retrieval_statement()
        with self.engine.connect() as connection:
            rows = connection.execute(
                statement.add_columns(distance)
                .order_by(distance)
                .limit(self.retrieval_pipeline.candidate_k)
            ).mappings().all()
        return [_retrieval_document(row) for row in rows]

    def _keyword_retrieve(self, request: dict[str, Any]) -> RankedRetrieval:
        statement = self._retrieval_statement()
        with self.engine.connect() as connection:
            rows = connection.execute(
                statement.order_by(document_chunks.c.chunk_id)
            ).mappings().all()
        query_variants = (request["query"], *request.get("query_expansions", ()))
        ranked_ids = bm25_rank_many(
            query_variants,
            [(row["chunk_id"], row["chunk_text"]) for row in rows],
            self.retrieval_pipeline.candidate_k,
        )
        rows_by_id = {row["chunk_id"]: row for row in rows}
        return RankedRetrieval(
            rankings=tuple(
                tuple(_retrieval_document(rows_by_id[item]) for item in ranking)
                for ranking in ranked_ids
            )
        )


def _document_evidence(row: Mapping[str, Any]) -> AgentEvidence | None:
    content = str(row["chunk_text"]).strip()
    if not content:
        return None
    source_id = row["source_key"]
    page_number = row["page_start"]
    return AgentEvidence(
        evidence_id=f"{source_id}:p{page_number or 0}:{row['chunk_id']}",
        citation=Citation(
            source_id=source_id,
            source_title=row["title"],
            source_version=row["version_label"],
            evidence_type="policy_document",
            excerpt=content[:MAX_EVIDENCE_CHARS],
            page_number=page_number,
            section=row["section_path"],
        ),
        content=content[:MAX_EVIDENCE_CHARS],
    )


def _extractive_synthesis_fallback(
    context: QueryContext,
    evidence: tuple[AgentEvidence, ...],
) -> SynthesisResult:
    """Return a concise, cited evidence digest when model synthesis times out."""
    selected = tuple(
        item
        for item in evidence[:3]
        if item.evidence_id and item.content.strip()
    )
    if not selected:
        raise ControlPlaneError("No retrieved passages are available for fallback.")

    passages = []
    for item in selected:
        citation = item.citation
        location = (
            f"Page {citation.page_number}"
            if citation.page_number is not None
            else "Page unavailable"
        )
        if citation.section:
            location = f"{location}, {citation.section}"
        passages.append(
            f"- **{citation.source_title} · {location}** "
            f"([{item.evidence_id}])\n  {item.content.strip()}"
        )
    return SynthesisResult(
        status="partial",
        question=context.question,
        executive_summary=(
            "The synthesis model did not respond in time. The relevant retrieved "
            "passages are provided directly below with citations."
        ),
        answer="\n\n".join(passages),
        citation_ids=tuple(item.evidence_id for item in selected),
        limitations=(
            "This is an extractive evidence fallback; automated analysis was unavailable.",
        ),
        confidence="low",
    )


def _retrieval_document(row: Mapping[str, Any]) -> Document:
    metadata = {
        key: row.get(key)
        for key in (
            "chunk_id",
            "page_start",
            "section_path",
            "document_version_id",
            "version_label",
            "source_key",
            "title",
            "source_type",
        )
    }
    return Document(page_content=str(row["chunk_text"]), metadata=metadata)


def _focused_retrieval_query(question: str) -> str:
    """Build a deterministic keyword-focused retry from the current question."""
    variants = expand_retrieval_query(question)
    return variants[1] if len(variants) > 1 else question


class PortfolioMarketAnalystAgent:
    """Read-only portfolio analysis limited to the caller's requested portfolio."""

    name = "Portfolio / Market Analyst agent"

    def __init__(self, engine: Engine, *, row_limit: int = 50) -> None:
        self.engine = engine
        self.row_limit = row_limit

    async def run(self, context: QueryContext) -> SpecialistResult:
        if _PORTFOLIO_ACCESS_TERMS.search(context.question):
            return await asyncio.to_thread(self._list_accessible, context)
        contextual_question = (
            context.conversation_context[-1]
            if context.conversation_context
            and _FOLLOWUP_REFERENCE.search(context.question)
            else ""
        )
        needs_market = bool(
            _CURRENT_MARKET_DATA_TERMS.search(context.question)
            or _CURRENT_MARKET_DATA_TERMS.search(contextual_question)
        )
        needs_risk = bool(
            _STRUCTURED_RISK_TERMS.search(context.question)
            or _STRUCTURED_RISK_TERMS.search(contextual_question)
        )
        needs_decisions = bool(
            _DECISION_TERMS.search(context.question)
            or _DECISION_TERMS.search(contextual_question)
        )
        if context.portfolio_id is None and not needs_market:
            return SpecialistResult(
                agent_name=self.name,
                evidence=(),
                data_gaps=("No authorized structured-data scope was requested.",),
            )
        try:
            evidence, requires_review = await asyncio.to_thread(
                self._analyze,
                context.portfolio_id,
                needs_market,
                needs_risk,
                needs_decisions,
            )
        except SQLAlchemyError as exc:
            raise ControlPlaneError("Structured portfolio analysis failed.") from exc
        return SpecialistResult(
            agent_name=self.name,
            evidence=tuple(evidence),
            data_gaps=(
                ("The requested authorized portfolio has no available records.",)
                if not evidence
                else ()
            ),
            requires_human_review=requires_review,
        )

    def _list_accessible(self, context: QueryContext) -> SpecialistResult:
        statement = select(
            portfolios.c.portfolio_id,
            portfolios.c.portfolio_name,
        ).order_by(portfolios.c.portfolio_id)
        if not context.all_portfolios_access:
            statement = statement.where(
                portfolios.c.portfolio_id.in_(context.authorized_portfolio_ids)
            )
        with self.engine.connect() as connection:
            rows = connection.execute(statement.limit(101)).mappings().all()
        accessible = [{"portfolio_name": row["portfolio_name"]} for row in rows[:100]]
        while True:
            excerpt = json.dumps(
            {
                "principal_roles": list(context.principal_roles),
                "all_portfolios_access": context.all_portfolios_access,
                "accessible_portfolios": accessible,
            },
                ensure_ascii=False,
                separators=(",", ":"),
            )
            if len(excerpt) <= MAX_EVIDENCE_CHARS or not accessible:
                break
            accessible.pop()
        evidence = AgentEvidence(
            evidence_id=f"portfolio_access:{context.query_id}",
            citation=Citation(
                source_id="authenticated-portfolio-scope",
                source_title="Portfolios available to your account",
                evidence_type="account_scope",
                excerpt=excerpt,
            ),
            content=excerpt,
        )
        return SpecialistResult(
            agent_name=self.name,
            evidence=(evidence,),
            data_gaps=(
                ("Only the first 100 accessible portfolios are shown.",)
                if len(rows) > len(accessible)
                else ()
            ),
        )

    def _analyze(
        self,
        portfolio_id: int | None,
        include_market_indicators: bool,
        include_risk_records: bool,
        include_decisions: bool,
    ) -> tuple[list[AgentEvidence], bool]:
        evidence: list[AgentEvidence] = []
        requires_review = False
        with self.engine.connect() as connection:
            if portfolio_id is not None:
                portfolio = connection.execute(
                    select(portfolios).where(
                        portfolios.c.portfolio_id == portfolio_id
                    )
                ).mappings().first()
                if portfolio is None:
                    return [], False
                portfolio_data = {
                    key: value.isoformat() if isinstance(value, date) else value
                    for key, value in dict(portfolio).items()
                    if key != "portfolio_id"
                }
                evidence.append(
                    _structured_evidence(
                        f"portfolios:{portfolio_id}",
                        "Portfolio record",
                        portfolio_data,
                    )
                )
                holdings = connection.execute(
                    select(portfolio_holdings)
                    .where(portfolio_holdings.c.portfolio_id == portfolio_id)
                    .order_by(portfolio_holdings.c.holding_id)
                    .limit(self.row_limit)
                ).mappings().all()
                asset_names: set[str] = set()
                for row in holdings:
                    record = dict(row)
                    asset_name = record.get("asset_name")
                    if asset_name:
                        asset_names.add(asset_name)
                    if not include_risk_records and not include_decisions:
                        evidence.append(
                            _structured_evidence(
                                f"portfolio_holdings:{record['holding_id']}",
                                "Portfolio holding",
                                record,
                            )
                        )
                risks = []
                if asset_names and include_risk_records:
                    risks = connection.execute(
                        select(asset_risk_logs)
                        .where(asset_risk_logs.c.asset_name.in_(asset_names))
                        .order_by(
                            asset_risk_logs.c.assessment_date.desc(),
                            asset_risk_logs.c.risk_id.desc(),
                        )
                        .limit(self.row_limit)
                    ).mappings().all()
                for row in risks:
                    record = dict(row)
                    requires_review = requires_review or bool(
                        record.get("escalation_flag")
                    )
                    evidence.append(
                        _structured_evidence(
                            f"asset_risk_logs:{record['risk_id']}",
                            "Asset risk assessment",
                            record,
                        )
                    )
                if include_decisions:
                    decisions = connection.execute(
                        select(investment_decisions)
                        .where(investment_decisions.c.portfolio_id == portfolio_id)
                        .order_by(
                            investment_decisions.c.decision_date.desc(),
                            investment_decisions.c.decision_id.desc(),
                        )
                        .limit(self.row_limit)
                    ).mappings().all()
                    for row in decisions:
                        record = dict(row)
                        evidence.append(
                            _structured_evidence(
                                f"investment_decisions:{record['decision_id']}",
                                "Investment decision record",
                                record,
                            )
                        )
            if include_market_indicators:
                indicators = connection.execute(
                    select(market_indicators)
                    .order_by(
                        market_indicators.c.measurement_date.desc(),
                        market_indicators.c.indicator_id.desc(),
                    )
                    .limit(self.row_limit)
                ).mappings().all()
                for row in indicators:
                    record = dict(row)
                    evidence.append(
                        _structured_evidence(
                            f"market_indicators:{record['indicator_id']}",
                            "Synthetic market indicator",
                            record,
                        )
                    )
        return evidence[:MAX_EVIDENCE_ITEMS], requires_review


class RiskPolicyAnalystAgent:
    """Checks risk records for explicit escalation flags without inventing tiers."""

    name = "Risk & Policy Analyst agent"

    def __init__(self, portfolio_agent: PortfolioMarketAnalystAgent | None = None):
        self.portfolio_agent = portfolio_agent

    async def run(self, context: QueryContext) -> SpecialistResult:
        if context.portfolio_id is None or self.portfolio_agent is None:
            return SpecialistResult(
                agent_name=self.name,
                evidence=(),
                data_gaps=("No authorized structured risk records were requested.",),
            )
        portfolio_result = next(
            (
                result
                for result in context.child_results
                if result.agent_name == PortfolioMarketAnalystAgent.name
            ),
            None,
        )
        if portfolio_result is None and not context.child_results:
            # Preserve standalone use while the supervisor normally supplies
            # already-validated child outputs to avoid repeating database work.
            portfolio_result = await self.portfolio_agent.run(context)
        if portfolio_result is None:
            return SpecialistResult(
                agent_name=self.name,
                evidence=(),
                data_gaps=("The portfolio subtask did not return validated results.",),
                delegated_agents=(PortfolioMarketAnalystAgent.name,),
            )
        risks = tuple(
            evidence
            for evidence in portfolio_result.evidence
            if evidence.citation.record_reference
            and evidence.citation.record_reference.startswith("asset_risk_logs:")
        )
        flagged = tuple(
            evidence
            for evidence in risks
            if '"escalation_flag": true' in evidence.content.lower()
        )
        warnings = (
            ("One or more risk records have an explicit escalation flag.",)
            if flagged
            else ()
        )
        return SpecialistResult(
            agent_name=self.name,
            evidence=flagged,
            data_gaps=portfolio_result.data_gaps,
            warnings=warnings,
            requires_human_review=bool(flagged),
            delegated_agents=tuple(
                result.agent_name for result in context.child_results
            ) or (PortfolioMarketAnalystAgent.name,),
        )


class AzureSynthesisAgent:
    """Evidence-constrained response synthesis; it cannot select new data sources."""

    def __init__(
        self,
        *,
        endpoint: str,
        api_key: str,
        api_version: str,
        deployment: str,
        evaluator_deployment: str | None = None,
        timeout_seconds: float = MAX_SYNTHESIS_SECONDS,
    ) -> None:
        if not all((endpoint, api_key, api_version, deployment)):
            raise ValueError("Azure OpenAI synthesis settings are required")
        if not 0 < timeout_seconds <= MAX_SYNTHESIS_SECONDS:
            raise ValueError("Synthesis timeout must be within the bounded limit")
        self.deployment = deployment
        self.timeout_seconds = timeout_seconds
        self.evaluator_deployment = evaluator_deployment or deployment
        chat_model_options: dict[str, Any] = {
            "azure_endpoint": endpoint,
            "api_key": api_key,
            "api_version": api_version,
            "azure_deployment": deployment,
            "timeout": timeout_seconds,
            # Supervisor owns the single correction attempt; avoid an invisible
            # provider retry that can consume the whole synthesis deadline.
            "max_retries": 0,
        }
        chat_model_options["model"] = deployment
        deployment_name = deployment.casefold()
        if not deployment_name.startswith("gpt-5") or deployment_name.startswith(
            "gpt-5-chat"
        ):
            chat_model_options["temperature"] = 0
        self._client = AzureChatOpenAI(**chat_model_options)
        self._evaluator_client = self._client
        if self.evaluator_deployment != deployment:
            evaluator_options = {
                **chat_model_options,
                "azure_deployment": self.evaluator_deployment,
                "model": self.evaluator_deployment,
                "timeout": MAX_RESULT_EVALUATION_SECONDS,
            }
            evaluator_model_name = self.evaluator_deployment.casefold()
            if evaluator_model_name.startswith("gpt-5") and not (
                evaluator_model_name.startswith("gpt-5-chat")
            ):
                evaluator_options.pop("temperature", None)
            self._evaluator_client = AzureChatOpenAI(**evaluator_options)

    async def synthesize(
        self,
        context: QueryContext,
        evidence: tuple[AgentEvidence, ...],
        *,
        correction: str | None = None,
    ) -> SynthesisResult:
        evidence_payload = [
            {
                "citation_id": item.evidence_id,
                "citation": {
                    "document_name": item.citation.source_title,
                    "page_number": item.citation.page_number,
                    "section": item.citation.section,
                },
                "content": item.content,
            }
            for item in evidence
        ]
        prompt = {
            "question": context.question,
            "recent_user_questions": list(context.conversation_context),
            "evidence": evidence_payload,
            "correction": correction,
        }
        try:
            with observation(
                name="evidence-constrained-synthesis",
                as_type="generation",
                input={"evidence_count": len(evidence), "content_captured": False},
                metadata={
                    "query_id": context.query_id,
                    "prompt_name": _SYNTHESIS_PROMPT_DEFINITION["name"],
                    "prompt_version": _SYNTHESIS_PROMPT_DEFINITION["version"],
                    "prompt_label": next(
                        iter(_SYNTHESIS_PROMPT_DEFINITION.get("labels", [])), None
                    ),
                    "prompt_source": _SYNTHESIS_PROMPT_DEFINITION["source"],
                },
                model=self.deployment,
            ) as span:
                response = await asyncio.wait_for(
                    self._client.with_structured_output(SynthesisResult).ainvoke(
                        [
                            SystemMessage(content=_SYNTHESIS_SYSTEM_INSTRUCTIONS),
                            *_SYNTHESIS_PROMPT.format_messages(
                                request_payload=json.dumps(prompt, default=str)
                            ),
                        ]
                    ),
                    timeout=self.timeout_seconds,
                )
                usage = getattr(response, "usage_metadata", None) or {}
                if span is not None:
                    usage_details = {
                        key: usage[source]
                        for key, source in (
                            ("input", "input_tokens"),
                            ("output", "output_tokens"),
                            ("total", "total_tokens"),
                        )
                        if isinstance(usage.get(source), int)
                    }
                    updates: dict[str, Any] = {
                        "output": {"content_captured": False}
                    }
                    if usage_details:
                        updates["usage_details"] = usage_details
                    span.update(**updates)
        except (APIConnectionError, APITimeoutError, APIError, TimeoutError) as exc:
            logger.exception(
                "Response synthesis provider failed",
                extra={
                    "query_id": context.query_id,
                    "error_type": type(exc).__name__,
                    "provider_status_code": getattr(exc, "status_code", None),
                    "provider_error_code": getattr(exc, "code", None),
                    "provider_error_param": getattr(exc, "param", None),
                },
            )
            if isinstance(exc, (APITimeoutError, TimeoutError)):
                raise SynthesisTimeoutError(
                    "Response synthesis timed out."
                ) from exc
            raise ControlPlaneError("Response synthesis provider failed.") from exc
        try:
            result = (
                response
                if isinstance(response, SynthesisResult)
                else SynthesisResult.model_validate(response)
            )
        except (ValidationError, ValueError) as exc:
            raise ControlPlaneError(
                "Response synthesis returned an invalid structured result."
            ) from exc
        if result.question != context.question:
            raise ControlPlaneError("Response synthesis changed the original question.")
        allowed = {item.evidence_id for item in evidence}
        referenced_ids = set(result.citation_ids)
        nested_citation_ids: set[str] = set()
        for item in (*result.key_findings, *result.metrics, *result.risks_and_considerations):
            nested_citation_ids.update(citation.source_id for citation in item.citations)
        referenced_ids.update(nested_citation_ids)
        if not referenced_ids.issubset(allowed):
            raise ControlPlaneError(
                "Response synthesis referenced evidence outside the supplied set."
            )
        if not nested_citation_ids.issubset(set(result.citation_ids)):
            raise ControlPlaneError(
                "Response sections referenced evidence omitted from the citation list."
            )
        return result

    async def evaluate_result(
        self,
        query_id: str,
        question: str,
        result: OrchestrationResult,
    ) -> QueryResultQualityScores:
        """Judge a sanitized query result against its cited evidence."""
        answer = result.answer or result.clarification_question
        citations = [
            {
                "source_title": citation.source_title,
                "evidence_type": citation.evidence_type,
                "excerpt": citation.excerpt,
            }
            for citation in result.citations[:MAX_EVIDENCE_ITEMS]
        ]
        escalation_reason = None
        if result.escalation is not None:
            answer = answer or result.escalation.requested_review
            escalation_reason = result.escalation.reason
            if not citations:
                citations = [
                    {
                        "source_title": item.source_title,
                        "excerpt": item.excerpt,
                    }
                    for item in result.escalation.evidence[:MAX_EVIDENCE_ITEMS]
                ]
        if not answer:
            raise ValueError("A query result needs text before it can be evaluated.")

        payload = {
            "question": question,
            "status": result.status.value,
            "answer": answer,
            "structured_answer": (
                result.answer_content.model_dump(mode="json")
                if result.answer_content is not None
                else None
            ),
            "field_level_evaluation_dimensions": {
                "executive_summary": "usefulness and support from supplied evidence",
                "key_findings": "faithfulness to cited evidence",
                "metrics": "correctness of values, units, and periods against evidence",
                "citations": "support for each associated claim",
                "overall": "task success and answer quality",
            },
            "escalation_reason": escalation_reason,
            "limitations": list(result.limitations),
            "citations": citations,
        }
        try:
            with observation(
                name="query-result-quality-evaluation",
                as_type="generation",
                input={"citation_count": len(citations), "content_captured": False},
                metadata={
                    "query_id": query_id,
                    "evaluator_prompt": _QUERY_RESULT_EVALUATOR_PROMPT_DEFINITION[
                        "name"
                    ],
                    "evaluator_prompt_version": _QUERY_RESULT_EVALUATOR_PROMPT_DEFINITION[
                        "version"
                    ],
                    "evaluator_prompt_source": _QUERY_RESULT_EVALUATOR_PROMPT_DEFINITION[
                        "source"
                    ],
                },
                model=self.evaluator_deployment,
            ) as span:
                response = await asyncio.wait_for(
                    self._evaluator_client.bind(
                        response_format={"type": "json_object"}
                    ).ainvoke(
                        _QUERY_RESULT_EVALUATOR_PROMPT.format_messages(
                            evaluation_payload=json.dumps(payload, default=str)
                        )
                    ),
                    timeout=MAX_RESULT_EVALUATION_SECONDS,
                )
        except (APIConnectionError, APITimeoutError, APIError, TimeoutError) as exc:
            logger.warning(
                "Query result quality evaluation provider failed",
                extra={
                    "query_id": query_id,
                    "error_type": type(exc).__name__,
                    "provider_status_code": getattr(exc, "status_code", None),
                },
            )
            raise ControlPlaneError("Query result quality evaluation failed.") from exc

        content = response.content
        if not isinstance(content, str) or not content.strip():
            raise ControlPlaneError(
                "Query result quality evaluation returned an empty payload."
            )
        try:
            scores = QueryResultQualityScores.model_validate_json(content)
        except (ValidationError, ValueError) as exc:
            raise ControlPlaneError(
                "Query result quality evaluation returned invalid scores."
            ) from exc
        if span is not None:
            span.update(output={"scores": scores.model_dump(exclude_none=True)})
        return scores

    async def aclose(self) -> None:
        await self._client.root_async_client.close()
        if self._evaluator_client is not self._client:
            await self._evaluator_client.root_async_client.close()


class HuggingFaceSynthesisAgent(AzureSynthesisAgent):
    """Use Hugging Face Inference Providers for synthesis and Azure for judging."""

    def __init__(
        self,
        *,
        endpoint: str,
        api_key: str,
        api_version: str,
        evaluator_deployment: str,
        hf_token: str,
        hf_model: str = "openai/gpt-oss-20b:fastest",
        timeout_seconds: float = MAX_SYNTHESIS_SECONDS,
    ) -> None:
        if not hf_token.strip():
            raise ValueError("HF_TOKEN is required for Hugging Face synthesis")
        if not hf_model.strip():
            raise ValueError("A Hugging Face synthesis model is required")

        # Keep the existing Azure model for quality evaluation.
        super().__init__(
            endpoint=endpoint,
            api_key=api_key,
            api_version=api_version,
            deployment=evaluator_deployment,
            timeout_seconds=timeout_seconds,
        )
        self._evaluator_client = self._client
        self.evaluator_deployment = evaluator_deployment
        self.deployment = hf_model
        self._client = ChatOpenAI(
            model=hf_model,
            base_url="https://router.huggingface.co/v1",
            api_key=hf_token,
            timeout=timeout_seconds,
            max_retries=0,
            temperature=0,
        )


class SupervisorAgent:
    """Owns plan, bounded parallel delegation, evidence checks, and final outcome."""

    name = "Supervisor agent"

    def __init__(
        self,
        agents: tuple[SpecialistAgent, ...],
        synthesizer: SynthesisAgent,
        *,
        planner: QueryPlanner | None = None,
        event_sink: WorkflowEventSink | None = None,
        agent_timeout_seconds: float = MAX_AGENT_SECONDS,
        workflow_timeout_seconds: float = MAX_WORKFLOW_SECONDS,
    ) -> None:
        if not 0 < agent_timeout_seconds <= MAX_AGENT_SECONDS:
            raise ValueError("Agent timeout must be within the bounded limit")
        if not 0 < workflow_timeout_seconds <= MAX_WORKFLOW_SECONDS:
            raise ValueError("Workflow timeout must be within the bounded limit")
        self.agents = {agent.name: agent for agent in agents}
        self.synthesizer = synthesizer
        self.planner = planner or QueryPlanner()
        self.event_sink = event_sink
        self.agent_timeout_seconds = agent_timeout_seconds
        self.workflow_timeout_seconds = workflow_timeout_seconds
        from agents.workflow_graph import compile_workflow

        self._graph = compile_workflow(self)

    async def run(self, context: QueryContext) -> OrchestrationResult:
        from agents.workflow_graph import run_workflow

        return await run_workflow(self, context)

    def _workflow_task(
        self,
        index: int,
        agent_name: str,
        context: QueryContext,
        *,
        child_agent_names: tuple[str, ...] = (),
    ) -> WorkflowTask:
        child_agents = (
            child_agent_names
            if agent_name == RiskPolicyAnalystAgent.name
            else ()
        )
        objectives = {
            DocumentRetrievalAgent.name: (
                "Retrieve approved, relevant document evidence."
            ),
            PortfolioMarketAnalystAgent.name: (
                "Analyze only the explicitly authorized structured-data scope."
            ),
            RiskPolicyAnalystAgent.name: (
                "Coordinate risk checks and flag records requiring human review."
            ),
        }
        return WorkflowTask(
            task_id=f"task-{index}",
            manager_agent=self.name,
            agent_name=agent_name,
            objective=objectives.get(
                agent_name, "Complete the assigned bounded analysis."
            ),
            child_agents=child_agents,
        )

    async def _run_specialist(
        self, agent: SpecialistAgent, context: QueryContext
    ) -> SpecialistResult:
        started_at = time.perf_counter()
        await self._emit("agent_started", agent.name, {})
        try:
            with observation(
                name=f"specialist:{agent.name}",
                as_type="agent",
                input={"content_captured": False},
                metadata={
                    "query_id": context.query_id,
                    "portfolio_id": context.portfolio_id,
                    "has_task_objective": context.task_objective is not None,
                },
            ) as span:
                result = await asyncio.wait_for(
                    agent.run(context), timeout=self.agent_timeout_seconds
                )
            if result.agent_name != agent.name:
                raise ControlPlaneError("Specialist identity did not match its contract.")
            evidence_ids: set[str] = set()
            for item in result.evidence:
                if item.evidence_id in evidence_ids:
                    raise ControlPlaneError("Specialist returned duplicate evidence IDs.")
                evidence_ids.add(item.evidence_id)
                if not all(
                    value.strip()
                    for value in (
                        item.citation.source_id,
                        item.citation.source_title,
                        item.citation.evidence_type,
                        item.content,
                    )
                ):
                    raise ControlPlaneError("Specialist evidence provenance was incomplete.")
            await self._emit(
                "agent_completed",
                agent.name,
                {
                    "evidence_count": len(result.evidence),
                    "data_gap_count": len(result.data_gaps),
                    "evidence_types": sorted(
                        {item.citation.evidence_type for item in result.evidence}
                    ),
                    "duration_seconds": round(time.perf_counter() - started_at, 4),
                },
            )
            if span is not None:
                span.update(
                    output={
                        "evidence_count": len(result.evidence),
                        "data_gap_count": len(result.data_gaps),
                        "warning_count": len(result.warnings),
                        "requires_human_review": result.requires_human_review,
                        "evidence_types": sorted(
                            {item.citation.evidence_type for item in result.evidence}
                        ),
                        "duration_seconds": round(time.perf_counter() - started_at, 4),
                    }
                )
            return result
        except TimeoutError as exc:
            await self._emit("agent_timed_out", agent.name, {})
            raise ControlPlaneError(f"{agent.name} timed out.") from exc
        except Exception as exc:
            await self._emit("agent_failed", agent.name, {})
            cause_types: list[str] = []
            cause: BaseException | None = exc.__cause__ or exc.__context__
            while cause is not None and len(cause_types) < 5:
                cause_types.append(type(cause).__name__)
                cause = cause.__cause__ or cause.__context__
            logger.error(
                "Specialist execution raised an exception",
                extra={
                    "query_id": context.query_id,
                    "agent_name": agent.name,
                    "error_type": type(exc).__name__,
                    "cause_types": cause_types,
                },
            )
            raise ControlPlaneError(f"{agent.name} failed.") from exc

    async def _synthesize(
        self,
        context: QueryContext,
        evidence: tuple[AgentEvidence, ...],
        *,
        allow_correction: bool = True,
        workflow_state: SynthesisCorrectionState | None = None,
    ) -> SynthesisResult:
        def validate_result(result: SynthesisResult) -> None:
            allowed = {item.evidence_id for item in evidence}
            nested_ids = {
                citation.source_id
                for item in (
                    *result.key_findings,
                    *result.metrics,
                    *result.risks_and_considerations,
                )
                for citation in item.citations
            }
            failures: list[str] = []
            if result.question != context.question:
                failures.append("Synthesis changed the original question.")
            if not result.executive_summary.strip():
                failures.append("Executive summary was empty.")
            if not result.answer.strip():
                failures.append("Detailed answer was empty.")
            if not result.citation_ids:
                failures.append("Synthesis returned no citations.")
            invalid_ids = set(result.citation_ids) - allowed
            if invalid_ids:
                failures.append("Citation IDs were not present in retrieved evidence.")
            if not nested_ids.issubset(set(result.citation_ids)):
                failures.append("A finding, metric, or risk cited an ID omitted from the main citation list.")
            if failures:
                if workflow_state is not None:
                    workflow_state.review_context.setdefault(
                        "initial_answer", result.model_dump(mode="json")
                    )
                    workflow_state.review_context.setdefault(
                        "validation_errors", []
                    ).extend(failures)
                    citation_errors = [
                        failure for failure in failures if "citation" in failure.lower()
                    ]
                    workflow_state.review_context.setdefault(
                        "citation_validation_errors", []
                    ).extend(citation_errors)
                    workflow_state.review_context["failed_verification_criteria"] = failures
                raise ControlPlaneError(" ".join(failures))

        try:
            result = await asyncio.wait_for(
                self.synthesizer.synthesize(context, evidence),
                timeout=MAX_SYNTHESIS_SECONDS,
            )
            validate_result(result)
            return result
        except (SynthesisTimeoutError, TimeoutError) as exc:
            if evidence:
                logger.warning(
                    "Synthesis timed out; returning cited source excerpts",
                    extra={
                        "query_id": context.query_id,
                        "evidence_count": len(evidence),
                    },
                )
                with observation(
                    name="extractive-synthesis-fallback",
                    as_type="chain",
                    input={"evidence_count": len(evidence), "content_captured": False},
                    metadata={"query_id": context.query_id, "reason": "synthesis_timeout"},
                ) as span:
                    fallback = _extractive_synthesis_fallback(context, evidence)
                    if span is not None:
                        span.update(
                            output={
                                "status": fallback.status,
                                "citation_count": len(fallback.citation_ids),
                                "content_captured": False,
                            }
                        )
                return fallback
            raise ControlPlaneError(
                "Synthesis timed out and no evidence was available for a safe fallback."
            ) from exc
        except ControlPlaneError as first_error:
            if not allow_correction:
                raise ControlPlaneError(
                    "Synthesis failed after the workflow correction budget was used."
                ) from first_error
            first_error = (
                first_error
                if isinstance(first_error, ControlPlaneError)
                else ControlPlaneError("Response synthesis timed out.")
            )
            if workflow_state is not None:
                workflow_state.correction_used = True
                workflow_state.correction_target = "response synthesis"
                workflow_state.review_context["correction_explanation"] = str(first_error)
            await self._emit(
                "bounded_reflection",
                self.name,
                {
                    "attempt": 1,
                    "reason": "Synthesis failed response or citation validation.",
                },
            )
            try:
                result = await asyncio.wait_for(
                    self.synthesizer.synthesize(
                        context, evidence, correction=str(first_error)
                    ),
                    timeout=MAX_SYNTHESIS_SECONDS,
                )
            except (SynthesisTimeoutError, TimeoutError):
                return _extractive_synthesis_fallback(context, evidence)
            except ControlPlaneError as second_error:
                if workflow_state is not None:
                    workflow_state.review_context.setdefault(
                        "validation_errors", []
                    ).append(str(second_error))
                raise ControlPlaneError(
                    "Synthesis remained invalid after one correction attempt."
                ) from second_error
            try:
                validate_result(result)
            except ControlPlaneError:
                if workflow_state is not None:
                    workflow_state.review_context["corrected_answer"] = result.model_dump(mode="json")
                raise ControlPlaneError(
                    "Synthesis remained invalid after one correction attempt."
                ) from first_error
            if workflow_state is not None:
                workflow_state.review_context["corrected_answer"] = result.model_dump(mode="json")
            return result

    async def _emit(
        self, event_type: str, agent_name: str | None, details: dict[str, Any]
    ) -> None:
        trace_fields = {
            key: value
            for key, value in details.items()
            if key
            in {
                "intent",
                "route_name",
                "routing_confidence",
                "decision_reason",
                "routing_latency_seconds",
                "specialists",
                "tasks",
                "task_id",
                "manager_agent",
                "agent_name",
                "attempt",
                "accepted",
                "reason",
                "scope_unchanged",
                "from",
                "to",
                "correction_budget",
                "correction_mode",
                "delegated_agents",
                "evidence_count",
                "data_gap_count",
                "status",
                "citation_count",
                "route",
                "specialist_count",
                "evidence_types",
                "duration_seconds",
            }
        }
        with observation(
            name=f"workflow-{event_type}",
            as_type="span",
            input={"content_captured": False},
            metadata={
                "event_type": event_type,
                "agent_name": agent_name or self.name,
                **(
                    {"query_id": details["query_id"]}
                    if details.get("query_id") is not None
                    else {}
                ),
            },
        ) as trace:
            if trace is not None:
                trace.update(
                    output={"event_type": event_type, **trace_fields},
                    metadata={"event_type": event_type},
                )
        logger.info(
            "Multi-agent workflow event",
            extra={
                "workflow_event": event_type,
                "agent_name": agent_name or self.name,
                "evidence_count": details.get("evidence_count"),
                "data_gap_count": details.get("data_gap_count"),
                "intent": details.get("intent"),
                "specialists": details.get("specialists"),
                **{
                    key: value
                    for key, value in trace_fields.items()
                    if key in {
                        "from",
                        "to",
                        "task_id",
                        "attempt",
                        "accepted",
                        "correction_mode",
                        "scope_unchanged",
                        "route",
                    }
                },
            },
        )
        if self.event_sink is not None:
            await self.event_sink(event_type, agent_name, details)

    @staticmethod
    def _escalate(
        reason: str,
        *,
        evidence: tuple[AgentEvidence, ...] = (),
        attempted: list[str] | tuple[str, ...] = (),
        data_gaps: list[str] | tuple[str, ...] = (),
        review_context: dict[str, Any] | None = None,
    ) -> OrchestrationResult:
        handoff = tuple(
            HandoffEvidence(
                source_id=item.citation.source_id,
                source_title=item.citation.source_title,
                source_version=item.citation.source_version,
                excerpt=item.citation.excerpt,
                page_number=item.citation.page_number,
                record_reference=item.citation.record_reference,
            )
            for item in evidence
        )
        packet = EscalationPacket(
            reason=reason,
            evidence=handoff,
            attempted_steps=tuple(attempted),
            data_gaps=tuple(data_gaps),
            requested_review=(
                "Review the evidence, data limitations, and requested analysis; "
                "provide human guidance without authorizing a trade or portfolio change."
            ),
            review_context=review_context or {},
        )
        return OrchestrationResult(
            status=QueryStatus.ESCALATED,
            limitations=("The result requires human review.",),
            escalation=packet,
        )


def _structured_evidence(
    record_reference: str,
    title: str,
    record: dict[str, Any],
) -> AgentEvidence:
    safe_record = {
        key: value.isoformat() if isinstance(value, date) else value
        for key, value in record.items()
        if key not in {"portfolio_id"}
    }
    excerpt = json.dumps(safe_record, default=str, sort_keys=True)
    return AgentEvidence(
        evidence_id=record_reference,
        citation=Citation(
            source_id="friis-finance-dataset",
            source_title=title,
            evidence_type="structured_data",
            excerpt=excerpt[:MAX_EVIDENCE_CHARS],
            record_reference=record_reference,
        ),
        content=excerpt[:MAX_EVIDENCE_CHARS],
    )
