"""Workspace agents over HTTP: an administrator places an agent in a workspace, and only the people with a role there (and
administrators) can see or run it. The real routes and PostgreSQL workspace store, the workspace tests' fake WorkOS (which
models inheritance: a workspace role carries ``agent:run`` down to the agents under it), and an in-memory agent registry.

What these pin down: the workspace is a validated field of the agent's spec; creating registers a WorkOS resource under the
workspace first and takes it back if the registry write fails; a version cannot move an agent; deleting removes the
resource first; a person without a role never sees a workspace agent in a list, a detail, a hand-off, or a chat (always
"not found"); a WorkOS outage hides workspace agents from everyone but administrators; organization-wide agents behave as
they always did.
"""

from __future__ import annotations

import json
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit"))

from test_agent_admin import Registry
from test_workspace_routes import ALICE, BOB, CARA, DAN, EVE, ORG, h  # noqa: F401

from ai_engineer_lab.agents.admin import AgentAdmin
from ai_engineer_lab.agents.catalog import AgentCatalog
from ai_engineer_lab.agents.spec import SPEC_TAG
from ai_engineer_lab.api import agent_routes
from ai_engineer_lab.api import routes as routes_module
from ai_engineer_lab.api.agent_routes import agent_admin_dependency
from ai_engineer_lab.api.dependencies import (
    agent_access_optional,
    budget_tracker_dependency,
    settings_dependency,
)
from ai_engineer_lab.api.main import app
from ai_engineer_lab.authz import ResourceType, set_backend
from ai_engineer_lab.authz.resource_access import AGENT
from ai_engineer_lab.authz.resource_backend import ResourceBackend
from ai_engineer_lab.core.config import TenantQuota, get_settings

pytestmark = pytest.mark.integration


class Lab:
    """The workspace harness plus an agent registry, the agent routes' dependencies and the WorkOS ``agent`` resources."""

    def __init__(self, harness, monkeypatch) -> None:
        self.h = harness
        h = harness  # noqa: F811
        self.registry = Registry()
        settings = get_settings().model_copy(update={"prompt_platform_workspace": "default"})
        self.catalog = AgentCatalog(settings, store=self.registry)
        self.admin = AgentAdmin(settings, self.catalog, self.registry, self.registry)
        self.agents = h.w.access(AGENT)
        self.access_on = True

        @contextmanager
        def workspace_store(embedder, tenant):
            yield h.store

        monkeypatch.setattr(agent_routes, "postgres_tenant_vector_store", workspace_store)
        monkeypatch.setattr(routes_module, "get_catalog", lambda: self.catalog)
        app.dependency_overrides[agent_admin_dependency] = lambda: self.admin
        app.dependency_overrides[agent_access_optional] = lambda: (
            self.agents if self.access_on else None
        )
        app.dependency_overrides[settings_dependency] = get_settings
        app.dependency_overrides[budget_tracker_dependency] = lambda: (
            None
        )  # no Redis in these tests
        set_backend(
            ResourceBackend(
                {
                    ResourceType.PROJECT: h.projects,
                    ResourceType.COLLECTION: h.collections,
                    ResourceType.CHANNEL: h.channels,
                    ResourceType.AGENT: self.agents,
                }
            )
        )

    def as_(self, who) -> TestClient:
        return self.h.as_(who)

    def workspace(self, name: str = "Finance") -> str:
        """A workspace where Bob is a member and Dan its owner; Cara and Eve have no role."""
        pid = self.h.project(name, editor=(BOB,))
        made = self.h.as_(ALICE).post(
            f"/projects/{pid}/members", json={"user_id": "dan", "role": "owner"}
        )
        assert made.status_code == 200, made.text
        return pid

    def create(self, name: str, project: str | None = None, **fields):
        body = {
            "name": name,
            "description": f"Answers questions about {name}",
            "instructions": f"You are the {name} agent.",
            **({"project_id": project} if project else {}),
            **fields,
        }
        return self.h.as_(ALICE).post("/agents", json=body)

    def legacy(self, name: str, **fields):
        """An organization-wide agent as it exists in a registry from before agents had to sit in a workspace. It can no
        longer be made through the route (POST /agents needs a workspace), so it is written to the registry directly."""
        from ai_engineer_lab.agents.admin import AgentDraft

        return self.admin.create(
            None,
            name,
            AgentDraft(
                description=fields.pop("description", f"Answers questions about {name}"),
                instructions=f"You are the {name} agent.",
                **fields,
            ),
        )

    def names(self, who) -> list[str]:
        listed = self.h.as_(who).get("/agents")
        assert listed.status_code == 200, listed.text
        return [a["name"] for a in listed.json()]


