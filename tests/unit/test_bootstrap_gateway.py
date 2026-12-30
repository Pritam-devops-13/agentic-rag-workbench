"""Bootstrap creates the gateway endpoints: the default Ollama one, and any provider named in LLM_GATEWAY_ENDPOINTS."""

from __future__ import annotations

import json

import httpx
import pytest
from pydantic import ValidationError

from ai_engineer_lab.core.config import GatewayEndpoint, Settings
from ai_engineer_lab.services import bootstrap


class FakeMlflow:
    """The few gateway REST routes bootstrap uses, backed by lists."""

    def __init__(self) -> None:
        self.secrets: list[dict] = []
        self.models: list[dict] = []
        self.endpoints: list[dict] = []
        self.created: list[tuple[str, dict]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        _, _, resource, action = request.url.path.rsplit("/", 3)
        body = json.loads(request.content) if request.content else None
        if action == "list":
            key = {
                "secrets": "secrets",
                "model-definitions": "model_definitions",
                "endpoints": "endpoints",
            }[resource]
            rows = {
                "secrets": self.secrets,
                "model-definitions": self.models,
                "endpoints": self.endpoints,
            }[resource]
            return httpx.Response(200, json={key: rows})
        self.created.append((resource, body))
        if resource == "endpoints" and action == "update":
            row = next(e for e in self.endpoints if e.get("endpoint_id") == body["endpoint_id"])
            row["usage_tracking"] = body["usage_tracking"]
            return httpx.Response(200, json={"endpoint": row})
        if resource == "secrets":
            row = {
                "secret_id": f"s{len(self.secrets)}",
                "secret_name": body["secret_name"],
                "provider": body["provider"],
                "auth_config": body.get("auth_config"),
            }
            self.secrets.append(row)
            return httpx.Response(200, json={"secret": row})
        if resource == "model-definitions":
            row = {**body, "model_definition_id": f"m{len(self.models)}"}
            self.models.append(row)
            return httpx.Response(200, json={"model_definition": row})
        row = {
            "name": body["name"],
            "endpoint_id": f"e{len(self.endpoints)}",
            "usage_tracking": body.get("usage_tracking", True),
            "model_mappings": [
                {"model_definition_id": c["model_definition_id"]} for c in body["model_configs"]
            ],
        }
        self.endpoints.append(row)
        return httpx.Response(200, json={"endpoint": row})


@pytest.fixture
def mlflow(monkeypatch) -> FakeMlflow:
    fake = FakeMlflow()
    real = httpx.Client

    def client(**kwargs):
        return real(transport=httpx.MockTransport(fake.handle), **kwargs)

    monkeypatch.setattr(bootstrap.httpx, "Client", client)
    return fake


def settings(**values) -> Settings:
    return Settings(_env_file=None, mlflow_tracking_uri="http://mlflow:5000", **values)


AZURE = {
    "name": "gpt4o",
    "provider": "azure",
    "model": "gpt-4o",
    "api_base": "https://acme.openai.azure.com",
    "auth_config": {"api_version": "2024-06-01"},
    "secret_env": {"api_key": "AZURE_OPENAI_API_KEY"},
}


def test_with_nothing_set_the_one_ollama_endpoint_is_created_under_the_names_deployments_already_have(
    mlflow,
) -> None:
    bootstrap.provision_gateway(settings(llm_model="local-llama32", ollama_model="llama3.2:1b"), {})

    assert [(r, b.get("secret_name") or b["name"]) for r, b in mlflow.created] == [
        ("secrets", "local-llama32-ollama"),
        ("model-definitions", "local-llama32-ollama"),
        ("endpoints", "local-llama32"),
    ]
    secret = mlflow.created[0][1]
    assert secret["secret_value"] == {"api_key": "ollama"}
    assert secret["provider"] == "openai"
    assert secret["auth_config"] == {"api_base": "http://host.docker.internal:11434/v1"}
    assert mlflow.created[1][1]["model_name"] == "llama3.2:1b"


def test_running_it_again_creates_nothing(mlflow) -> None:
    config = settings()
    bootstrap.provision_gateway(config, {})
    created = len(mlflow.created)

    bootstrap.provision_gateway(config, {})

    assert len(mlflow.created) == created


def test_another_provider_is_handed_to_mlflow_as_written_and_its_key_comes_from_the_environment(
    mlflow, capsys
) -> None:
    config = settings(llm_gateway_endpoints=[AZURE])

    bootstrap.provision_gateway(config, {"AZURE_OPENAI_API_KEY": "sk-secret-value"})

    secret = mlflow.created[0][1]
    assert secret["secret_name"] == "gpt4o-azure"
    assert secret["provider"] == "azure"
    assert secret["secret_value"] == {"api_key": "sk-secret-value"}
    assert secret["auth_config"] == {
        "api_version": "2024-06-01",
        "api_base": "https://acme.openai.azure.com",
    }
    assert mlflow.created[1][1]["provider"] == "azure"
    assert mlflow.created[1][1]["model_name"] == "gpt-4o"
    assert "sk-secret-value" not in capsys.readouterr().out


def test_several_endpoints_are_all_created(mlflow) -> None:
    other = {
        **AZURE,
        "name": "claude",
        "provider": "anthropic",
        "model": "claude-sonnet",
        "api_base": None,
        "auth_config": {},
        "secret_env": {"api_key": "ANTHROPIC_API_KEY"},
    }
    config = settings(llm_gateway_endpoints=[AZURE, other])

    bootstrap.provision_gateway(config, {"AZURE_OPENAI_API_KEY": "a", "ANTHROPIC_API_KEY": "b"})

    assert [e["name"] for e in mlflow.endpoints] == ["gpt4o", "claude"]


def test_a_missing_key_names_the_variable_and_creates_nothing(mlflow) -> None:
    with pytest.raises(RuntimeError, match="AZURE_OPENAI_API_KEY"):
        bootstrap.provision_gateway(settings(llm_gateway_endpoints=[AZURE]), {})

    assert mlflow.created == []


def test_an_existing_connection_set_up_differently_is_refused_not_replaced(mlflow) -> None:
    mlflow.secrets.append(
        {
            "secret_id": "s9",
            "secret_name": "gpt4o-azure",
            "provider": "azure",
            "auth_config": {
                "api_base": "https://other.openai.azure.com",
                "api_version": "2024-06-01",
            },
        }
    )

    with pytest.raises(RuntimeError, match="set up differently"):
        bootstrap.provision_gateway(
            settings(llm_gateway_endpoints=[AZURE]), {"AZURE_OPENAI_API_KEY": "k"}
        )

    assert mlflow.created == []


def test_an_endpoint_an_operator_made_by_hand_is_left_alone(mlflow) -> None:
    mlflow.endpoints.append({"name": "gpt4o", "model_mappings": []})

    bootstrap.provision_gateway(settings(llm_gateway_endpoints=[AZURE]), {})

    assert mlflow.created == []


def test_the_same_endpoint_name_twice_is_refused(mlflow) -> None:
    with pytest.raises(RuntimeError, match="more than once"):
        bootstrap.provision_gateway(
            settings(llm_gateway_endpoints=[AZURE, AZURE]), {"AZURE_OPENAI_API_KEY": "k"}
        )


def test_the_endpoints_can_be_given_as_json_in_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("LLM_GATEWAY_ENDPOINTS", json.dumps([AZURE]))

    loaded = Settings(_env_file=None)

    assert loaded.llm_gateway_endpoints[0].name == "gpt4o"
    assert loaded.llm_gateway_endpoints[0].secret_env == {"api_key": "AZURE_OPENAI_API_KEY"}


def test_an_entry_without_any_credential_is_invalid() -> None:
    with pytest.raises(ValidationError):
        GatewayEndpoint(name="x", model="m")


# ── whether the gateway traces every call ────────────────────────────────────


def test_endpoints_are_created_without_gateway_tracing(mlflow) -> None:
    bootstrap.provision_gateway(settings(), {})

    assert mlflow.endpoints[0]["usage_tracking"] is False


def test_endpoints_are_created_with_gateway_tracing_when_it_is_asked_for(mlflow) -> None:
    bootstrap.provision_gateway(settings(llm_gateway_tracing=True), {})

    assert mlflow.endpoints[0]["usage_tracking"] is True


def test_an_endpoint_the_app_manages_that_has_tracing_on_is_turned_off_and_it_says_so(
    mlflow, capsys
) -> None:
    bootstrap.provision_gateway(settings(), {})
    mlflow.endpoints[0]["usage_tracking"] = (
        True  # made earlier, or switched on in the MLflow screen
    )
    before = len(mlflow.created)

    bootstrap.provision_gateway(settings(), {})

    assert mlflow.created[before:] == [
        ("endpoints", {"endpoint_id": "e0", "usage_tracking": False})
    ]
    assert mlflow.endpoints[0]["usage_tracking"] is False
    assert "tracing turned off" in capsys.readouterr().out


def test_tracing_is_turned_on_when_it_is_asked_for(mlflow) -> None:
    bootstrap.provision_gateway(settings(), {})

    bootstrap.provision_gateway(settings(llm_gateway_tracing=True), {})

    assert mlflow.endpoints[0]["usage_tracking"] is True


def test_an_endpoint_already_as_wanted_is_not_touched(mlflow) -> None:
    bootstrap.provision_gateway(settings(), {})
    before = len(mlflow.created)

    bootstrap.provision_gateway(settings(), {})

    assert len(mlflow.created) == before


def test_an_endpoint_an_operator_made_by_hand_keeps_its_tracing_setting(mlflow) -> None:
    mlflow.endpoints.append(
        {"name": "gpt4o", "endpoint_id": "hand", "usage_tracking": True, "model_mappings": []}
    )

    bootstrap.provision_gateway(settings(llm_gateway_endpoints=[AZURE]), {})

    assert mlflow.created == [] and mlflow.endpoints[0]["usage_tracking"] is True


def test_tracing_is_off_by_default_and_read_from_the_environment(monkeypatch) -> None:
    assert Settings(_env_file=None).llm_gateway_tracing is False
    monkeypatch.setenv("LLM_GATEWAY_TRACING", "true")
    assert Settings(_env_file=None).llm_gateway_tracing is True
    monkeypatch.setenv("LLM_GATEWAY_TRACING", "")
    assert Settings(_env_file=None).llm_gateway_tracing is False  # blank is "not set"
