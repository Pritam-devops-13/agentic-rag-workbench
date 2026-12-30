from __future__ import annotations

import json

import pytest
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import INTERNAL_ERROR, RESOURCE_DOES_NOT_EXIST

from ai_engineer_lab.agents.catalog import AgentCatalog
from ai_engineer_lab.agents.spec import KIND, MODEL_ID_TAG, SPEC_TAG, InvalidAgentSpec
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.prompts.mlflow_backend import StoredPrompt

PLATFORM = "default"
TENANT_A, WS_A = "org_AAA111", "org-aaa111"
TENANT_B, WS_B = "org_BBB222", "org-bbb222"
GOOD = json.dumps({"description": "Answers questions about billing", "tools": ["calculator"]})


class FakeStore:
    def __init__(self) -> None:
        self.prompts: dict[tuple[str | None, str], StoredPrompt] = {}
        self.numbered: dict[tuple[str | None, str, int], StoredPrompt] = {}
        self.aliases: dict[tuple[str | None, str, str], int] = {}
        self.failing: set[str | None] = set()
        self.missing_workspaces: set[str | None] = set()
        self.calls = 0

    def add(
        self, workspace, name, *, text="Be helpful.", number=1, kind=KIND, spec=GOOD, model_id=None, created_at=None
    ) -> None:
        tags = {"kind": kind}
        if spec is not None:
            tags[SPEC_TAG] = spec
        if model_id is not None:
            tags[MODEL_ID_TAG] = model_id
        self.prompts[(workspace, name)] = StoredPrompt(
            label=f"v{number}", description="", template=text, number=number, tags=tags, created_at=created_at
        )

    def add_version(self, workspace, name, number, *, text, alias=None, spec=GOOD) -> None:
        self.numbered[(workspace, name, number)] = StoredPrompt(
            label=f"v{number}", description="", template=text, number=number, tags={"kind": KIND, SPEC_TAG: spec}
        )
        if alias:
            self.aliases[(workspace, name, alias)] = number

    def alias_version(self, name, alias, workspace):
        self._check(workspace)
        return self.aliases.get((workspace, name, alias))

    def _check(self, workspace) -> None:
        self.calls += 1
        if workspace in self.missing_workspaces:
            raise MlflowException(f"Workspace '{workspace}' not found", RESOURCE_DOES_NOT_EXIST)
        if workspace in self.failing:
            raise MlflowException("registry down", INTERNAL_ERROR)

    def names(self, workspace, kind="template"):
        self._check(workspace)
        return sorted(n for (ws, n), p in self.prompts.items() if ws == workspace and p.tags.get("kind") == kind)

    def versions(self, name, workspace):
        raise AssertionError("the catalog reads production versions only")

    def load(self, name, number, workspace):
        self._check(workspace)
        if number is not None and (workspace, name, number) in self.numbered:
            return self.numbered[(workspace, name, number)]
        return self.prompts.get((workspace, name))


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def store() -> FakeStore:
    return FakeStore()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def catalog(store, clock) -> AgentCatalog:
    settings = get_settings().model_copy(update={"prompt_platform_workspace": PLATFORM, "prompt_cache_ttl_seconds": 30.0})
    return AgentCatalog(settings, store=store, clock=clock)


def test_get_returns_the_instructions_spec_and_version(store, catalog) -> None:
    store.add(PLATFORM, "billing", text="You handle billing.", number=3)

    agent = catalog.get("billing", TENANT_A)

    assert (agent.name, agent.version, agent.instructions) == ("billing", 3, "You handle billing.")
    assert agent.spec.tools == ["calculator"]


def test_an_organizations_agent_replaces_the_platform_one_of_the_same_name(store, catalog) -> None:
    store.add(PLATFORM, "billing", text="platform")
    store.add(WS_A, "billing", text="tenant a")

    assert catalog.get("billing", TENANT_A).instructions == "tenant a"
    assert catalog.get("billing", TENANT_B).instructions == "platform"