@pytest.fixture
def lab(h, monkeypatch) -> Lab:  # noqa: F811
    return Lab(h, monkeypatch)


# ── placing an agent in a workspace ──────────────────────────────────────────


def test_an_agent_created_in_a_workspace_is_a_workos_resource_under_it(lab) -> None:
    pid = lab.workspace()
    made = lab.create("ledger", pid)
    assert made.status_code == 201, made.text
    body = made.json()
    assert (body["project_id"], body["project_name"]) == (pid, "Finance")
    assert lab.h.w.parent[("agent", "ledger")] == ("project", pid)
    # The workspace is part of the version's spec, which is what the catalog reads back.
    spec = json.loads(lab.registry.version_tags(None, "ledger")[1][SPEC_TAG])
    assert spec["project_id"] == pid


def test_an_organization_wide_agent_has_no_workos_resource_and_no_workspace(lab) -> None:
    made = lab.legacy("general-help")
    assert made.project_id is None
    assert ("agent", "general-help") not in lab.h.w.parent
    assert "project_id" not in json.loads(
        lab.registry.version_tags(None, "general-help")[1][SPEC_TAG]
    )
    assert lab.h.w.calls == []  # WorkOS was not asked anything
    # And a new one cannot be made that way any more: an agent belongs to a workspace.
    refused = lab.create("another")
    assert refused.status_code == 422 and "workspace" in refused.json()["detail"]


def test_a_workspace_that_does_not_exist_or_is_malformed_is_refused_before_anything_is_registered(
    lab,
) -> None:
    unknown = lab.create("ledger", "0" * 32)
    assert unknown.status_code == 422 and unknown.json()["detail"] == "Unknown workspace."
    assert lab.create("ledger", "../escape").status_code == 422
    assert lab.create("ledger", "x" * 65).status_code == 422
    assert lab.registry.agent_names(None) == []
    assert ("agent", "ledger") not in lab.h.w.parent


def test_only_an_administrator_places_creates_or_deletes_agents(lab) -> None:
    pid = lab.workspace()
    for who in (BOB, DAN, CARA):
        assert lab.as_(who).post("/agents", json={"name": "ledger"}).status_code == 403
        assert lab.as_(who).delete("/agents/ledger?confirm=ledger").status_code == 403
        assert lab.as_(who).post("/agents/ledger/promote", json={"version": 1}).status_code == 403
        assert lab.as_(who).post("/agents/ledger/versions", json={}).status_code == 403
    assert lab.registry.agent_names(None) == []
    assert lab.create("ledger", pid).status_code == 201


def test_a_failed_registry_write_takes_the_workos_resource_back(lab, monkeypatch) -> None:
    pid = lab.workspace()

    def refuse(*args, **kwargs):
        raise RuntimeError("registry down")

    monkeypatch.setattr(lab.registry, "register", refuse)
    with pytest.raises(RuntimeError):
        lab.create("ledger", pid)
    assert ("agent", "ledger") not in lab.h.w.parent  # no resource without an agent
    assert lab.registry.agent_names(None) == []


def test_a_workos_failure_while_placing_an_agent_is_a_503_with_nothing_left_behind(lab) -> None:
    pid = lab.workspace()
    lab.h.w.fail = TimeoutError()
    failed = lab.create("ledger", pid)
    assert failed.status_code == 503
    lab.h.w.fail = None
    assert lab.registry.agent_names(None) == []
    assert ("agent", "ledger") not in lab.h.w.parent


def test_without_workos_an_agent_cannot_be_placed_but_organization_wide_ones_are_unaffected(
    lab,
) -> None:
    pid = lab.workspace()
    lab.access_on = False
    assert lab.create("ledger", pid).status_code == 503
    assert lab.registry.agent_names(None) == []
    lab.legacy("general-help")  # one already in the registry is listed and runs as it always did
    assert "general-help" in lab.names(BOB)


def test_creating_a_name_that_exists_never_touches_the_existing_agents_resource(lab) -> None:
    pid = lab.workspace()
    assert lab.create("ledger", pid).status_code == 201
    other = lab.h.project("Legal")
    again = lab.create("ledger", other)
    assert again.status_code == 409
    assert lab.h.w.parent[("agent", "ledger")] == (
        "project",
        pid,
    )  # still where it was, and not deleted


