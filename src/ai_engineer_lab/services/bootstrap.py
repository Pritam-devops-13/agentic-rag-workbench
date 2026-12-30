"""Idempotent local setup using existing schema owners and the MLflow 3.16 REST API."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from collections.abc import Callable, Mapping
from typing import Any

import httpx
from pydantic import ValidationError

from ai_engineer_lab.core.config import GatewayEndpoint, Settings, current_git_sha, get_settings

logger = logging.getLogger(__name__)


def initialize_database(settings: Settings) -> None:
    from ai_engineer_lab.api.schema_warmup import warm_up_schemas
    from ai_engineer_lab.authentication.repository import UserStore
    from ai_engineer_lab.persistence.hitl_ledger import postgres_hitl_ledger

    failed = warm_up_schemas()
    if failed:
        raise RuntimeError(
            f"Database initialization failed: {', '.join(failed)}. Check PostgreSQL logs."
        )
    asyncio.run(UserStore(settings).setup())
    with postgres_hitl_ledger(None, settings):
        logger.debug("HITL ledger schema ensured.")
    print("Database schemas ready.")


def gateway_endpoints(settings: Settings) -> list[GatewayEndpoint]:
    """The models to create in the gateway: ``LLM_GATEWAY_ENDPOINTS``, or the one Ollama endpoint of ``LLM_MODEL``."""
    if settings.llm_gateway_endpoints:
        return list(settings.llm_gateway_endpoints)
    return [
        GatewayEndpoint(
            name=settings.llm_model,
            provider="openai",  # Ollama speaks the OpenAI protocol
            model=settings.ollama_model,
            api_base=settings.ollama_base_url,
            secret_value={"api_key": "ollama"},
            connection="ollama",  # the name existing deployments already have
        )
    ]


def _same_url(a: object, b: object) -> bool:
    return str(a or "").rstrip("/") == str(b or "").rstrip("/")


def provision_gateway(settings: Settings, environ: Mapping[str, str] | None = None) -> None:
    """Create missing resources; refuse drift instead of replacing an operator's endpoint."""
    environ = os.environ if environ is None else environ
    headers = {"X-MLFLOW-WORKSPACE": settings.llm_gateway_workspace}
    specs = gateway_endpoints(settings)
    names = [spec.name for spec in specs]
    if len(set(names)) != len(names):
        raise RuntimeError("LLM_GATEWAY_ENDPOINTS names an endpoint more than once.")
    seen_resources: dict[str, tuple[str, str, dict[str, Any]]] = {}
    for spec in specs:
        signature = (spec.provider, spec.model, dict(spec.effective_auth_config))
        prior = seen_resources.get(spec.resource_name)
        if prior is not None and prior != signature:
            raise RuntimeError(
                f"LLM_GATEWAY_ENDPOINTS defines conflicting entries sharing connection {spec.resource_name!r}."
            )
        seen_resources[spec.resource_name] = signature
    with httpx.Client(base_url=settings.mlflow_tracking_uri, headers=headers, timeout=30) as client:

        def request(resource: str, action: str, payload: dict | None = None) -> dict:
            url = f"/api/3.0/mlflow/gateway/{resource}/{action}"
            response = client.get(url) if payload is None else client.post(url, json=payload)
            if not response.is_success:
                # Upstream bodies can contain credentials. Keep the diagnostic bounded.
                raise RuntimeError(
                    f"MLflow {resource}/{action} returned HTTP {response.status_code}. Check MLflow logs."
                )
            return response.json()

        for spec in specs:
            _provision_endpoint(request, spec, environ, tracing=settings.llm_gateway_tracing)
    print(
        "Gateway endpoints ready: "
        + ", ".join(f"{spec.name} ({spec.provider}: {spec.model})" for spec in specs)
        + "."
    )


def _ensure_gateway_secret(
    request: Callable[..., dict[str, Any]],
    spec: GatewayEndpoint,
    environ: Mapping[str, str],
) -> dict[str, Any]:
    name, secret_name = spec.name, spec.resource_name
    wanted = spec.effective_auth_config
    secrets = request("secrets", "list").get("secrets", [])
    secret = next((item for item in secrets if item["secret_name"] == secret_name), None)
    if secret is None:
        value = dict(spec.secret_value)
        for field, variable in spec.secret_env.items():
            if not environ.get(variable):
                raise RuntimeError(
                    f"Gateway endpoint {name} needs the environment variable {variable} (its {field}). "
                    "Set it in .env and name it under app-init in docker-compose.mlflow.yml."
                )
            value[field] = environ[variable]
        payload: dict[str, Any] = {
            "secret_name": secret_name,
            "secret_value": value,
            "provider": spec.provider,
        }
        if wanted:
            payload["auth_config"] = wanted
        return request("secrets", "create", payload)["secret"]
    existing = secret.get("auth_config") or {}
    if secret.get("provider", spec.provider) != spec.provider or any(
        not (_same_url(existing.get(k), v) if k == "api_base" else existing.get(k) == v)
        for k, v in wanted.items()
    ):
        raise RuntimeError(
            f"Existing connection {secret_name} is set up differently from the {name} entry. "
            "Update it in MLflow or choose a new endpoint name."
        )
    return secret


