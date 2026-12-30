"""Pure helpers for token-derived feature flags, permissions, and role-gated menu flags.

Lives under ``core/`` so ``authentication/`` can parse token claims and compute
``/auth/me`` feature flags without importing upward from ``api/feature_flags.py``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ai_engineer_lab.authz import Action
from ai_engineer_lab.authz.backend import ROLE_PERMISSIONS
from ai_engineer_lab.authz.platform import record_is_platform_session, record_platform_role
from ai_engineer_lab.core.config import get_settings

DOCUMENTS = "documents"
OBSERVABILITY = "observability"
HIDE_PREFIX = "hide-"
VIEW_SUFFIX = ":view"


def flags_from_claims(claims: Mapping[str, Any]) -> list[str]:
    """The flag slugs in a verified token; anything that is not a list of strings counts as none."""
    raw = claims.get("feature_flags")
    if not isinstance(raw, list):
        return []
    return sorted({slug for slug in raw if isinstance(slug, str) and slug})


def permissions_from_claims(claims: Mapping[str, Any]) -> list[str]:
    """The permission slugs of the caller's role; anything that is not a list of strings counts as none."""
    raw = claims.get("permissions")
    if not isinstance(raw, list):
        return []
    return sorted({slug for slug in raw if isinstance(slug, str) and slug})


def feature_enabled(record: object, slug: str, *, auth_enabled: bool | None = None) -> bool:
    """Whether ``slug`` is on for the caller whose verified auth record is ``record``."""
    enforced = get_settings().auth_enabled if auth_enabled is None else auth_enabled
    if not enforced:
        return True  # local development without WorkOS has no token to read flags from
    if not isinstance(record, Mapping):
        return False
    if slug == OBSERVABILITY:
        # Platform-wide metrics and consoles belong to the platform supervisor alone.
        return record_platform_role(record) is not None
    if record_is_platform_session(record):
        return False  # a platform session has no tenant: no tenant feature is on
    flags = record.get("feature_flags")
    permissions = record.get("permissions")
    hidden = isinstance(flags, list) and f"{HIDE_PREFIX}{slug}" in flags
    allowed = isinstance(permissions, list) and f"{slug}{VIEW_SUFFIX}" in permissions
    return allowed and not hidden


def features_for(record: object, *, auth_enabled: bool | None = None) -> dict[str, bool]:
    """What the UI may show: one entry per flag the app knows, already honouring enforcement."""
    return {
        slug: feature_enabled(record, slug, auth_enabled=auth_enabled)
        for slug in (DOCUMENTS, OBSERVABILITY)
    }


def _role_grants(record: object, action: Action) -> bool:
    if not isinstance(record, Mapping) or record_is_platform_session(record):
        return False
    return action in ROLE_PERMISSIONS.get(str(record.get("role", "")), {})


def access_admin(record: object, *, auth_enabled: bool | None = None) -> bool:
    """Whether the caller may manage the organization's people (``Action.ORG_MEMBERS_MANAGE``)."""
    enforced = get_settings().auth_enabled if auth_enabled is None else auth_enabled
    if not enforced:
        return False
    return _role_grants(record, Action.ORG_MEMBERS_MANAGE)


def usage_admin(record: object) -> bool:
    """Whether the caller may read the organization's token use (``Action.ORG_USAGE_READ``)."""
    return _role_grants(record, Action.ORG_USAGE_READ)


def budget_admin(record: object) -> bool:
    """Whether the caller may split the organization's budget (``Action.ORG_BUDGET_MANAGE``)."""
    return _role_grants(record, Action.ORG_BUDGET_MANAGE)


def agent_admin(record: object) -> bool:
    """Whether the caller may manage agents (``Action.AGENT_MANAGE``)."""
    return _role_grants(record, Action.AGENT_MANAGE)


def prompt_admin(record: object) -> bool:
    """Whether the caller may write prompt templates (``Action.PROMPT_MANAGE``)."""
    return _role_grants(record, Action.PROMPT_MANAGE)


def job_replay(record: object) -> bool:
    """Whether the caller may retry a failed background job (``Action.JOB_REPLAY``)."""
    return _role_grants(record, Action.JOB_REPLAY)


def menu_features(record: object, *, auth_enabled: bool | None = None) -> dict[str, bool]:
    """All menu-level feature and admin flags returned by ``GET /auth/me``."""
    return {
        **features_for(record, auth_enabled=auth_enabled),
        "access_admin": access_admin(record, auth_enabled=auth_enabled),
        "agent_admin": agent_admin(record),
        "prompt_admin": prompt_admin(record),
        "job_replay": job_replay(record),
        "usage_admin": usage_admin(record),
        "budget_admin": budget_admin(record),
    }