def test_a_prompt_that_is_not_an_agent_is_never_served_as_one(store, catalog) -> None:
    store.add(PLATFORM, "qa", kind="template")
    store.add(PLATFORM, "agent_router", kind="agent")

    for name in ("qa", "agent_router"):
        with pytest.raises(KeyError, match="not found"):
            catalog.get(name)


def test_a_name_that_could_not_be_an_agent_is_not_looked_up(store, catalog) -> None:
    with pytest.raises(KeyError):
        catalog.get("../etc/passwd")

    assert store.calls == 0


def test_an_agent_without_a_valid_spec_is_an_error_on_get_and_skipped_in_the_list(store, catalog) -> None:
    store.add(PLATFORM, "good")
    store.add(PLATFORM, "no-spec", spec=None)
    store.add(PLATFORM, "bad-tool", spec=json.dumps({"description": "Uses a tool that is not there", "tools": ["x"]}))

    with pytest.raises(InvalidAgentSpec):
        catalog.get("no-spec", TENANT_B)
    assert [a.name for a in catalog.list(TENANT_B)] == ["good"]


def test_list_merges_organization_and_platform_agents_in_name_order(store, catalog) -> None:
    store.add(PLATFORM, "support")
    store.add(PLATFORM, "billing", text="platform")
    store.add(WS_A, "billing", text="mine")
    store.add(WS_B, "theirs")

    listed = catalog.list(TENANT_A)

    assert [(a.name, a.instructions) for a in listed] == [("billing", "mine"), ("support", "Be helpful.")]


def test_an_organization_without_a_workspace_still_lists_the_platform_agents(store, catalog) -> None:
    store.add(PLATFORM, "support")
    store.missing_workspaces.add(WS_A)

    assert [a.name for a in catalog.list(TENANT_A)] == ["support"]


def test_a_transient_error_in_an_organizations_workspace_does_not_fall_back_to_platform(store, catalog) -> None:
    store.add(PLATFORM, "support")
    store.failing.add(WS_A)

    with pytest.raises(MlflowException):
        catalog.list(TENANT_A)
    with pytest.raises(MlflowException):
        catalog.get("support", TENANT_A)
    with pytest.raises(MlflowException):
        catalog.get_version("support", 1, TENANT_A)
    with pytest.raises(MlflowException):
        catalog.get_alias("support", "staging", TENANT_A)


def test_an_organizations_agent_without_the_requested_version_never_falls_back_to_platform(store, catalog) -> None:
    class StrictStore(FakeStore):
        def load(self, name, number, workspace):
            self._check(workspace)
            if number is not None:
                return self.numbered.get((workspace, name, number))
            return self.prompts.get((workspace, name))

    strict = StrictStore()
    strict.add(WS_A, "billing", text="ours v1", number=1)
    strict.add_version(PLATFORM, "billing", 2, text="platform v2")
    strict_catalog = AgentCatalog(catalog._settings, store=strict)

    with pytest.raises(KeyError, match="no version 2"):
        strict_catalog.get_version("billing", 2, TENANT_A)


def test_cache_does_not_conflate_none_and_empty_tenant(store, catalog) -> None:
    store.add(None, "billing", text="default-ws")

    catalog.get("billing", None)
    assert catalog._cache._entries.keys() == {(None, "billing")}


def test_placements_returns_name_and_project_id(store, catalog) -> None:
    spec = json.dumps({"description": "Scoped billing assistant", "project_id": "proj-1"})
    store.add(WS_A, "billing", spec=spec)
    store.add(PLATFORM, "support")

    assert catalog.placements(TENANT_A) == [("billing", "proj-1"), ("support", None)]


def test_a_failing_platform_registry_is_an_error(store, catalog) -> None:
    store.failing.add(PLATFORM)

    with pytest.raises(MlflowException):
        catalog.list(TENANT_A)


