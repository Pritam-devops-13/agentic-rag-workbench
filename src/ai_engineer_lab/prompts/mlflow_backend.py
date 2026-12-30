"""Prompt templates from the MLflow Prompt Registry.

A template is one registry prompt: ``kind=template`` marks it as a prompt-lab template (as opposed to an agent's
instructions), each version carries its display label (``v1``, ``v2``... the names the API has always shown) in
``template.version``, and the ``production`` alias says which version a caller who names none gets.

Lookup order for an organization is its own workspace, then the platform workspace; with no organization (auth
off) it is the workspace MLflow is already using.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from mlflow import MlflowClient
from mlflow.exceptions import MlflowException

from ai_engineer_lab.core.cache import TenantTTLCache
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.evaluation._text import escape_mlflow_filter_value
from ai_engineer_lab.prompts.template import PromptTemplate, version_key
from ai_engineer_lab.tracking.workspaces import tenant_workspace_name, workspace_context

logger = logging.getLogger(__name__)

PRODUCTION_ALIAS = "production"
STAGING_ALIAS = "staging"
_MAX_RESULTS = 1000


@dataclass(frozen=True)
class StoredPrompt:
    label: str
    description: str
    template: str
    number: int = 0
    tags: dict[str, str] = field(default_factory=dict)
    # When this version was written, in milliseconds since the epoch (MLflow's creation timestamp); None when unknown.
    created_at: int | None = None


def workspace_scopes(settings: Settings, tenant_id: str | None) -> list[tuple[str | None, bool]]:
    """Workspaces to look in, in order, each with whether an error there may be skipped.

    An organization whose workspace does not exist yet simply has no prompts of its own."""
    if tenant_id is None:
        return [(None, False)]
    return [(tenant_workspace_name(tenant_id), True), (settings.prompt_platform_workspace, False)]


def extract_prompt_versions(found: Any) -> list[Any]:
    """Normalize MLflow's ``search_prompt_versions`` return value (paged object or plain sequence)."""
    return list(getattr(found, "prompt_versions", found))


def collect_workspace_names(
    settings: Settings,
    store: PromptStore,
    tenant_id: str | None,
    *,
    kind: str = "template",
) -> list[str]:
    """Sorted prompt names visible across ``workspace_scopes``, skipping missing tenant workspaces."""
    names: set[str] = set()
    for workspace, skippable in workspace_scopes(settings, tenant_id):
        try:
            names.update(store.names(workspace, kind))
        except MlflowException:
            if not skippable:
                raise
    return sorted(names)


class PromptStore(Protocol):
    """What the backend needs from the registry; ``workspace`` is an exact MLflow workspace name, or None for
    the one MLflow is already using."""

    def names(self, workspace: str | None, kind: str = "template") -> list[str]: ...

    def versions(self, name: str, workspace: str | None) -> dict[str, int]:
        """Version label -> MLflow version number; empty when the prompt does not exist there."""
        ...

    def load(self, name: str, number: int | None, workspace: str | None) -> StoredPrompt | None:
        """One version, or the ``production`` one for ``number=None``; None when it does not exist there."""
        ...

    def alias_version(self, name: str, alias: str, workspace: str | None) -> int | None:
        """The version number ``alias`` points at; None when the prompt or the alias does not exist there."""
        ...


def is_missing(exc: MlflowException) -> bool:
    """Whether MLflow is saying "there is no such prompt, version or alias" (as opposed to a real failure).

    A missing prompt is RESOURCE_DOES_NOT_EXIST, but a missing alias comes back as INVALID_PARAMETER_VALUE with
    "... alias staging not found" (seen on MLflow 3.16.0), so that code counts only when the message says not found."""
    if exc.error_code == "RESOURCE_DOES_NOT_EXIST":
        return True
    return exc.error_code == "INVALID_PARAMETER_VALUE" and "not found" in str(exc).lower()