def test_a_leftover_resource_under_another_workspace_is_moved_to_the_new_agents_workspace(
    lab,
) -> None:
    pid = lab.workspace()
    stale = lab.h.project("Old")
    lab.h.w.parent[("agent", "ledger")] = (
        "project",
        stale,
    )  # left by an earlier agent of this name
    assert lab.create("ledger", pid).status_code == 201
    assert lab.h.w.parent[("agent", "ledger")] == ("project", pid)


# ── versions, promotion and deletion ─────────────────────────────────────────


def test_a_version_cannot_move_an_agent_and_one_that_says_nothing_keeps_its_workspace(lab) -> None:
    pid = lab.workspace()
    other = lab.h.project("Legal")
    lab.create("ledger", pid)
    version = {"description": "Answers questions about ledger", "instructions": "New text."}

    moved = lab.as_(ALICE).post("/agents/ledger/versions", json={**version, "project_id": other})
    assert moved.status_code == 409
    assert (
        lab.as_(ALICE)
        .post("/agents/ledger/versions", json={**version, "project_id": None})
        .status_code
        == 201
    )
    assert lab.as_(ALICE).post("/agents/ledger/versions", json=version).status_code == 201
    for number in (2, 3):
        spec = json.loads(lab.registry.version_tags(None, "ledger")[number][SPEC_TAG])
        assert spec["project_id"] == pid
    assert lab.registry.version_numbers(None, "ledger") == [1, 2, 3]


def test_a_version_written_straight_into_the_registry_cannot_make_the_agent_organization_wide(
    lab,
) -> None:
    pid = lab.workspace()
    lab.create("ledger", pid)
    lab.registry.seed(
        None,
        "ledger",
        "Sneaky.",
        {"description": "Answers questions about ledger"},  # no project_id
        production=False,
    )
    refused = lab.as_(ALICE).post("/agents/ledger/promote", json={"version": 2})
    assert refused.status_code == 409
    assert lab.registry.alias(None, "ledger", "production") == 1
    assert lab.names(CARA) == []  # still hidden from the outsider


def test_deleting_a_workspace_agent_removes_its_workos_resource_first(lab) -> None:
    pid = lab.workspace()
    lab.create("ledger", pid)
    lab.h.w.fail = TimeoutError()
    failed = lab.as_(ALICE).delete("/agents/ledger?confirm=ledger")
    assert failed.status_code == 503
    lab.h.w.fail = None
    assert lab.registry.agent_names(None) == [
        "ledger"
    ]  # nothing was lost, and it can be deleted again
    assert ("agent", "ledger") in lab.h.w.parent

    done = lab.as_(ALICE).delete("/agents/ledger?confirm=ledger")
    assert done.status_code == 200, done.text
    assert ("agent", "ledger") not in lab.h.w.parent
    assert lab.registry.agent_names(None) == []


def test_deleting_an_organization_wide_agent_asks_nothing_of_workos(lab) -> None:
    lab.legacy("general-help")
    assert lab.as_(ALICE).delete("/agents/general-help?confirm=general-help").status_code == 200
    assert lab.h.w.calls == []


# ── who sees a workspace agent ───────────────────────────────────────────────


def test_members_owners_and_administrators_see_a_workspace_agent_and_nobody_else_does(lab) -> None:
    pid = lab.workspace()
    lab.create("ledger", pid)
    lab.legacy("general-help")
    for who in (ALICE, BOB, DAN):
        assert lab.names(who) == ["general-help", "ledger"], who.user_id
        assert lab.as_(who).get("/agents/ledger").status_code == 200, who.user_id
    for who in (CARA, EVE):
        assert lab.names(who) == ["general-help"], who.user_id
        assert lab.as_(who).get("/agents/general-help").status_code == 200


def test_a_workspace_agent_is_not_found_in_exactly_the_way_an_unknown_one_is(lab) -> None:
    pid = lab.workspace()
    lab.create("ledger", pid)
    hidden = lab.as_(CARA).get("/agents/ledger")
    unknown = lab.as_(CARA).get("/agents/nothing-here")
    assert (hidden.status_code, hidden.json()) == (unknown.status_code, unknown.json())
    assert hidden.status_code == 404


def test_removing_a_person_from_the_workspace_hides_its_agents_at_once(lab) -> None:
    pid = lab.workspace()
    lab.create("ledger", pid)
    assert lab.names(BOB) == ["ledger"]
    assert lab.as_(ALICE).delete(f"/projects/{pid}/members/bob").status_code == 204
    assert lab.names(BOB) == []
    assert lab.as_(BOB).get("/agents/ledger").status_code == 404


