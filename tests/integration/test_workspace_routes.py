"""Workspaces and collections over HTTP: the real routes and the real PostgreSQL store, with a fake WorkOS that models
inheritance (a workspace role carries its collection permissions down), groups and organization-wide permissions.

What these pin down: who may create and manage; that a restricted collection is invisible (404) to everyone without a
role on it, and its documents are not listed; that changing a role, moving a collection, or leaving a group changes
access at once; and that a WorkOS outage leaves only the open collections visible.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_collections import open_store, upload
from workspace_fakes import FakeOrgGroups, FakeWorkOS

from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import (
    channel_access_dependency,
    chat_store_dependency,
    collection_access_dependency,
    org_directory_dependency,
    org_groups_dependency,
    project_access_dependency,
    settings_dependency,
    tenant_document_store_dependency,
    tenant_id_dependency,
)
from ai_engineer_lab.api.main import app
from ai_engineer_lab.api.org_directory import Member
from ai_engineer_lab.authz import AuthenticatedUser, ResourceType, RoleBackend, set_backend
from ai_engineer_lab.authz.resource_access import CHANNEL, COLLECTION, ORG_ROLE_PERMISSIONS, PROJECT
from ai_engineer_lab.authz.resource_backend import ResourceBackend

pytestmark = pytest.mark.integration

psycopg = pytest.importorskip("psycopg")

ORG = "org_01ABC"


def person(user_id: str, role: str = "member") -> AuthenticatedUser:
    return AuthenticatedUser(user_id, ORG, role, membership_id=f"om_{user_id}")


ALICE = person("alice", "admin")
BOB, CARA, DAN, EVE = person("bob"), person("cara"), person("dan"), person("eve")
EVERYONE = (ALICE, BOB, CARA, DAN, EVE)


class FakeDirectory:
    def __init__(self) -> None:
        self.people = {
            u.user_id: Member(
                u.user_id, u.membership_id or "", u.user_id.title(), f"{u.user_id}@x.io", u.role
            )
            for u in EVERYONE
        }

    async def members(self, organization_id: str, *, refresh: bool = False):
        return list(self.people.values())

    async def membership_id_for(self, organization_id: str, user_id: str):
        found = self.people.get(user_id)
        return found.membership_id if found else None


class Harness:
    def __init__(self, store, monkeypatch, chat=None) -> None:
        self.store = store
        self.chat = chat
        self.w = FakeWorkOS()
        self.w.users = {u.membership_id: u.user_id for u in EVERYONE}
        # What the administrator role holds in the dashboard: everything on workspaces, collections and channels.
        self.w.org_permissions = {"om_alice": set(ORG_ROLE_PERMISSIONS["admin"])}
        self.groups = FakeOrgGroups(self.w, ORG)
        self.projects = self.w.access(PROJECT)
        self.collections = self.w.access(COLLECTION)
        self.channels = self.w.access(CHANNEL)
        self.who = ALICE
        self.directory = FakeDirectory()

        def off():
            return SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)

        import ai_engineer_lab.api.feature_flags as flags
        import ai_engineer_lab.api.middleware as middleware
        import ai_engineer_lab.authentication.middleware as auth_middleware

        for module in (middleware, auth_middleware, flags):
            monkeypatch.setattr(module, "get_settings", off)
        overrides = {
            current_user: lambda: self.who,
            tenant_id_dependency: lambda: ORG,
            tenant_document_store_dependency: lambda: self.store,
            project_access_dependency: lambda: self.projects,
            collection_access_dependency: lambda: self.collections,
            channel_access_dependency: lambda: self.channels,
            chat_store_dependency: lambda: self.chat,
            org_directory_dependency: lambda: self.directory,
            org_groups_dependency: lambda: self.groups,
            settings_dependency: lambda: SimpleNamespace(conversation_max_shares=20),
        }
        app.dependency_overrides.update(overrides)
        app.state.collection_access = self.collections
        app.state.project_access = self.projects
        app.state.channel_access = self.channels
        set_backend(
            ResourceBackend(
                {
                    ResourceType.PROJECT: self.projects,
                    ResourceType.COLLECTION: self.collections,
                    ResourceType.CHANNEL: self.channels,
                }
            )
        )
        self.http = TestClient(app)

    def as_(self, who: AuthenticatedUser) -> TestClient:
        self.who = who
        return self.http

    def project(self, name: str = "Finance", *, editor: tuple[AuthenticatedUser, ...] = ()) -> str:
        made = self.as_(ALICE).post("/projects", json={"name": name})
        assert made.status_code == 201, made.text
        pid = made.json()["id"]
        for who in editor:
            assert (
                self.as_(ALICE)
                .post(f"/projects/{pid}/members", json={"user_id": who.user_id, "role": "member"})
                .status_code
                == 200
            )
        return pid

    def collection(self, name: str, project: str, by: AuthenticatedUser = ALICE) -> str:
        """A collection in a workspace: a collection always belongs to one."""
        made = self.as_(by).post("/rag/collections", json={"name": name, "project_id": project})
        assert made.status_code == 201, made.text
        return made.json()["id"]

    def legacy_collection(self, name: str, *, visibility: str = "restricted") -> str:
        """A collection directly under the organization, as it was made before collections had to sit in a workspace
        (still readable until moved). It cannot be made through the routes any more, so it is written to the store and
        registered in WorkOS the way the old route did."""
        made = self.store.create_collection(
            name, created_by="alice", visibility=visibility, project_id=None
        )
        import asyncio

        asyncio.run(self.collections.ensure_resource(ORG, made.collection_id, name, None))
        return made.collection_id

    def listed(self, who: AuthenticatedUser) -> set[str]:
        return {d["filename"] for d in self.as_(who).get("/rag/documents").json()}


@pytest.fixture
def h(it_postgres, monkeypatch) -> Iterator[Harness]:
    from psycopg.conninfo import make_conninfo

    name = f"ws_it_{uuid.uuid4().hex[:10]}"
    try:
        admin = psycopg.connect(it_postgres, autocommit=True, connect_timeout=3)
    except Exception as exc:
        pytest.skip(f"disposable postgres unreachable ({type(exc).__name__})")
    with admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            from psycopg.rows import dict_row

            from ai_engineer_lab.persistence.chat_store import ChatStore

            dsn = make_conninfo(it_postgres, dbname=name)
            store = open_store(dsn, tenant=ORG)
            chat_connection = psycopg.connect(dsn, row_factory=dict_row, autocommit=True)
            chat = ChatStore(chat_connection, ORG, max_messages=400)
            chat.setup()
            yield Harness(store, monkeypatch, chat)
            chat_connection.close()
            store.connection.close()
        finally:
            app.dependency_overrides.clear()
            app.state.collection_access = None
            app.state.project_access = None
            app.state.channel_access = None
            set_backend(RoleBackend())
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


# ── workspaces ───────────────────────────────────────────────────────────────


def test_only_an_administrator_creates_a_workspace_and_its_creator_owns_it(h) -> None:
    assert h.as_(BOB).post("/projects", json={"name": "Nope"}).status_code == 403
    made = h.as_(ALICE).post("/projects", json={"name": "Finance", "description": "Money"})
    assert made.status_code == 201 and made.json()["can"] == {"edit": True, "manage": True}
    pid = made.json()["id"]
    assert h.w.roles[("project", pid)] == {"om_alice": "owner"}
    assert h.as_(ALICE).post("/projects", json={"name": "finance"}).status_code == 409
    assert [p["name"] for p in h.as_(ALICE).get("/projects").json()] == ["Finance"]
    assert (
        h.as_(BOB).get("/projects").json() == []
    )  # nobody gave Bob a role: he does not even see it exists


def test_a_workspace_owner_changes_a_persons_role_and_removes_it_and_it_is_felt_at_once(h) -> None:
    pid = h.project()
    assert (
        h.as_(ALICE)
        .post(f"/projects/{pid}/members", json={"user_id": "bob", "role": "member"})
        .status_code
        == 200
    )
    seen = h.as_(BOB).get("/projects").json()
    assert [(p["name"], p["can"]) for p in seen] == [("Finance", {"edit": True, "manage": False})]
    # a member cannot manage who is in it: forbidden, not "not found", because Bob can see the workspace
    assert (
        h.as_(BOB)
        .post(f"/projects/{pid}/members", json={"user_id": "cara", "role": "member"})
        .status_code
        == 403
    )

    h.as_(ALICE).post(
        f"/projects/{pid}/members", json={"user_id": "bob", "role": "owner"}
    )  # a change is a replacement
    assert h.w.roles[("project", pid)]["om_bob"] == "owner"
    assert h.as_(BOB).get("/projects").json()[0]["can"] == {"edit": True, "manage": True}

    assert h.as_(ALICE).delete(f"/projects/{pid}/members/bob").status_code == 204
    assert h.as_(BOB).get("/projects").json() == []
    assert h.as_(BOB).get(f"/projects/{pid}").status_code == 404
    assert h.as_(ALICE).delete(f"/projects/{pid}/members/bob").status_code == 404


def test_a_workspace_can_be_renamed_and_deleted_only_when_empty(h) -> None:
    pid = h.project()
    assert (
        h.as_(ALICE).patch(f"/projects/{pid}", json={"name": "Treasury"}).json()["name"]
        == "Treasury"
    )
    h.collection("Payroll", project=pid)
    assert (
        h.as_(ALICE).delete(f"/projects/{pid}").status_code == 409
    )  # a collection is still inside it
    cid = next(k.collection_id for k in h.store.list_collections() if k.name == "Payroll")
    assert h.as_(ALICE).delete(f"/rag/collections/{cid}").status_code == 204  # emptied: deleted
    watch = h.store.get_project(pid).watch_collection_id
    assert (
        h.as_(ALICE).delete(f"/projects/{pid}").status_code == 204
    )  # its empty watch collection goes with it
    assert ("project", pid) not in h.w.parent
    assert ("collection", watch) not in h.w.parent


# ── collections ──────────────────────────────────────────────────────────────


def test_a_workspace_member_creates_a_collection_and_outsiders_never_see_it(h) -> None:
    pid = h.project(editor=(BOB,))
    cid = h.collection("Payroll", project=pid, by=BOB)  # the right to edit the workspace is enough
    assert h.w.parent[("collection", cid)] == ("project", pid)
    assert (
        h.w.roles.get(("collection", cid), {}) == {}
    )  # no role on the collection itself, not even the creator's

    assert h.as_(CARA).get(f"/rag/collections/{cid}").status_code == 404
    assert cid not in {c["id"] for c in h.as_(CARA).get("/rag/collections").json()}
    assert (
        h.as_(CARA).post("/rag/collections", json={"name": "X", "project_id": pid}).status_code
        == 404
    )  # no such workspace for Cara

    # an administrator holds every collection permission organization-wide
    assert (
        h.as_(ALICE).patch(f"/rag/collections/{cid}", json={"name": "Salaries"}).status_code == 200
    )


def test_a_collection_always_belongs_to_a_workspace(h) -> None:
    pid = h.project(editor=(BOB,))
    for who in (
        ALICE,
        BOB,
        CARA,
    ):  # nobody makes one outside a workspace, an administrator included
        assert h.as_(who).post("/rag/collections", json={"name": "Mine"}).status_code == 422
    made = h.as_(BOB).post("/rag/collections", json={"name": "Mine", "project_id": pid})
    assert made.status_code == 201 and made.json()["project_id"] == pid
    # A visibility sent by an old client changes nothing: the people of the workspace are the audience.
    again = h.as_(BOB).post(
        "/rag/collections", json={"name": "Open", "project_id": pid, "visibility": "org"}
    )
    assert again.status_code == 201 and again.json()["visibility"] == "restricted"
    assert (
        h.as_(CARA).post("/rag/collections", json={"name": "X", "project_id": pid}).status_code
        == 404
    )


def test_nobody_is_given_a_role_on_a_single_collection(h) -> None:
    pid = h.project(editor=(BOB, CARA))
    cid = h.collection("Payroll", project=pid, by=BOB)
    grant = {"user_id": "dan", "role": "reader"}
    for who in (ALICE, BOB, CARA):
        for verb, path, body in (
            ("post", f"/rag/collections/{cid}/members", grant),
            ("get", f"/rag/collections/{cid}/members", None),
            ("delete", f"/rag/collections/{cid}/members/dan", None),
            ("post", f"/rag/collections/{cid}/groups", {"group_id": "group_FIN", "role": "reader"}),
            ("get", f"/rag/collections/{cid}/groups", None),
            ("delete", f"/rag/collections/{cid}/groups/group_FIN", None),
        ):
            call = getattr(h.as_(who), verb)
            got = call(path, json=body) if body else call(path)
            assert got.status_code in (404, 405), (who.user_id, verb, path)
    assert h.w.roles.get(("collection", cid), {}) == {}
    # And a collection cannot be moved out to the organization.
    assert h.as_(ALICE).post(f"/rag/collections/{cid}/move", json={}).status_code == 422
    assert (
        h.as_(ALICE).post(f"/rag/collections/{cid}/move", json={"project_id": None}).status_code
        == 422
    )


def test_documents_follow_the_collection_in_listings_and_in_what_a_person_may_do(h) -> None:
    pid = h.project(editor=(BOB,))
    secret = h.collection("Payroll", project=pid, by=BOB)
    upload(h.store, "payroll.pdf", "payroll salary bands", collection=secret)
    upload(h.store, "tips.pdf", "canteen parking tips")

    assert h.listed(BOB) == {"payroll.pdf", "tips.pdf"}  # editor of the workspace
    assert h.listed(CARA) == {"tips.pdf"}  # no role: the document is not even listed
    assert h.listed(ALICE) == {
        "payroll.pdf",
        "tips.pdf",
    }  # she created the workspace, so she owns it and reads it

    # An administrator who is not an owner still reads everything: the organization role holds the read permissions.
    assert h.as_(ALICE).delete(f"/projects/{pid}/members/alice").status_code == 204
    assert h.listed(ALICE) == {"payroll.pdf", "tips.pdf"}

    doc = next(d for d in h.as_(BOB).get("/rag/documents").json() if d["filename"] == "payroll.pdf")
    assert doc["collection_id"] == secret and doc["can"]["update"] is True
    # Cara has no role in the workspace, so the document is not found for her. Bob edits the workspace, but deleting a
    # document (taking it out of search for everyone) is an administrator's decision: he is refused, not told it is missing.
    assert h.as_(DAN).delete(f"/rag/documents/{doc['document_id']}").status_code == 404
    assert h.as_(CARA).delete(f"/rag/documents/{doc['document_id']}").status_code == 404
    assert h.as_(BOB).delete(f"/rag/documents/{doc['document_id']}").status_code == 403
    assert doc["can"]["delete"] is False
    assert h.as_(ALICE).delete(f"/rag/documents/{doc['document_id']}").status_code == 204


def test_changing_a_collections_workspace_changes_who_can_read_it_at_once(h) -> None:
    one, two = h.project("One", editor=(BOB,)), h.project("Two", editor=(CARA,))
    cid = h.collection("Shared", project=one, by=ALICE)
    upload(h.store, "plan.pdf", "roadmap plan", collection=cid)
    assert (h.listed(BOB), h.listed(CARA)) == ({"plan.pdf"}, set())

    assert (
        h.as_(ALICE).post(f"/rag/collections/{cid}/move", json={"project_id": two}).status_code
        == 200
    )
    assert h.w.parent[("collection", cid)] == ("project", two)
    assert (h.listed(BOB), h.listed(CARA)) == (set(), {"plan.pdf"})

    # It cannot leave for the organization: a collection is always in a workspace.
    assert (
        h.as_(ALICE).post(f"/rag/collections/{cid}/move", json={"project_id": None}).status_code
        == 422
    )
    assert h.w.parent[("collection", cid)] == ("project", two)
    assert (
        h.as_(ALICE).post(f"/rag/collections/{cid}/move", json={"project_id": "0" * 32}).status_code
        == 404
    )


def test_a_failed_move_in_workos_leaves_the_collection_where_it_was(h) -> None:
    one, two = h.project("One"), h.project("Two")
    cid = h.collection("Shared", project=one)
    real = h.collections.move_resource

    async def broken(*args, **kwargs):
        raise TimeoutError()

    h.collections.move_resource = broken  # type: ignore[method-assign]
    assert (
        h.as_(ALICE).post(f"/rag/collections/{cid}/move", json={"project_id": two}).status_code
        == 503
    )
    h.collections.move_resource = real  # type: ignore[method-assign]
    assert (
        h.store.get_collection(cid).project_id == one
    )  # the row was put back: the two sides agree


def test_a_group_role_on_a_workspace_reaches_its_members_and_leaving_takes_it_away(h) -> None:
    pid = h.project()
    cid = h.collection("Shared", project=pid)
    upload(h.store, "plan.pdf", "roadmap plan", collection=cid)
    h.groups.add("group_FIN", "Finance team", "om_dan")
    assert h.listed(DAN) == set()

    given = h.as_(ALICE).post(
        f"/projects/{pid}/groups", json={"group_id": "group_FIN", "role": "member"}
    )
    assert given.json() == {"group_id": "group_FIN", "name": "Finance team", "role": "member"}
    assert h.listed(DAN) == {"plan.pdf"}

    h.w.groups["group_FIN"].discard("om_dan")  # leaving the group
    assert h.listed(DAN) == set()
    h.w.groups["group_FIN"].add("om_dan")
    assert h.listed(DAN) == {"plan.pdf"}

    assert (
        h.as_(ALICE)
        .post(f"/projects/{pid}/groups", json={"group_id": "group_NOPE", "role": "member"})
        .status_code
        == 422
    )
    assert h.as_(ALICE).delete(f"/projects/{pid}/groups/group_FIN").status_code == 204
    assert h.listed(DAN) == set()
    assert h.as_(ALICE).delete(f"/projects/{pid}/groups/group_FIN").status_code == 404


def test_when_workos_is_down_only_the_open_collections_are_visible_and_nothing_breaks(h) -> None:
    pid = h.project(editor=(BOB,))
    cid = h.collection("Payroll", project=pid, by=BOB)
    upload(h.store, "payroll.pdf", "salary bands", collection=cid)
    upload(h.store, "tips.pdf", "canteen tips")
    assert h.listed(BOB) == {"payroll.pdf", "tips.pdf"}

    h.w.fail = TimeoutError()
    answer = h.as_(BOB).get("/rag/documents")
    assert answer.status_code == 200
    assert {d["filename"] for d in answer.json()} == {
        "tips.pdf"
    }  # fail closed: never the restricted ones


def test_only_an_empty_collection_is_deleted(h) -> None:
    pid = h.project()
    cid = h.collection("Payroll", project=pid)
    upload(h.store, "payroll.pdf", "salary bands", collection=cid)
    assert h.as_(ALICE).delete(f"/rag/collections/{cid}").status_code == 409

    doc = h.store.find_by_filename("payroll.pdf")
    assert (
        h.as_(ALICE)
        .post("/rag/collections/general/documents", json={"document_id": doc.document_id})
        .status_code
        == 200
    )
    assert h.as_(ALICE).delete(f"/rag/collections/{cid}").status_code == 204
    assert ("collection", cid) not in h.w.parent
    assert (
        h.as_(ALICE).delete("/rag/collections/general").status_code == 422
    )  # the default one is not deletable


def test_moving_a_document_needs_write_on_the_target_and_manage_on_where_it_is(h) -> None:
    pid = h.project(editor=(BOB,))
    source = h.collection(
        "Source", project=pid, by=ALICE
    )  # Bob is an editor of the workspace, not an owner here
    target = h.collection("Target", project=pid, by=ALICE)
    upload(h.store, "a.pdf", "alpha text", collection=source)
    doc = h.store.find_by_filename("a.pdf")

    # Bob may write in Target (workspace editor) but may not take a document out of Source: that needs manage there
    moved = h.as_(BOB).post(
        f"/rag/collections/{target}/documents", json={"document_id": doc.document_id}
    )
    assert moved.status_code == 403
    assert h.store.get_document(doc.document_id).collection_id == source

    # Alice owns the workspace (she made it), so she has both rights; the move is recorded in the document's ledger
    done = h.as_(ALICE).post(
        f"/rag/collections/{target}/documents", json={"document_id": doc.document_id}
    )
    assert done.status_code == 200
    assert h.store.get_document(doc.document_id).collection_id == target
    assert h.store.list_events(doc.document_id)[-1].event == "moved"

    # An administrator holds read, write and manage organization-wide, so with no role anywhere she can move it back.
    h.as_(ALICE).delete(f"/projects/{pid}/members/alice")
    h.as_(ALICE).delete(f"/rag/collections/{source}/members/alice")
    h.as_(ALICE).delete(f"/rag/collections/{target}/members/alice")
    assert (
        h.as_(ALICE)
        .post(f"/rag/collections/{source}/documents", json={"document_id": doc.document_id})
        .status_code
        == 200
    )


# ── the access matrix ────────────────────────────────────────────────────────


def test_the_access_matrix_lists_direct_grants_groups_and_memberships_for_administrators_only(
    h,
) -> None:
    pid = h.project(editor=(BOB,))
    cid = h.collection("Payroll", project=pid)
    h.groups.add("group_FIN", "Finance team", "om_dan")
    h.as_(ALICE).post(
        f"/projects/{pid}/groups", json={"group_id": "group_FIN", "role": "member"}
    )  # roles are given on workspaces; a collection has none of its own

    assert h.as_(BOB).get("/org/access/matrix").status_code == 403
    body = h.as_(ALICE).get("/org/access/matrix").json()

    assert body["truncated"] is False
    assert {p["id"] for p in body["people"]} == {"alice", "bob", "cara", "dan", "eve"}
    assert body["groups"] == [{"id": "group_FIN", "name": "Finance team"}]
    assert [p["id"] for p in body["projects"]] == [pid]
    watch = h.store.get_project(pid).watch_collection_id
    assert {c["id"] for c in body["collections"]} == {"general", cid, watch}
    assert next(c for c in body["collections"] if c["id"] == cid)["project_id"] == pid
    assert body["roles"]["collection"] == [
        {"key": "reader", "label": "Reader"},
        {"key": "contributor", "label": "Contributor"},
        {"key": "owner", "label": "Owner"},
    ]
    grants = {
        (
            g["subject"]["kind"],
            g["subject"]["id"],
            g["resource"]["kind"],
            g["resource"]["id"],
            g["role"],
        )
        for g in body["grants"]
    }
    assert ("person", "bob", "project", pid, "member") in grants
    assert ("person", "alice", "project", pid, "owner") in grants
    assert ("group", "group_FIN", "project", pid, "member") in grants
    assert not any(kind == "collection" for _, _, kind, _, _ in grants)
    assert body["memberships"] == [{"person_id": "dan", "group_id": "group_FIN"}]


# ── the access inspector ─────────────────────────────────────────────────────


def subject(h, who, kind="person", **params):
    return h.as_(ALICE).get("/org/access/subject", params={"kind": kind, "id": who, **params})


def test_the_inspector_explains_one_persons_access_with_every_source(h) -> None:
    fin = h.project("Finance", editor=(BOB,))
    hr = h.project("HR")
    payroll = h.collection("Payroll", project=fin)
    h.legacy_collection(
        "Secret"
    )  # restricted, directly under the organization (made before): Bob has no way into it
    h.groups.add("group_HR", "HR team", "om_bob")
    h.as_(ALICE).post(f"/projects/{hr}/groups", json={"group_id": "group_HR", "role": "member"})

    body = subject(h, "bob").json()

    assert body["subject"] == {
        "kind": "person",
        "id": "bob",
        "name": "Bob",
        "email": "bob@x.io",
        "org_role": "member",
    }
    assert body["groups"] == [{"id": "group_HR", "name": "HR team"}]
    items = {i["id"]: i for i in body["items"]}
    assert (items[fin]["role"], items[fin]["direct_role"], items[fin]["can"]) == (
        "member",
        "member",
        ["read", "edit"],
    )
    pay = next(c for c in items[fin]["collections"] if c["id"] == payroll)
    assert (pay["role"], pay["can"], pay["direct_role"]) == ("contributor", ["read", "write"], None)
    assert pay["sources"] == [{"kind": "workspace", "label": "Finance", "role": "contributor"}]
    assert items[hr]["sources"] == [{"kind": "group", "label": "HR team", "role": "member"}]
    secret = next(c for c in items["organization"]["collections"] if c["name"] == "Secret")
    assert secret["has_access"] is False  # and the screen can say so: he cannot open it
    assert body["summary"]["workspaces_total"] == 2 and body["summary"]["groups"] == 1


def test_the_inspector_filters_pages_and_says_when_it_filtered(h) -> None:
    ids = [h.project(name, editor=(BOB,)) for name in ("Alpha", "Beta", "Gamma")]
    other = h.project("Delta")  # Bob has nothing here

    first = subject(h, "bob", page_size=2).json()
    assert (first["total"], first["page"], len(first["items"]), first["filtered"]) == (
        4,
        1,
        2,
        False,
    )  # + organization-wide
    assert subject(h, "bob", page_size=2, page=2).json()["items"][-1]["name"] == "Gamma"

    chosen = subject(h, "bob", project=[ids[0], other]).json()
    assert chosen["filtered"] is True and [i["name"] for i in chosen["items"]] == [
        "Alpha"
    ]  # Delta: nothing to show
    assert chosen["summary"]["workspaces_total"] == 4  # the summary is never narrowed by the filter

    why = subject(h, "bob", project=[other], scope="selected").json()["items"]
    assert [(i["name"], i["has_access"]) for i in why] == [("Delta", False)]
    assert [i["name"] for i in subject(h, "bob", q="gam").json()["items"]] == ["Gamma"]


def test_the_inspector_shows_a_group_with_its_members_and_roles(h) -> None:
    pid = h.project("Finance")
    h.groups.add("group_FIN", "Finance team", "om_dan", "om_cara")
    h.as_(ALICE).post(f"/projects/{pid}/groups", json={"group_id": "group_FIN", "role": "member"})

    body = subject(h, "group_FIN", kind="group").json()

    assert body["subject"]["name"] == "Finance team" and body["groups"] == []
    assert sorted(m["id"] for m in body["members"]) == ["cara", "dan"]
    fin = next(i for i in body["items"] if i["id"] == pid)
    assert (fin["role"], fin["direct_role"]) == (
        "member",
        "member",
    )  # the group's own role is what is editable here


def test_the_inspector_is_for_administrators_and_unknown_subjects_are_not_found(h) -> None:
    assert (
        h.as_(BOB).get("/org/access/subject", params={"kind": "person", "id": "bob"}).status_code
        == 403
    )
    assert subject(h, "nobody").status_code == 404
    assert subject(h, "group_NOPE", kind="group").status_code == 404
    assert subject(h, "bob", page_size=500).status_code == 422


def test_the_inspector_shows_what_an_administrators_role_gives_her(h) -> None:
    pid = h.project("Finance")
    h.as_(ALICE).delete(f"/projects/{pid}/members/alice")  # an administrator who is not an owner
    fin = next(i for i in subject(h, "alice").json()["items"] if i["id"] == pid)
    assert fin["can"] == ["read", "edit", "manage"] and [s["kind"] for s in fin["sources"]] == [
        "organization"
    ]


# ── asking WorkOS about only the workspaces that can matter ──────────────────


def many_workspaces(h, count: int = 8):
    """`count` workspaces, each with one restricted collection holding one document; returns their document names."""
    names = []
    for n in range(count):
        pid = h.project(f"W{n}")
        cid = h.collection(f"C{n}", project=pid)
        upload(h.store, f"doc{n}.pdf", f"text number {n}", collection=cid)
        names.append((pid, cid, f"doc{n}.pdf"))
    return names


def lookups(h, membership: str) -> int:
    return sum(1 for c in h.w.calls if c[0] == "readable_ids" and c[1] == membership)


def test_a_member_is_asked_about_only_the_workspaces_where_a_role_could_reach_them(h) -> None:
    made = many_workspaces(h)
    (p0, _, _), (p1, _, _), (p2, _, _) = made[0], made[1], made[2]
    h.as_(ALICE).post(f"/projects/{p0}/members", json={"user_id": "bob", "role": "member"})
    h.as_(ALICE).post(f"/projects/{p1}/members", json={"user_id": "bob", "role": "member"})
    h.groups.add("group_G", "Team", "om_bob")
    h.as_(ALICE).post(f"/projects/{p2}/groups", json={"group_id": "group_G", "role": "member"})
    h.w.calls.clear()

    assert h.listed(BOB) == {
        "doc0.pdf",
        "doc1.pdf",
        "doc2.pdf",
    }  # a direct role and a group's are both found

    # 8 workspaces hold collections; Bob is asked about only the 3 that can reach him (the organization has no
    # collection of its own, so it is not asked about either)
    assert lookups(h, "om_bob") == 3


def test_narrowing_never_hides_what_the_full_lookup_would_show(h) -> None:
    made = many_workspaces(h, 7)
    for who, workspace in (("bob", 0), ("cara", 3), ("dan", 6)):
        h.as_(ALICE).post(
            f"/projects/{made[workspace][0]}/members", json={"user_id": who, "role": "member"}
        )
    expected = {BOB: {"doc0.pdf"}, CARA: {"doc3.pdf"}, DAN: {"doc6.pdf"}, EVE: set()}
    assert {who: h.listed(who) for who in expected} == expected

    # and a person with no role anywhere is asked about no workspace at all
    h.w.calls.clear()
    h.listed(EVE)
    assert lookups(h, "om_eve") == 0


def test_an_administrator_is_asked_about_every_workspace_because_the_role_reaches_everywhere(
    h,
) -> None:
    many_workspaces(h, 8)
    h.w.calls.clear()
    h.listed(ALICE)
    assert (
        lookups(h, "om_alice") == 8
    )  # her organization role holds collection permissions: nothing can be ruled out


def test_when_narrowing_fails_the_full_lookup_is_tried_before_giving_up(h) -> None:
    made = many_workspaces(h, 7)
    h.as_(ALICE).post(f"/projects/{made[2][0]}/members", json={"user_id": "bob", "role": "member"})

    async def broken(membership_id):
        raise TimeoutError()

    real = h.collections.assignments
    h.collections.assignments = broken  # type: ignore[method-assign]
    try:
        assert h.listed(BOB) == {
            "doc2.pdf"
        }  # still right: it fell back to asking about every workspace
    finally:
        h.collections.assignments = real  # type: ignore[method-assign]


def test_a_small_organization_skips_narrowing_and_asks_directly(h) -> None:
    made = many_workspaces(h, 3)
    h.as_(ALICE).post(f"/projects/{made[1][0]}/members", json={"user_id": "bob", "role": "member"})
    h.w.calls.clear()
    assert h.listed(BOB) == {"doc1.pdf"}
    assert not any(
        c[0] in ("assignments", "membership_groups") for c in h.w.calls
    )  # one round, no extra lookups
    assert lookups(h, "om_bob") == 3


# ── only administrators move people and groups between workspaces ────────────


def test_a_workspace_owner_sees_who_is_in_it_but_only_an_administrator_changes_it(h) -> None:
    pid = h.project("Finance")
    h.as_(ALICE).post(f"/projects/{pid}/members", json={"user_id": "bob", "role": "owner"})
    h.groups.add("group_FIN", "Finance team", "om_dan")
    h.as_(ALICE).post(f"/projects/{pid}/groups", json={"group_id": "group_FIN", "role": "member"})

    # Bob owns the workspace: he may see its people and groups ...
    assert {m["user_id"] for m in h.as_(BOB).get(f"/projects/{pid}/members").json()} >= {"bob"}
    assert h.as_(BOB).get(f"/projects/{pid}/groups").status_code == 200
    # ... and rename it (that is his), but he may not put anyone in, change a role, or take anyone out
    assert h.as_(BOB).patch(f"/projects/{pid}", json={"description": "mine"}).status_code == 200
    body = {"user_id": "cara", "role": "member"}
    assert h.as_(BOB).post(f"/projects/{pid}/members", json=body).status_code == 403
    assert (
        h.as_(BOB)
        .post(f"/projects/{pid}/members", json={"user_id": "bob", "role": "member"})
        .status_code
        == 403
    )
    assert h.as_(BOB).delete(f"/projects/{pid}/members/bob").status_code == 403
    assert (
        h.as_(BOB)
        .post(f"/projects/{pid}/groups", json={"group_id": "group_FIN", "role": "owner"})
        .status_code
        == 403
    )
    assert h.as_(BOB).delete(f"/projects/{pid}/groups/group_FIN").status_code == 403

    # nothing changed
    assert (
        h.w.roles[("project", pid)]["om_bob"] == "owner"
        and "om_cara" not in h.w.roles[("project", pid)]
    )
    assert h.w.group_roles[("project", pid)] == {"group_FIN": "member"}

    # an administrator can: the same person, from another workspace, into this one
    assert h.as_(ALICE).post(f"/projects/{pid}/members", json=body).status_code == 200
    assert h.as_(ALICE).delete(f"/projects/{pid}/members/cara").status_code == 204


def test_an_unknown_workspace_is_not_found_for_an_administrator_and_never_reaches_workos(h) -> None:
    h.w.calls.clear()
    body = {"user_id": "bob", "role": "member"}
    assert h.as_(ALICE).post(f"/projects/{'0' * 32}/members", json=body).status_code == 404
    assert (
        h.as_(ALICE)
        .post(f"/projects/{'0' * 32}/groups", json={"group_id": "group_X", "role": "member"})
        .status_code
        == 404
    )
    assert h.as_(ALICE).delete(f"/projects/{'0' * 32}/members/bob").status_code == 404
    assert not [c for c in h.w.calls if c[0] in ("assign", "assign_group", "unassign")]


# ── the watch collection ─────────────────────────────────────────────────────


def test_a_new_workspace_gets_a_watch_collection_its_people_read_and_only_administrators_see_the_folder(
    h,
) -> None:
    pid = h.project("Finance", editor=(BOB,))
    project = h.store.get_project(pid)
    watch = project.watch_collection_id
    assert watch
    collection = h.store.get_collection(watch)
    assert collection.name == "Watched files - Finance" and collection.project_id == pid
    assert collection.restricted
    assert h.w.parent[("collection", watch)] == (
        "project",
        pid,
    )  # a WorkOS resource under the workspace

    admin_view = h.as_(ALICE).get(f"/projects/{pid}").json()
    assert admin_view["watch_collection_id"] == watch
    assert admin_view["watch_folder"] == f"workspaces/{ORG}/{pid}/watch/"
    listed = next(p for p in h.as_(ALICE).get("/projects").json() if p["id"] == pid)
    assert listed["watch_folder"] == f"workspaces/{ORG}/{pid}/watch/"

    member_view = h.as_(BOB).get(f"/projects/{pid}").json()
    assert member_view["watch_folder"] is None and member_view["watch_collection_id"] is None
    assert (
        next(p for p in h.as_(BOB).get("/projects").json() if p["id"] == pid)["watch_folder"]
        is None
    )

    # What lands in it is read by the workspace's people and nobody else.
    upload(h.store, "dropped.pdf", "dropped by an administrator", collection=watch)
    assert h.listed(BOB) == {"dropped.pdf"}
    assert h.listed(CARA) == set()


def test_a_workos_failure_while_making_the_watch_collection_leaves_no_workspace_behind(h) -> None:
    async def refuse(*args, **kwargs):
        raise RuntimeError("WorkOS is down")

    h.collections.ensure_resource = refuse
    made = h.as_(ALICE).post("/projects", json={"name": "Finance"})
    assert made.status_code == 503
    assert h.store.list_projects() == []
    assert [c.collection_id for c in h.store.list_collections()] == [
        "general"
    ]  # no collection left behind


def test_the_watch_collection_cannot_be_renamed_deleted_or_moved(h) -> None:
    pid = h.project("Finance")
    other = h.project("Legal")
    watch = h.store.get_project(pid).watch_collection_id
    assert h.as_(ALICE).patch(f"/rag/collections/{watch}", json={"name": "Mine"}).status_code == 422
    assert h.as_(ALICE).delete(f"/rag/collections/{watch}").status_code == 422
    moved = h.as_(ALICE).post(f"/rag/collections/{watch}/move", json={"project_id": other})
    assert moved.status_code == 422
    assert h.store.get_collection(watch).project_id == pid
    assert h.w.parent[("collection", watch)] == ("project", pid)


def test_a_workspace_with_a_document_in_its_watch_collection_cannot_be_deleted(h) -> None:
    pid = h.project("Finance")
    watch = h.store.get_project(pid).watch_collection_id
    upload(h.store, "dropped.pdf", "text", collection=watch)
    assert h.as_(ALICE).delete(f"/projects/{pid}").status_code == 409
    assert h.store.get_project(pid).watch_collection_id == watch
