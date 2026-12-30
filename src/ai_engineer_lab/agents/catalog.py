"""The agents an organization can use, read from the MLflow registry.

Each agent is the ``production`` version of a registry prompt tagged ``kind=agent_definition`` (see spec.py). An
organization's own workspace is read first, then the platform's, and an agent the organization defines replaces a
platform agent of the same name. A definition that fails validation is skipped from the list (and logged), never
run.
"""

from __future__ import annotations

import builtins
import logging
import re
import time
from collections.abc import Callable
from typing import TypeVar

from mlflow.exceptions import MlflowException

from ai_engineer_lab.agents.spec import (
    KIND,
    MODEL_ID_TAG,
    NAME_PATTERN,
    SPEC_TAG,
    AgentDefinition,
    InvalidAgentSpec,
    parse_spec,
)
from ai_engineer_lab.core.cache import TenantTTLCache
from ai_engineer_lab.core.config import Settings, cached_for_settings, get_settings
from ai_engineer_lab.prompts.mlflow_backend import (
    MlflowPromptStore,
    PromptStore,
    StoredPrompt,
    is_missing,
    workspace_scopes,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

__all__ = ["AgentCatalog", "AgentDefinition", "get_catalog"]


class AgentCatalog:
    def __init__(
        self,
        settings: Settings,
        store: PromptStore | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._store = store or MlflowPromptStore(settings.mlflow_tracking_uri)
        self._cache: TenantTTLCache[str, object] = TenantTTLCache(
            lambda: self._settings.prompt_cache_ttl_seconds,
            clock=clock,
        )

    def get(self, name: str, tenant_id: str | None = None) -> AgentDefinition:
        """The production version of agent ``name``. KeyError if there is none; InvalidAgentSpec if it is broken."""
        if not re.fullmatch(NAME_PATTERN, name):
            raise KeyError(f"Agent '{name}' not found")
        return self._cached(tenant_id, name, lambda: self._fetch(name, tenant_id))

    def list(self, tenant_id: str | None = None) -> list[AgentDefinition]:
        """Every valid agent available to the organization, by name."""
        return self._cached(tenant_id, "*", lambda: self._list(tenant_id))

    def placements(self, tenant_id: str | None = None) -> builtins.list[tuple[str, str | None]]:
        """``(name, project_id)`` for every valid agent available to the organization."""
        return [(a.name, a.spec.project_id) for a in self.list(tenant_id)]

    def get_version(self, name: str, number: int, tenant_id: str | None = None) -> AgentDefinition:
        """One specific version, not only the production one: to check or promote it. Never cached.

        An organization that defines the agent is the only place looked in: asking for a version it does not have is a
        miss, never the platform's version of the same name."""
        if not re.fullmatch(NAME_PATTERN, name):
            raise KeyError(f"Agent '{name}' not found")
        for workspace, skippable in workspace_scopes(self._settings, tenant_id):
            try:
                stored = self._store.load(name, number, workspace)
                if stored is not None and stored.tags.get("kind") == KIND:
                    return self._build(name, stored, workspace)
                if self._workspace_has_agent(name, workspace):
                    raise KeyError(f"Agent '{name}' has no version {number}")
            except MlflowException as exc:
                if skippable and is_missing(exc):
                    continue
                raise
        raise KeyError(f"Agent '{name}' not found")

    def _load_alias_in_workspace(
        self, name: str, alias: str, workspace: str | None
    ) -> AgentDefinition | None:
        number = self._store.alias_version(name, alias, workspace)
        if number is None:
            if self._workspace_has_agent(name, workspace):
                raise KeyError(f"Agent '{name}' has no '{alias}' version")
            return None
        stored = self._store.load(name, number, workspace)
        if stored is not None and stored.tags.get("kind") == KIND:
            return self._build(name, stored, workspace)
        return None

    def get_alias(self, name: str, alias: str, tenant_id: str | None = None) -> AgentDefinition:
        """The version an alias such as ``staging`` points at. Never cached.

        An organization that has the agent is the only place looked in: its own agent without that alias is a miss,
        not the platform's agent of the same name."""
        if not re.fullmatch(NAME_PATTERN, name):
            raise KeyError(f"Agent '{name}' not found")
        for workspace, skippable in workspace_scopes(self._settings, tenant_id):
            try:
                found = self._load_alias_in_workspace(name, alias, workspace)
            except MlflowException as exc:
                if skippable and is_missing(exc):
                    continue
                raise
            if found is not None:
                return found
        raise KeyError(f"Agent '{name}' not found")

    def invalidate(self, tenant_id: str | None = None) -> None:
        """Forget what this process cached for an organization, so a change it just made shows at once. Other
        processes see it when their own cache expires."""
        self._cache.invalidate(tenant_id)

    def _workspace_has_agent(self, name: str, workspace: str | None) -> bool:
        production = self._store.load(name, None, workspace)
        return production is not None and production.tags.get("kind") == KIND

    def _list(self, tenant_id: str | None) -> builtins.list[AgentDefinition]:
        names: set[str] = set()
        for workspace, skippable in workspace_scopes(self._settings, tenant_id):
            try:
                names.update(self._store.names(workspace, KIND))
            except MlflowException as exc:
                if skippable and is_missing(exc):
                    continue
                raise
        found: list[AgentDefinition] = []
        for name in sorted(names):
            try:
                found.append(self.get(name, tenant_id))
            except (KeyError, InvalidAgentSpec) as exc:
                logger.warning("agent %r skipped: %s", name, exc)
        return found

    def _fetch(self, name: str, tenant_id: str | None, number: int | None = None) -> AgentDefinition:
        for workspace, skippable in workspace_scopes(self._settings, tenant_id):
            try:
                stored = self._store.load(name, number, workspace)
            except MlflowException as exc:
                if skippable and is_missing(exc):
                    continue
                raise
            # A prompt that is not tagged as an agent (a template, an agent's stage prompt) is never an agent.
            if stored is None or stored.tags.get("kind") != KIND:
                continue
            return self._build(name, stored, workspace)
        raise KeyError(f"Agent '{name}' not found")

    @staticmethod
    def _build(name: str, stored: StoredPrompt, workspace: str | None) -> AgentDefinition:
        return AgentDefinition(
            name=name,
            version=stored.number,
            instructions=stored.template,
            spec=parse_spec(name, stored.tags.get(SPEC_TAG)),
            workspace=workspace,
            model_id=stored.tags.get(MODEL_ID_TAG),
            updated_at=stored.created_at,
        )

    def _cached(self, tenant_id: str | None, item_key: str, load: Callable[[], T]) -> T:
        """Fresh within the TTL; the last loaded value is served while the registry is failing. A miss or an
        invalid definition is not cached."""
        return self._cache.get_or_load(  # type: ignore[return-value]
            tenant_id,
            item_key,
            load,
            uncached_errors=(KeyError, InvalidAgentSpec),
            on_stale=lambda key: logger.warning(
                "agent registry unavailable; serving the last loaded %r", key, exc_info=True
            ),
        )


_shared: tuple[object, AgentCatalog] | None = None


def get_catalog() -> AgentCatalog:
    """The process's catalog (it holds the cache), rebuilt only if the settings object changes."""
    global _shared
    settings = get_settings()
    _shared = cached_for_settings(_shared, settings, AgentCatalog)
    return _shared[1]
