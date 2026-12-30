"""Sharing a conversation: who may read or continue it, and what a share can never unlock."""

from __future__ import annotations

import asyncio

import pytest
from sharing_fakes import EDITOR, VIEWER, FakeAccess

from ai_engineer_lab.authz import Action, AuthenticatedUser, Resource, ResourceType, seam
from ai_engineer_lab.authz.backend import RoleBackend
from ai_engineer_lab.authz.conversation_backend import ConversationBackend
from ai_engineer_lab.authz.errors import AuthorizationError
from ai_engineer_lab.authz.models import AuthzContext, DenyReason

pytestmark = pytest.mark.unit

ORG = "org_01A"
CONTEXT = AuthzContext()


def person(
    user_id: str, role: str = "member", org: str = ORG, membership: str | None = ""
) -> AuthenticatedUser:
    return AuthenticatedUser(
        user_id, org, role, membership_id=f"om_{user_id}" if membership == "" else membership
    )


def conversation(owner: str = "owner", shared: bool = True, org: str = ORG) -> Resource:
    return Resource(ResourceType.CONVERSATION, "c" * 32, org, owner, shared=shared)


def decide(backend, user, action, resource):
    return asyncio.run(backend.check(user, action, resource, CONTEXT))


@pytest.fixture
def access() -> FakeAccess:
    fake = FakeAccess()
    fake.resources.add("c" * 32)
    return fake


@pytest.fixture
def backend(access) -> ConversationBackend:
    return ConversationBackend(access)


def give(access: FakeAccess, user_id: str, role: str) -> None:
    access.roles.setdefault("c" * 32, {})[f"om_{user_id}"] = role


def test_the_owner_passes_without_asking_workos_even_when_it_is_down(backend, access) -> None:
    access.fail = RuntimeError("down")
    for action in (Action.CONVERSATION_READ, Action.CONVERSATION_WRITE, Action.CONVERSATION_SHARE):
        assert decide(backend, person("owner"), action, conversation()).allowed
    assert access.calls == []


def test_a_viewer_reads_but_cannot_continue(backend, access) -> None:
    give(access, "vic", VIEWER)
    assert decide(backend, person("vic"), Action.CONVERSATION_READ, conversation()).allowed
    denied = decide(backend, person("vic"), Action.CONVERSATION_WRITE, conversation())
    assert not denied.allowed and denied.reason is DenyReason.NOT_OWNER


def test_an_editor_reads_and_continues(backend, access) -> None:
    give(access, "ed", EDITOR)
    assert decide(backend, person("ed"), Action.CONVERSATION_READ, conversation()).allowed
    assert decide(backend, person("ed"), Action.CONVERSATION_WRITE, conversation()).allowed


@pytest.mark.parametrize(
    "action",
    [Action.CONVERSATION_RENAME, Action.CONVERSATION_SHARE, Action.CONVERSATION_DELETE],
)
def test_an_editor_cannot_rename_share_or_delete(backend, access, action) -> None:
    give(access, "ed", EDITOR)
    assert not decide(backend, person("ed"), action, conversation()).allowed
    assert (
        access.calls == []
    )  # these never reach WorkOS: only read and write can be unlocked by a share


def test_someone_with_no_share_is_denied(backend) -> None:
    assert not decide(backend, person("eve"), Action.CONVERSATION_READ, conversation()).allowed


def test_a_conversation_that_was_never_shared_is_not_looked_up_in_workos(backend, access) -> None:
    give(
        access, "ed", EDITOR
    )  # a stale grant must not matter: Postgres says nobody was given access
    assert not decide(
        backend, person("ed"), Action.CONVERSATION_READ, conversation(shared=False)
    ).allowed
    assert access.calls == []


def test_a_caller_without_a_membership_id_is_denied(backend, access) -> None:
    give(access, "ed", EDITOR)
    assert not decide(
        backend, person("ed", membership=None), Action.CONVERSATION_READ, conversation()
    ).allowed
    assert access.calls == []


def test_a_workos_error_denies_instead_of_raising(backend, access) -> None:
    give(access, "ed", EDITOR)
    access.fail = TimeoutError("slow")
    decision = decide(backend, person("ed"), Action.CONVERSATION_READ, conversation())
    assert (
        not decision.allowed and decision.reason is DenyReason.NOT_OWNER
    )  # same answer as "not yours"


def test_an_administrator_gets_no_access_to_someone_elses_conversation(backend) -> None:
    assert not decide(
        backend, person("root", "admin"), Action.CONVERSATION_READ, conversation()
    ).allowed


def test_an_unknown_role_is_refused_even_with_a_share(backend, access) -> None:
    give(access, "intern", EDITOR)
    decision = decide(backend, person("intern", "intern"), Action.CONVERSATION_READ, conversation())
    assert decision.reason is DenyReason.UNKNOWN_ROLE
    assert access.calls == []


def test_removing_the_share_takes_effect_on_the_next_check(backend, access) -> None:
    give(access, "ed", EDITOR)
    assert decide(backend, person("ed"), Action.CONVERSATION_READ, conversation()).allowed
    asyncio.run(access.unassign("om_ed", "c" * 32))
    assert not decide(backend, person("ed"), Action.CONVERSATION_READ, conversation()).allowed


def test_filtering_keeps_owned_and_shared_and_drops_the_rest(backend, access) -> None:
    give(access, "ed", EDITOR)
    mine = Resource(ResourceType.CONVERSATION, "a" * 32, ORG, "ed")
    shared = conversation()
    other = Resource(ResourceType.CONVERSATION, "b" * 32, ORG, "someone", shared=True)
    kept = asyncio.run(
        backend.filter_authorized(
            person("ed"), Action.CONVERSATION_READ, [mine, shared, other], CONTEXT
        )
    )
    assert kept == [mine, shared]


def test_other_resource_types_keep_the_role_answer(backend, access) -> None:
    document = Resource(ResourceType.DOCUMENT, "d1", ORG, "someone")
    assert (
        decide(backend, person("m"), Action.DOCUMENT_READ, None).allowed
        == decide(RoleBackend(), person("m"), Action.DOCUMENT_READ, None).allowed
    )
    assert not decide(backend, person("m"), Action.DOCUMENT_DELETE, document).allowed
    assert access.calls == []


# ── through the seam: its rules still run first, whatever WorkOS says ────────


@pytest.fixture
def installed(backend):
    seam.set_backend(backend)
    yield
    seam.set_backend(RoleBackend())


def test_another_organizations_conversation_is_refused_by_the_seam_before_workos(
    installed, access
) -> None:
    give(access, "ed", EDITOR)
    foreign = conversation(org="org_01OTHER")
    with pytest.raises(AuthorizationError) as refused:
        asyncio.run(seam.authorize(person("ed"), Action.CONVERSATION_READ, foreign))
    assert refused.value.reason is DenyReason.TENANT_MISMATCH
    assert access.calls == []


def test_the_seam_allows_a_shared_read_and_refuses_the_rest(installed, access) -> None:
    give(access, "vic", VIEWER)
    asyncio.run(seam.authorize(person("vic"), Action.CONVERSATION_READ, conversation()))
    with pytest.raises(AuthorizationError):
        asyncio.run(seam.authorize(person("vic"), Action.CONVERSATION_WRITE, conversation()))
