"""Langfuse SDK 5 client construction and hosted dataset retrieval."""

from __future__ import annotations

from typing import Any

from langfuse import Langfuse

from evaluation.langfuse.config import ExperimentConfig


def create_langfuse_client(config: ExperimentConfig) -> Langfuse:
    return Langfuse(
        public_key=config.langfuse_public_key,
        secret_key=config.langfuse_secret_key,
        host=config.langfuse_host,
    )


def fetch_hosted_dataset(client: Langfuse, dataset_name: str) -> Any:
    """Fetch all hosted items through the installed Langfuse 5 SDK."""
    dataset = client.get_dataset(dataset_name, fetch_items_page_size=50)
    if not dataset.items:
        raise ValueError(f"Langfuse dataset {dataset_name!r} contains no items")
    return dataset

