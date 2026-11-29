"""Deterministic and managed-prompt evaluators for hosted FRIIS runs."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from langfuse import Evaluation
from pydantic import BaseModel, ConfigDict, Field

TERMINAL_SUCCESS_STATUSES = {"completed", "needs_clarification", "escalated"}
_DOC_REF = re.compile(r"^\s*(project-pdf-\d+|project[\s-]+blueprint)\s*§\s*(.+)$", re.IGNORECASE)
_TABLES = (
    "portfolio_holdings",
    "asset_risk_logs",
    "investment_decisions",
    "market_indicators",
    "portfolios",
)


class EvaluatorSummary(BaseModel):
    """Validated shape used to normalize the project judge result."""

    model_config = ConfigDict(extra="forbid")

    correctness: float = Field(ge=0, le=1)
    faithfulness: float = Field(ge=0, le=1)
    answer_relevance: float = Field(ge=0, le=1)
    usefulness: float = Field(ge=0, le=1)
    risk_classification: str


def deterministic_evaluator(*, input: Any, output: Any, expected_output: Any = None, **_: Any) -> list[Evaluation]:
    result = output if isinstance(output, Mapping) else {}
    expected = expected_output if isinstance(expected_output, Mapping) else {}
    scores: list[Evaluation] = [
        Evaluation(
            name="friis_api_success",
            value=float(result.get("status") in TERMINAL_SUCCESS_STATUSES),
            comment=f"FRIIS terminal status: {result.get('status', 'missing')}.",
        )
    ]
    scores.append(
        Evaluation(
            name="route_accuracy_status",
            value="unavailable_executed_route_not_exposed",
            data_type="CATEGORICAL",
            comment="Expected route is labeled in the dataset, but QueryResponse does not expose the executed route.",
        )
    )
    expected_escalation = expected.get("expected_escalation")
    if isinstance(expected_escalation, bool):
        actual_escalation = result.get("status") == "escalated"
        scores.append(
            Evaluation(
                name="escalation_accuracy",
                value=float(actual_escalation == expected_escalation),
                comment=f"Expected escalation={expected_escalation}; actual={actual_escalation}.",
            )
        )

    required = expected.get("required_evidence")
    citations = result.get("citations") or []
    if isinstance(required, list) and required:
        matched, total = citation_evidence_counts(required, citations)
        scores.append(
            Evaluation(
                name="citation_accuracy",
                value=matched / total if total else 0.0,
                comment=f"Matched {matched} of {total} expected evidence references using returned citations.",
            )
        )
    else:
        scores.append(
            Evaluation(
                name="citation_accuracy_status",
                value="unavailable_expected_evidence_missing",
                data_type="CATEGORICAL",
                comment="No required_evidence list was provided by the hosted item.",
            )
        )

    latency = result.get("latency_seconds")
    if isinstance(latency, (int, float)):
        scores.extend(
            [
                Evaluation(
                    name="latency_seconds",
                    value=float(latency),
                    comment="Submit-to-terminal-poll wall time; includes queue wait and API workflow.",
                ),
                Evaluation(
                    name="latency_within_2s",
                    value=float(latency <= 2.0),
                    comment="Reference target only; it is not a production acceptance SLO.",
                ),
            ]
        )
    else:
        scores.append(
            Evaluation(
                name="latency_status",
                value="unavailable_task_failed",
                data_type="CATEGORICAL",
            )
        )

    scores.append(
        Evaluation(
            name="context_precision_status",
            value="unavailable_raw_retrieval_context_not_exposed",
            data_type="CATEGORICAL",
            comment=(result.get("retrieval_information_limitation") or "Raw retrieved chunks are not exposed by the query API."),
        )
    )
    return scores


def citation_evidence_counts(requirements: Sequence[str], citations: Sequence[Any]) -> tuple[int, int]:
    parsed = [_parse_evidence_target(value) for value in requirements]
    targets: list[tuple[str, str, str | None]] = []
    for target in parsed:
        if target is None:
            continue
        if target[0] == "records":
            targets.extend(
                ("record", target[1], row_id)
                for row_id in (target[2] or "").split(",")
                if row_id
            )
        else:
            targets.append(target)
    matched = sum(any(_citation_matches(target, citation) for citation in citations if isinstance(citation, Mapping)) for target in targets)
    return matched, len(targets)


def _parse_evidence_target(value: Any) -> tuple[str, str, str | None] | None:
    if not isinstance(value, str):
        return None
    doc = _DOC_REF.match(value)
    if doc:
        section = _normalize(doc.group(2))
        section = re.sub(r"^\d+\s+", "", section)
        return "document", _normalize(doc.group(1)), section
    normalized = _normalize(value)
    table = next(
        (
            name
            for name in _TABLES
            if re.search(rf"\b{re.escape(_normalize(name))}\b", normalized)
        ),
        None,
    )
    if not table:
        return None
    row_match = re.search(r"\brows?\s+([\d\s,and]+)", normalized)
    if row_match:
        ids = re.findall(r"\d+", row_match.group(1))
        return "records", table, ",".join(ids)
    return "table", table, None


def _citation_matches(target: tuple[str, str, str | None], citation: Mapping[str, Any]) -> bool:
    kind, value, extra = target
    record_ref = str(citation.get("record_reference") or "").casefold()
    if kind == "record":
        return record_ref == f"{value}:{extra}"
    if kind == "table":
        return record_ref.startswith(f"{value}:")
    source_id = _normalize(str(citation.get("source_id") or ""))
    source_title = _normalize(str(citation.get("source_title") or ""))
    if value not in {source_id, source_title} and value not in source_title:
        return False
    if not extra:
        return True
    section_text = _normalize(str(citation.get("section") or citation.get("excerpt") or ""))
    return all(token in section_text.split() for token in extra.split())


def _normalize(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


def create_llm_judge_evaluator(judge_client: Any, deployment: str, judge_case_fn: Any = None):
    """Build an async evaluator reusing the repository's managed judge prompt/schema."""

    async def evaluator(*, input: Any, output: Any, expected_output: Any = None, **_: Any) -> list[Evaluation]:
        result = output if isinstance(output, Mapping) else {}
        expected = expected_output if isinstance(expected_output, Mapping) else {}
        if result.get("status") != "completed" or not result.get("generated_answer"):
            return [
                Evaluation(
                    name="judge_evaluation_status",
                    value="skipped_no_terminal_answer",
                    data_type="CATEGORICAL",
                    comment="API/task failures are recorded separately from evaluator failures.",
                )
            ]
        if not expected:
            return [
                Evaluation(
                    name="judge_evaluation_status",
                    value="skipped_expected_output_missing",
                    data_type="CATEGORICAL",
                )
            ]

        try:
            active_judge_case = judge_case_fn
            if active_judge_case is None:
                from evaluation.slo_evaluation import judge_case

                active_judge_case = judge_case

            input_data = input if isinstance(input, Mapping) else {"question": input}
            case = {
                "id": str(result.get("item_id", "hosted-item")),
                "question": input_data.get("question") or result.get("question", ""),
                "answer_rubric": expected.get("answer_rubric", ""),
                "required_evidence": expected.get("required_evidence", []),
                "expected_result": expected.get("expected_result"),
                "expected_risk_class": expected.get("expected_risk_class", "not_applicable"),
            }
            api_result = {
                "status": result.get("status"),
                "answer": result.get("generated_answer"),
                "citations": result.get("citations", []),
            }
            scores = await active_judge_case(
                judge_client,
                deployment=deployment,
                case=case,
                result=api_result,
            )
            validated = EvaluatorSummary(
                correctness=scores.correctness,
                faithfulness=scores.faithfulness,
                answer_relevance=scores.answer_relevance,
                usefulness=scores.usefulness,
                risk_classification=scores.risk_classification,
            )
            citation_evidence_present = any(
                isinstance(citation, Mapping)
                and any(citation.get(key) for key in ("excerpt", "section", "page_number", "record_reference"))
                for citation in result.get("citations", [])
            )
            faithfulness = validated.faithfulness if citation_evidence_present else 0.0
            scores_to_return = [
                Evaluation(name="correctness", value=validated.correctness, comment="Managed FRIIS rubric judge; uses only this item's expected rubric/result and API evidence."),
                Evaluation(name="faithfulness", value=faithfulness, comment="Scored against returned cited excerpts only; forced to 0 when the API returns no evidence metadata."),
                Evaluation(name="answer_relevance", value=validated.answer_relevance, comment="Managed FRIIS rubric judge."),
                Evaluation(name="usefulness", value=validated.usefulness, comment="Managed FRIIS rubric judge; reuses the existing JudgeScores schema."),
                Evaluation(name="unsupported_claims_score", value=1.0 - faithfulness, comment="Derived proxy (1 − faithfulness), not an independent claim count."),
                Evaluation(name="context_precision_status", value="unavailable_raw_retrieval_context_not_exposed", data_type="CATEGORICAL", comment="The API does not expose all retrieved chunks, so precision over the full retrieval set cannot be measured."),
            ]
            expected_risk = expected.get("expected_risk_class")
            if isinstance(expected_risk, str):
                scores_to_return.append(
                    Evaluation(
                        name="risk_classification_accuracy",
                        value=float(validated.risk_classification == expected_risk),
                        comment="Exact comparison between managed judge output and hosted expected risk label.",
                    )
                )
            scores_to_return.append(
                Evaluation(name="judge_evaluation_status", value="completed", data_type="CATEGORICAL", comment=f"Judge deployment: {deployment}; predicted risk class: {validated.risk_classification}.")
            )
            return scores_to_return
        except Exception as exc:  # noqa: BLE001 - distinguish judge errors from FRIIS answer failures
            return [
                Evaluation(
                    name="judge_evaluation_status",
                    value="failed",
                    data_type="CATEGORICAL",
                    comment=f"Evaluator failed ({type(exc).__name__}); FRIIS task output is retained.",
                )
            ]

    return evaluator

