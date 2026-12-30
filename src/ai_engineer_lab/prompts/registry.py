"""Prompt templates by name and version.

Versions live in the MLflow Prompt Registry (``prompt_backend=mlflow``, the default); ``prompt_backend=seed`` reads
the YAML under ``prompts/seed/`` instead, which tests and CI use so they never touch a live MLflow. Pass
``tenant_id`` to look in an organization's own workspace first, then in the platform's.
"""

from __future__ import annotations

import threading
from typing import Protocol

from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.prompts.template import PromptTemplate

__all__ = ["PromptTemplate", "get", "invalidate", "list_all", "list_versions", "mlflow_tags", "render"]


class PromptBackend(Protocol):
    def get(self, name: str, version: str | None = None, tenant_id: str | None = None) -> PromptTemplate: ...

    def list_versions(self, name: str, tenant_id: str | None = None) -> list[str]: ...

    def list_all(self, tenant_id: str | None = None) -> list[str]: ...


_selected: tuple[object, PromptBackend] | None = None
_backend_lock = threading.Lock()


def _backend() -> PromptBackend:
    """The backend for the current settings, built once per settings object (it holds the prompt cache)."""
    global _selected
    settings = get_settings()
    with _backend_lock:
        if _selected is None or _selected[0] is not settings:
            if settings.prompt_backend == "seed":
                from ai_engineer_lab.prompts.seed_backend import SeedBackend

                backend: PromptBackend = SeedBackend()
            else:
                from ai_engineer_lab.prompts.mlflow_backend import MlflowBackend

                backend = MlflowBackend(settings)
            _selected = (settings, backend)
        return _selected[1]


def get(name: str, version: str | None = None, tenant_id: str | None = None) -> PromptTemplate:
    """Load a prompt by name; no version means the one promoted to production (the newest, for the seed backend).

    Raises KeyError when the prompt or the version does not exist.
    """
    return _backend().get(name, version, tenant_id)


def list_versions(name: str, tenant_id: str | None = None) -> list[str]:
    return _backend().list_versions(name, tenant_id)


def list_all(tenant_id: str | None = None) -> list[str]:
    """Names of the prompt templates a caller can use."""
    return _backend().list_all(tenant_id)


def invalidate(tenant_id: str | None = None) -> None:
    """Drop this process's cached prompts for an organization (after changing one of its prompts)."""
    backend = _backend()
    if hasattr(backend, "invalidate"):
        backend.invalidate(tenant_id)


def render(name: str, variables: dict, version: str | None = None, tenant_id: str | None = None) -> str:
    return get(name, version=version, tenant_id=tenant_id).render(variables)


def mlflow_tags(name: str, version: str | None = None, tenant_id: str | None = None) -> dict[str, str]:
    """Return a dict ready to pass to mlflow.log_params() for lineage tracking."""
    tpl = get(name, version=version, tenant_id=tenant_id)
    return {"prompt_name": tpl.name, "prompt_version": tpl.version, "prompt_lineage": tpl.lineage_tag}
