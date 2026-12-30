"""Unit tests for the authorization seam (no FastAPI involved)."""

from __future__ import annotations

import asyncio
import dataclasses
import logging

import anyio.to_thread
import pytest
from langgraph.store.memory import InMemoryStore

from ai_engineer_lab.authz import (
    ACTION_RESOURCE_TYPE,
    Action,
    AuthenticatedUser,
    AuthenticationRequired,
    AuthorizationError,
    AuthzContext,
    Decision,
    DenyReason,
    Resource,
    ResourceType,
    RoleBackend,
    authorize,
    can,
    filter_authorized,
    get_backend,
    grant,
    revoke,
    set_backend,
)
from ai_engineer_lab.authz import seam as seam_module
from ai_engineer_lab.authz.ownership import get_thread_owner, record_thread_owner
from ai_engineer_lab.authz.principal import DEV_USER, resolve_user, user_from_auth_record
from ai_engineer_lab.authz.sync import authorize_sync, can_sync, grant_sync, revoke_sync
from ai_engineer_lab.core.config import Settings

pytestmark = pytest.mark.unit


def run(coro):
    return asyncio.run(coro)


def make_user(
    role: str = "member", user_id: str = "u1", tenant_id: str = "t1"
) -> AuthenticatedUser:
    return AuthenticatedUser(user_id=user_id, tenant_id=tenant_id, role=role)


def make_resource(
    type_: ResourceType = ResourceType.DOCUMENT,
    id_: str = "r1",
    tenant_id: str = "t1",
    owner_id: str | None = "u1",
) -> Resource:
    return Resource(type_, id_, tenant_id, owner_id)


@pytest.fixture(autouse=True)
def _reset_backend():
    original = get_backend()
    yield
    set_backend(original)


class RecordingBackend:
    """Contract double: what an FGA backend has to look like to the seam."""

    def __init__(self, allow: bool = True) -> None:
        self.allow = allow
        self.calls: list[tuple] = []

    async def check(self, user, action, resource, context) -> Decision:
        self.calls.append(("check", user.user_id, action, resource))
        return Decision(True) if self.allow else Decision(False, DenyReason.ROLE_NOT_PERMITTED)

    async def grant(self, resource, subject_id, relation) -> None:
        self.calls.append(("grant", resource, subject_id, relation))

    async def revoke(self, resource, subject_id) -> None:
        self.calls.append(("revoke", resource, subject_id))

    async def filter_authorized(self, user, action, resources, context) -> list[Resource]:
        self.calls.append(("filter", tuple(resources)))
        return list(resources)


# ── role x action matrix ─────────────────────────────────────────────────────

# (role, action, resource owner relative to the caller, expected allowed).
# Written out longhand rather than derived from ROLE_PERMISSIONS, so a change
# to the matrix has to be a visible change here too.
SELF, OTHER, NONE = "self", "other", None

