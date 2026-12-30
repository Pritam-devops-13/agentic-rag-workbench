"""The policy asks what the asker may do now; it fails closed, and its cache bounds how long a revocation goes unnoticed."""

from __future__ import annotations

import pytest

from ai_engineer_lab.agents.policy import (
    AllowListPolicy,
    Decision,
    Grants,
    RefreshingAllowList,
    RefreshingPolicy,
)

pytestmark = pytest.mark.unit


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Source:
    """What the policy asks: a set of names that a test changes, or an outage."""

    def __init__(self, names) -> None:
        self.names = names
        self.calls = 0
        self.down = False

    def __call__(self):
        self.calls += 1
        if self.down:
            raise ConnectionError("permission service is down")
        return self.names


def test_a_decision_that_could_not_be_made_is_not_an_allowance() -> None:
    unknown = Decision.unverified("no answer")

    assert unknown.allowed is False and unknown.verified is False
    assert Decision.deny("no").verified is True and Decision.deny("no").allowed is False
    assert Decision.allow().allowed is True


def test_a_fixed_list_allows_only_what_it_names_and_none_means_everything() -> None:
    assert AllowListPolicy(["a"]).authorize_agent("a").allowed
    assert not AllowListPolicy(["a"]).authorize_agent("b").allowed
    assert AllowListPolicy(None).authorize_agent("anything").allowed
    assert AllowListPolicy([]).authorize_agent("a").allowed is False


def test_a_tool_call_inherits_the_permission_to_run_the_agent_that_makes_it() -> None:
    policy = AllowListPolicy(["a"])

    assert policy.authorize_tool("a", "calculator").allowed
    assert not policy.authorize_tool("b", "calculator").allowed


def test_the_source_is_asked_once_per_ttl_not_once_per_question() -> None:
    clock, source = Clock(), Source({"a"})
    policy = RefreshingAllowList(source, ttl_seconds=30, clock=clock)

    for _ in range(5):
        assert policy.authorize_agent("a").allowed
    assert source.calls == 1

    clock.now = 31
    policy.authorize_agent("a")
    assert source.calls == 2


def test_a_revocation_is_felt_once_the_ttl_has_passed_and_not_before() -> None:
    clock, source = Clock(), Source({"a", "b"})
    policy = RefreshingAllowList(source, ttl_seconds=30, clock=clock)
    assert policy.authorize_agent("b").allowed

    source.names = {"a"}  # an administrator revokes b
    clock.now = 29
    assert policy.authorize_agent("b").allowed  # the TTL is the longest a revocation can go unnoticed

    clock.now = 31
    revoked = policy.authorize_agent("b")
    assert revoked.allowed is False and revoked.verified is True


def test_when_the_source_fails_the_answer_is_unverified_not_the_last_known_one() -> None:
    clock, source = Clock(), Source({"a"})
    policy = RefreshingAllowList(source, ttl_seconds=30, clock=clock)
    assert policy.authorize_agent("a").allowed

    source.down = True
    clock.now = 31
    decision = policy.authorize_agent("a")

    assert decision.allowed is False and decision.verified is False
    assert policy.authorize_tool("a", "calculator").verified is False


def test_a_failure_is_not_cached_so_the_next_question_asks_again_and_recovers() -> None:
    clock, source = Clock(), Source({"a"})
    source.down = True
    policy = RefreshingAllowList(source, ttl_seconds=30, clock=clock)

    assert policy.authorize_agent("a").verified is False
    assert policy.authorize_agent("a").verified is False
    assert source.calls == 2

    source.down = False
    assert policy.authorize_agent("a").allowed
    assert source.calls == 3


def test_none_from_the_source_means_every_agent() -> None:
    assert RefreshingAllowList(Source(None), ttl_seconds=1, clock=Clock()).authorize_agent("x").allowed


def test_a_negative_ttl_is_refused() -> None:
    with pytest.raises(ValueError, match="ttl_seconds"):
        RefreshingAllowList(Source(None), ttl_seconds=-1)


# ── tool permissions ──────────────────────────────────────────────────────────


def test_a_tool_that_names_a_permission_needs_it_and_a_local_tool_needs_none() -> None:
    clock = Clock()
    policy = RefreshingPolicy(lambda: Grants.of(permissions=[]), ttl_seconds=30, clock=clock)

    assert policy.authorize_tool("a", "calculator").allowed  # local: nothing to hold
    denied = policy.authorize_tool("a", "web_search")
    assert denied.allowed is False and denied.verified is True and "tool:web_search" in denied.reason


def test_holding_the_permission_allows_the_tool() -> None:
    policy = RefreshingPolicy(lambda: Grants.of(permissions=["tool:web_search"]), ttl_seconds=30, clock=Clock())

    assert policy.authorize_tool("a", "web_search").allowed


def test_a_tool_is_never_allowed_to_an_agent_the_asker_may_not_run() -> None:
    policy = RefreshingPolicy(
        lambda: Grants.of(agents=["other"], permissions=["tool:web_search"]), ttl_seconds=30, clock=Clock()
    )

    assert policy.authorize_tool("a", "web_search").allowed is False


def test_permissions_that_are_not_enforced_allow_every_tool_as_for_a_run_with_no_asker() -> None:
    assert AllowListPolicy(None).authorize_tool("a", "web_search").allowed
    assert RefreshingPolicy(lambda: Grants(), ttl_seconds=30, clock=Clock()).authorize_tool("a", "web_search").allowed


def test_a_tool_the_registry_does_not_know_is_denied() -> None:
    assert AllowListPolicy(None).authorize_tool("a", "teleport").allowed is False


def test_a_lost_tool_permission_is_felt_after_the_ttl_and_an_outage_is_unverified() -> None:
    clock, grants = Clock(), {"now": Grants.of(permissions=["tool:web_search"])}
    down = {"on": False}

    def source() -> Grants:
        if down["on"]:
            raise ConnectionError("down")
        return grants["now"]

    policy = RefreshingPolicy(source, ttl_seconds=30, clock=clock)
    assert policy.authorize_tool("a", "web_search").allowed

    grants["now"] = Grants.of(permissions=[])
    clock.now = 31
    assert policy.authorize_tool("a", "web_search").allowed is False

    down["on"] = True
    clock.now = 62
    assert policy.authorize_tool("a", "web_search").verified is False


def test_an_answer_the_caller_just_obtained_is_not_asked_for_again_within_the_ttl() -> None:
    clock, source = Clock(), Source(None)
    policy = RefreshingPolicy(
        lambda: Grants.of(agents=source()), ttl_seconds=30, clock=clock, initial=Grants.of(agents=["a"])
    )

    assert policy.authorize_agent("a").allowed and not policy.authorize_agent("b").allowed
    assert source.calls == 0

    clock.now = 31
    assert policy.authorize_agent("b").allowed  # the source says everything, once the answer is old
    assert source.calls == 1
