"""How MLflow reports "not there", as the real server does, against the code that must treat it as a miss."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import (
    INTERNAL_ERROR,
    INVALID_PARAMETER_VALUE,
    RESOURCE_DOES_NOT_EXIST,
)

from ai_engineer_lab.agents.admin import MlflowAgentWriter
from ai_engineer_lab.prompts.mlflow_backend import MlflowPromptStore, is_missing

ALIAS_MISSING = MlflowException("Prompt alias staging not found.", INVALID_PARAMETER_VALUE)  # seen on MLflow 3.16.0
PROMPT_MISSING = MlflowException("Registered Model with name=x not found", RESOURCE_DOES_NOT_EXIST)
BAD_NAME = MlflowException("Invalid prompt name: 'a b'", INVALID_PARAMETER_VALUE)
SERVER_ERROR = MlflowException("database is locked", INTERNAL_ERROR)


class DeletingClient:
    """Records what a delete asked for; ``missing`` names the calls that find nothing there."""

    def __init__(self, versions=(1, 2), missing=(), fail=None) -> None:
        self.versions, self.missing, self.fail = list(versions), set(missing), fail
        self.calls: list[tuple] = []

    def _go(self, what, *args):
        self.calls.append((what, *args))
        if self.fail is not None:
            raise self.fail
        if what in self.missing:
            raise ALIAS_MISSING if what == "alias" else PROMPT_MISSING

    def delete_prompt_alias(self, name, alias):
        self._go("alias", name, alias)

    def search_prompt_versions(self, name, max_results=None):
        return [SimpleNamespace(version=str(v)) for v in self.versions]

    def delete_prompt_version(self, name, version):
        self._go("version", name, version)

    def delete_prompt(self, name):
        self._go("prompt", name)


class RaisingClient:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def get_prompt_version_by_alias(self, name, alias):
        raise self.error

    def get_prompt_version(self, name, number):
        raise self.error

    def search_prompt_versions(self, name, max_results=None):
        raise self.error


def store(error: Exception) -> MlflowPromptStore:
    built = MlflowPromptStore.__new__(MlflowPromptStore)
    built._client = RaisingClient(error)
    return built


def writer(error: Exception) -> MlflowAgentWriter:
    built = MlflowAgentWriter.__new__(MlflowAgentWriter)
    built._client = RaisingClient(error)
    return built


@pytest.mark.parametrize(
    ("error", "missing"),
    [(ALIAS_MISSING, True), (PROMPT_MISSING, True), (BAD_NAME, False), (SERVER_ERROR, False)],
)
def test_only_a_not_found_is_a_miss(error, missing) -> None:
    assert is_missing(error) is missing


def test_a_prompt_with_no_production_alias_is_a_miss_not_a_crash() -> None:
    assert store(ALIAS_MISSING).load("agent", None, None) is None


def test_a_version_that_does_not_exist_is_a_miss() -> None:
    assert store(PROMPT_MISSING).load("agent", 9, None) is None
    assert store(PROMPT_MISSING).versions("agent", None) == {}


@pytest.mark.parametrize("error", [BAD_NAME, SERVER_ERROR])
def test_a_real_failure_is_still_raised(error) -> None:
    with pytest.raises(MlflowException):
        store(error).load("agent", None, None)
    with pytest.raises(MlflowException):
        writer(error).alias(None, "agent", "staging")


def test_an_agent_with_no_staging_version_has_no_staging_alias() -> None:
    assert writer(ALIAS_MISSING).alias(None, "agent", "staging") is None


def test_an_agent_that_does_not_exist_has_no_kind() -> None:
    assert writer(PROMPT_MISSING).prompt_kind(None, "agent") is None


def test_the_writer_reads_the_alias_it_finds() -> None:
    class Found:
        def get_prompt_version_by_alias(self, name, alias):
            return SimpleNamespace(version="3")

    built = MlflowAgentWriter.__new__(MlflowAgentWriter)
    built._client = Found()

    assert built.alias(None, "agent", "production") == 3


def test_the_alias_a_prompt_points_at_is_read_and_a_missing_one_is_none() -> None:
    class Found:
        def get_prompt_version_by_alias(self, name, alias):
            return SimpleNamespace(version="4")

    found = MlflowPromptStore.__new__(MlflowPromptStore)
    found._client = Found()

    assert found.alias_version("agent", "staging", None) == 4
    assert store(ALIAS_MISSING).alias_version("agent", "staging", None) is None
    with pytest.raises(MlflowException):
        store(SERVER_ERROR).alias_version("agent", "staging", None)


def test_deleting_removes_the_aliases_then_every_version_then_the_prompt() -> None:
    client = DeletingClient(versions=(1, 2, 3))
    built = MlflowAgentWriter.__new__(MlflowAgentWriter)
    built._client = client

    assert built.delete_agent(None, "agent") == 3
    assert client.calls == [
        ("alias", "agent", "production"),
        ("alias", "agent", "staging"),
        ("version", "agent", "1"),
        ("version", "agent", "2"),
        ("version", "agent", "3"),
        ("prompt", "agent"),
    ]


def test_deleting_is_repeatable_when_aliases_or_the_prompt_are_already_gone() -> None:
    client = DeletingClient(versions=(1,), missing={"alias", "prompt"})
    built = MlflowAgentWriter.__new__(MlflowAgentWriter)
    built._client = client

    assert built.delete_agent(None, "agent") == 1


def test_deleting_stops_on_a_real_failure() -> None:
    built = MlflowAgentWriter.__new__(MlflowAgentWriter)
    built._client = DeletingClient(fail=SERVER_ERROR)

    with pytest.raises(MlflowException):
        built.delete_agent(None, "agent")
