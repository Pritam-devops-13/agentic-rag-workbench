"""Writing to an organization's own MLflow registry workspace: what both prompt templates and agents need.

Each kind of prompt (a template, an agent's definition) has its own small writer on top of this; the operations here
do not care what the prompt is for. ``tenant_id`` None means the workspace already in use (authentication off).
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from typing import Any

from mlflow import MlflowClient
from mlflow.exceptions import MlflowException

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.evaluation._text import escape_mlflow_filter_value
from ai_engineer_lab.prompts.mlflow_backend import (
    PRODUCTION_ALIAS,
    STAGING_ALIAS,
    extract_prompt_versions,
    is_missing,
)
from ai_engineer_lab.tracking.workspaces import tenant_context

_MAX_RESULTS = 1000


class RegistryWriter:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        uri = settings.mlflow_tracking_uri
        self._client = MlflowClient(tracking_uri=uri, registry_uri=uri)

    def _in(self, tenant_id: str | None) -> AbstractContextManager[str | None]:
        # Guard before reading ``self._settings`` so unit tests constructing via ``__new__`` with ``tenant_id=None`` work.
        if not tenant_id:
            return nullcontext(None)
        return tenant_context(self._settings, tenant_id)

    def prompt_kind(self, tenant_id: str | None, name: str) -> str | None:
        """The ``kind`` of the newest version of prompt ``name`` in the workspace, None if there is no such prompt."""
        with self._in(tenant_id):
            try:
                found = self._client.search_prompt_versions(name, max_results=_MAX_RESULTS)
            except MlflowException as exc:
                if is_missing(exc):
                    return None
                raise
            items = extract_prompt_versions(found)
            if not items:
                return None
            newest = max(items, key=lambda item: int(item.version))
            return (newest.tags or {}).get("kind", "")

    def names_of_kind(self, tenant_id: str | None, kind: str) -> list[str]:
        with self._in(tenant_id):
            escaped = escape_mlflow_filter_value(kind)
            found = self._client.search_prompts(
                filter_string=f"tag.kind = '{escaped}'", max_results=_MAX_RESULTS
            )
            return sorted(prompt.name for prompt in found)

    def version_numbers(self, tenant_id: str | None, name: str) -> list[int]:
        with self._in(tenant_id):
            try:
                found = self._client.search_prompt_versions(name, max_results=_MAX_RESULTS)
            except MlflowException as exc:
                if is_missing(exc):
                    return []
                raise
            return sorted(int(item.version) for item in extract_prompt_versions(found))

    def version_tags(self, tenant_id: str | None, name: str) -> dict[int, dict[str, str]]:
        """Every version's tags, in one call: ``{version number: {tag: value}}``."""
        with self._in(tenant_id):
            try:
                found = self._client.search_prompt_versions(name, max_results=_MAX_RESULTS)
            except MlflowException as exc:
                if is_missing(exc):
                    return {}
                raise
            return {
                int(item.version): dict(item.tags or {}) for item in extract_prompt_versions(found)
            }

    def set_version_tag(self, tenant_id: str | None, name: str, version: int, key: str, value: str) -> None:
        """A version's text is immutable, but its tags are not: this is how a measurement is attached to it."""
        with self._in(tenant_id):
            self._client.set_prompt_version_tag(name, version, key, value)

    def register_version(self, tenant_id: str | None, name: str, template: str, tags: dict[str, str], message: str) -> int:
        with self._in(tenant_id):
            created = self._client.register_prompt(name=name, template=template, commit_message=message, tags=tags)
            return int(created.version)

    def alias(self, tenant_id: str | None, name: str, alias: str) -> int | None:
        with self._in(tenant_id):
            try:
                return int(self._client.get_prompt_version_by_alias(name, alias).version)
            except MlflowException as exc:
                if is_missing(exc):
                    return None
                raise

    def set_alias(self, tenant_id: str | None, name: str, alias: str, version: int) -> None:
        with self._in(tenant_id):
            self._client.set_prompt_alias(name, alias, version)

    def delete_prompt(self, tenant_id: str | None, name: str) -> int:
        """Remove every version and alias of prompt ``name`` from the workspace; how many versions there were."""
        with self._in(tenant_id):
            for alias in (PRODUCTION_ALIAS, STAGING_ALIAS):
                self._ignoring_missing(self._client.delete_prompt_alias, name, alias)
            try:
                found = self._client.search_prompt_versions(name, max_results=_MAX_RESULTS)
                versions = [int(item.version) for item in extract_prompt_versions(found)]
            except MlflowException as exc:
                if is_missing(exc):
                    versions = []
                else:
                    raise
            for version in versions:
                self._ignoring_missing(self._client.delete_prompt_version, name, str(version))
            self._ignoring_missing(self._client.delete_prompt, name)
            return len(versions)

    @staticmethod
    def _ignoring_missing(call: Callable[..., Any], *args: Any) -> None:
        """Deleting is repeatable: something that is already gone is what was wanted."""
        try:
            call(*args)
        except MlflowException as exc:
            if not is_missing(exc):
                raise