MATRIX = [
    # tenant-level actions
    ("admin", Action.CHAT_CREATE, NONE, True),
    ("member", Action.CHAT_CREATE, NONE, True),
    ("admin", Action.AGENT_RUN, NONE, True),
    ("member", Action.AGENT_RUN, NONE, True),
    # everyone lists the agents they can run; only an administrator defines or promotes one
    ("admin", Action.AGENT_READ, NONE, True),
    ("member", Action.AGENT_READ, NONE, True),
    ("admin", Action.AGENT_MANAGE, NONE, True),
    ("member", Action.AGENT_MANAGE, NONE, False),
    # likewise prompt templates: everyone reads the ones they can use, only an administrator writes them
    ("admin", Action.PROMPT_READ, NONE, True),
    ("member", Action.PROMPT_READ, NONE, True),
    ("admin", Action.PROMPT_MANAGE, NONE, True),
    ("member", Action.PROMPT_MANAGE, NONE, False),
    ("admin", Action.PROMPT_RUN, NONE, True),
    ("member", Action.PROMPT_RUN, NONE, True),
    # a tool that sends text to a third party and bills for it: held by both roles today, the switch to take it away
    ("admin", Action.TOOL_WEB_SEARCH, NONE, True),
    ("member", Action.TOOL_WEB_SEARCH, NONE, True),
    ("admin", Action.DOCUMENT_UPLOAD, NONE, True),
    ("member", Action.DOCUMENT_UPLOAD, NONE, True),
    ("admin", Action.DOCUMENT_READ, NONE, True),
    ("member", Action.DOCUMENT_READ, NONE, True),
    ("admin", Action.DOCUMENT_QUERY, NONE, True),
    ("member", Action.DOCUMENT_QUERY, NONE, True),
    ("admin", Action.EVAL_RUN, NONE, True),
    ("member", Action.EVAL_RUN, NONE, False),
    ("admin", Action.EVAL_FEEDBACK, NONE, True),
    ("member", Action.EVAL_FEEDBACK, NONE, True),
    ("admin", Action.EVAL_DATASET_SYNC, NONE, True),
    ("member", Action.EVAL_DATASET_SYNC, NONE, False),
    ("admin", Action.SLO_READ, NONE, True),
    ("member", Action.SLO_READ, NONE, False),
    ("admin", Action.HITL_PROPOSE, NONE, True),
    ("member", Action.HITL_PROPOSE, NONE, True),
    ("admin", Action.JOB_CREATE, NONE, True),
    ("member", Action.JOB_CREATE, NONE, True),
    ("admin", Action.JOB_LIST, NONE, True),
    ("member", Action.JOB_LIST, NONE, True),
    # object-scoped actions
    ("admin", Action.DOCUMENT_DELETE, OTHER, True),
    # Taking a document out of search is an administrator's decision, even for the member who uploaded it.
    ("member", Action.DOCUMENT_DELETE, SELF, False),
    ("member", Action.DOCUMENT_DELETE, OTHER, False),
    ("member", Action.DOCUMENT_UPDATE, SELF, True),
    ("member", Action.DOCUMENT_UPDATE, OTHER, False),
    # A saved conversation is private: its owner reads and writes it, administrators included. An administrator
    # may delete anyone's (a compliance request) but never reads it.
    ("admin", Action.CONVERSATION_READ, SELF, True),
    ("admin", Action.CONVERSATION_READ, OTHER, False),
    ("member", Action.CONVERSATION_READ, SELF, True),
    ("member", Action.CONVERSATION_READ, OTHER, False),
    ("admin", Action.CONVERSATION_WRITE, SELF, True),
    ("admin", Action.CONVERSATION_WRITE, OTHER, False),
    ("member", Action.CONVERSATION_WRITE, SELF, True),
    ("member", Action.CONVERSATION_WRITE, OTHER, False),
    ("admin", Action.CONVERSATION_DELETE, OTHER, True),
    ("member", Action.CONVERSATION_DELETE, SELF, True),
    ("member", Action.CONVERSATION_DELETE, OTHER, False),
    ("admin", Action.CONVERSATION_CREATE, NONE, True),
    ("member", Action.CONVERSATION_CREATE, NONE, True),
    ("admin", Action.CONVERSATION_LIST, NONE, True),
    ("member", Action.CONVERSATION_LIST, NONE, True),
    ("admin", Action.CONVERSATION_ERASE_MINE, NONE, True),
    ("member", Action.CONVERSATION_ERASE_MINE, NONE, True),
    # renaming and sharing are the owner's alone, administrators included
    ("admin", Action.CONVERSATION_RENAME, SELF, True),
    ("admin", Action.CONVERSATION_RENAME, OTHER, False),
    ("member", Action.CONVERSATION_RENAME, SELF, True),
    ("member", Action.CONVERSATION_RENAME, OTHER, False),
    ("admin", Action.CONVERSATION_SHARE, SELF, True),
    ("admin", Action.CONVERSATION_SHARE, OTHER, False),
    ("member", Action.CONVERSATION_SHARE, SELF, True),
    ("member", Action.CONVERSATION_SHARE, OTHER, False),
    # the people of one's own organization, for pickers
    ("admin", Action.ORG_MEMBERS_READ, NONE, True),
    ("member", Action.ORG_MEMBERS_READ, NONE, True),
    # changing roles, removing people and reading the access model are administrators' alone
    ("admin", Action.ORG_MEMBERS_MANAGE, NONE, True),
    ("member", Action.ORG_MEMBERS_MANAGE, NONE, False),
    ("admin", Action.ORG_MODEL_READ, NONE, True),
    ("member", Action.ORG_MODEL_READ, NONE, False),
    # the organization's token use, per workspace, person and model: administrators' alone
    ("admin", Action.ORG_USAGE_READ, NONE, True),
    ("member", Action.ORG_USAGE_READ, NONE, False),
    # splitting the organization's monthly budget among its workspaces: administrators' alone
    ("admin", Action.ORG_BUDGET_MANAGE, NONE, True),
    ("member", Action.ORG_BUDGET_MANAGE, NONE, False),
    # everyone lists their organization's groups to share with one; only administrators manage them
    ("admin", Action.ORG_GROUPS_READ, NONE, True),
    ("member", Action.ORG_GROUPS_READ, NONE, True),
    ("admin", Action.ORG_GROUPS_MANAGE, NONE, True),
    ("member", Action.ORG_GROUPS_MANAGE, NONE, False),
    # Workspaces and collections: the role table only says who may create one and who may list them. What a person may
    # do on an existing one is a WorkOS role assignment (tests/unit/test_resource_backend.py), so a member has no row
    # here, and an administrator has all of them (that is what local development, with no WorkOS, runs on).
    ("admin", Action.PROJECT_CREATE, NONE, True),
    ("member", Action.PROJECT_CREATE, NONE, False),
    ("admin", Action.PROJECT_LIST, NONE, True),
    ("member", Action.PROJECT_LIST, NONE, True),
    ("admin", Action.PROJECT_READ, OTHER, True),
    ("member", Action.PROJECT_READ, OTHER, False),
    ("admin", Action.PROJECT_EDIT, OTHER, True),
    ("member", Action.PROJECT_EDIT, OTHER, False),
    ("admin", Action.PROJECT_MANAGE, OTHER, True),
    ("member", Action.PROJECT_MANAGE, OTHER, False),
    ("admin", Action.PROJECT_MEMBERS_MANAGE, NONE, True),
    ("member", Action.PROJECT_MEMBERS_MANAGE, NONE, False),
    ("admin", Action.AGENT_USE, NONE, True),
    ("member", Action.AGENT_USE, NONE, False),  # WorkOS decides for a member: the workspace's roles carry agent:run
    ("admin", Action.COLLECTION_CREATE, NONE, True),
    ("member", Action.COLLECTION_CREATE, NONE, False),
    ("admin", Action.COLLECTION_LIST, NONE, True),
    ("member", Action.COLLECTION_LIST, NONE, True),
    ("admin", Action.COLLECTION_READ, OTHER, True),
    ("member", Action.COLLECTION_READ, OTHER, False),
    ("admin", Action.COLLECTION_WRITE, OTHER, True),
    ("member", Action.COLLECTION_WRITE, OTHER, False),
    ("admin", Action.COLLECTION_MANAGE, OTHER, True),
    ("member", Action.COLLECTION_MANAGE, OTHER, False),
    ("admin", Action.CHANNEL_LIST, NONE, True),
    ("member", Action.CHANNEL_LIST, NONE, True),
    ("admin", Action.CHANNEL_READ, OTHER, True),
    ("member", Action.CHANNEL_READ, OTHER, False),
    ("admin", Action.CHANNEL_ASK, OTHER, True),
    ("member", Action.CHANNEL_ASK, OTHER, False),
    ("admin", Action.CHANNEL_MANAGE, OTHER, True),
    ("member", Action.CHANNEL_MANAGE, OTHER, False),
    ("admin", Action.ORG_INVITES_MANAGE, NONE, True),
    ("member", Action.ORG_INVITES_MANAGE, NONE, False),
    ("admin", Action.ACCESS_REQUEST_MINE, NONE, True),
    ("member", Action.ACCESS_REQUEST_MINE, NONE, True),
    ("admin", Action.ACCESS_REQUEST_DECIDE, NONE, True),
    ("member", Action.ACCESS_REQUEST_DECIDE, NONE, False),
    ("admin", Action.ORG_ACCESS_READ, NONE, True),
    ("member", Action.ORG_ACCESS_READ, NONE, False),
    # A new version changes what the agent answers: only the owner or an administrator may make one.
    ("admin", Action.DOCUMENT_UPDATE, OTHER, True),
    ("member", Action.DOCUMENT_UPDATE, SELF, True),
    ("member", Action.DOCUMENT_UPDATE, OTHER, False),
    # Publishing, rolling back and erasing are administrators' decisions, even on one's own document.
    ("admin", Action.DOCUMENT_PUBLISH, OTHER, True),
    ("member", Action.DOCUMENT_PUBLISH, SELF, False),
    ("admin", Action.DOCUMENT_PURGE, OTHER, True),
    ("member", Action.DOCUMENT_PURGE, SELF, False),
    # History is readable by every member of the organization, as the documents themselves are.
    ("admin", Action.DOCUMENT_HISTORY_READ, OTHER, True),
    ("member", Action.DOCUMENT_HISTORY_READ, OTHER, True),
    # An administrator sees every thread of the organization and decides only their own.
    ("admin", Action.HITL_APPROVE, SELF, True),
    ("admin", Action.HITL_APPROVE, OTHER, False),
    ("member", Action.HITL_APPROVE, SELF, True),
    ("member", Action.HITL_APPROVE, OTHER, False),
    ("admin", Action.HITL_READ, OTHER, True),
    ("member", Action.HITL_READ, SELF, True),
    ("member", Action.HITL_READ, OTHER, False),
    ("admin", Action.HITL_REWIND, SELF, True),
    ("admin", Action.HITL_REWIND, OTHER, False),
    ("member", Action.HITL_REWIND, SELF, True),
    ("member", Action.HITL_REWIND, OTHER, False),
    ("admin", Action.HITL_DELETE, SELF, True),
    ("admin", Action.HITL_DELETE, OTHER, False),
    ("member", Action.HITL_DELETE, SELF, True),
    ("member", Action.HITL_DELETE, OTHER, False),
    ("admin", Action.HITL_LIST, NONE, True),
    ("member", Action.HITL_LIST, NONE, True),
    ("admin", Action.HITL_LIST_ALL, NONE, True),
    ("member", Action.HITL_LIST_ALL, NONE, False),
    ("admin", Action.JOB_READ, OTHER, True),
    ("member", Action.JOB_READ, SELF, True),
    ("member", Action.JOB_READ, OTHER, False),
    ("admin", Action.JOB_CANCEL, OTHER, True),
    ("member", Action.JOB_CANCEL, SELF, True),
    ("member", Action.JOB_CANCEL, OTHER, False),
    # replaying a failed job is an operator's decision, even for the job's own creator
    ("admin", Action.JOB_REPLAY, OTHER, True),
    ("member", Action.JOB_REPLAY, SELF, False),
    ("member", Action.JOB_REPLAY, OTHER, False),
    # budgets are owner-only for every role
    ("admin", Action.BUDGET_READ, SELF, True),
    ("admin", Action.BUDGET_READ, OTHER, False),
    ("member", Action.BUDGET_READ, SELF, True),
    ("member", Action.BUDGET_READ, OTHER, False),
]


