"""Who may see and run which agents, when an administrator has placed some of them in a workspace.

An agent whose spec has no ``project_id`` is organization-wide: every member who may run agents runs it, exactly as before.
One that has a ``project_id`` is a workspace agent: WorkOS answers ``agent:run`` on its resource (the workspace's roles carry
it down), and an administrator, who manages every agent, always may. Everything fails closed: a WorkOS error, a missing
membership or no WorkOS at all means a workspace agent is not shown and not run, never the reverse.

A person is told nothing about a workspace agent they may not run: it is "not found" on every route, in lists, and as a
hand-off target (graphs/supervisor.py ``allowed_agents``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Sequence

from ai_engineer_lab.agents.catalog import get_catalog
from ai_engineer_lab.agents.policy import Grants, RefreshingPolicy
from ai_engineer_lab.authz import Action, AuthenticatedUser, Resource, ResourceType
from ai_engineer_lab.authz import seam as _seam
from ai_engineer_lab.authz.sync import can_sync, run_sync
from ai_engineer_lab.graphs.tools import TOOLS

logger = logging.getLogger(__name__)

CONCURRENCY = 8


def agent_resource(user: AuthenticatedUser, name: str) -> Resource:
    return Resource(ResourceType.AGENT, name, user.tenant_id, shared=True)


async def _is_administrator(user: AuthenticatedUser) -> bool:
    try:
        return bool(await _seam.can(user, Action.AGENT_MANAGE))
    except Exception as exc:  # the seam denies on its own failures; this is only a belt
        logger.warning("agent admin check failed: %s", type(exc).__name__)
        return False


async def runnable_workspace_agents(user: AuthenticatedUser, names: Iterable[str]) -> set[str]:
    """Of these workspace agents, the ones this person may run. Concurrent, bounded, and never raises."""
    wanted = sorted(set(names))
    if not wanted:
        return set()
    if await _is_administrator(user):
        return set(wanted)
    limit = asyncio.Semaphore(CONCURRENCY)

    async def one(name: str) -> bool:
        async with limit:
            try:
                return bool(await _seam.can(user, Action.AGENT_USE, agent_resource(user, name)))
            except Exception as exc:
                logger.warning("agent access check failed: %s", type(exc).__name__)
                return False

    verdicts = await asyncio.gather(*(one(n) for n in wanted))
    return {n for n, ok in zip(wanted, verdicts, strict=True) if ok}


def may_run(user: AuthenticatedUser, name: str, project_id: str | None) -> bool:
    """For a sync route: may this person run agent ``name`` (placed in ``project_id``, or in no workspace)?"""
    if project_id is None:
        return True
    return name in run_sync(runnable_workspace_agents, user, [name])


def visible_names(
    user: AuthenticatedUser, placements: Sequence[tuple[str, str | None]]
) -> set[str] | None:
    """The names of the agents this person may see or run, given ``(name, project_id)`` for every agent of the
    organization; None only when no agent is placed in a workspace. When any workspace agent exists, a concrete
    set is returned (containing every agent for administrators)."""
    in_workspaces = [name for name, project in placements if project is not None]
    if not in_workspaces:
        return None
    allowed = run_sync(runnable_workspace_agents, user, in_workspaces)
    return {name for name, project in placements if project is None or name in allowed}


# The action behind each permission a tool declares (``Tool.requires`` holds the action's value). A closed list: a tool that names a
# permission missing here is not held by anyone until it is added, never allowed because nobody looked.
TOOL_ACTIONS: dict[str, Action] = {Action.TOOL_WEB_SEARCH.value: Action.TOOL_WEB_SEARCH}


def held_tool_permissions(user: AuthenticatedUser) -> frozenset[str]:
    """Of the permissions that agent tools declare (``Tool.requires``), the ones this person holds now. One that is not in
    ``TOOL_ACTIONS``, or whose check fails, is not held."""
    held: set[str] = set()
    for slug in sorted({tool.requires for tool in TOOLS.values() if tool.requires}):
        action = TOOL_ACTIONS.get(slug)
        if action is None:
            logger.warning("tool permission %s has no action registered in TOOL_ACTIONS; treating it as not held", slug)
            continue
        try:
            if can_sync(user, action):
                held.add(slug)
        except Exception as exc:  # a check that fails is a permission that is not held
            logger.warning("tool permission check failed for %s: %s", slug, type(exc).__name__)
    return frozenset(held)


def live_run_policy(
    user: AuthenticatedUser,
    tenant_id: str | None,
    *,
    ttl_seconds: float,
    initial_agents: Sequence[str] | None,
) -> RefreshingPolicy:
    """What this person may do, asked again by a running agent at its boundaries (agents/policy.py), at most once per TTL.

    ``initial_agents`` is the answer the request has just worked out (None: unrestricted), so the run does not repeat the
    question at its first step. When the catalog cannot be read at a refresh the answer is *unverified* and the run stops,
    where the request-time filter above answers "no agents" instead: a run that is already going must not continue on a
    list nobody can confirm. WorkOS errors are the seam's to turn into a denial (it denies on its own failures), so those
    arrive as a denial, not as unverified: still closed, only worded differently."""

    def source() -> Grants:
        placements = get_catalog().placements(tenant_id)
        return Grants.of(agents=visible_names(user, placements), permissions=held_tool_permissions(user))

    return RefreshingPolicy(
        source,
        ttl_seconds=ttl_seconds,
        initial=Grants.of(agents=initial_agents, permissions=held_tool_permissions(user)),
    )
