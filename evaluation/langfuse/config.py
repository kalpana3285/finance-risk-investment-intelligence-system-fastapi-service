"""Configuration for a hosted Langfuse dataset run against the FRIIS API."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

DEFAULT_DATASET_NAME = "friis-golden-evaluation-v1.1.0"
DEFAULT_EXPERIMENT_NAME = "FRIIS hosted golden dataset"


@dataclass(frozen=True)
class ExperimentConfig:
    langfuse_public_key: str
    langfuse_secret_key: str
    langfuse_host: str
    dataset_name: str
    experiment_name: str
    api_url: str
    api_token: str
    timeout_seconds: float = 180.0
    poll_interval_seconds: float = 1.0
    concurrency: int = 1
    retries: int = 3
    submission_interval_seconds: float = 6.0
    azure_endpoint: str | None = None
    azure_api_key: str | None = None
    azure_api_version: str | None = None
    judge_deployment: str | None = None

    @classmethod
    def from_environment(
        cls,
        *,
        require_judge: bool = True,
        require_api_token: bool = True,
        overrides: dict[str, object] | None = None,
    ) -> ExperimentConfig:
        project_root = Path(__file__).resolve().parents[2]
        load_dotenv(project_root / ".env", override=False)
        values: dict[str, object] = {
            "langfuse_public_key": os.getenv("LANGFUSE_PUBLIC_KEY"),
            "langfuse_secret_key": os.getenv("LANGFUSE_SECRET_KEY"),
            "langfuse_host": os.getenv("LANGFUSE_HOST")
            or os.getenv("LANGFUSE_BASE_URL")
            or "https://cloud.langfuse.com",
            "dataset_name": os.getenv("LANGFUSE_DATASET_NAME", DEFAULT_DATASET_NAME),
            "experiment_name": os.getenv(
                "LANGFUSE_EXPERIMENT_NAME", DEFAULT_EXPERIMENT_NAME
            ),
            "api_url": os.getenv(
                "FRIIS_EVALUATION_API_URL", "http://127.0.0.1:8000"
            ),
            "api_token": os.getenv("FRIIS_EVALUATION_TOKEN") or "",
            "timeout_seconds": float(
                os.getenv("FRIIS_EVALUATION_TIMEOUT_SECONDS", "180")
            ),
            "poll_interval_seconds": float(
                os.getenv("FRIIS_EVALUATION_POLL_INTERVAL_SECONDS", "1")
            ),
            "concurrency": int(os.getenv("FRIIS_EVALUATION_CONCURRENCY", "1")),
            "retries": int(os.getenv("FRIIS_EVALUATION_RETRIES", "3")),
            "submission_interval_seconds": float(
                os.getenv("FRIIS_EVALUATION_SUBMISSION_INTERVAL_SECONDS", "6")
            ),
            "azure_endpoint": os.getenv("AZURE_OPENAI_ENDPOINT"),
            "azure_api_key": os.getenv("AZURE_OPENAI_API_KEY"),
            "azure_api_version": os.getenv("AZURE_OPENAI_API_VERSION"),
            "judge_deployment": os.getenv("AZURE_OPENAI_JUDGE_DEPLOYMENT")
            or os.getenv("AZURE_OPENAI_LLM_DEPLOYMENT"),
        }
        if overrides:
            values.update({key: value for key, value in overrides.items() if value is not None})

        required = ["langfuse_public_key", "langfuse_secret_key", "dataset_name"]
        if require_api_token:
            required.append("api_token")
        if require_judge:
            required.extend(
                ["azure_endpoint", "azure_api_key", "azure_api_version", "judge_deployment"]
            )
        missing = [name for name in required if not values.get(name)]
        if missing:
            env_names = {
                "langfuse_public_key": "LANGFUSE_PUBLIC_KEY",
                "langfuse_secret_key": "LANGFUSE_SECRET_KEY",
                "dataset_name": "LANGFUSE_DATASET_NAME",
                "api_token": "FRIIS_EVALUATION_TOKEN",
                "azure_endpoint": "AZURE_OPENAI_ENDPOINT",
                "azure_api_key": "AZURE_OPENAI_API_KEY",
                "azure_api_version": "AZURE_OPENAI_API_VERSION",
                "judge_deployment": "AZURE_OPENAI_JUDGE_DEPLOYMENT or AZURE_OPENAI_LLM_DEPLOYMENT",
            }
            raise RuntimeError(
                "Missing experiment configuration: "
                + ", ".join(env_names.get(name, name) for name in missing)
            )
        config = cls(**values)
        if not config.api_url.startswith(("http://", "https://")):
            raise ValueError("FRIIS_EVALUATION_API_URL must be an HTTP(S) origin")
        if (
            config.timeout_seconds <= 0
            or config.poll_interval_seconds <= 0
            or config.submission_interval_seconds < 0
        ):
            raise ValueError("Timeout and poll interval must be positive; submission interval must be non-negative")
        if config.concurrency < 1 or config.retries < 0:
            raise ValueError("Concurrency must be positive and retries non-negative")
        return config

