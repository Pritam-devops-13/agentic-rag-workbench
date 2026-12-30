"""The access inspector's logic: for one person or group, what they hold on each workspace and collection, and why."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai_engineer_lab.api.access_inspector import (
    GroupInput,
    build_items,
    select,
    summarize,
)
from ai_engineer_lab.authz.resource_access import ORG_ROLE_PERMISSIONS, Assignment

pytestmark = pytest.mark.unit

FIN = SimpleNamespace(project_id="p-fin", name="Finance")
HR = SimpleNamespace(project_id="p-hr", name="HR")
PAYROLL = SimpleNamespace(
    collection_id="c-pay", name="Payroll", visibility="restricted", project_id="p-fin"
)
NOTICES = SimpleNamespace(
    collection_id="c-not", name="Notices", visibility="org", project_id="p-fin"
)
POLICY = SimpleNamespace(
    collection_id="c-pol", name="Policies", visibility="restricted", project_id="p-hr"
)
GENERAL = SimpleNamespace(
    collection_id="general", name="General", visibility="org", project_id=None
)
CONTRACTS = SimpleNamespace(
    collection_id="c-con", name="Contracts", visibility="restricted", project_id=None
)
ALL = [PAYROLL, NOTICES, POLICY, GENERAL, CONTRACTS]
NONE = frozenset()


def items(direct=(), groups=(), org=NONE):
    return {
        i.id: i
        for i in build_items(
            projects=[FIN, HR],
            collections=ALL,
            direct=list(direct),
            groups=list(groups),
            org_permissions=org,
        )
    }


def coll(item, cid):
    return next(c for c in item.collections if c.id == cid)


def test_a_workspace_role_gives_its_permissions_and_reaches_the_collections_inside() -> None:
    got = items(direct=[Assignment("project", "p-fin", "member")])
    fin = got["p-fin"]
    assert (fin.role, fin.direct_role, fin.can) == ("member", "member", ["read", "edit"])
    pay = coll(fin, "c-pay")
    assert (pay.role, pay.can, pay.direct_role) == ("contributor", ["read", "write"], None)
    assert [(s.kind, s.label, s.role) for s in pay.sources] == [
        ("workspace", "Finance", "contributor")
    ]
    assert not got["p-hr"].has_access  # nothing there


def test_a_collection_open_to_everyone_is_readable_with_no_role_at_all() -> None:
    got = items()
    assert coll(got["p-fin"], "c-not").can == ["read"]
    assert [s.kind for s in coll(got["p-fin"], "c-not").sources] == ["open"]
    assert coll(got["organization"], "general").has_access
    assert not coll(got["organization"], "c-con").has_access  # restricted: not visible to him
    assert (
        got["p-fin"].has_access and not got["p-fin"].can
    )  # no role, yet its open collection is reachable


def test_a_group_role_names_the_group_and_stacks_with_a_direct_role_strongest_wins() -> None:
    hr_team = GroupInput("g1", "HR team", [Assignment("project", "p-hr", "member")])
    got = items(direct=[Assignment("project", "p-hr", "owner")], groups=[hr_team])
    hr = got["p-hr"]
    assert (hr.role, hr.direct_role) == ("owner", "owner")
    assert sorted((s.kind, s.label, s.role) for s in hr.sources) == [
        ("direct", None, "owner"),
        ("group", "HR team", "member"),
    ]
    only_group = items(groups=[hr_team])["p-hr"]
    assert (only_group.role, only_group.direct_role, only_group.can) == (
        "member",
        None,
        ["read", "edit"],
    )


def test_a_direct_collection_role_is_editable_and_beats_a_weaker_inherited_one() -> None:
    got = items(
        direct=[
            Assignment("project", "p-fin", "member"),
            Assignment("collection", "c-pay", "owner"),
        ]
    )
    pay = coll(got["p-fin"], "c-pay")
    assert (pay.role, pay.direct_role, pay.can) == ("owner", "owner", ["read", "write", "manage"])
    assert sorted(s.kind for s in pay.sources) == ["direct", "workspace"]


def test_a_collection_role_inside_a_workspace_the_person_is_not_in_still_shows_the_workspace() -> (
    None
):
    got = items(direct=[Assignment("collection", "c-pol", "reader")])
    hr = got["p-hr"]
    assert (
        hr.role is None and hr.can == [] and hr.has_access
    )  # no workspace role, but one collection is reachable
    assert coll(hr, "c-pol").can == ["read"]


def test_the_organization_role_adds_what_the_dashboard_gives_it_everywhere() -> None:
    admin = items(org=ORG_ROLE_PERMISSIONS["admin"])
    assert admin["p-fin"].can == [
        "read",
        "edit",
        "manage",
    ]  # an administrator holds all of a workspace's permissions
    pay = coll(admin["p-fin"], "c-pay")
    assert pay.can == ["read", "write", "manage"] and pay.role is None  # reads and edits it too
    assert [s.kind for s in pay.sources] == ["organization"]
    assert coll(admin["organization"], "c-con").can == ["read", "write", "manage"]
    assert items(org=ORG_ROLE_PERMISSIONS["member"])["p-fin"].can == []


def test_the_organization_wide_space_comes_first_then_workspaces_by_name() -> None:
    assert list(items()) == ["organization", "p-fin", "p-hr"]


# ── choosing what to show ────────────────────────────────────────────────────


def view(got, **kw):
    return [
        i.id
        for i in select(
            list(got.values()),
            only=kw.get("only", []),
            scope=kw.get("scope", "access"),
            query=kw.get("query", ""),
        )
    ]


def test_by_default_only_what_the_subject_can_reach_is_shown() -> None:
    got = items(direct=[Assignment("project", "p-fin", "member")])
    assert view(got) == [
        "organization",
        "p-fin",
    ]  # HR has nothing for them; the open General collection is reachable


def test_a_chosen_workspace_without_access_is_shown_only_when_asked_for() -> None:
    got = items(direct=[Assignment("project", "p-fin", "member")])
    assert view(got, only=["p-hr"]) == []
    assert view(got, only=["p-hr"], scope="selected") == ["p-hr"]  # "why can he not open HR?"
    assert view(got, only=["p-fin", "p-hr"], scope="selected") == ["p-fin", "p-hr"]


def test_a_search_matches_workspace_names_or_narrows_to_matching_collections() -> None:
    got = items(direct=[Assignment("project", "p-fin", "member")])
    assert view(got, query="financ") == ["p-fin"]
    chosen = select(list(got.values()), only=[], scope="access", query="pay")
    assert [i.id for i in chosen] == ["p-fin"] and [c.id for c in chosen[0].collections] == [
        "c-pay"
    ]


def test_the_summary_counts_across_everything_not_only_the_page() -> None:
    got = items(direct=[Assignment("project", "p-fin", "member")])
    s = summarize(list(got.values()), groups=2)
    assert (s.workspaces_total, s.workspaces_with_access, s.groups) == (2, 1, 2)
    assert s.collections_total == 5
    assert (
        s.collections_with_access == 3
    )  # Payroll (inherited), Notices and General (open); not Policies or Contracts
