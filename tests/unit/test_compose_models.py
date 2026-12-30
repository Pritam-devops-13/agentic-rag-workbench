"""The compose files let a model be added by editing .env alone."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

DOCKER = Path(__file__).resolve().parents[2] / "docker"


def load(name: str) -> dict:
    return yaml.safe_load((DOCKER / name).read_text())


def test_every_api_container_gets_the_gateway_list_and_a_blank_means_follow_it() -> None:
    api = load("docker-compose.mlflow.yml")["x-api-environment"]

    assert (
        api["LLM_GATEWAY_ENDPOINTS"] == "${LLM_GATEWAY_ENDPOINTS:-[]}"
    )  # names of key variables, never keys
    assert api["LLM_ENDPOINTS"] == "${LLM_ENDPOINTS:-}" and api["LLM_MODEL"] == "${LLM_MODEL:-}"


def test_the_workers_follow_the_same_rule_as_the_api() -> None:
    workers = load("docker-compose.messaging.yml")["x-worker-environment"]

    assert workers["LLM_GATEWAY_ENDPOINTS"] == "${LLM_GATEWAY_ENDPOINTS:-[]}"
    assert (
        workers["LLM_ENDPOINTS"] == "${LLM_ENDPOINTS:-}"
        and workers["LLM_MODEL"] == "${LLM_MODEL:-}"
    )


def test_only_the_init_step_gets_the_provider_keys_and_the_usual_providers_are_listed() -> None:
    services = load("docker-compose.mlflow.yml")["services"]
    keys = {"OPENAI_API_KEY", "ANTHROPIC_API_KEY", "AZURE_OPENAI_API_KEY", "GEMINI_API_KEY", "MISTRAL_API_KEY", "COHERE_API_KEY",
            "TOGETHER_API_KEY", "GROQ_API_KEY", "DEEPSEEK_API_KEY", "XAI_API_KEY", "OPENROUTER_API_KEY", "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"}  # fmt: skip

    assert keys <= set(
        services["app-init"]["environment"]
    )  # adding a model for one of these is an edit to .env alone
    for name, service in services.items():
        if name != "app-init":
            assert not keys & set(service.get("environment") or {}), (
                f"{name} must not receive a provider key"
            )
    assert not keys & set(load("docker-compose.mlflow.yml")["x-api-environment"])