class MlflowPromptStore:
    """Reads through ``MlflowClient``, not ``mlflow.genai.load_prompt``: that function's process-wide cache is
    not keyed by workspace, so one organization could be served another's prompt (scripts/probe_mlflow_registry.py,
    check 1c)."""

    def __init__(self, tracking_uri: str) -> None:
        self._client = MlflowClient(tracking_uri=tracking_uri, registry_uri=tracking_uri)

    def names(self, workspace: str | None, kind: str = "template") -> list[str]:
        with workspace_context(workspace):
            escaped = escape_mlflow_filter_value(kind)
            found = self._client.search_prompts(
                filter_string=f"tag.kind = '{escaped}'", max_results=_MAX_RESULTS
            )
            return sorted(prompt.name for prompt in found)

    def versions(self, name: str, workspace: str | None) -> dict[str, int]:
        with workspace_context(workspace):
            try:
                found = self._client.search_prompt_versions(name, max_results=_MAX_RESULTS)
            except MlflowException as exc:
                if is_missing(exc):
                    return {}
                raise
            return {self._label(item): int(item.version) for item in extract_prompt_versions(found)}

    def load(self, name: str, number: int | None, workspace: str | None) -> StoredPrompt | None:
        with workspace_context(workspace):
            try:
                if number is None:
                    item = self._client.get_prompt_version_by_alias(name, PRODUCTION_ALIAS)
                else:
                    item = self._client.get_prompt_version(name, number)
            except MlflowException as exc:
                if is_missing(exc):
                    return None
                raise
        if item is None:
            return None
        tags = dict(item.tags or {})
        return StoredPrompt(
            label=self._label(item),
            description=tags.get("template.description", ""),
            template=item.template,
            number=int(item.version),
            tags=tags,
            created_at=getattr(item, "creation_timestamp", None),
        )

    def alias_version(self, name: str, alias: str, workspace: str | None) -> int | None:
        with workspace_context(workspace):
            try:
                return int(self._client.get_prompt_version_by_alias(name, alias).version)
            except MlflowException as exc:
                if is_missing(exc):
                    return None
                raise

    @staticmethod
    def _label(item: Any) -> str:
        return (item.tags or {}).get("template.version") or f"v{item.version}"


class MlflowBackend:
    def __init__(
        self,
        settings: Settings,
        store: PromptStore | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._store = store or MlflowPromptStore(settings.mlflow_tracking_uri)
        # Keyed by (tenant_id, (name, requested version)) on purpose.
        self._cache: TenantTTLCache[tuple[str, str], PromptTemplate] = TenantTTLCache(
            lambda: self._settings.prompt_cache_ttl_seconds,
            clock=clock,
        )

    def _scopes(self, tenant_id: str | None) -> list[tuple[str | None, bool]]:
        return workspace_scopes(self._settings, tenant_id)

    def get(self, name: str, version: str | None = None, tenant_id: str | None = None) -> PromptTemplate:
        return self._cache.get_or_load(
            tenant_id,
            (name, version or ""),
            lambda: self._fetch(name, version, tenant_id),
            uncached_errors=(KeyError,),
            on_stale=lambda _key: logger.warning(
                "prompt registry unavailable; serving the last loaded %r", name, exc_info=True
            ),
        )

    def invalidate(self, tenant_id: str | None = None) -> None:
        """Forget what this process cached for an organization, so a change it just made shows at once. Other
        processes see it when their own cache expires."""
        self._cache.invalidate(tenant_id)

    def _resolve_version(
        self, name: str, version: str | None, workspace: str | None
    ) -> tuple[bool, int | None]:
        if version is None:
            return True, None
        labels = self._store.versions(name, workspace)
        if not labels:
            return False, None
        if version not in labels:
            available = ", ".join(sorted(labels, key=version_key))
            raise KeyError(f"Version '{version}' not found for '{name}'. Available: {available}")
        return True, labels[version]

    def _fetch(self, name: str, version: str | None, tenant_id: str | None) -> PromptTemplate:
        for workspace, skippable in self._scopes(tenant_id):
            try:
                found, number = self._resolve_version(name, version, workspace)
                if not found:
                    continue
                stored = self._store.load(name, number, workspace)
            except MlflowException:
                if skippable:
                    logger.debug("no usable prompt registry in workspace %r", workspace, exc_info=True)
                    continue
                raise
            if stored is not None:
                return PromptTemplate(
                    name=name, version=stored.label, description=stored.description, template=stored.template
                )
        raise KeyError(f"Prompt '{name}' not found")

    def list_versions(self, name: str, tenant_id: str | None = None) -> list[str]:
        for workspace, skippable in self._scopes(tenant_id):
            try:
                labels = self._store.versions(name, workspace)
            except MlflowException:
                if skippable:
                    continue
                raise
            if labels:
                return sorted(labels, key=version_key)
        return []

    def list_all(self, tenant_id: str | None = None) -> list[str]:
        return collect_workspace_names(self._settings, self._store, tenant_id, kind="template")