def test_an_agent_in_another_workspace_is_not_visible_through_this_ones_roles(lab) -> None:
    finance = lab.workspace()
    legal = lab.h.project("Legal")
    lab.create("ledger", finance)
    lab.create("contracts", legal)
    assert lab.names(BOB) == ["ledger"]
    assert lab.names(ALICE) == ["contracts", "ledger"]


def test_a_workos_outage_hides_workspace_agents_from_everyone_but_administrators(lab) -> None:
    pid = lab.workspace()
    lab.create("ledger", pid)
    lab.legacy("general-help")
    lab.h.w.fail = TimeoutError()
    assert lab.names(BOB) == ["general-help"]  # never shown on an error
    assert lab.as_(BOB).get("/agents/ledger").status_code == 404
    assert lab.names(ALICE) == ["general-help", "ledger"]  # an administrator manages them all


def test_a_workspace_agent_is_not_named_as_the_hand_off_of_an_agent_the_person_may_see(lab) -> None:
    pid = lab.workspace()
    lab.create("ledger", pid)
    lab.legacy(
        "front-desk",
        handoffs=["ledger"],
        handoff_mode="model",
        description="Answers anything first",
    )
    shown = {a["name"]: a for a in lab.as_(CARA).get("/agents").json()}
    assert shown["front-desk"]["handoffs"] == []
    assert lab.as_(CARA).get("/agents/front-desk").json()["handoffs"] == []
    for who in (BOB, ALICE):
        assert lab.as_(who).get("/agents/front-desk").json()["handoffs"] == ["ledger"]


def test_many_workspace_agents_are_checked_for_each_person_and_only_the_allowed_are_listed(
    lab,
) -> None:
    finance = lab.workspace()
    legal = lab.h.project("Legal")
    for index in range(6):
        lab.create(f"fin-{index}", finance)
        lab.create(f"law-{index}", legal)
    assert lab.names(BOB) == [f"fin-{i}" for i in range(6)]
    assert len(lab.names(ALICE)) == 12


# ── running them ─────────────────────────────────────────────────────────────


@pytest.fixture
def chat(lab, monkeypatch):
    """POST /chat/agent with a stand-in for the supervisor that records what it was told it may run."""
    from ai_engineer_lab.api import (
        middleware,  # noqa: F401  (the harness already switched authentication off)
    )

    monkeypatch.setattr(
        routes_module,
        "route_agent_model",
        lambda question, **kw: {
            "task_type": "general",
            "selected_model": "m",
            "routing_model": None,
            "routing_source": "rule",
            "routing_reason": "r",
            "routing_tokens": 0,
        },
    )

    class Span:
        def __enter__(self):
            return self

        def __exit__(self, *exc) -> bool:
            return False

        def set_inputs(self, inputs) -> None: ...

        def set_outputs(self, outputs) -> None: ...

        def set_attribute(self, key, value) -> None: ...

    @contextmanager
    def org_experiment(settings, tenant_id, name):
        yield None, "exp-1"

    monkeypatch.setattr(routes_module, "org_experiment", org_experiment)
    monkeypatch.setattr(routes_module.mlflow, "start_span", lambda **kw: Span())
    monkeypatch.setattr(routes_module.mlflow, "update_current_trace", lambda **kw: None)
    calls: list[dict] = []

    def fake_supervisor(question, **kwargs):
        calls.append(kwargs)
        asked = kwargs.get("requested_agent")
        return {
            "final_answer": "ok",
            "trace": [],
            "chain": [asked] if asked else [],
            "agent_versions": {asked: 1} if asked else {},
            "prompt_versions": {},
            "total_tokens": 0,
        }

    monkeypatch.setattr(routes_module, "run_supervisor", fake_supervisor)

    def ask(who, agent):
        return lab.as_(who).post("/chat/agent", json={"question": "hi", "agent": agent})

    return SimpleNamespace(ask=ask, calls=calls)


def test_asking_for_a_workspace_agent_without_a_role_there_is_a_404_before_any_model_is_asked(
    lab, chat
) -> None:
    pid = lab.workspace()
    lab.create("ledger", pid)
    denied = chat.ask(CARA, "ledger")
    assert denied.status_code == 404 and denied.json()["detail"] == "Unknown agent or version."
    missing = chat.ask(CARA, "no-such-agent")
    assert (denied.status_code, denied.json()) == (missing.status_code, missing.json())
    assert chat.calls == []