@pytest.mark.parametrize(("role", "action", "owner", "allowed"), MATRIX)
def test_role_action_matrix(role, action, owner, allowed) -> None:
    user = make_user(role)
    resource = None
    expected_type = ACTION_RESOURCE_TYPE.get(action)
    if expected_type is not None:
        resource = make_resource(expected_type, owner_id="u1" if owner == SELF else "someone-else")

    if allowed:
        run(authorize(user, action, resource))
    else:
        with pytest.raises(AuthorizationError):
            run(authorize(user, action, resource))


def test_every_action_has_an_explicit_matrix_row_for_both_roles() -> None:
    covered = {(role, action) for role, action, _, _ in MATRIX}
    for action in Action:
        for role in ("admin", "member"):
            assert (role, action) in covered, f"matrix test is missing {role} x {action.value}"


# ── default deny and invariants ──────────────────────────────────────────────


@pytest.mark.parametrize("bad", ["document:destroy", "", "ADMIN", "chat:create ", None, 7])
def test_unknown_actions_are_denied(bad) -> None:
    with pytest.raises(AuthorizationError) as exc:
        run(authorize(make_user("admin"), bad))
    assert exc.value.reason is DenyReason.UNKNOWN_ACTION


def test_unknown_role_gets_no_permissions() -> None:
    with pytest.raises(AuthorizationError) as exc:
        run(authorize(make_user("superuser"), Action.CHAT_CREATE))
    assert exc.value.reason is DenyReason.UNKNOWN_ROLE


