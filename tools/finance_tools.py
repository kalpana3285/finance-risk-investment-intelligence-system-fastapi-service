"""Tool-enabled data access for the finance agent.

These tools intentionally expose only read-only database queries so the model can
fetch approved portfolio, risk, and market data without mutating the system.
"""

from __future__ import annotations

import json
import contextvars
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import wraps
from typing import Annotated, Any

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.engine import Engine

from services.database import (
    asset_risk_logs,
    document_chunks,
    document_versions,
    market_indicators,
    portfolio_holdings,
    portfolios,
    source_documents,
)
from services.langfuse_tracing import observation

try:
    from langchain_core.tools import tool
except ImportError:  # pragma: no cover - exercised when langchain is absent.
    def tool(*_args: Any, **_kwargs: Any):
        def decorator(func: Any) -> Any:
            return func

        return decorator


_TOOL_ENGINE: Engine | None = None
MAX_TOOL_CALLS_PER_REQUEST = 4


class ToolCallLimitExceeded(RuntimeError):
    """Raised when a tool agent reaches its per-request execution budget."""


@dataclass
class ToolCallBudget:
    maximum: int = MAX_TOOL_CALLS_PER_REQUEST
    calls: int = 0
    budget_exceeded: bool = False
    tool_names: list[str] = field(default_factory=list)

    def consume(self, tool_name: str) -> None:
        if self.calls >= self.maximum:
            self.budget_exceeded = True
            raise ToolCallLimitExceeded("The request reached its tool-call limit.")
        self.calls += 1
        self.tool_names.append(tool_name)


_ACTIVE_TOOL_BUDGET: contextvars.ContextVar[ToolCallBudget | None] = (
    contextvars.ContextVar("friis_tool_call_budget", default=None)
)


@contextmanager
def bounded_tool_calls(maximum: int = MAX_TOOL_CALLS_PER_REQUEST):
    """Set an execution budget inherited by tool calls in worker threads."""
    if not 1 <= maximum <= MAX_TOOL_CALLS_PER_REQUEST:
        raise ValueError(f"Tool-call maximum must be between 1 and {MAX_TOOL_CALLS_PER_REQUEST}")
    budget = ToolCallBudget(maximum=maximum)
    token = _ACTIVE_TOOL_BUDGET.set(budget)
    try:
        yield budget
    finally:
        _ACTIVE_TOOL_BUDGET.reset(token)


def configure_finance_tools(engine: Engine | None = None) -> list[Any]:
    """Register the current SQL engine for tool execution."""
    global _TOOL_ENGINE
    _TOOL_ENGINE = engine
    return [
        get_portfolio_summary,
        get_risk_snapshot,
        get_market_indicators,
        search_policy_documents,
    ]


def _require_engine() -> Engine:
    if _TOOL_ENGINE is None:
        raise RuntimeError("Finance tools are not configured with a database engine.")
    return _TOOL_ENGINE


def _set_tool_statement_timeout(connection: Any) -> None:
    """Bound read-query time on PostgreSQL while leaving SQLite fixtures portable."""
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql("SET LOCAL statement_timeout = 10000")


def _trace_tool(function: Any) -> Any:
    """Trace tool timing and outcome without capturing financial content."""

    @wraps(function)
    def wrapped(*args: Any, **kwargs: Any) -> str:
        started_at = time.perf_counter()
        with observation(
            name=f"finance-tool:{function.__name__}",
            as_type="tool",
            input={"content_captured": False},
            metadata={"tool_name": function.__name__},
        ) as span:
            try:
                budget = _ACTIVE_TOOL_BUDGET.get()
                if budget is not None:
                    budget.consume(function.__name__)
                result = function(*args, **kwargs)
            except Exception as exc:
                if span is not None:
                    span.update(
                        output={
                            "status": "failed",
                            "failure_category": type(exc).__name__,
                            "duration_seconds": round(time.perf_counter() - started_at, 4),
                        }
                    )
                raise
            if span is not None:
                span.update(
                    output={
                        "status": "completed",
                        "result_characters": len(result),
                        "duration_seconds": round(time.perf_counter() - started_at, 4),
                        "content_captured": False,
                    }
                )
            return result

    return wrapped


@tool
@_trace_tool
def get_portfolio_summary(portfolio_id: Annotated[int, Field(gt=0)]) -> str:
    """Return the portfolio summary plus top holding allocation details."""
    engine = _require_engine()
    with engine.connect() as connection:
        _set_tool_statement_timeout(connection)
        portfolio_row = connection.execute(
            select(portfolios).where(portfolios.c.portfolio_id == portfolio_id)
        ).mappings().first()
        if portfolio_row is None:
            return json.dumps({"error": "Portfolio not found."})
        holding_rows = connection.execute(
            select(portfolio_holdings)
            .where(portfolio_holdings.c.portfolio_id == portfolio_id)
            .order_by(portfolio_holdings.c.allocation_percentage.desc())
            .limit(10)
        ).mappings().all()

    holdings = [
        {
            "holding_id": row["holding_id"],
            "asset_name": row["asset_name"],
            "asset_type": row["asset_type"],
            "sector": row["sector"],
            "allocation_percentage": float(row["allocation_percentage"])
            if row["allocation_percentage"] is not None
            else None,
            "market_value": float(row["market_value"])
            if row["market_value"] is not None
            else None,
        }
        for row in holding_rows
    ]
    summary = {
        "portfolio_id": portfolio_row["portfolio_id"],
        "portfolio_name": portfolio_row["portfolio_name"],
        "portfolio_manager": portfolio_row["portfolio_manager"],
        "risk_category": portfolio_row["risk_category"],
        "benchmark_index": portfolio_row["benchmark_index"],
        "total_value": float(portfolio_row["total_value"])
        if portfolio_row["total_value"] is not None
        else None,
        "holding_count": len(holdings),
        "top_holdings": holdings,
    }
    return json.dumps(summary)


