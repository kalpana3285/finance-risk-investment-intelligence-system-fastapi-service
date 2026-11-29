"""Run a Langfuse-hosted golden dataset through the complete FRIIS query API."""

from __future__ import annotations

import argparse
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from openai import AsyncAzureOpenAI

from evaluation.langfuse.client import create_langfuse_client, fetch_hosted_dataset
from evaluation.langfuse.config import ExperimentConfig
from evaluation.langfuse.evaluators import (
    create_llm_judge_evaluator,
    deterministic_evaluator,
)
from evaluation.langfuse.task import create_task
from prompts.catalog import get_prompt

logger = logging.getLogger("friis.langfuse_experiment")


def run_hosted_experiment(
    config: ExperimentConfig,
    *,
    skip_judge: bool = False,
    report_path: Path | None = None,
) -> dict[str, Any]:
    """Fetch hosted items, run the API task and return a content-safe summary."""
    langfuse = create_langfuse_client(config)
    judge_client = None
    try:
        dataset = fetch_hosted_dataset(langfuse, config.dataset_name)
        evaluator_prompt = get_prompt("finance-rag-evaluator") if not skip_judge else None
        evaluator_list = [deterministic_evaluator]
        if not skip_judge:
            judge_client = AsyncAzureOpenAI(
                azure_endpoint=config.azure_endpoint,
                api_key=config.azure_api_key,
                api_version=config.azure_api_version,
                timeout=min(config.timeout_seconds, 30.0),
                max_retries=2,
            )
            evaluator_list.append(
                create_llm_judge_evaluator(judge_client, config.judge_deployment or "")
            )

        with httpx.Client() as api_client:
            task = create_task(config, api_client)
            run = dataset.run_experiment(
                name=config.experiment_name,
                description=(
                    "Runs each hosted FRIIS golden case through the authenticated "
                    "query API and scores the resulting answer."
                ),
                task=task,
                evaluators=evaluator_list,
                max_concurrency=config.concurrency,
                metadata={
                    "application": "FRIIS",
                    "workflow": "POST /api/v1/queries → poll GET /api/v1/queries/{query_id}",
                    "dataset_name": config.dataset_name,
                    "api_origin": config.api_url,
                    "judge_enabled": str(not skip_judge).lower(),
                    "judge_deployment": config.judge_deployment if not skip_judge else None,
                    "evaluator_prompt_name": evaluator_prompt.get("name") if evaluator_prompt else None,
                    "evaluator_prompt_version": evaluator_prompt.get("version") if evaluator_prompt else None,
                    "run_started_at": datetime.now(UTC).isoformat(),
                    "context_precision": "unavailable: raw retrieved chunks are not exposed by API",
                },
            )
        outputs = [
            getattr(item_result, "output", None)
            for item_result in getattr(run, "item_results", [])
        ]
        statuses = [
            output.get("status", "unknown")
            for output in outputs
            if isinstance(output, dict)
        ]
        summary = {
            "dataset_name": config.dataset_name,
            "experiment_name": getattr(run, "run_name", config.experiment_name),
            "experiment_id": getattr(run, "experiment_id", None),
            "experiment_url": getattr(run, "experiment_url", None),
            "model_version": config.judge_deployment if not skip_judge else None,
            "prompt_version": evaluator_prompt.get("version") if evaluator_prompt else None,
            "item_count": len(dataset.items),
            "results_count": len(outputs),
            "completed": sum(status in {"completed", "needs_clarification", "escalated"} for status in statuses),
            "task_errors": sum(status == "task_error" for status in statuses),
            "api_failed": sum(status == "failed" for status in statuses),
            "evaluator_failures": sum(
                any(getattr(score, "name", "") == "judge_evaluation_status" and getattr(score, "value", "") == "failed" for score in getattr(item_result, "evaluations", []))
                for item_result in getattr(run, "item_results", [])
            ),
            "skip_judge": skip_judge,
        }
        if report_path:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        return summary
    finally:
        if judge_client is not None:
            import asyncio

            asyncio.run(judge_client.close())
        langfuse.flush()
        langfuse.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run a Langfuse-hosted dataset through the authenticated FRIIS query API."
    )
    parser.add_argument("--dataset-name", help="Hosted Langfuse dataset name.")
    parser.add_argument("--experiment-name", help="Langfuse experiment display name.")
    parser.add_argument("--api-url", help="Override FRIIS_EVALUATION_API_URL.")
    parser.add_argument("--timeout-seconds", type=float, help="Per-item end-to-end timeout.")
    parser.add_argument("--concurrency", type=int, help="API task concurrency; defaults to 1 for API rate limits.")
    parser.add_argument("--skip-judge", action="store_true", help="Run deterministic checks only.")
    parser.add_argument("--report", type=Path, help="Write a content-safe JSON run summary.")
    args = parser.parse_args()
    overrides = {
        "dataset_name": args.dataset_name,
        "experiment_name": args.experiment_name,
        "api_url": args.api_url,
        "timeout_seconds": args.timeout_seconds,
        "concurrency": args.concurrency,
    }
    config = ExperimentConfig.from_environment(
        require_judge=not args.skip_judge,
        overrides=overrides,
    )
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    summary = run_hosted_experiment(config, skip_judge=args.skip_judge, report_path=args.report)
    print(json.dumps(summary, indent=2))
    if summary["results_count"] != summary["item_count"] or summary["task_errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