def test_role_slug_matching_is_exact() -> None:
    with pytest.raises(AuthorizationError):
        run(authorize(make_user("Admin"), Action.SLO_READ))


def test_object_action_without_resource_is_denied() -> None:
    with pytest.raises(AuthorizationError) as exc:
        run(authorize(make_user("admin"), Action.DOCUMENT_DELETE))
    assert exc.value.reason is DenyReason.RESOURCE_REQUIRED


def test_wrong_resource_type_is_denied() -> None:
    thread = make_resource(ResourceType.HITL_THREAD)
    with pytest.raises(AuthorizationError) as exc:
        run(authorize(make_user("admin"), Action.DOCUMENT_DELETE, thread))
    assert exc.value.reason is DenyReason.RESOURCE_TYPE_MISMATCH


def test_cross_tenant_resource_is_denied_even_if_backend_allows_everything() -> None:
    backend = RecordingBackend(allow=True)
    set_backend(backend)
    foreign = make_resource(tenant_id="other-tenant", owner_id="u1")

    with pytest.raises(AuthorizationError) as exc:
        run(authorize(make_user("admin"), Action.DOCUMENT_DELETE, foreign))

    assert exc.value.reason is DenyReason.TENANT_MISMATCH
    assert exc.value.conceal is True
    assert backend.calls == [], "the backend must never be consulted across a tenant boundary"


