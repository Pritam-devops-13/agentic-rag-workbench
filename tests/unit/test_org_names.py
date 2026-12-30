"""The organization-name lookup: names for display, never at startup, and a failure costs only the name."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from ai_engineer_lab.api import org_names
from ai_engineer_lab.api.org_names import WorkOSOrgNames

pytestmark = pytest.mark.unit


class Organizations:
    def __init__(self, known: dict[str, str], fail: set[str] | None = None) -> None:
        self.known, self.fail, self.asked, self.pages = known, fail or set(), [], 0

    async def create_organization(self, *, name, domain_data=None):
        self.domain_data = domain_data
        new_id = f"org_made{len(self.known) + 1}"
        self.known[new_id] = name
        return SimpleNamespace(id=new_id, name=name)

    async def list_organizations(self, *, limit=10, after=None):
        self.pages += 1
        ids = sorted(self.known)
        start = ids.index(after) + 1 if after else 0
        chunk = ids[start : start + 2]  # two to a page, so paging is exercised
        more = chunk[-1] if start + 2 < len(ids) else None
        return SimpleNamespace(
            data=[SimpleNamespace(id=i, name=self.known[i]) for i in chunk],
            list_metadata=SimpleNamespace(after=more),
        )

    async def get_organization(self, organization_id):
        self.asked.append(organization_id)
        if organization_id in self.fail:
            raise RuntimeError("workos says no: secret detail")
        return SimpleNamespace(name=self.known[organization_id])


def lookup(organizations: Organizations, **kwargs) -> WorkOSOrgNames:
    return WorkOSOrgNames(SimpleNamespace(organizations=organizations), **kwargs)


def test_it_is_built_without_touching_the_client() -> None:
    WorkOSOrgNames(
        SimpleNamespace()
    )  # a client with no ``organizations`` (as in the startup tests) is fine until asked


def test_it_names_the_organizations_workos_knows_and_leaves_out_the_rest(caplog) -> None:
    organizations = Organizations({"org_a": "Acme", "org_b": "Beta"}, fail={"org_b"})

    found = asyncio.run(lookup(organizations).names(["org_a", "org_b"]))

    assert found == {"org_a": "Acme"}
    assert "secret detail" not in caplog.text  # the exception's type only


def test_a_name_is_cached_and_each_organization_is_asked_once(monkeypatch) -> None:
    organizations = Organizations({"org_a": "Acme"})
    names = lookup(organizations)

    asyncio.run(names.names(["org_a", "org_a"]))
    asyncio.run(names.names(["org_a"]))

    assert organizations.asked == ["org_a"]


def test_a_name_is_asked_for_again_after_it_expires(monkeypatch) -> None:
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(org_names.time, "monotonic", lambda: clock.now)
    organizations = Organizations({"org_a": "Acme"})
    names = lookup(organizations, ttl=60.0)

    asyncio.run(names.names(["org_a"]))
    clock.now += 61
    asyncio.run(names.names(["org_a"]))

    assert organizations.asked == ["org_a", "org_a"]


def test_a_failed_lookup_is_not_cached_so_the_next_screen_tries_again() -> None:
    organizations = Organizations({"org_a": "Acme"}, fail={"org_a"})
    names = lookup(organizations)

    assert asyncio.run(names.names(["org_a"])) == {}
    organizations.fail.clear()
    assert asyncio.run(names.names(["org_a"])) == {"org_a": "Acme"}


def test_the_listing_reads_every_page_and_names_them_all() -> None:
    organizations = Organizations(
        {"org_a": "Acme", "org_b": "Beta", "org_c": "Gamma", "org_d": "Delta", "org_e": "Eps"}
    )

    found = asyncio.run(lookup(organizations).listing())

    assert found == {
        "org_a": "Acme",
        "org_b": "Beta",
        "org_c": "Gamma",
        "org_d": "Delta",
        "org_e": "Eps",
    }
    assert organizations.pages == 3


def test_the_listing_is_cached_and_it_fills_the_name_cache_so_no_single_lookups_follow() -> None:
    organizations = Organizations({"org_a": "Acme", "org_b": "Beta"})
    names = lookup(organizations)

    asyncio.run(names.listing())
    asyncio.run(names.listing())
    assert asyncio.run(names.names(["org_a", "org_b"])) == {"org_a": "Acme", "org_b": "Beta"}

    assert organizations.pages == 1 and organizations.asked == []


def test_an_organization_without_a_name_is_listed_by_its_id() -> None:
    organizations = Organizations({"org_a": ""})

    assert asyncio.run(lookup(organizations).listing()) == {"org_a": "org_a"}


def test_a_created_organization_is_returned_named_and_shows_in_the_listing_at_once() -> None:
    organizations = Organizations({"org_a": "Acme"})
    names = lookup(organizations)
    asyncio.run(names.listing())  # cached: the new one must not hide behind it

    created = asyncio.run(names.create("New Customer"))

    assert created == ("org_made2", "New Customer")
    assert asyncio.run(names.listing())["org_made2"] == "New Customer"
    assert asyncio.run(names.names(["org_made2"])) == {"org_made2": "New Customer"}
    assert organizations.asked == []  # named from what creating returned: no extra lookup


def test_a_domain_is_added_as_pending_so_it_grants_nothing_until_verified() -> None:
    organizations = Organizations({"org_a": "Acme"})

    asyncio.run(lookup(organizations).create("New Customer", ["newcustomer.io", "new.io"]))

    assert organizations.domain_data == [
        {"domain": "newcustomer.io", "state": "pending"},
        {"domain": "new.io", "state": "pending"},
    ]


def test_no_domain_sends_none_to_workos() -> None:
    organizations = Organizations({"org_a": "Acme"})

    asyncio.run(lookup(organizations).create("New Customer"))

    assert organizations.domain_data is None


def test_details_carry_each_domain_with_a_trusted_state_and_the_creation_time() -> None:
    organizations = Organizations({"org_a": "Acme", "org_b": "Beta"})
    original = organizations.list_organizations

    async def with_domains(*, limit=10, after=None):
        page = await original(limit=limit, after=after)
        for item in page.data:
            item.created_at = "2026-11-04T10:00:00.000Z"
            item.domains = (
                [
                    SimpleNamespace(domain="acme.com", state="pending"),
                    SimpleNamespace(domain="old.com", state="legacy_verified"),
                    SimpleNamespace(domain="ok.com", state="verified"),
                    SimpleNamespace(domain="bad.com", state="failed"),
                    SimpleNamespace(domain="odd.com", state="something_new"),
                    SimpleNamespace(domain="none.com", state=None),
                ]
                if item.id == "org_a"
                else []
            )
        return page

    organizations.list_organizations = with_domains
    found = asyncio.run(lookup(organizations).details())

    assert found["org_a"].domains == (
        ("acme.com", "pending"),
        ("old.com", "verified"),
        ("ok.com", "verified"),
        ("bad.com", "failed"),
        ("odd.com", "pending"),  # an unknown state is never trusted
        ("none.com", "pending"),
    )
    assert found["org_a"].created_at == "2026-11-04T10:00:00.000Z"
    assert (found["org_b"].name, found["org_b"].domains) == ("Beta", ())
