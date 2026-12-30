"""The WorkOS groups endpoints the pinned SDK lacks, against a fake server that answers like the documented API."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from ai_engineer_lab.api.org_groups import WorkOSOrgGroups
from ai_engineer_lab.authz.conversation_access import WorkOSConversationAccess
from ai_engineer_lab.authz.workos_http import (
    WorkOSConflict,
    WorkOSHttp,
    WorkOSHttpError,
    WorkOSNotFound,
    seg,
)

pytestmark = pytest.mark.unit

KEY = "sk_test_SECRET_KEY"
CID = "c" * 32


def run(coro):
    return asyncio.run(coro)


class Server:
    """Records every request and answers from ``routes``: (method, path) -> status, body or a callable."""

    def __init__(self, routes: dict | None = None) -> None:
        self.routes = routes or {}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.routes.get((request.method, request.url.raw_path.decode().split("?")[0]))
        if callable(answer):
            answer = answer(request)
        if answer is None:
            return httpx.Response(404, json={"message": "no such thing"})
        status, body = answer
        return httpx.Response(status, json=body) if body is not None else httpx.Response(status)

    def http(self) -> WorkOSHttp:
        return WorkOSHttp(KEY, timeout=1.0, transport=httpx.MockTransport(self))

    def sent(self, i: int = -1) -> dict:
        return json.loads(self.requests[i].content or b"null")


def page(items: list, after: str | None = None) -> tuple[int, dict]:
    return 200, {"object": "list", "data": items, "list_metadata": {"before": None, "after": after}}


def group(gid: str, name: str = "Finance", description: str | None = "d") -> dict:
    return {
        "object": "group",
        "id": gid,
        "organization_id": "org_1",
        "name": name,
        "description": description,
    }


# ── the client ───────────────────────────────────────────────────────────────


def test_the_key_goes_in_the_bearer_header_and_nowhere_else() -> None:
    server = Server({("GET", "/x"): (200, {"ok": True})})
    assert run(server.http().request("GET", "/x")) == {"ok": True}
    request = server.requests[0]
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert KEY not in str(request.url) and KEY.encode() not in request.content


@pytest.mark.parametrize(
    ("status", "kind"),
    [(404, WorkOSNotFound), (409, WorkOSConflict), (500, WorkOSHttpError), (401, WorkOSHttpError)],
)
def test_errors_carry_the_status_and_never_the_body_or_the_key(status, kind) -> None:
    server = Server({("GET", "/x"): (status, {"message": f"leak {KEY} and secrets"})})
    with pytest.raises(kind) as caught:
        run(server.http().request("GET", "/x"))
    assert caught.value.status == status
    assert KEY not in str(caught.value) and "leak" not in str(caught.value)


def test_a_204_has_no_body_to_parse() -> None:
    server = Server({("DELETE", "/x"): (204, None)})
    assert run(server.http().request("DELETE", "/x")) is None


def test_pages_follow_the_cursor_and_stop_at_the_last_page() -> None:
    answers = iter([page([{"n": 1}], after="p2"), page([{"n": 2}], after="p3"), page([{"n": 3}])])
    server = Server({("GET", "/list"): lambda r: next(answers)})
    assert run(server.http().pages("/list")) == [{"n": 1}, {"n": 2}, {"n": 3}]
    assert [r.url.params.get("after") for r in server.requests] == [None, "p2", "p3"]
    assert all(r.url.params["limit"] == "100" for r in server.requests)


def test_a_cursor_that_never_ends_is_cut_off() -> None:
    server = Server({("GET", "/list"): lambda r: page([{"n": 1}], after="again")})
    assert len(run(server.http().pages("/list"))) == 20


def test_an_id_cannot_add_path_segments() -> None:
    assert seg("a/../b") == "a%2F..%2Fb"
    assert seg("group_01?x=1#y") == "group_01%3Fx%3D1%23y"


# ── groups ───────────────────────────────────────────────────────────────────


def groups_for(server: Server) -> WorkOSOrgGroups:
    return WorkOSOrgGroups(server.http(), timeout=1.0)


def test_groups_are_listed_by_name_across_pages() -> None:
    answers = iter(
        [page([group("group_b", "Zeta")], after="p2"), page([group("group_a", "alpha")])]
    )
    server = Server({("GET", "/organizations/org_1/groups"): lambda r: next(answers)})
    found = run(groups_for(server).groups("org_1"))
    assert [g.name for g in found] == ["alpha", "Zeta"]


def test_a_missing_description_is_an_empty_string() -> None:
    server = Server({("GET", "/organizations/org_1/groups"): page([group("group_a", "A", None)])})
    assert run(groups_for(server).groups("org_1"))[0].description == ""


def test_create_posts_the_name_and_only_a_description_that_was_given() -> None:
    server = Server(
        {("POST", "/organizations/org_1/groups"): (201, group("group_a", "Finance", "team"))}
    )
    made = run(groups_for(server).create("org_1", "Finance", "team"))
    assert (made.id, made.name, made.description) == ("group_a", "Finance", "team")
    assert server.sent() == {"name": "Finance", "description": "team"}
    run(groups_for(server).create("org_1", "Finance", ""))
    assert server.sent() == {"name": "Finance"}


def test_update_sends_only_what_changes_and_a_missing_group_is_none() -> None:
    server = Server(
        {("PATCH", "/organizations/org_1/groups/group_a"): (200, group("group_a", "New"))}
    )
    assert run(groups_for(server).update("org_1", "group_a", "New", None)).name == "New"
    assert server.sent() == {"name": "New"}
    assert run(groups_for(server).update("org_1", "group_gone", "x", None)) is None


def test_delete_says_whether_the_group_was_there() -> None:
    server = Server({("DELETE", "/organizations/org_1/groups/group_a"): (204, None)})
    assert run(groups_for(server).delete("org_1", "group_a")) is True
    assert run(groups_for(server).delete("org_1", "group_gone")) is False


def test_members_are_the_active_memberships_and_a_missing_group_is_none() -> None:
    items = [
        {"id": "om_1", "user_id": "u_1", "status": "active"},
        {"id": "om_2", "user_id": "u_2", "status": "inactive"},
    ]
    path = "/organizations/org_1/groups/group_a/organization-memberships"
    server = Server({("GET", path): page(items)})
    members = run(groups_for(server).members("org_1", "group_a"))
    assert [(m.user_id, m.membership_id) for m in members] == [("u_1", "om_1")]
    assert run(groups_for(server).members("org_1", "group_gone")) is None


def test_add_and_remove_member_use_the_membership_id_and_report_a_missing_group() -> None:
    base = "/organizations/org_1/groups/group_a/organization-memberships"
    server = Server(
        {("POST", base): (200, group("group_a")), ("DELETE", f"{base}/om_1"): (204, None)}
    )
    api = groups_for(server)
    assert run(api.add_member("org_1", "group_a", "om_1")) is True
    assert server.sent() == {"organization_membership_id": "om_1"}
    assert run(api.add_member("org_1", "group_gone", "om_1")) is False
    assert run(api.remove_member("org_1", "group_a", "om_1")) is True
    assert run(api.remove_member("org_1", "group_a", "om_2")) is False


def test_an_organization_or_group_id_with_slashes_stays_one_segment() -> None:
    server = Server({})
    run(groups_for(server).delete("org_1/../org_2", "group_a/x"))
    assert (
        server.requests[0].url.raw_path.decode()
        == "/organizations/org_1%2F..%2Forg_2/groups/group_a%2Fx"
    )


# ── group roles on conversations ─────────────────────────────────────────────


def assignment(role: str, external_id: str = CID, kind: str = "conversation") -> dict:
    return {
        "object": "group_role_assignment",
        "id": "gra_1",
        "group_id": "group_a",
        "role": {"slug": role},
        "resource": {
            "id": "authz_resource_1",
            "external_id": external_id,
            "resource_type_slug": kind,
        },
    }


def access_for(server: Server, **direct) -> WorkOSConversationAccess:
    auth = SimpleNamespace(**direct)
    return WorkOSConversationAccess(
        SimpleNamespace(authorization=auth), timeout=1.0, http=server.http()
    )


ROLES = "/authorization/groups/group_a/role_assignments"


def test_assigning_a_group_adds_the_new_role_and_removes_the_other_in_one_atomic_call() -> None:
    server = Server({("PATCH", ROLES): (200, None)})
    run(access_for(server).assign_group("group_a", CID, "editor"))
    assert len(server.requests) == 1
    assert server.sent() == {
        "add": [
            {
                "role_slug": "conversation-editor",
                "resource_external_id": CID,
                "resource_type_slug": "conversation",
            }
        ],
        "remove": [
            {
                "role_slug": "conversation-viewer",
                "resource_external_id": CID,
                "resource_type_slug": "conversation",
            }
        ],
    }
    run(access_for(server).assign_group("group_a", CID, "viewer"))
    assert server.sent()["add"][0]["role_slug"] == "conversation-viewer"
    assert server.sent()["remove"][0]["role_slug"] == "conversation-editor"


def test_unassigning_a_group_removes_both_roles_and_a_missing_group_is_fine() -> None:
    server = Server({("PATCH", ROLES): (200, None)})
    run(access_for(server).unassign_group("group_a", CID))
    body = server.sent()
    assert "add" not in body
    assert {r["role_slug"] for r in body["remove"]} == {
        "conversation-viewer",
        "conversation-editor",
    }
    run(access_for(server).unassign_group("group_gone", CID))  # 404: already what was wanted


def test_a_workos_failure_assigning_a_group_is_raised_not_swallowed() -> None:
    server = Server({("PATCH", ROLES): (500, {"message": "boom"})})
    with pytest.raises(WorkOSHttpError):
        run(access_for(server).assign_group("group_a", CID, "viewer"))


def test_a_groups_role_on_a_conversation_ignores_other_resources_and_roles() -> None:
    items = [
        assignment("conversation-viewer", external_id="other"),
        assignment("admin"),  # an organization-level role is not a conversation role
        assignment("conversation-viewer", kind="project"),
        assignment("conversation-viewer"),
    ]
    server = Server({("GET", ROLES): page(items)})
    assert run(access_for(server).group_role("group_a", CID)) == "viewer"


def test_a_group_with_both_roles_is_an_editor_and_with_none_or_missing_is_none() -> None:
    both = Server(
        {
            ("GET", ROLES): page(
                [assignment("conversation-viewer"), assignment("conversation-editor")]
            )
        }
    )
    assert run(access_for(both).group_role("group_a", CID)) == "editor"
    assert run(access_for(Server({("GET", ROLES): page([])})).group_role("group_a", CID)) is None
    assert run(access_for(Server({})).group_role("group_gone", CID)) is None


def test_group_grants_returns_only_the_groups_that_hold_a_role() -> None:
    server = Server(
        {
            ("GET", "/authorization/groups/group_a/role_assignments"): page(
                [assignment("conversation-editor")]
            ),
            ("GET", "/authorization/groups/group_b/role_assignments"): page([]),
            ("GET", "/authorization/groups/group_c/role_assignments"): page(
                [assignment("conversation-viewer")]
            ),
        }
    )
    grants = run(access_for(server).group_grants(["group_a", "group_b", "group_c"], CID))
    assert [(g.group_id, g.role) for g in grants] == [("group_a", "editor"), ("group_c", "viewer")]


def test_shared_with_adds_what_a_persons_groups_hold_and_lists_each_conversation_once() -> None:
    other = "d" * 32
    server = Server(
        {
            ("GET", "/user_management/organization_memberships/om_1/groups"): page(
                [group("group_a"), group("group_b")]
            ),
            ("GET", "/authorization/groups/group_a/role_assignments"): page(
                [assignment("conversation-viewer", CID)]
            ),
            ("GET", "/authorization/groups/group_b/role_assignments"): page(
                [assignment("conversation-viewer", CID), assignment("conversation-editor", other)]
            ),
        }
    )
    direct = SimpleNamespace(
        resource=SimpleNamespace(resource_type_slug="conversation", external_id=CID)
    )

    async def list_role_assignments(**_k):
        return SimpleNamespace(data=[direct], list_metadata=SimpleNamespace(after=None))

    access = access_for(server, list_role_assignments=list_role_assignments)
    assert run(access.shared_with("om_1")) == [CID, other]


def test_a_workos_failure_looking_through_groups_is_raised() -> None:
    server = Server({("GET", "/user_management/organization_memberships/om_1/groups"): (500, {})})

    async def list_role_assignments(**_k):
        return SimpleNamespace(data=[], list_metadata=SimpleNamespace(after=None))

    with pytest.raises(WorkOSHttpError):
        run(access_for(server, list_role_assignments=list_role_assignments).shared_with("om_1"))


def test_without_a_groups_client_only_direct_shares_are_listed_and_group_calls_refuse() -> None:
    async def list_role_assignments(**_k):
        return SimpleNamespace(data=[], list_metadata=SimpleNamespace(after=None))

    access = WorkOSConversationAccess(
        SimpleNamespace(authorization=SimpleNamespace(list_role_assignments=list_role_assignments)),
        timeout=1.0,
    )
    assert run(access.shared_with("om_1")) == []
    with pytest.raises(RuntimeError):
        run(access.assign_group("group_a", CID, "viewer"))


def test_a_role_on_a_resource_of_another_type_with_the_same_id_is_not_access_to_the_conversation() -> (
    None
):
    items = [assignment("conversation-editor", kind="project")]
    server = Server({("GET", ROLES): page(items)})
    assert run(access_for(server).group_role("group_a", CID)) is None