def test_cross_tenant_check_also_applies_to_tenant_level_actions_with_a_resource() -> None:
    set_backend(RecordingBackend(allow=True))
    foreign = make_resource(tenant_id="other-tenant")
    with pytest.raises(AuthorizationError):
        run(authorize(make_user("admin"), Action.DOCUMENT_READ, foreign))


def test_not_owner_and_tenant_mismatch_are_concealed_but_role_denials_are_not() -> None:
    member = make_user("member")
    with pytest.raises(AuthorizationError) as not_owner:
        run(authorize(member, Action.DOCUMENT_UPDATE, make_resource(owner_id="x")))
    assert not_owner.value.reason is DenyReason.NOT_OWNER
    assert not_owner.value.conceal is True

    with pytest.raises(AuthorizationError) as role_denied:
        run(authorize(member, Action.SLO_READ))
    assert role_denied.value.conceal is False


def test_non_user_principal_is_a_programming_error() -> None:
    with pytest.raises(TypeError):
        run(authorize({"role": "admin"}, Action.CHAT_CREATE))  # type: ignore[arg-type]


# ── fail closed ──────────────────────────────────────────────────────────────


def test_backend_exception_is_a_denial() -> None:
    class Exploding(RecordingBackend):
        async def check(self, user, action, resource, context):
            raise RuntimeError("fga unreachable")

    set_backend(Exploding())
    with pytest.raises(AuthorizationError) as exc:
        run(authorize(make_user("admin"), Action.CHAT_CREATE))
    assert exc.value.reason is DenyReason.BACKEND_ERROR
    assert run(can(make_user("admin"), Action.CHAT_CREATE)) is False


