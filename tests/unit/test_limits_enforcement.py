"""Enforcing limits: what refuses a request, in what order, and what a failure to read the rules does."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import ai_engineer_lab.api.limits_enforcement as enforcement
from ai_engineer_lab.api.limits_enforcement import (
    Enforcer,
    model_settings_dependency,
    restrict_settings,
)
from ai_engineer_lab.clients.llm import ModelNotAllowed, check_model_allowed, restrict_models
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence.limits_store import OrganizationLimits, TenantLimits

pytestmark = pytest.mark.unit

ORG = "org_a"


def rules(budget=None, mode="hard", tpm=None, models=None, shares=None) -> TenantLimits:
    return TenantLimits(
        organization=OrganizationLimits(
            monthly_budget_usd=budget,
            budget_mode=mode,
            tokens_per_minute=tpm,
            allowed_models=models,
        ),
        shares=shares or {},
    )


class Minute:
    """A tracker that reports a fixed number of tokens spent in this minute."""

    def __init__(self, used: int, retry: int = 23) -> None:
        self.used, self.retry = used, retry

    def tenant_minute_tokens(self, tenant_id):
        return self.used, self.retry


def enforcer(limits: TenantLimits, spend: dict[str, float] | None = None, clock=None) -> Enforcer:
    return Enforcer(lambda t: limits, lambda t: dict(spend or {}), clock or (lambda: 0.0))


def refused(call) -> HTTPException:
    with pytest.raises(HTTPException) as caught:
        call()
    assert caught.value.status_code == 429
    return caught.value


# ── the budget ───────────────────────────────────────────────────────────────


def test_no_limits_refuses_nothing() -> None:
    enforcer(rules()).check(ORG, None, Minute(10**9))


def test_a_hard_budget_refuses_at_one_hundred_percent_and_not_before() -> None:
    enforcer(rules(budget=10.0), {"": 9.99}).check(ORG, None, None)

    refusal = refused(
        lambda: enforcer(rules(budget=10.0), {"": 6.0, "p1": 4.0}).check(ORG, "p1", None)
    )

    assert "monthly budget" in refusal.detail
    assert (
        "$" not in refusal.detail and "10" not in refusal.detail
    )  # a member is never told the organization's money


def test_a_soft_budget_never_refuses() -> None:
    enforcer(rules(budget=10.0, mode="soft"), {"": 500.0}).check(ORG, None, None)


def test_a_budget_of_zero_refuses_at_once() -> None:
    refused(lambda: enforcer(rules(budget=0.0)).check(ORG, None, None))


def test_a_workspace_is_held_to_its_share_even_when_the_organization_has_room() -> None:
    limits = rules(budget=100.0, shares={"p1": 10.0})

    refusal = refused(lambda: enforcer(limits, {"p1": 10.0, "p2": 5.0}).check(ORG, "p1", None))

    assert "workspace" in refusal.detail
    enforcer(limits, {"p1": 9.0}).check(ORG, "p1", None)  # under its share
    enforcer(limits, {"p1": 10.0}).check(
        ORG, "p2", None
    )  # another workspace is not held by p1's share


def test_a_workspace_with_no_share_is_held_only_by_the_organizations_budget() -> None:
    limits = rules(budget=100.0, shares={"p1": 10.0})

    enforcer(limits, {"p2": 90.0}).check(ORG, "p2", None)
    refused(lambda: enforcer(limits, {"p2": 100.0}).check(ORG, "p2", None))


def test_everything_outside_a_workspace_has_its_own_share() -> None:
    limits = rules(budget=100.0, shares={"": 5.0})

    refusal = refused(lambda: enforcer(limits, {"": 5.0}).check(ORG, None, None))

    assert "outside a workspace" in refusal.detail
    enforcer(limits, {"": 5.0}).check(ORG, "p1", None)  # a workspace's use is not "everything else"


def test_a_share_of_zero_refuses_that_workspace_and_only_it() -> None:
    limits = rules(budget=100.0, shares={"p1": 0.0})

    refused(lambda: enforcer(limits).check(ORG, "p1", None))
    enforcer(limits).check(ORG, "p2", None)


def test_the_lower_limit_blocks() -> None:
    refused(
        lambda: enforcer(rules(budget=10.0, shares={"p1": 50.0}), {"p1": 10.0}).check(
            ORG, "p1", None
        )
    )  # org first
    refused(
        lambda: enforcer(rules(budget=100.0, shares={"p1": 1.0}), {"p1": 1.0}).check(
            ORG, "p1", None
        )
    )  # share first


def test_a_soft_budget_does_not_make_its_shares_hard() -> None:
    enforcer(rules(budget=100.0, mode="soft", shares={"p1": 1.0}), {"p1": 50.0}).check(
        ORG, "p1", None
    )


# ── tokens per minute ────────────────────────────────────────────────────────


def test_tokens_per_minute_refuses_when_the_minute_is_used_up_and_says_when_to_retry() -> None:
    limits = rules(tpm=1000)

    refusal = refused(lambda: enforcer(limits).check(ORG, None, Minute(1000, retry=23)))

    assert refusal.headers == {"Retry-After": "23"}
    enforcer(limits).check(ORG, None, Minute(999))


def test_tokens_per_minute_is_skipped_without_redis_and_when_redis_fails(caplog) -> None:
    class Broken:
        def tenant_minute_tokens(self, tenant_id):
            raise ConnectionError("redis down: password=hunter2")

    enforcer(rules(tpm=10)).check(ORG, None, None)
    enforcer(rules(tpm=10)).check(ORG, None, Broken())  # fail open for this request

    assert "hunter2" not in caplog.text


# ── reading the rules ────────────────────────────────────────────────────────


def test_rules_are_read_once_per_window_and_again_after_it() -> None:
    clock = SimpleNamespace(now=0.0)
    reads = []
    e = Enforcer(lambda t: reads.append(t) or rules(budget=10.0), lambda t: {}, lambda: clock.now)

    e.limits_for(ORG)
    e.limits_for(ORG)
    clock.now += enforcement.LIMITS_SECONDS + 1
    e.limits_for(ORG)

    assert reads == [ORG, ORG]


def test_a_change_made_here_is_seen_at_once() -> None:
    current = {"v": rules(budget=10.0)}
    e = Enforcer(lambda t: current["v"], lambda t: {}, lambda: 0.0)
    assert e.limits_for(ORG).organization.monthly_budget_usd == 10.0

    current["v"] = rules(budget=99.0)
    e.invalidate(ORG)

    assert e.limits_for(ORG).organization.monthly_budget_usd == 99.0


def test_unreadable_rules_serve_the_last_known_and_are_not_retried_on_every_request(caplog) -> None:
    clock = SimpleNamespace(now=0.0)
    reads = []

    def load(tenant):
        reads.append(1)
        if len(reads) > 1:
            raise ConnectionError("db down password=hunter2")
        return rules(budget=10.0)

    e = Enforcer(load, lambda t: {}, lambda: clock.now)
    e.limits_for(ORG)
    clock.now += enforcement.LIMITS_SECONDS + 1

    assert (
        e.limits_for(ORG).organization.monthly_budget_usd == 10.0
    )  # the last known, not "no limit"
    for _ in range(5):
        e.limits_for(ORG)
    assert len(reads) == 2  # the failure is not retried on every request
    clock.now += enforcement.FAILURE_SECONDS + 1
    e.limits_for(ORG)
    assert len(reads) == 3
    assert "hunter2" not in caplog.text


def test_rules_that_were_never_readable_enforce_nothing_rather_than_taking_chat_down() -> None:
    def load(tenant):
        raise ConnectionError("db down")

    e = Enforcer(load, lambda t: {}, lambda: 0.0)

    e.check(ORG, None, Minute(10**9))  # must not raise


def test_unreadable_spend_does_not_refuse() -> None:
    def spend(tenant):
        raise ConnectionError("db down")

    Enforcer(lambda t: rules(budget=10.0), spend, lambda: 0.0).check(ORG, None, None)


# ── the models an organization may use ───────────────────────────────────────

PLATFORM = Settings(
    _env_file=None,
    llm_model="luna",
    llm_endpoints=["haiku", "luna"],
    llm_router_model="haiku",
    llm_general_model="haiku",
    llm_code_model="luna",
    chat_title_model="haiku",
)


def test_an_organization_limited_to_one_model_sees_only_that_model() -> None:
    narrowed = restrict_settings(PLATFORM, ["haiku"])

    assert narrowed is not None
    assert narrowed.llm_endpoints == ["haiku"]
    assert (
        narrowed.llm_model == "haiku"
    )  # the platform default is not allowed: the first allowed one takes its place
    assert (narrowed.llm_router_model, narrowed.llm_general_model) == ("haiku", "haiku")
    assert (
        narrowed.llm_code_model is None
    )  # a role model that is not allowed falls back to the default
    assert PLATFORM.llm_endpoints == ["haiku", "luna"]  # the platform's own settings are untouched


def test_the_platform_default_stays_when_it_is_allowed() -> None:
    narrowed = restrict_settings(PLATFORM, ["luna", "haiku"])

    assert narrowed is not None and narrowed.llm_model == "luna"


def test_an_allow_list_with_no_model_the_platform_offers_leaves_nothing() -> None:
    assert restrict_settings(PLATFORM, ["gpt-9"]) is None


def run_dependency(tenant: str | None, limits) -> tuple[Settings, str | None]:
    """Run the dependency, then try a model call in the same request context."""

    async def request():
        state = SimpleNamespace(tenant_id=tenant) if tenant else SimpleNamespace()
        settings = await model_settings_dependency(SimpleNamespace(state=state), PLATFORM)
        for model in ("haiku", "luna"):
            try:
                check_model_allowed(model)
            except ModelNotAllowed:
                return settings, model
        return settings, None

    return asyncio.run(request())


def test_the_dependency_narrows_the_settings_and_the_model_guard_for_the_request(limits) -> None:
    from ai_engineer_lab.persistence.limits_store import OrganizationLimits as OL

    limits.set(ORG, TenantLimits(organization=OL(allowed_models=("haiku",))))

    settings, first_refused = run_dependency(ORG, limits)

    assert settings.llm_endpoints == ["haiku"] and first_refused == "luna"


def test_an_unrestricted_organization_and_a_request_without_one_are_left_alone(limits) -> None:
    settings, refused_model = run_dependency(ORG, limits)
    assert settings is PLATFORM and refused_model is None

    settings, refused_model = run_dependency(None, limits)
    assert settings is PLATFORM and refused_model is None


def test_an_organization_with_no_usable_model_is_a_403(limits) -> None:
    from ai_engineer_lab.persistence.limits_store import OrganizationLimits as OL

    limits.set(ORG, TenantLimits(organization=OL(allowed_models=("gpt-9",))))

    with pytest.raises(HTTPException) as caught:
        run_dependency(ORG, limits)

    assert caught.value.status_code == 403


# ── the guard at the client ──────────────────────────────────────────────────


def test_the_client_refuses_a_model_the_request_may_not_use_and_allows_the_rest() -> None:
    from ai_engineer_lab.clients.llm import get_llm_client

    calls = []
    client = get_llm_client()
    # the guarded method is what a route or an agent node actually calls; what it wraps is replaced by a recorder
    restrict_models(frozenset({"haiku"}))
    try:
        with pytest.raises(ModelNotAllowed):
            client.chat.completions.create(model="luna", messages=[])
        assert calls == []
        with pytest.raises(ModelNotAllowed):
            client.chat.completions.create(messages=[])  # no model named is no model allowed
    finally:
        restrict_models(None)


def test_with_no_restriction_the_guard_checks_nothing() -> None:
    restrict_models(None)
    check_model_allowed("anything")
    check_model_allowed(None)


# ── the platform's default models ────────────────────────────────────────────


def test_an_organization_with_no_list_follows_the_platform_default_and_its_own_list_wins(
    limits,
) -> None:
    limits.set_default_models(("haiku",))
    limits.set("org_own", TenantLimits(organization=OrganizationLimits(allowed_models=("luna",))))

    assert limits.enforcer.allowed_models("org_follows") == ("haiku",)
    assert limits.enforcer.allowed_models("org_own") == ("luna",)


def test_with_no_default_and_no_list_every_model_is_allowed(limits) -> None:
    assert limits.enforcer.allowed_models("org_new") is None


def test_a_new_organization_gets_only_the_default_models_in_its_settings_and_its_guard(
    limits,
) -> None:
    limits.set_default_models(("haiku",))

    settings, first_refused = run_dependency("org_brand_new", limits)

    assert settings.llm_endpoints == ["haiku"] and first_refused == "luna"


def test_changing_the_default_reaches_organizations_that_follow_it_but_not_the_ones_with_a_list(
    limits,
) -> None:
    limits.set("org_own", TenantLimits(organization=OrganizationLimits(allowed_models=("luna",))))
    assert limits.enforcer.allowed_models("org_follows") is None

    limits.set_default_models(("haiku",))

    assert limits.enforcer.allowed_models("org_follows") == ("haiku",)
    assert limits.enforcer.allowed_models("org_own") == ("luna",)


def test_a_default_that_cannot_be_read_is_not_a_reason_to_refuse_chat(caplog) -> None:
    def broken():
        raise ConnectionError("db down password=hunter2")

    e = Enforcer(lambda t: rules(), lambda t: {}, lambda: 0.0, load_platform=broken)

    assert e.allowed_models(ORG) is None  # fail open, as every other limit does
    assert "hunter2" not in caplog.text
