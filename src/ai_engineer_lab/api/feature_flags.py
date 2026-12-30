"""FastAPI route guard for organization feature flags.

Pure claim extraction and feature/menu predicates live in ``core/feature_claims.py`` so
``authentication/`` can use them without importing upward from ``api/``. All public names
are re-exported here for backwards compatibility.
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import HTTPException, Request

from ai_engineer_lab.core.feature_claims import (
    DOCUMENTS,
    HIDE_PREFIX,
    OBSERVABILITY,
    VIEW_SUFFIX,
    access_admin,
    agent_admin,
    budget_admin,
    feature_enabled,
    features_for,
    flags_from_claims,
    job_replay,
    menu_features,
    permissions_from_claims,
    prompt_admin,
    usage_admin,
)


def require_feature(slug: str) -> Callable[[Request], None]:
    """A route dependency that answers 403 unless ``slug`` is on for the caller."""

    def dependency(request: Request) -> None:
        if not feature_enabled(getattr(request.state, "auth_user", None), slug):
            raise HTTPException(403, "This feature is not enabled for your organization.")

    return dependency


__all__ = [
    "DOCUMENTS",
    "HIDE_PREFIX",
    "OBSERVABILITY",
    "VIEW_SUFFIX",
    "access_admin",
    "agent_admin",
    "budget_admin",
    "feature_enabled",
    "features_for",
    "flags_from_claims",
    "job_replay",
    "menu_features",
    "permissions_from_claims",
    "prompt_admin",
    "require_feature",
    "usage_admin",
]