def test_malformed_backend_decision_is_a_denial() -> None:
    class Sloppy(RecordingBackend):
        async def check(self, user, action, resource, context):
            return True  # not a Decision

    set_backend(Sloppy())
    with pytest.raises(AuthorizationError) as exc:
        run(authorize(make_user("admin"), Action.CHAT_CREATE))
    assert exc.value.reason is DenyReason.BACKEND_ERROR


def test_can_returns_a_bool_and_never_raises_on_denial() -> None:
    assert run(can(make_user("member"), Action.SLO_READ)) is False
    assert run(can(make_user("admin"), Action.SLO_READ)) is True
    assert run(can(make_user("admin"), "nonsense")) is False


# ── backend contract (what the FGA swap relies on) ───────────────────────────


def test_authorize_delegates_to_the_installed_backend() -> None:
    backend = RecordingBackend(allow=True)
    set_backend(backend)
    resource = make_resource()

    run(authorize(make_user("member"), Action.DOCUMENT_DELETE, resource))

    assert backend.calls == [("check", "u1", Action.DOCUMENT_DELETE, resource)]


def test_grant_and_revoke_reach_the_backend() -> None:
    backend = RecordingBackend()
    set_backend(backend)
    resource = make_resource()

    run(grant(resource, "u1"))
    run(revoke(resource))

    assert backend.calls == [("grant", resource, "u1", "owner"), ("revoke", resource, None)]


def test_role_backend_grant_and_revoke_are_noops() -> None:
    backend = RoleBackend()
    assert run(backend.grant(make_resource(), "u1", "owner")) is None
    assert run(backend.revoke(make_resource(), None)) is None


def test_filter_authorized_drops_foreign_and_wrongly_typed_resources_before_the_backend() -> None:
    backend = RecordingBackend()
    set_backend(backend)
    mine = make_resource(id_="a")
    foreign = make_resource(id_="b", tenant_id="other")
    wrong_type = make_resource(ResourceType.HITL_THREAD, id_="c")

    result = run(
        filter_authorized(make_user("admin"), Action.DOCUMENT_DELETE, [mine, foreign, wrong_type])
    )

    assert result == [mine]
    assert backend.calls == [("filter", (mine,))]


def test_filter_authorized_never_returns_more_than_it_offered() -> None:
    class Overreaching(RecordingBackend):
        async def filter_authorized(self, user, action, resources, context):
            return [*resources, make_resource(id_="smuggled")]

    set_backend(Overreaching())
    mine = make_resource(id_="a")
    assert run(filter_authorized(make_user("admin"), Action.DOCUMENT_DELETE, [mine])) == [mine]


def test_filter_authorized_fails_closed() -> None:
    class Exploding(RecordingBackend):
        async def filter_authorized(self, user, action, resources, context):
            raise RuntimeError("down")

    set_backend(Exploding())
    mine = make_resource()
    assert run(filter_authorized(make_user("admin"), Action.DOCUMENT_DELETE, [mine])) == []
    assert run(filter_authorized(make_user("admin"), "bogus", [mine])) == []


def test_role_backend_filter_authorized_applies_ownership() -> None:
    owned = make_resource(id_="a", owner_id="u1")
    not_owned = make_resource(id_="b", owner_id="u2")
    result = run(filter_authorized(make_user("member"), Action.DOCUMENT_UPDATE, [owned, not_owned]))
    assert result == [owned]


# ── audit logging ────────────────────────────────────────────────────────────


