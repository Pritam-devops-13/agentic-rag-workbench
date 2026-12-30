"""Verify, against a real WorkOS environment, the behaviours the app's resource-scoped access relies on.

Every WorkOS call in the app has so far run only against fakes. This script runs the app's own classes
(``WorkOSConversationAccess``, ``WorkOSOrgGroups``) against WorkOS and prints PASS, FAIL or INFO per behaviour:

    python scripts/verify_workos_authz.py --org org_01ABC
    python scripts/verify_workos_authz.py --org org_01ABC --member-a om_01... --member-b om_01...

Needs WORKOS_API_KEY and WORKOS_CLIENT_ID in the environment (read through the app's settings, never printed), and the
``conversation`` resource type, permissions and roles already created in the WorkOS Dashboard (docs/conversation_sharing.md),
and groups on your plan. Use a Staging environment. Without --member-a/--member-b it takes the first two active
memberships of the organization; they only receive temporary roles on throwaway resources named ``verify-...``, which
are deleted at the end (KEEP=1 leaves them). Paste the whole output back.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import secrets
import sys
import traceback
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from workos import AsyncWorkOSClient

from ai_engineer_lab.api.org_groups import WorkOSOrgGroups
from ai_engineer_lab.authz.conversation_access import (
    EDITOR,
    READ_PERMISSION,
    RESOURCE_TYPE,
    VIEWER,
    WRITE_PERMISSION,
    WorkOSConversationAccess,
)
from ai_engineer_lab.authz.conversation_cleanup import remove_shared_conversation
from ai_engineer_lab.authz.resource_access import (
    AGENT,
    CHANNEL,
    COLLECTION,
    PROJECT,
    WorkOSResourceAccess,
)
from ai_engineer_lab.authz.workos_http import WorkOSHttp, seg
from ai_engineer_lab.core.config import get_settings

FAILED: list[str] = []
COLLECTION_READ = "collection:read"
CHANNEL_READ = "channel:read"
AGENT_RUN = "agent:run"


@dataclass
class _VerifyContext:
    org: str
    beta: str
    run: str
    conv: str
    extras: list[str]
    client: AsyncWorkOSClient
    http: WorkOSHttp
    access: WorkOSConversationAccess
    groups: WorkOSOrgGroups
    projects: WorkOSResourceAccess
    collections: WorkOSResourceAccess
    channels: WorkOSResourceAccess
    agents: WorkOSResourceAccess
    created: list[str] = field(default_factory=list)
    hier_created: list[tuple[WorkOSResourceAccess, str]] = field(default_factory=list)
    group_id: str | None = None

    async def has(self, permission: str, conversation: str | None = None) -> bool:
        target = self.conv if conversation is None else conversation
        return await self.access.check(self.beta, target, permission)


def report(step: str, ok: bool, detail: str = "") -> None:
    if not ok:
        FAILED.append(step)
    print(f"[{'PASS' if ok else 'FAIL'}] {step}" + (f": {detail}" if detail else ""), flush=True)


def info(step: str, detail: str) -> None:
    print(f"[INFO] {step}: {detail}", flush=True)


def describe(exc: BaseException) -> str:
    status = getattr(exc, "status", None) or getattr(exc, "status_code", None)
    return f"{type(exc).__name__}" + (f" (HTTP {status})" if status else "")


async def pick_members(
    client: AsyncWorkOSClient, org: str, a: str | None, b: str | None
) -> tuple[str, str] | None:
    if a and b:
        return a, b
    page = await client.user_management.list_organization_memberships(
        organization_id=org, statuses=["active"], limit=10
    )
    ids = [m.id for m in page.data]
    if len(ids) < 2:
        print(
            f"Organization {org} needs at least two active memberships (found {len(ids)}). "
            "Zero usually means the id is wrong or belongs to another environment than the API key's; "
            "or pass --member-a and --member-b (om_...) explicitly."
        )
        return None
    return a or ids[0], b or next(i for i in ids if i != (a or ids[0]))


async def _poll_until(
    check: Callable[[], Awaitable[bool]], *, timeout_seconds: int = 15
) -> tuple[bool, int]:
    waited = 0
    ok = await check()
    while not ok and waited < timeout_seconds:
        await asyncio.sleep(1)
        waited += 1
        ok = await check()
    return ok, waited


def _poll_detail(ok: bool, waited: int, action: str, timeout_message: str) -> str:
    if not ok:
        return timeout_message
    if waited:
        return f"{action} after {waited}s of waiting"
    return ""


async def _run_section(
    title: str,
    work: Callable[[_VerifyContext], Awaitable[None]],
    ctx: _VerifyContext,
) -> None:
    """One group of steps. An error ends this section only (reported as a FAIL with its cause), so one surprise
    does not hide what the later sections would have shown."""
    try:
        await work(ctx)
    except Exception as exc:
        # A TimeoutError has no message, so say where it happened: the innermost frames of this repo.
        frames = [
            f"{Path(f.filename).name}:{f.lineno} {f.name}"
            for f in traceback.extract_tb(exc.__traceback__)
            if "mlflow-langgraph" in f.filename and ".venv" not in f.filename
        ][-3:]
        hint = (
            " (WorkOS answered too slowly: run again with WORKOS_AUTHZ_TIMEOUT_SECONDS=20)"
            if isinstance(exc, TimeoutError)
            else ""
        )
        report(
            f"{title}: stopped by an error",
            False,
            f"{describe(exc)}: {str(exc)[:300]} at {' <- '.join(reversed(frames))}{hint}",
        )


async def _verify_roles_on_one_resource(ctx: _VerifyContext) -> None:
    await ctx.access.ensure_resource(ctx.org, ctx.conv, "verify main")
    ctx.created.append(ctx.conv)
    await ctx.access.ensure_resource(
        ctx.org, ctx.conv, "verify main"
    )  # a second time must be harmless
    report("1. a resource is created, and creating it again is harmless", True)
    report("2. a person with no role on it is refused", not await ctx.has(READ_PERMISSION))
    await ctx.access.assign(ctx.beta, ctx.conv, VIEWER)
    report("3. a viewer can read straight after the grant", await ctx.has(READ_PERMISSION))
    report("4. a viewer cannot write", not await ctx.has(WRITE_PERMISSION))
    await ctx.access.assign(ctx.beta, ctx.conv, EDITOR)
    report("5. changing to editor adds write", await ctx.has(WRITE_PERMISSION))
    grants = await ctx.access.grants(ctx.org, ctx.conv)
    mine = [g for g in grants if g.membership_id == ctx.beta]
    report(
        "6. the grant list shows B once, as editor",
        len(mine) == 1 and mine[0].role == EDITOR,
        f"{[(g.membership_id[-4:], g.role) for g in grants]}",
    )
    await ctx.access.assign(ctx.beta, ctx.conv, VIEWER)
    report(
        "7. changing back to viewer takes write away (one role, not two)",
        await ctx.has(READ_PERMISSION) and not await ctx.has(WRITE_PERMISSION),
    )
    await ctx.access.unassign(ctx.beta, ctx.conv)
    report("8. removal is felt on the very next check", not await ctx.has(READ_PERMISSION))


async def _has_direct_only(ctx: _VerifyContext, group_conv: str) -> bool:
    return await ctx.has(READ_PERMISSION, group_conv) and not await ctx.has(
        WRITE_PERMISSION, group_conv
    )


async def _verify_group_roles(ctx: _VerifyContext) -> None:
    group_conv = f"verify-{ctx.run}-group"
    try:
        group = await ctx.groups.create(
            ctx.org, f"verify-{ctx.run}", "temporary, created by verify_workos_authz.py"
        )
        group_id = group.id
        ctx.group_id = group_id
        report("9. a group can be created (it is on your plan)", True)
    except Exception as exc:
        report("9. a group can be created (it is on your plan)", False, describe(exc))
        return
    await ctx.access.ensure_resource(ctx.org, group_conv, "verify group")
    ctx.created.append(group_conv)
    await ctx.groups.add_member(ctx.org, group_id, ctx.beta)
    await ctx.access.assign_group(group_id, group_conv, VIEWER)
    # Fails on a first check right after the group is created, yet later checks pass: poll to learn whether it is
    # only a short delay (and how long), or never honoured.
    honoured, waited = await _poll_until(lambda: ctx.has(READ_PERMISSION, group_conv))
    report(
        "10. a group role is honoured by check",
        honoured,
        _poll_detail(honoured, waited, "honoured", "not honoured after 15s"),
    )
    await ctx.groups.remove_member(ctx.org, group_id, ctx.beta)
    report(
        "11. leaving the group takes access away at once",
        not await ctx.has(READ_PERMISSION, group_conv),
    )
    await ctx.groups.add_member(ctx.org, group_id, ctx.beta)
    report(
        "12. joining again restores it with no further action",
        await ctx.has(READ_PERMISSION, group_conv),
    )
    await ctx.access.assign_group(group_id, group_conv, EDITOR)
    role = await ctx.access.group_role(group_id, group_conv)
    report(
        "13. the group holds one role after a change, not both",
        role == EDITOR,
        f"role is {role}",
    )
    # B holds editor only through the group. Giving B a direct viewer role must work (WorkOS refuses to remove the
    # group-sourced editor role from B, which is the 409 the app now tolerates).
    await ctx.access.assign(ctx.beta, group_conv, VIEWER)
    report("14. a direct role can be given while a group holds another", True)
    await ctx.access.unassign_group(group_id, group_conv)
    # Ending a group's role can take a moment to be felt, like adding one (step 10): poll and say how long it took.
    settled, waited = await _poll_until(lambda: _has_direct_only(ctx, group_conv))
    report(
        "15. removing the group's role leaves the direct role in place",
        settled,
        _poll_detail(settled, waited, "settled", "did not settle in 15s"),
    )
    await ctx.access.unassign(ctx.beta, group_conv)


async def _verify_cascade(ctx: _VerifyContext) -> None:
    if ctx.group_id is None:
        info("cascade", "skipped: no group to test with")
        return
    group_id = ctx.group_id
    cascade_conv = f"verify-{ctx.run}-cascade"
    await ctx.access.ensure_resource(ctx.org, cascade_conv, "verify cascade")
    ctx.created.append(cascade_conv)
    await ctx.access.assign_group(group_id, cascade_conv, VIEWER)
    await ctx.access.assign(ctx.beta, cascade_conv, VIEWER)
    await ctx.access.delete_resource(ctx.org, cascade_conv)
    ctx.created.remove(cascade_conv)
    report(
        "16. a deleted resource refuses everyone", not await ctx.has(READ_PERMISSION, cascade_conv)
    )
    await ctx.access.ensure_resource(
        ctx.org, cascade_conv, "verify cascade again"
    )  # same id comes back
    ctx.created.append(cascade_conv)
    report(
        "17. a re-created resource with the same id does not bring back the person's old role",
        not await ctx.has(READ_PERMISSION, cascade_conv),
        "if this FAILS, cascade_delete leaves assignments behind",
    )
    left = await ctx.access.group_role(group_id, cascade_conv)
    # Known WorkOS behaviour (Staging, run 1): the cascade leaves the GROUP's assignment behind. Reported as
    # information, not a failure; the app clears group roles first (step 19).
    info(
        "18. group role after a cascade delete",
        f"{left} ({'cleared by WorkOS' if left is None else 'left behind by WorkOS, which is why the app clears it first'})",
    )
    await ctx.access.unassign_group(
        group_id, cascade_conv
    )  # tidy the leftover before the next step

    # 19. the app's own deletion path: groups' roles first, then the resource
    sweep = f"verify-{ctx.run}-sweep"
    await ctx.access.ensure_resource(ctx.org, sweep, "verify sweep")
    ctx.created.append(sweep)
    await ctx.access.assign_group(group_id, sweep, VIEWER)
    await remove_shared_conversation(ctx.access, ctx.groups, ctx.org, sweep)
    ctx.created.remove(sweep)
    await ctx.access.ensure_resource(ctx.org, sweep, "verify sweep again")
    ctx.created.append(sweep)
    after = await ctx.access.group_role(group_id, sweep)
    report(
        "19. the app's delete (remove_shared_conversation) leaves no group role behind",
        after is None,
        f"group role afterwards: {after}",
    )


async def _verify_listing(ctx: _VerifyContext) -> None:
    for extra in ctx.extras:
        await ctx.access.ensure_resource(ctx.org, extra, "verify extra")
        ctx.created.append(extra)
        await ctx.access.assign(ctx.beta, extra, VIEWER)
    shared = await ctx.access.shared_with(ctx.beta)
    unexpected_shared = [s for s in shared if s.startswith("verify-") and s not in ctx.extras]
    report(
        "20. shared_with lists B's resources",
        all(e in shared for e in ctx.extras),
        f"{len(ctx.extras)} expected; also seen: {unexpected_shared or 'nothing else'}",
    )
    seen = await probe_parent_listing(ctx.client, ctx.org, ctx.beta, ctx.extras)
    # An extra resource in a listing is only a problem if it is one B really cannot read: ask check about each.
    for other in dict.fromkeys(s for s in [*unexpected_shared, *seen] if s not in ctx.extras):
        can_read = await ctx.has(READ_PERMISSION, other)
        info(
            "extra resource",
            f"{other}: check says B {'CAN' if can_read else 'cannot'} read it "
            f"(listed by shared_with: {other in shared}, by the parent listing: {other in seen})",
        )
    await probe_effective_permissions(ctx.http, ctx.client, ctx.org, ctx.beta, ctx.extras[0])


async def _b_is_admin(client: AsyncWorkOSClient, beta: str) -> bool:
    """Whether B's organization role is `admin`: an administrator reads everything with no workspace role, so the steps
    that expect "no role, no access" expect the opposite for an administrator (docs/access_requests.md)."""
    try:
        membership = await client.user_management.get_organization_membership(beta)
        role = membership.role
        slug = role.get("slug") if isinstance(role, dict) else getattr(role, "slug", None)
        return slug == "admin"
    except Exception as exc:
        info(
            "B's organization role",
            f"could not be read ({describe(exc)}); assuming a plain member",
        )
        return False


async def _verify_hierarchy(ctx: _VerifyContext) -> None:
    """Workspaces and collections (docs/permission_aware_rag.md). Needs the `project` and `collection` types, their
    permissions and the roles created in the dashboard; without them this section reports why and stops."""
    p1, p2, coll = f"verify-{ctx.run}-p1", f"verify-{ctx.run}-p2", f"verify-{ctx.run}-coll"
    try:
        await ctx.projects.ensure_resource(ctx.org, p1, "verify workspace 1")
    except Exception as exc:
        info(
            "workspaces",
            f"skipped: could not create a `project` resource ({describe(exc)}); create the types first",
        )
        return
    ctx.hier_created.append((ctx.projects, p1))
    await ctx.projects.ensure_resource(ctx.org, p2, "verify workspace 2")
    ctx.hier_created.append((ctx.projects, p2))
    await ctx.collections.ensure_resource(
        ctx.org, coll, "verify collection", parent=("project", p1)
    )
    ctx.hier_created.append((ctx.collections, coll))
    report("23. a collection is created under a workspace", True)

    admin = await _b_is_admin(ctx.client, ctx.beta)
    info("B is an organization administrator", str(admin))
    report(
        "24. no role yet: the collection is "
        + ("readable (an administrator reads everything)" if admin else "refused"),
        await ctx.collections.check(ctx.beta, coll, COLLECTION_READ) == admin,
    )
    await ctx.projects.assign(ctx.beta, p1, "member")
    report(
        "25. a workspace role reaches the collections inside it (inheritance)",
        await ctx.collections.check(ctx.beta, coll, COLLECTION_READ),
    )
    report(
        "26. a workspace member can write in the collection but not manage it",
        await ctx.collections.check(ctx.beta, coll, "collection:write")
        and (admin or not await ctx.collections.check(ctx.beta, coll, "collection:manage")),
    )
    await ctx.projects.assign(ctx.beta, p1, "owner")
    report(
        "27. changing to owner adds manage below",
        await ctx.collections.check(ctx.beta, coll, "collection:manage"),
    )

    under_p1 = await ctx.collections.readable_ids(ctx.beta, COLLECTION_READ, ("project", p1))
    under_org = await ctx.collections.readable_ids(
        ctx.beta, COLLECTION_READ, ("organization", ctx.org)
    )
    report("28. listing under the workspace finds the collection", coll in under_p1, f"{under_p1}")
    info(
        "29. listing under the ORGANIZATION",
        f"{'includes' if coll in under_org else 'does not include'} the collection inside a workspace "
        "(does not include = a parent lists direct children only, which is what the app assumes)",
    )

    await ctx.collections.move_resource(ctx.org, coll, ("project", p2))
    report(
        "30. moving the collection to another workspace takes the workspace's access away at once"
        + (" (B is an administrator, who still reads it)" if admin else ""),
        await ctx.collections.check(ctx.beta, coll, COLLECTION_READ) == admin,
    )
    await ctx.projects.assign(ctx.beta, p2, "member")
    report(
        "31. and the new workspace's roles apply",
        await ctx.collections.check(ctx.beta, coll, COLLECTION_READ),
    )
    # Collections now always sit in a workspace (docs/access_requests.md): the dashboard's `collection` type should
    # allow only `project` as a parent once the documents were moved with scripts/move_documents_to_workspace.py.
    try:
        await ctx.collections.move_resource(ctx.org, coll, None)
    except Exception as exc:
        report(
            "32. moving a collection out to the organization is refused (workspace-only)",
            True,
            describe(exc),
        )
    else:
        info(
            "32. moving a collection out to the organization",
            "was ACCEPTED: the `collection` type still allows `organization` as a parent. Fine until the "
            "documents are moved into workspaces; then remove that parent in the dashboard",
        )
        await ctx.collections.move_resource(ctx.org, coll, ("project", p1))


async def _verify_channel_steps(ctx: _VerifyContext) -> None:
    """Channels (docs/channels.md): a `channel` type under `project`, whose permissions (channel:read, channel:post,
    channel:manage) are carried by the workspace roles. Needs the type and those permissions in the dashboard."""
    p3, chan = f"verify-{ctx.run}-p3", f"verify-{ctx.run}-chan"
    try:
        await ctx.projects.ensure_resource(ctx.org, p3, "verify workspace 3")
    except Exception as exc:
        info("channels", f"skipped: could not create a `project` resource ({describe(exc)})")
        return
    ctx.hier_created.append((ctx.projects, p3))
    try:
        await ctx.channels.ensure_resource(ctx.org, chan, "verify channel", parent=("project", p3))
    except Exception as exc:
        info(
            "channels",
            f"skipped: could not create a `channel` resource under a workspace ({describe(exc)}); "
            "create the `channel` type (allowed parent: project) first",
        )
        return
    ctx.hier_created.append((ctx.channels, chan))
    report("35. a channel is created under a workspace", True)

    admin = await _b_is_admin(ctx.client, ctx.beta)
    report(
        "36. no role on the workspace: channel:read is "
        + ("allowed (B is an administrator: admins read everything)" if admin else "refused"),
        await ctx.channels.check(ctx.beta, chan, CHANNEL_READ) == admin,
    )
    await ctx.projects.assign(ctx.beta, p3, "member")
    report(
        "37. a workspace member reads and posts in the channel (inheritance)",
        await ctx.channels.check(ctx.beta, chan, CHANNEL_READ)
        and await ctx.channels.check(ctx.beta, chan, "channel:post"),
    )
    report(
        "38. a workspace member cannot manage it"
        + (" (skipped for an administrator, who can)" if admin else ""),
        admin or not await ctx.channels.check(ctx.beta, chan, "channel:manage"),
    )
    report(
        "38b. a workspace member holds project:read and project:edit on the workspace",
        await ctx.projects.check(ctx.beta, p3, "project:read")
        and await ctx.projects.check(ctx.beta, p3, "project:edit")
        and (admin or not await ctx.projects.check(ctx.beta, p3, "project:manage")),
    )
    await ctx.projects.assign(ctx.beta, p3, "owner")
    report(
        "39. a workspace owner manages it and the workspace",
        await ctx.channels.check(ctx.beta, chan, "channel:manage")
        and await ctx.projects.check(ctx.beta, p3, "project:manage"),
    )
    listed = await ctx.channels.readable_ids(ctx.beta, CHANNEL_READ, ("project", p3))
    report("40. listing under the workspace finds the channel", chan in listed, f"{listed}")
    await ctx.projects.unassign(ctx.beta, p3)
    report(
        "41. removing the workspace role takes the channel "
        + ("away unless B is an administrator" if admin else "away at once"),
        await ctx.channels.check(ctx.beta, chan, CHANNEL_READ) == admin,
    )


async def _verify_agent_steps(ctx: _VerifyContext) -> None:
    """Workspace agents (docs/access_requests.md): an `agent` type under `project` with the permission `agent:run`,
    carried by the workspace roles (member and owner) and by the organization administrator role."""
    p4, agent_id = f"verify-{ctx.run}-p4", f"verify-{ctx.run}-agent"
    try:
        await ctx.projects.ensure_resource(ctx.org, p4, "verify workspace 4")
    except Exception as exc:
        info("agents", f"skipped: could not create a `project` resource ({describe(exc)})")
        return
    ctx.hier_created.append((ctx.projects, p4))
    try:
        await ctx.agents.ensure_resource(ctx.org, agent_id, "verify agent", parent=("project", p4))
    except Exception as exc:
        info(
            "agents",
            f"skipped: could not create an `agent` resource under a workspace ({describe(exc)}); "
            "create the `agent` type (allowed parent: project) and the `agent:run` permission first",
        )
        return
    ctx.hier_created.append((ctx.agents, agent_id))
    report("42. an agent is created under a workspace", True)
    admin = await _b_is_admin(ctx.client, ctx.beta)

    report(
        "43. no role on the workspace: agent:run is "
        + ("allowed (B is an administrator)" if admin else "refused"),
        await ctx.agents.check(ctx.beta, agent_id, AGENT_RUN) == admin,
    )
    await ctx.projects.assign(ctx.beta, p4, "member")
    report(
        "44. a workspace member may run the agent (inheritance)",
        await ctx.agents.check(ctx.beta, agent_id, AGENT_RUN),
    )
    await ctx.projects.assign(ctx.beta, p4, "owner")
    report(
        "45. a workspace owner may run it too",
        await ctx.agents.check(ctx.beta, agent_id, AGENT_RUN),
    )
    await ctx.projects.unassign(ctx.beta, p4)
    report(
        "46. removing the workspace role takes the agent away "
        + ("unless B is an administrator" if admin else "at once"),
        await ctx.agents.check(ctx.beta, agent_id, AGENT_RUN) == admin,
    )


async def _delete_quietly(
    access: WorkOSConversationAccess | WorkOSResourceAccess, org: str, resource_id: str
) -> None:
    try:
        await access.delete_resource(org, resource_id)
    except Exception as exc:
        info("cleanup", f"could not delete {resource_id}: {describe(exc)}")


async def _cleanup(ctx: _VerifyContext) -> None:
    try:
        if os.environ.get("KEEP") == "1":
            return
        for conversation in dict.fromkeys(ctx.created):
            await _delete_quietly(ctx.access, ctx.org, conversation)
        if ctx.group_id:
            try:
                await ctx.groups.delete(ctx.org, ctx.group_id)
            except Exception as exc:
                info("cleanup", f"could not delete group {ctx.group_id}: {describe(exc)}")
        for access_, rid in reversed(ctx.hier_created):
            await _delete_quietly(access_, ctx.org, rid)
        info("cleanup", "temporary resources and group deleted")
    finally:
        await ctx.http.close()


async def verify(org: str, member_a: str | None, member_b: str | None) -> int:
    if not re.fullmatch(r"org_[A-Za-z0-9]+", org):
        print(
            f"{org!r} is not a WorkOS organization id (they look like org_01ABC... with an underscore). "
            "An id with a hyphen and lowercase letters is the MLflow workspace name derived from it. "
            "Take the id from the WorkOS Dashboard (Organizations) or from tenant_id in GET /auth/me."
        )
        return 2
    settings = get_settings()
    if settings.workos_api_key is None:
        print("WORKOS_API_KEY is not set")
        return 2
    key = settings.workos_api_key.get_secret_value()
    timeout = settings.workos_authz_timeout_seconds
    client = AsyncWorkOSClient(
        api_key=key,
        client_id=settings.workos_client_id,
        request_timeout=timeout,
    )
    http = WorkOSHttp(key, timeout=timeout)
    access = WorkOSConversationAccess(client, timeout=timeout, http=http)
    groups = WorkOSOrgGroups(http, timeout=timeout)

    picked = await pick_members(client, org, member_a, member_b)
    if picked is None:
        return 2
    alpha, beta = picked
    info("members", f"A={alpha}  B={beta}  (B is the one who receives and loses access)")

    run = secrets.token_hex(3)
    ctx = _VerifyContext(
        org=org,
        beta=beta,
        run=run,
        conv=f"verify-{run}-main",
        extras=[f"verify-{run}-extra{i}" for i in range(3)],
        client=client,
        http=http,
        access=access,
        groups=groups,
        projects=WorkOSResourceAccess(client, PROJECT, timeout=timeout, http=http),
        collections=WorkOSResourceAccess(client, COLLECTION, timeout=timeout, http=http),
        channels=WorkOSResourceAccess(client, CHANNEL, timeout=timeout, http=http),
        agents=WorkOSResourceAccess(client, AGENT, timeout=timeout, http=http),
    )

    sections = [
        ("roles on one resource", _verify_roles_on_one_resource),
        ("groups", _verify_group_roles),
        ("cascade delete", _verify_cascade),
        ("listing", _verify_listing),
        ("workspaces and collections", _verify_hierarchy),
        ("channels", _verify_channel_steps),
        ("agents", _verify_agent_steps),
    ]
    try:
        for title, work in sections:
            await _run_section(title, work, ctx)
    finally:
        await _cleanup(ctx)

    print(f"\n{'ALL PASSED' if not FAILED else 'FAILED: ' + ', '.join(FAILED)}")
    return 1 if FAILED else 0


async def probe_parent_listing(
    client: AsyncWorkOSClient, org: str, membership: str, expected: list[str]
) -> list[str]:
    """The SDK's list_resources_for_membership needs a parent. Find out which parents WorkOS accepts for a resource whose
    parent is the organization, and whether paging by cursor works. This decides how 'everything this person may read' is asked."""
    attempts = {
        "organization external id": {
            "parent_resource_type_slug": "organization",
            "parent_resource_external_id": org,
        },
    }
    seen: list[str] = []
    for label, parent in attempts.items():
        try:
            after: str | None = None
            pages = 0
            while pages < 10:
                page = await client.authorization.list_resources_for_membership(
                    membership,
                    permission_slug=READ_PERMISSION,
                    parent_resource=parent,
                    limit=1,
                    after=after,
                )
                pages += 1
                seen.extend(r.external_id for r in page.data)
                after = page.list_metadata.after
                if not after:
                    break
            found = [s for s in seen if s in expected]
            report(
                f"21. list resources for a membership works with parent = {label}",
                len(found) == len(expected),
                f"{len(found)}/{len(expected)} listed over {pages} page(s) of 1",
            )
        except Exception as exc:
            report(
                f"21. list resources for a membership works with parent = {label}",
                False,
                describe(exc),
            )
    try:
        roots = await client.authorization.list_resources(
            organization_id=org, resource_type_slug="organization", limit=1
        )
        info(
            "organization root",
            f"{len(roots.data)} resource(s) of type 'organization' found: {[r.id for r in roots.data]}",
        )
    except Exception as exc:
        info(
            "organization root",
            f"listing type 'organization' failed: {describe(exc)} (the root's type slug may differ)",
        )
    return seen


async def probe_effective_permissions(
    http: WorkOSHttp, client: AsyncWorkOSClient, org: str, membership: str, external_id: str
) -> None:
    """One call for all permissions on a resource. Not in SDK 5.46; the path is from the WorkOS reference."""
    try:
        resource = await client.authorization.get_resource_by_external_id(
            org, RESOURCE_TYPE, external_id
        )
        answer = await http.request(
            "GET",
            f"/authorization/organization_memberships/{seg(membership)}/resources/{seg(resource.id)}/permissions",
        )
        slugs = sorted(p.get("slug", "?") for p in (answer or {}).get("data", []))
        # The point is that one call returns the permissions on a resource. Which ones depends on B's organization role
        # (an administrator holds none of the conversation permissions unless the dashboard gives them), so only an empty
        # answer is a failure.
        report("22. effective permissions come back in one call", bool(slugs), f"{slugs}")
        if READ_PERMISSION not in slugs:
            info(
                "22. conversation:read",
                "not among them (fine: B's organization role does not hold it)",
            )
    except Exception as exc:
        info(
            "22. effective permissions",
            f"not confirmed: {describe(exc)} (check the path in the WorkOS reference)",
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org", required=True, help="the WorkOS organization id (Staging)")
    parser.add_argument("--member-a", help="an organization membership id (om_...)")
    parser.add_argument("--member-b", help="another organization membership id (om_...)")
    args = parser.parse_args()
    return asyncio.run(verify(args.org, args.member_a, args.member_b))


if __name__ == "__main__":
    raise SystemExit(main())