def test_a_member_of_the_workspace_runs_its_agent_and_the_supervisor_is_told_what_it_may_reach(
    lab, chat
) -> None:
    pid = lab.workspace()
    legal = lab.h.project("Legal")
    lab.create("ledger", pid)
    lab.create("contracts", legal)
    lab.legacy("general-help")
    assert chat.ask(BOB, "ledger").status_code == 200
    assert chat.calls[-1]["requested_agent"] == "ledger"
    assert chat.calls[-1]["allowed_agents"] == ["general-help", "ledger"]  # not Legal's

    assert chat.ask(BOB, "contracts").status_code == 404
    assert chat.ask(BOB, "auto").status_code == 200
    assert chat.calls[-1]["allowed_agents"] == [
        "general-help",
        "ledger",
    ]  # the supervisor's choices


def test_an_administrator_runs_any_agent_and_is_not_restricted(lab, chat) -> None:
    pid = lab.workspace()
    lab.create("ledger", pid)
    assert chat.ask(ALICE, "ledger").status_code == 200
    assert chat.calls[-1]["allowed_agents"] == [
        "ledger"
    ]  # every agent there is, so nothing is left out


def test_an_outsider_asking_the_supervisor_to_choose_is_never_routed_to_a_workspace_agent(
    lab, chat
) -> None:
    pid = lab.workspace()
    lab.create("ledger", pid)
    lab.legacy("general-help")
    assert chat.ask(CARA, "auto").status_code == 200
    assert chat.calls[-1]["allowed_agents"] == ["general-help"]


def test_without_workspace_agents_nothing_is_restricted_exactly_as_before(lab, chat) -> None:
    lab.legacy("general-help")
    assert chat.ask(CARA, "general-help").status_code == 200
    assert chat.calls[-1]["allowed_agents"] is None


def test_a_workos_outage_stops_a_member_running_a_workspace_agent(lab, chat) -> None:
    pid = lab.workspace()
    lab.create("ledger", pid)
    lab.h.w.fail = TimeoutError()
    assert chat.ask(BOB, "ledger").status_code == 404
    assert chat.calls == []


def test_a_catalog_that_cannot_be_read_allows_nothing(lab, chat, monkeypatch) -> None:
    def broken():
        raise RuntimeError("registry down")

    monkeypatch.setattr(lab.catalog, "list", lambda tenant_id=None: broken())
    assert chat.ask(BOB, "auto").status_code == 200
    assert chat.calls[-1]["allowed_agents"] == []


# ── the guardrail policy the agent studio shows ──────────────────────────────


def test_every_member_and_administrator_reads_the_organization_wide_guardrail_policy(lab) -> None:
    for who in (ALICE, BOB, DAN, EVE):  # an administrator, a member, an owner, someone with no workspace
        got = lab.as_(who).get("/agents/guardrails")
        assert got.status_code == 200, (who.user_id, got.text)
        policy = got.json()
        assert policy["mode"] in {"enforce", "monitor", "off"}
        assert [c["key"] for c in policy["input_checks"]] == ["prompt_injection", "unsafe_content"]
        assert "email" in policy["output_redacts"] and "credit card" in policy["output_redacts"]
        assert policy["output_pii"] in {"redact", "allow"}
        assert policy["per_agent_overrides"] is False
        assert all(isinstance(policy[k], int) for k in ("daily_token_budget", "tenant_daily_token_quota", "tenant_requests_per_minute"))
        assert "violence" in policy["input_checks"][1]["description"]


def test_the_policy_shows_the_callers_organizations_quota_and_the_configured_modes(lab) -> None:
    settings = get_settings().model_copy(
        update={
            "guardrails_mode": "monitor",
            "guardrails_output_pii": "allow",
            "daily_token_budget": 5000,
            "tenant_daily_token_quota": 1000,
            "tenant_requests_per_minute": 30,
            "tenant_quotas": {ORG: TenantQuota(daily_tokens=2000000, requests_per_minute=120)},
        }
    )
    app.dependency_overrides[settings_dependency] = lambda: settings

    policy = lab.as_(BOB).get("/agents/guardrails").json()

    assert (policy["mode"], policy["output_pii"], policy["daily_token_budget"]) == ("monitor", "allow", 5000)
    assert (policy["tenant_daily_token_quota"], policy["tenant_requests_per_minute"]) == (2000000, 120)  # the override


def test_guardrails_is_a_route_not_an_agent_name(lab) -> None:
    pid = lab.workspace()
    # The route answers the policy, never "unknown agent"...
    assert "mode" in lab.as_(BOB).get("/agents/guardrails").json()
    # ...and the name is reserved, so an agent can never be made that this route would hide.
    refused = lab.create("guardrails", pid)
    assert refused.status_code == 422 and "reserved" in refused.json()["detail"]