@pytest.fixture
def audit_records():
    """Capture decision records directly on the logger.

    ``ai_engineer_lab.api.main`` (imported by other test modules) reconfigures this logger with
    ``propagate=False``, so ``caplog`` on the root logger cannot be relied on.
    """
    logger = logging.getLogger("ai_engineer_lab.authz")
    records: list[logging.LogRecord] = []

    class _Collector(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if record.msg == "authz_decision":
                records.append(record)

    handler = _Collector()
    previous_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    yield records
    logger.removeHandler(handler)
    logger.setLevel(previous_level)


def test_denials_are_always_logged_without_secrets(audit_records, monkeypatch) -> None:
    monkeypatch.setattr(seam_module, "_log_allows", lambda: False)
    user = AuthenticatedUser(user_id="u1", tenant_id="t1", role="member", email="a@example.com")

    with pytest.raises(AuthorizationError):
        run(authorize(user, Action.SLO_READ, context=AuthzContext(request_id="req-1")))

    (record,) = audit_records
    assert record.levelno == logging.WARNING
    fields = record.fields
    assert fields["decision"] == "deny"
    assert fields["reason"] == "role_not_permitted"
    assert fields["action"] == "slo:read"
    assert fields["user_id"] == "u1"
    assert fields["tenant_id"] == "t1"
    assert fields["request_id"] == "req-1"
    assert "a@example.com" not in repr(fields)


def test_allows_are_logged_only_when_enabled(audit_records, monkeypatch) -> None:
    user = make_user("admin")

    monkeypatch.setattr(seam_module, "_log_allows", lambda: False)
    run(authorize(user, Action.CHAT_CREATE))
    assert audit_records == []

    monkeypatch.setattr(seam_module, "_log_allows", lambda: True)
    run(authorize(user, Action.CHAT_CREATE))

    (record,) = audit_records
    assert record.levelno == logging.INFO
    assert record.fields["decision"] == "allow"
    assert record.fields["reason"] is None


def test_hostile_action_strings_are_truncated_in_the_log(audit_records) -> None:
    with pytest.raises(AuthorizationError):
        run(authorize(make_user("admin"), "x" * 5000))
    (record,) = audit_records
    assert len(record.fields["action"]) <= 64


# ── value types ──────────────────────────────────────────────────────────────


def test_context_rejects_unknown_keys() -> None:
    with pytest.raises(TypeError):
        AuthzContext(request_id="r", is_admin=True)  # type: ignore[call-arg]


def test_authenticated_user_is_frozen_and_validated() -> None:
    user = make_user()
    with pytest.raises(dataclasses.FrozenInstanceError):
        user.role = "admin"  # type: ignore[misc]
    with pytest.raises(ValueError):
        AuthenticatedUser(user_id="", tenant_id="t", role="member")
    with pytest.raises(ValueError):
        AuthenticatedUser(user_id="u", tenant_id="t", role="")


def test_resource_requires_ids() -> None:
    with pytest.raises(ValueError):
        Resource(ResourceType.DOCUMENT, "", "t1")
    with pytest.raises(ValueError):
        Resource(ResourceType.DOCUMENT, "r", "")


def test_decision_invariants() -> None:
    with pytest.raises(ValueError):
        Decision(True, DenyReason.NOT_OWNER)
    with pytest.raises(ValueError):
        Decision(False)


# ── principal construction ───────────────────────────────────────────────────

RECORD = {
    "workos_id": "user_1",
    "tenant_id": "org_1",
    "role": "member",
    "email": "a@example.com",
}


def test_user_is_built_from_the_verified_record() -> None:
    user = user_from_auth_record(RECORD, "sess_1")
    assert (user.user_id, user.tenant_id, user.role) == ("user_1", "org_1", "member")
    assert user.email == "a@example.com"
    assert user.session_id == "sess_1"
    assert user.is_dev is False
    assert user.membership_id is None


def test_membership_id_reaches_the_principal() -> None:
    user = user_from_auth_record({**RECORD, "membership_id": "om_1"}, "sess_1")
    assert user.membership_id == "om_1"
    assert DEV_USER.membership_id is None


@pytest.mark.parametrize("missing", ["workos_id", "tenant_id", "role"])
def test_incomplete_record_is_unauthenticated(missing) -> None:
    record = {k: v for k, v in RECORD.items() if k != missing}
    with pytest.raises(AuthenticationRequired):
        user_from_auth_record(record)


@pytest.mark.parametrize("record", [None, "admin", 42, []])
def test_non_mapping_record_is_unauthenticated(record) -> None:
    with pytest.raises(AuthenticationRequired):
        user_from_auth_record(record)


def test_verified_record_wins_over_dev_mode() -> None:
    user = resolve_user(RECORD, "s", auth_enabled=False, environment="local")
    assert user.user_id == "user_1"
    assert user.is_dev is False


def test_dev_principal_only_when_auth_is_off_in_local() -> None:
    assert resolve_user(None, auth_enabled=False, environment="local") == DEV_USER
    assert DEV_USER.is_dev is True


@pytest.mark.parametrize(
    ("auth_enabled", "environment"),
    [(True, "local"), (True, "production"), (False, "production"), (False, "staging")],
)
def test_no_principal_otherwise(auth_enabled, environment) -> None:
    with pytest.raises(AuthenticationRequired):
        resolve_user(None, auth_enabled=auth_enabled, environment=environment)


def test_settings_refuse_auth_off_outside_local() -> None:
    with pytest.raises(ValueError, match="ENVIRONMENT=local"):
        Settings(_env_file=None, auth_enabled=False, environment="production")
    assert Settings(_env_file=None, auth_enabled=False, environment="local").environment == "local"


# ── sync helpers ─────────────────────────────────────────────────────────────


def test_sync_helpers_work_outside_any_event_loop() -> None:
    user = make_user("member")
    authorize_sync(user, Action.CHAT_CREATE)
    with pytest.raises(AuthorizationError):
        authorize_sync(user, Action.SLO_READ)
    assert can_sync(user, Action.CHAT_CREATE) is True
    assert can_sync(user, Action.SLO_READ) is False


def test_sync_helpers_work_from_an_anyio_worker_thread() -> None:
    """This is how sync FastAPI route handlers call them."""
    backend = RecordingBackend()
    set_backend(backend)
    resource = make_resource()

    async def scenario() -> None:
        await anyio.to_thread.run_sync(
            lambda: authorize_sync(make_user("admin"), Action.CHAT_CREATE)
        )
        await anyio.to_thread.run_sync(lambda: grant_sync(resource, "u1"))
        await anyio.to_thread.run_sync(lambda: revoke_sync(resource))

    run(scenario())

    kinds = [call[0] for call in backend.calls]
    assert kinds == ["check", "grant", "revoke"]


def test_sync_helpers_refuse_to_run_inside_a_running_loop() -> None:
    async def scenario() -> None:
        authorize_sync(make_user("admin"), Action.CHAT_CREATE)

    with pytest.raises(RuntimeError, match="running event loop"):
        run(scenario())


def test_sync_helpers_do_not_swallow_errors_raised_by_the_backend_call() -> None:
    set_backend(RecordingBackend(allow=False))

    async def scenario() -> None:
        with pytest.raises(AuthorizationError):
            await anyio.to_thread.run_sync(
                lambda: authorize_sync(make_user("admin"), Action.CHAT_CREATE)
            )

    run(scenario())


# ── HITL thread ownership records ────────────────────────────────────────────


def test_thread_owner_round_trip_and_tenant_isolation() -> None:
    store = InMemoryStore()
    record_thread_owner(store, tenant_id="org_a", thread_id="th1", owner_id="alice")

    assert get_thread_owner(store, tenant_id="org_a", thread_id="th1") == "alice"
    assert get_thread_owner(store, tenant_id="org_b", thread_id="th1") is None
    assert get_thread_owner(store, tenant_id="org_a", thread_id="missing") is None


@pytest.mark.parametrize("tenant", ["", "a.b"])
def test_thread_owner_rejects_unusable_tenant_labels(tenant) -> None:
    with pytest.raises(ValueError):
        record_thread_owner(InMemoryStore(), tenant_id=tenant, thread_id="th", owner_id="o")
