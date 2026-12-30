"""Unit tests for RAG faithfulness, agent tool-call correctness, and CI gate ingest/read."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any

import pytest
import scripts.quality_gate as gate
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from ai_engineer_lab.api import platform_drift_routes as pdr
from ai_engineer_lab.api.authz_deps import current_user, install_authz
from ai_engineer_lab.api.dependencies import org_names_dependency, settings_dependency
from ai_engineer_lab.authentication.middleware import AuthenticationMiddleware
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.evaluation.custom_scorers import faithfulness_score
from ai_engineer_lab.evaluation.mlflow_genai_eval import score_faithfulness
from ai_engineer_lab.evaluation.tool_correctness import (
    ToolCall,
    ToolExpectation,
    evaluate_tool_calls,
)

pytestmark = pytest.mark.unit

PLATFORM_ORG = "org_PLATFORM01"
SUPERVISOR_ID = "user_SUPERVISOR"
ORG_A = "org_AAA111"
TOKEN = "ci-secret-token-value-123456"


def _settings(**over: Any) -> Settings:
    token = over.pop("ci_gate_ingest_token", SecretStr(TOKEN))
    return Settings(
        _env_file=None,
        platform_org_id=PLATFORM_ORG,
        platform_supervisors=[SUPERVISOR_ID],
        prompt_platform_workspace="default",
        ci_gate_ingest_token=token,
        **over,
    )


def _client(cfg: Settings, user: AuthenticatedUser | None = None) -> TestClient:
    app = FastAPI()
    install_authz(app)
    app.include_router(pdr.router)
    app.dependency_overrides[settings_dependency] = lambda: cfg
    app.dependency_overrides[org_names_dependency] = lambda: None
    if user is not None:
        app.dependency_overrides[current_user] = lambda: user
    return TestClient(app)


# ── RAG faithfulness / groundedness ──────────────────────────────────────────


def test_faithfulness_scorer_grounded_hallucinations_and_edge_cases():
    ctx = ["Refunds are available within 30 days for up to $1,000 per order."]

    ok = faithfulness_score("Refunds are available within 30 days for up to $1000 per order [1].", ctx)
    assert ok.score == 1.0 and ok.numeric_mismatches == 0 and ok.unsupported_claims == ()

    num_bad = faithfulness_score("Refunds are available within 14 days for up to $1,000 per order.", ctx)
    assert num_bad.score == 0.0 and num_bad.numeric_mismatches == 1

    mixed = faithfulness_score(
        "Refunds are available within 30 days. Free lifetime flights are included automatically.",
        ctx,
    )
    assert mixed.score == pytest.approx(0.5) and mixed.supported_claims == 1 and mixed.total_claims == 2

    empty_resp = faithfulness_score("   ", ctx)
    assert empty_resp.score == 0.0 and empty_resp.total_claims == 0

    empty_ctx = faithfulness_score("Refunds take 30 days.", [])
    assert empty_ctx.score == 0.0 and empty_ctx.supported_claims == 0 and empty_ctx.total_claims == 1

    assert score_faithfulness({"contexts": ctx}, "Refunds are available within 30 days.") == 1.0
    assert score_faithfulness({"context": ctx[0]}, "Completely invented dragon warranty policy.") == 0.0
    assert score_faithfulness({}, "Any claim without context.") == 0.0


# ── Agent tool-call correctness ──────────────────────────────────────────────


def test_tool_correctness_covers_selection_args_bool_trap_order_and_retries():
    # Exact valid call
    res = evaluate_tool_calls(
        [ToolCall("search", {"query": "refund", "top_k": 5})],
        ToolExpectation(
            expected_tools=("search",),
            required_args={"search": {"query": None, "top_k": 5}},
            arg_schemas={"search": {"query": "str", "top_k": "int"}},
        ),
    )
    assert res.score == 1.0 and res.tool_selection_match and res.arg_validity_rate == 1.0

    # No tool expected and none called -> 1.0; unexpected call -> mismatch
    assert evaluate_tool_calls([], ToolExpectation()).score == 1.0
    assert not evaluate_tool_calls([ToolCall("search", {})], ToolExpectation()).tool_selection_match

    # Forbidden tool zeroes out score
    forb = evaluate_tool_calls(
        [ToolCall("delete_all", {})],
        ToolExpectation(expected_tools=("read",), forbidden_tools=("delete_all",)),
    )
    assert forb.score == 0.0 and not forb.tool_selection_match

    # Python bool-as-int trap caught cleanly
    bool_trap = evaluate_tool_calls(
        [ToolCall("search", {"top_k": True})],
        ToolExpectation(expected_tools=("search",), arg_schemas={"search": {"top_k": "int"}}),
    )
    assert bool_trap.arg_validity_rate == 0.0

    # Consecutive identical retry loop caught; interleaved legitimate re-call is allowed
    loop = evaluate_tool_calls(
        [ToolCall("search", {"q": "a"}), ToolCall("search", {"q": "a"}), ToolCall("search", {"q": "a"})],
        ToolExpectation(expected_tools=("search",), max_retries_per_tool=1),
    )
    assert not loop.no_redundant_retries and loop.redundant_retry_count == 1

    interleaved = evaluate_tool_calls(
        [ToolCall("search", {"q": "a"}), ToolCall("search", {"q": "b"}), ToolCall("search", {"q": "a"})],
        ToolExpectation(expected_tools=("search",), max_retries_per_tool=1),
    )
    assert interleaved.no_redundant_retries and interleaved.redundant_retry_count == 0

    # Order enforcement
    out_of_order = evaluate_tool_calls(
        [ToolCall("b", {}), ToolCall("a", {})],
        ToolExpectation(expected_tools=("a", "b"), require_order=True),
    )
    assert not out_of_order.order_match

    # Non-JSON-serializable arg handled safely
    weird = evaluate_tool_calls(
        [ToolCall("search", {"obj": object()})],
        ToolExpectation(expected_tools=("search",)),
    )
    assert weird.tool_selection_match


def test_quality_gate_faithfulness_and_tool_correctness_suites_pass_thresholds():
    rules = gate.load_json(gate.RULES_PATH)
    baseline = gate.load_json(gate.BASELINE_PATH)
    for suite_name in ("faithfulness", "tool_correctness"):
        res = gate.run_suite(suite_name, rules=rules, baseline=baseline, require_all=True)
        assert res.status == "pass", f"{suite_name} failed: {res.failures} {res.notes}"


# ── CI gate ingest & platform-admin read ─────────────────────────────────────


def _sample_payload(**over: Any) -> dict[str, Any]:
    return {
        "git_sha": "ABCDEF1234567890",
        "branch": "main",
        "github_run_id": "987654321",
        "suites": [
            {"name": "scorers", "status": "pass", "metrics": {"factuality/mean": 0.41}, "seconds": 1.2},
            {"name": "faithfulness", "status": "pass", "metrics": {"grounded_mean_score": 1.0}, "seconds": 0.1},
        ],
        **over,
    }


def test_ci_gate_ingest_fails_closed_verifies_token_recomputes_status_and_is_idempotent(ci_gate_store):
    # Unset secret -> 503 fail-closed
    unconfigured = _client(_settings(ci_gate_ingest_token=None))
    assert (
        unconfigured.post(
            "/platform/drift/ci-gate",
            json=_sample_payload(),
            headers={"Authorization": f"Bearer {TOKEN}"},
        ).status_code
        == 503
    )

    c = _client(_settings())
    # Missing / wrong / malformed Authorization -> 401
    assert c.post("/platform/drift/ci-gate", json=_sample_payload()).status_code == 401
    assert c.post("/platform/drift/ci-gate", json=_sample_payload(), headers={"Authorization": "Basic abc"}).status_code == 401
    assert c.post("/platform/drift/ci-gate", json=_sample_payload(), headers={"Authorization": "Bearer wrong"}).status_code == 401

    # Validation edge cases -> 422
    headers = {"Authorization": f"Bearer {TOKEN}"}
    assert c.post("/platform/drift/ci-gate", json=_sample_payload(git_sha="not-hex!"), headers=headers).status_code == 422
    assert c.post("/platform/drift/ci-gate", json=_sample_payload(branch="bad branch"), headers=headers).status_code == 422
    assert c.post("/platform/drift/ci-gate", json=_sample_payload(suites=[]), headers=headers).status_code == 422
    assert (
        c.post(
            "/platform/drift/ci-gate",
            json=_sample_payload(suites=[{"name": "scorers", "status": "pass", "metrics": {"x": True}}]),
            headers=headers,
        ).status_code
        == 422
    )

    # Server recomputes status: tampered client "pass" cannot hide a failing suite.
    tampered = _sample_payload(
        status="pass",
        suites=[{"name": "scorers", "status": "fail", "metrics": {"factuality/mean": 0.1}, "failures": ["below floor"]}],
    )
    first = c.post("/platform/drift/ci-gate", json=tampered, headers=headers)
    assert first.status_code == 201
    assert first.json()["status"] == "fail"
    assert first.json()["git_sha"] == "abcdef1234567890"

    # Idempotent retry for same (github_run_id, git_sha) -> 200, updates existing row
    retry = c.post("/platform/drift/ci-gate", json=_sample_payload(), headers=headers)
    assert retry.status_code == 200
    assert retry.json()["id"] == first.json()["id"]
    assert retry.json()["status"] == "pass"
    assert len(ci_gate_store) == 1


def test_ci_gate_read_requires_platform_supervisor_and_handles_filters_and_db_outage(monkeypatch, ci_gate_store):
    cfg = _settings()
    import ai_engineer_lab.authz.platform as platform_authz

    monkeypatch.setattr(platform_authz, "_settings", lambda: cfg)

    # Seed two runs via ingest endpoint
    ingest_client = _client(cfg)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    ingest_client.post("/platform/drift/ci-gate", json=_sample_payload(git_sha="aaaa1111", branch="main", github_run_id="1"), headers=headers)
    ingest_client.post(
        "/platform/drift/ci-gate",
        json=_sample_payload(
            git_sha="bbbb2222",
            branch="release",
            github_run_id="2",
            suites=[{"name": "retrieval", "status": "fail", "metrics": {"mrr": 0.5}, "failures": ["regressed"]}],
        ),
        headers=headers,
    )

    # Non-supervisors refused with 403
    for caller in (
        AuthenticatedUser(user_id="u1", tenant_id=ORG_A, role="admin"),
        AuthenticatedUser(user_id="u2", tenant_id=ORG_A, role="member"),
        AuthenticatedUser(user_id="u3", tenant_id=PLATFORM_ORG, role="admin"),
        AuthenticatedUser(user_id=SUPERVISOR_ID, tenant_id=ORG_A, role="admin"),
    ):
        assert _client(cfg, caller).get("/platform/drift/ci-gate").status_code == 403

    # Supervisor sees runs, latest, suite_names, and filters work
    supervisor = AuthenticatedUser(user_id=SUPERVISOR_ID, tenant_id=PLATFORM_ORG, role="supervisor")
    sup_client = _client(cfg, supervisor)
    all_runs = sup_client.get("/platform/drift/ci-gate")
    assert all_runs.status_code == 200
    body = all_runs.json()
    assert body["latest"]["git_sha"] == "bbbb2222"
    assert set(body["suite_names"]) == {"faithfulness", "retrieval", "scorers"}

    only_main = sup_client.get("/platform/drift/ci-gate?branch=main&status=pass")
    assert [r["git_sha"] for r in only_main.json()["runs"]] == ["aaaa1111"]

    # DB outage fails closed with 503
    @contextmanager
    def broken_db(*_a, **_k):
        raise RuntimeError("pg down")
        yield  # pragma: no cover

    import ai_engineer_lab.api.platform_ci_gate_routes as ci_gate_routes

    monkeypatch.setattr(ci_gate_routes, "postgres_ci_gate_store", broken_db)
    assert sup_client.get("/platform/drift/ci-gate").status_code == 503


def test_auth_middleware_exempts_post_ci_gate_only(monkeypatch, ci_gate_store):
    from types import SimpleNamespace

    import ai_engineer_lab.authentication.middleware as auth_mw

    cfg = _settings()
    mw_cfg = SimpleNamespace(auth_enabled=True, auth_api_url="http://localhost:8000")
    monkeypatch.setattr(auth_mw, "get_settings", lambda: mw_cfg)

    app = FastAPI()
    install_authz(app)
    app.include_router(pdr.router)
    app.dependency_overrides[settings_dependency] = lambda: cfg
    app.add_middleware(AuthenticationMiddleware)
    c = TestClient(app)

    # POST bypasses WorkOS session check and enforces CI_GATE_INGEST_TOKEN directly
    assert c.post("/platform/drift/ci-gate", json=_sample_payload(), headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.post("/platform/drift/ci-gate", json=_sample_payload(), headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 201

    # GET still requires WorkOS session (503 here because auth service is unset in bare test app, never 200!)
    assert c.get("/platform/drift/ci-gate").status_code in {401, 503}