def test_the_cache_is_per_organization_and_expires(store, catalog, clock) -> None:
    store.add(WS_A, "billing", text="secret of a")
    store.add(PLATFORM, "billing", text="platform")

    assert catalog.get("billing", TENANT_A).instructions == "secret of a"
    assert catalog.get("billing", TENANT_B).instructions == "platform"

    store.add(WS_A, "billing", text="promoted", number=2)
    clock.now += 29
    assert catalog.get("billing", TENANT_A).instructions == "secret of a"
    clock.now += 2
    assert catalog.get("billing", TENANT_A).instructions == "promoted"


def test_the_last_loaded_agent_is_served_while_the_registry_is_down(store, catalog, clock) -> None:
    store.add(PLATFORM, "billing")
    catalog.get("billing", TENANT_B)
    store.failing.add(PLATFORM)
    clock.now += 60

    assert catalog.get("billing", TENANT_B).name == "billing"


def test_a_miss_and_an_invalid_agent_are_not_cached(store, catalog) -> None:
    with pytest.raises(KeyError):
        catalog.get("billing", TENANT_B)
    store.add(PLATFORM, "billing", spec=None)
    with pytest.raises(InvalidAgentSpec):
        catalog.get("billing", TENANT_B)

    store.add(PLATFORM, "billing")

    assert catalog.get("billing", TENANT_B).name == "billing"


def test_a_definition_knows_its_workspace_and_its_snapshot(store, catalog) -> None:
    store.add(WS_A, "billing", model_id="m-123")
    store.add(PLATFORM, "support")

    mine = catalog.get("billing", TENANT_A)
    shared = catalog.get("support", TENANT_A)

    assert (mine.workspace, mine.model_id) == (WS_A, "m-123")
    assert (shared.workspace, shared.model_id) == (PLATFORM, None)


def test_an_alias_names_the_version_it_points_at(store, catalog) -> None:
    store.add(WS_A, "billing", text="production text")
    store.add_version(WS_A, "billing", 2, text="staged text", alias="staging")

    staged = catalog.get_alias("billing", "staging", TENANT_A)

    assert (staged.version, staged.instructions, staged.workspace) == (2, "staged text", WS_A)
    assert catalog.get("billing", TENANT_A).instructions == "production text"


def test_an_organizations_agent_without_the_alias_never_falls_back_to_the_platforms(store, catalog) -> None:
    store.add(WS_A, "billing", text="ours")
    store.add_version(PLATFORM, "billing", 2, text="theirs", alias="staging")

    with pytest.raises(KeyError, match="no 'staging' version"):
        catalog.get_alias("billing", "staging", TENANT_A)


def test_an_agent_the_organization_does_not_have_uses_the_platforms_alias(store, catalog) -> None:
    store.add_version(PLATFORM, "support", 3, text="platform staged", alias="staging")

    assert catalog.get_alias("support", "staging", TENANT_A).instructions == "platform staged"


def test_an_alias_of_an_unknown_agent_or_with_a_bad_name_is_a_miss(store, catalog) -> None:
    with pytest.raises(KeyError, match="not found"):
        catalog.get_alias("nobody", "staging", TENANT_A)
    calls = store.calls
    with pytest.raises(KeyError):
        catalog.get_alias("../x", "staging", TENANT_A)
    assert store.calls == calls


def test_an_alias_that_points_at_something_that_is_not_an_agent_is_a_miss(store, catalog) -> None:
    store.numbered[(WS_A, "qa", 2)] = StoredPrompt("v2", "", "t", number=2, tags={"kind": "template"})
    store.aliases[(WS_A, "qa", "staging")] = 2

    with pytest.raises(KeyError, match="not found"):
        catalog.get_alias("qa", "staging", TENANT_A)


def test_a_definition_carries_when_its_running_version_was_written(store, catalog) -> None:
    store.add(WS_A, "qa", created_at=1_700_000_000_000)

    assert catalog.get("qa", TENANT_A).updated_at == 1_700_000_000_000


def test_a_definition_without_a_timestamp_has_none(store, catalog) -> None:
    store.add(WS_A, "qa")

    assert catalog.get("qa", TENANT_A).updated_at is None
