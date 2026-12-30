from __future__ import annotations

import json

import pytest

from ai_engineer_lab.agents import versioning
from ai_engineer_lab.agents.catalog import AgentDefinition
from ai_engineer_lab.agents.spec import AgentSpec, parse_spec
from ai_engineer_lab.agents.versioning import (
    ensure_snapshot,
    link_trace,
    snapshot_params,
    spec_hash,
)


def definition(*, text="Be helpful.", version=3, model_id=None, workspace="org-aaa111", **spec_fields) -> AgentDefinition:
    spec = parse_spec(
        "billing",
        json.dumps({"description": "Answers questions about billing", "tools": ["calculator"], **spec_fields}),
    )
    return AgentDefinition("billing", version, text, spec, workspace=workspace, model_id=model_id)


class FakeSnapshots:
    def __init__(self, existing: str | None = None) -> None:
        self.existing = existing
        self.created: list[tuple] = []
        self.recorded: list[tuple] = []

    def find(self, workspace, name, version):
        return self.existing

    def create(self, workspace, name, version, params, tags):
        self.created.append((workspace, name, version, params, tags))
        return "m-new"

    def record(self, workspace, name, version, model_id):
        self.recorded.append((workspace, name, version, model_id))


def test_a_version_that_already_has_a_snapshot_touches_nothing() -> None:
    store = FakeSnapshots()

    assert ensure_snapshot(definition(model_id="m-old"), store) == ("m-old", False)
    assert store.created == [] and store.recorded == []


def test_a_new_version_gets_a_snapshot_with_its_parameters_and_the_id_is_recorded_on_the_prompt() -> None:
    store = FakeSnapshots()

    model_id, created = ensure_snapshot(definition(model="local-llama32"), store, git_sha="abc1234")

    assert (model_id, created) == ("m-new", True)
    workspace, name, version, params, tags = store.created[0]
    assert (workspace, name, version) == ("org-aaa111", "billing", 3)
    assert params == {
        "prompt_uri": "prompts:/billing/3",
        "model": "local-llama32",
        "tools": "calculator",
        "handoffs": "",
        "handoff_mode": "none",
        "max_steps": "4",
    }
    assert tags["agent"] == "billing" and tags["agent_version"] == "3" and tags["git_sha"] == "abc1234"
    assert tags["spec_hash"] == spec_hash(definition(model="local-llama32"))
    assert store.recorded == [("org-aaa111", "billing", 3, "m-new")]


def test_a_snapshot_made_before_a_crash_is_reused_and_its_tag_is_written_again() -> None:
    store = FakeSnapshots(existing="m-earlier")

    assert ensure_snapshot(definition(), store) == ("m-earlier", False)
    assert store.created == []
    assert store.recorded == [("org-aaa111", "billing", 3, "m-earlier")]


def test_an_agent_with_no_model_of_its_own_records_that_routing_picks_it() -> None:
    assert snapshot_params(definition())["model"] == "routing"


def test_the_fingerprint_changes_with_the_instructions_or_the_spec_and_nothing_else() -> None:
    base = spec_hash(definition())

    assert spec_hash(definition()) == base
    assert spec_hash(definition(version=9, workspace=None)) == base
    assert spec_hash(definition(text="Be terse.")) != base
    assert spec_hash(definition(tools=["date"])) != base


def test_a_trace_is_tagged_and_linked_to_the_snapshot(monkeypatch) -> None:
    seen: dict = {}
    monkeypatch.setattr(versioning.mlflow, "get_current_active_span", lambda: object())
    monkeypatch.setattr(versioning.mlflow, "update_current_trace", lambda **kw: seen.update(kw))

    link_trace(definition(model_id="m-old"))

    assert seen["tags"] == {"agent": "billing", "agent_version": "3"}
    assert seen["metadata"] == {"mlflow.modelId": "m-old"}


def test_a_trace_of_a_version_without_a_snapshot_is_tagged_but_not_linked(monkeypatch) -> None:
    seen: dict = {}
    monkeypatch.setattr(versioning.mlflow, "get_current_active_span", lambda: object())
    monkeypatch.setattr(versioning.mlflow, "update_current_trace", lambda **kw: seen.update(kw))

    link_trace(definition())

    assert seen["tags"]["agent_version"] == "3" and seen["metadata"] == {}


def test_the_spec_object_is_what_is_hashed() -> None:
    assert isinstance(definition().spec, AgentSpec)


def test_without_an_open_trace_nothing_is_recorded(monkeypatch) -> None:
    monkeypatch.setattr(versioning.mlflow, "get_current_active_span", lambda: None)
    monkeypatch.setattr(
        versioning.mlflow, "update_current_trace", lambda **kw: pytest.fail("no trace is open")
    )

    link_trace(definition(model_id="m-old"))


def test_snapshot_find_rejects_invalid_agent_name() -> None:
    store = versioning.MlflowSnapshotStore.__new__(versioning.MlflowSnapshotStore)
    with pytest.raises(ValueError, match="Invalid agent name"):
        store.find("org-aaa111", "bad' OR 1=1 --", 1)