def _ensure_model_definition(
    request: Callable[..., dict[str, Any]],
    spec: GatewayEndpoint,
    secret: dict[str, Any],
) -> dict[str, Any]:
    name, secret_name = spec.name, spec.resource_name
    models = request("model-definitions", "list").get("model_definitions", [])
    model = next((item for item in models if item["name"] == secret_name), None)
    if model is None:
        return request(
            "model-definitions",
            "create",
            {
                "name": secret_name,
                "secret_id": secret["secret_id"],
                "provider": spec.provider,
                "model_name": spec.model,
            },
        )["model_definition"]
    if model["model_name"] != spec.model or model["secret_id"] != secret["secret_id"]:
        raise RuntimeError(
            f"Existing model definition {secret_name} differs from the {name} entry's model. "
            "Update it in MLflow or choose a new endpoint name."
        )
    return model


def _ensure_gateway_endpoint(
    request: Callable[..., dict[str, Any]],
    spec: GatewayEndpoint,
    endpoint: dict[str, Any] | None,
    model: dict[str, Any],
    *,
    tracing: bool,
) -> None:
    name = spec.name
    if endpoint is None:
        request(
            "endpoints",
            "create",
            {
                "name": name,
                "model_configs": [
                    {
                        "model_definition_id": model["model_definition_id"],
                        "linkage_type": "PRIMARY",
                        "weight": 1.0,
                    }
                ],
                "usage_tracking": tracing,
            },
        )
    elif not any(
        item["model_definition_id"] == model["model_definition_id"]
        for item in endpoint.get("model_mappings", [])
    ):
        raise RuntimeError(
            f"Existing gateway endpoint {name} uses another model. Choose a new name; existing endpoints are never overwritten."
        )
    elif endpoint.get("usage_tracking", True) != tracing and endpoint.get("endpoint_id"):
        # An endpoint this app manages is kept as LLM_GATEWAY_TRACING says. Left on, the gateway would trace every call of every
        # organization (prompt and answer included) together in one workspace.
        request("endpoints", "update", {"endpoint_id": endpoint["endpoint_id"], "usage_tracking": tracing})
        print(f"Gateway endpoint {name}: tracing turned {'on' if tracing else 'off'} (LLM_GATEWAY_TRACING).")


def _provision_endpoint(
    request: Callable[..., dict[str, Any]],
    spec: GatewayEndpoint,
    environ: Mapping[str, str],
    *,
    tracing: bool = False,
) -> None:
    name, secret_name = spec.name, spec.resource_name
    endpoints = request("endpoints", "list").get("endpoints", [])
    endpoint = next((item for item in endpoints if item["name"] == name), None)
    secrets = request("secrets", "list").get("secrets", [])
    if endpoint is not None and not any(item["secret_name"] == secret_name for item in secrets):
        print(
            f"Existing gateway endpoint preserved: {name}. Verify its provider configuration in MLflow."
        )
        return
    secret = _ensure_gateway_secret(request, spec, environ)
    model = _ensure_model_definition(request, spec, secret)
    _ensure_gateway_endpoint(request, spec, endpoint, model, tracing=tracing)


def seed_prompts(settings: Settings) -> None:
    """Put the default prompts into the registry, so that what the app reads at run time is there (prompts/seeding.py).

    Failing is deliberate: without them the prompt lab and the agents cannot work, and ``api`` waits for this step."""
    from ai_engineer_lab.prompts.seeding import promote_names, seed_registry

    try:
        report = seed_registry(settings, promote_on_release=promote_names(settings), git_sha=current_git_sha())
    except Exception as exc:
        raise RuntimeError(
            f"Prompt registry seeding failed ({type(exc).__name__}). Check that MLflow is reachable and that its "
            f"workspace {settings.prompt_platform_workspace!r} exists, then run this step again."
        ) from None
    print(
        f"Prompt registry ready: {len(report.registered)} registered, {len(report.skipped)} already there, "
        f"{len(report.promoted)} promoted by this release."
    )


def sync_qa_datasets(settings: Settings) -> None:
    """Apply packaged QA files to the explicitly configured MLflow workspaces."""
    if not settings.qa_dataset_sync_targets:
        return

    from ai_engineer_lab.datasets.mlflow_eval_datasets import sync_qa_dataset
    from ai_engineer_lab.tracking.workspaces import named_mlflow_workspace

    for target in settings.qa_dataset_sync_targets:
        with named_mlflow_workspace(target.workspace):
            dataset, count = sync_qa_dataset(
                dataset_version=target.dataset_version,
                prompt_name=target.prompt_name,
                dataset_name=target.dataset_name,
            )
            print(f"QA dataset ready: {target.workspace}/{dataset.name}, {count} file cases.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "component", choices=["database", "gateway", "prompts", "datasets", "all"], default="all", nargs="?"
    )
    args = parser.parse_args()
    try:
        settings = get_settings()
        if args.component in {"database", "all"}:
            initialize_database(settings)
        if args.component in {"gateway", "all"}:
            provision_gateway(settings)
        if args.component in {"prompts", "all"}:
            seed_prompts(settings)
        if args.component in {"datasets", "all"}:
            sync_qa_datasets(settings)
    except Exception as exc:
        # Settings hides input values; other exceptions are deliberately not rendered.
        message = (
            str(exc) if isinstance(exc, (RuntimeError, ValidationError)) else type(exc).__name__
        )
        print(f"Setup failed: {message}. See docs/TROUBLESHOOTING.md.", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
