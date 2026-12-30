"""Regression tests for prompts hardening, fail-closed gating, escaping, and template parsing."""

from __future__ import annotations

import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from mlflow.exceptions import MlflowException

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.prompts import (
    admin,
    mlflow_backend,
    provenance,
    registry,
    registry_writer,
    seeding,
    template,
)

pytestmark = pytest.mark.unit


def _missing_exc() -> MlflowException:
    exc = MlflowException("missing")
    exc.error_code = "RESOURCE_DOES_NOT_EXIST"
    return exc


def test_prompt_admin_create_fails_closed_when_platform_workspace_errors() -> None:
    store = Mock()
    store.load.side_effect = MlflowException("mlflow unavailable")
    writer = Mock()
    writer.prompt_kind.return_value = None
    writer.template_names.return_value = []
    settings = Settings(prompt_promotion_datasets={"gated": "ds"})
    svc = admin.PromptAdmin(settings, store, writer, invalidate=lambda _t: None)

    with pytest.raises(admin.PromptAdminError) as exc_info:
        svc.create("org_1", "gated", admin.PromptDraft(template="Hello {{ name }}"))
    assert exc_info.value.status == 503
    writer.register.assert_not_called()
    writer.set_alias.assert_not_called()


def test_mlflow_prompt_store_and_writer_escape_kind_and_handle_none_tags() -> None:
    client = Mock()
    client.search_prompts.return_value = []
    client.get_prompt_version.return_value = SimpleNamespace(
        version=2, template="hi", tags=None, creation_timestamp=None
    )
    client.search_prompt_versions.side_effect = _missing_exc()

    store = mlflow_backend.MlflowPromptStore.__new__(mlflow_backend.MlflowPromptStore)
    store._client = client
    store.names(None, kind="a'b")
    assert client.search_prompts.call_args.kwargs["filter_string"] == "tag.kind = 'a\\'b'"
    loaded = store.load("p", 2, None)
    assert loaded is not None and loaded.label == "v2" and loaded.tags == {}

    writer = registry_writer.RegistryWriter.__new__(registry_writer.RegistryWriter)
    writer._client = client
    writer.names_of_kind(None, "x'y")
    assert client.search_prompts.call_args.kwargs["filter_string"] == "tag.kind = 'x\\'y'"
    assert writer.version_numbers(None, "p") == []
    assert writer.version_tags(None, "p") == {}

    client.search_prompt_versions.side_effect = None
    client.search_prompt_versions.return_value = [SimpleNamespace(version=1, tags=None)]
    assert writer.prompt_kind(None, "p") == ""


def test_prompt_template_variables_and_version_key() -> None:
    tpl = template.PromptTemplate("t", "v1", "", "Hi {{ name }}, {legacy}, {bad}}, {{also_bad}")
    assert tpl.variables == ["legacy", "name"]
    assert template.version_key("vv2")[0] == -1
    assert template.version_key("v10") > template.version_key("v2")
    assert template.version_key("V3") == (3, "V3")


def test_provenance_versions_seen_ignores_non_mapping() -> None:
    samples = [
        {"prompt_versions": {"agent_step": "v2"}},
        {"prompt_versions": ["not-a-mapping"]},
        {"prompt_versions": None},
    ]
    assert provenance.versions_seen(samples) == {"agent_step": "v2"}


def test_seeding_promoted_label_handles_none_tags() -> None:
    client = Mock()
    client.get_prompt.return_value = SimpleNamespace(tags=None)
    assert seeding._promoted_label(client, "p") is None


def test_registry_backend_initializes_once_under_concurrency(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(prompt_backend="seed")
    created = 0

    class CountingSeed:
        def __init__(self) -> None:
            nonlocal created
            created += 1

    monkeypatch.setattr(registry, "get_settings", lambda: settings)
    monkeypatch.setattr(registry, "_selected", None)
    monkeypatch.setattr("ai_engineer_lab.prompts.seed_backend.SeedBackend", CountingSeed)

    barrier = threading.Barrier(4)
    results: list[object] = []

    def worker() -> None:
        barrier.wait()
        results.append(registry._backend())

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert created == 1
    assert len({id(r) for r in results}) == 1
