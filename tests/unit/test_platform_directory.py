"""Finding an existing account and adding it to an organization (WorkOSOrgDirectory), against a fake WorkOS client."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from ai_engineer_lab.api.org_directory import WorkOSOrgDirectory

pytestmark = pytest.mark.unit


class Users:
    def __init__(self) -> None:
        self.users = [
            SimpleNamespace(
                id="u_ann", email="Ann@Elsewhere.io", first_name="Ann", last_name="Else"
            )
        ]
        self.memberships = [SimpleNamespace(id="om_1", user_id="u_zoe", organization_id="org_acme")]
        self.created: list[dict] = []

    async def list_users(self, *, email=None, limit=10, **_):
        return SimpleNamespace(
            data=[u for u in self.users if email is None or u.email.lower() == email.lower()][
                :limit
            ]
        )

    async def list_organization_memberships(
        self, *, user_id=None, organization_id=None, limit=10, **_
    ):
        found = [
            m
            for m in self.memberships
            if (user_id is None or m.user_id == user_id)
            and (organization_id is None or m.organization_id == organization_id)
        ]
        return SimpleNamespace(data=found[:limit])

    async def create_organization_membership(self, *, user_id, organization_id, role_slug=None):
        self.created.append({"user": user_id, "org": organization_id, "role": role_slug})
        self.memberships.append(
            SimpleNamespace(id="om_new", user_id=user_id, organization_id=organization_id)
        )


def directory(users: Users) -> WorkOSOrgDirectory:
    return WorkOSOrgDirectory(SimpleNamespace(user_management=users))


def test_an_account_is_found_by_address_whatever_its_case_and_named() -> None:
    found = asyncio.run(directory(Users()).find_account("ann@elsewhere.io"))

    assert (found.user_id, found.name, found.email) == ("u_ann", "Ann Else", "Ann@Elsewhere.io")


def test_an_address_with_no_account_is_none_not_an_error() -> None:
    assert asyncio.run(directory(Users()).find_account("nobody@x.io")) is None


def test_a_person_is_added_with_the_role_and_the_member_cache_is_dropped() -> None:
    users = Users()
    d = directory(users)
    d._cache["org_beta"] = (0.0, [])

    assert asyncio.run(d.add("org_beta", "u_ann", "admin")) is True
    assert users.created == [{"user": "u_ann", "org": "org_beta", "role": "admin"}]
    assert "org_beta" not in d._cache


def test_someone_who_already_has_a_membership_is_not_added_again() -> None:
    users = Users()

    assert asyncio.run(directory(users).add("org_acme", "u_zoe", "member")) is False
    assert users.created == []