@tool
@_trace_tool
def get_risk_snapshot(
    portfolio_id: Annotated[int | None, Field(gt=0)] = None,
    asset_name: Annotated[str | None, Field(min_length=1, max_length=150)] = None,
    risk_level: Annotated[str | None, Field(min_length=1, max_length=50)] = None,
) -> str:
    """Return risk records filtered by portfolio or asset name, limited to read-only output."""
    engine = _require_engine()
    stmt = select(asset_risk_logs)
    if portfolio_id is not None:
        portfolio_assets = select(portfolio_holdings.c.asset_name).where(
            portfolio_holdings.c.portfolio_id == portfolio_id
        )
        stmt = stmt.where(asset_risk_logs.c.asset_name.in_(portfolio_assets))
    if asset_name:
        stmt = stmt.where(asset_risk_logs.c.asset_name == asset_name)
    if risk_level:
        stmt = stmt.where(asset_risk_logs.c.risk_level == risk_level)
    stmt = stmt.order_by(asset_risk_logs.c.assessment_date.desc(), asset_risk_logs.c.risk_id.desc()).limit(20)
    with engine.connect() as connection:
        _set_tool_statement_timeout(connection)
        rows = connection.execute(stmt).mappings().all()

    result = [
        {
            "risk_id": row["risk_id"],
            "asset_name": row["asset_name"],
            "risk_type": row["risk_type"],
            "risk_score": row["risk_score"],
            "risk_level": row["risk_level"],
            "risk_description": row["risk_description"],
            "assessment_date": str(row["assessment_date"])
            if row["assessment_date"] is not None
            else None,
            "escalation_flag": bool(row["escalation_flag"]),
        }
        for row in rows
    ]
    return json.dumps({"risk_records": result})


@tool
@_trace_tool
def get_market_indicators(
    region: Annotated[str | None, Field(min_length=1, max_length=100)] = None,
    limit: Annotated[int, Field(ge=1, le=20)] = 5,
) -> str:
    """Fetch tailored market indicators with optional region filters."""
    limit = min(max(limit, 1), 20)
    engine = _require_engine()
    stmt = select(market_indicators)
    if region:
        stmt = stmt.where(market_indicators.c.region == region)
    stmt = stmt.order_by(
        market_indicators.c.measurement_date.desc(),
        market_indicators.c.indicator_id.desc(),
    ).limit(limit)
    with engine.connect() as connection:
        _set_tool_statement_timeout(connection)
        rows = connection.execute(stmt).mappings().all()

    result = [
        {
            "indicator_id": row["indicator_id"],
            "indicator_name": row["indicator_name"],
            "region": row["region"],
            "indicator_value": float(row["indicator_value"])
            if row["indicator_value"] is not None
            else None,
            "measurement_date": str(row["measurement_date"])
            if row["measurement_date"] is not None
            else None,
            "trend_direction": row["trend_direction"],
        }
        for row in rows
    ]
    return json.dumps({"market_indicators": result})


@tool
@_trace_tool
def search_policy_documents(
    query: Annotated[str, Field(min_length=1, max_length=500)],
    limit: Annotated[int, Field(ge=1, le=10)] = 3,
) -> str:
    """Search approved policy and compliance documents using title and chunk text."""
    if not query.strip():
        return json.dumps({"error": "A search query is required."})
    limit = min(max(limit, 1), 10)
    engine = _require_engine()
    with engine.connect() as connection:
        _set_tool_statement_timeout(connection)
        rows = connection.execute(
            select(
                source_documents.c.source_key,
                source_documents.c.title,
                document_chunks.c.chunk_id,
                document_chunks.c.chunk_text,
                document_chunks.c.section_path,
            )
            .join(
                document_versions,
                document_versions.c.document_version_id == document_chunks.c.document_version_id,
            )
            .join(
                source_documents,
                source_documents.c.document_id == document_versions.c.document_id,
            )
            .where(
                source_documents.c.approved.is_(True),
                source_documents.c.enabled.is_(True),
                document_chunks.c.chunk_text.is_not(None),
            )
            .order_by(document_chunks.c.chunk_id)
            .limit(50)
        ).mappings().all()

    query_lower = query.lower()
    matches = []
    for row in rows:
        haystack = "\n".join(
            [
                str(row["title"] or ""),
                str(row["section_path"] or ""),
                str(row["chunk_text"] or ""),
            ]
        ).lower()
        if query_lower in haystack:
            matches.append(
                {
                    "source_key": row["source_key"],
                    "title": row["title"],
                    "chunk_id": row["chunk_id"],
                    "section_path": row["section_path"],
                    "excerpt": (row["chunk_text"] or "")[:400],
                }
            )
        if len(matches) >= limit:
            break

    return json.dumps({"matches": matches})
