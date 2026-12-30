"""Unit tests for platform supervisor prompt-drift overview, MLflow history, and edge cases."""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import RESOURCE_DOES_NOT_EXIST

from ai_engineer_lab.api import platform_drift_routes as pdr
from ai_engineer_lab.api.authz_deps import current_user, install_authz
from ai_engineer_lab.api.dependencies import org_names_dependency, settings_dependency
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.evaluation import drift_history as dh
from ai_engineer_lab.persistence.eval_policy_store import EvalPolicyStore, TenantEvalPolicy

pytestmark = pytest.mark.unit

PLATFORM_ORG = "org_PLATFORM01"
SUPERVISOR_ID = "user_SUPERVISOR"
ORG_A = "org_AAA111"
ORG_B = "org_BBB222"


def _settings(**overrides: Any) -> Settings:
    return Settings(
        _env_file=None,
        platform_org_id=PLATFORM_ORG,
        platform_supervisors=[SUPERVISOR_ID],
        prompt_platform_workspace="default",
        prompt_drift_judge_model="judge-model",
        **overrides,
    )


def _policy(org_id: str, prompt: str, outcome: str | None, mean: float | None = 0.8, delta: float | None = 0.0, **over: Any) -> TenantEvalPolicy:
    now = datetime.now(UTC)
    return TenantEvalPolicy(
        tenant_id=org_id,
        prompt_name=prompt,
        dataset_id=over.get("dataset_id", "ds-1"),
        dataset_name=over.get("dataset_name", "org-qa"),
        gate_enabled=over.get("gate_enabled", True),
        evaluation_schedule=over.get("evaluation_schedule", "daily"),
        model=over.get("model"),
        last_eval_job_id=over.get("last_eval_job_id", "job-1"),
        last_eval_run_id=over.get("last_eval_run_id", "run-1"),
        last_eval_outcome=outcome,
        last_eval_mean_score=mean,
        last_eval_delta=delta,
        last_eval_at=now if outcome else None,
        next_run_at=now,
        updated_by="admin@example.com",
        updated_at=now,
    )


def _run(
    run_id: str,
    *,
    exp_id: str = "exp-drift",
    status: str = "FINISHED",
    start_ms: int = 1_700_000_000_000,
    tags: dict[str, str] | None = None,
    metrics: dict[str, float] | None = None,
) -> Any:
    return SimpleNamespace(
        info=SimpleNamespace(
            run_id=run_id,
            experiment_id=exp_id,
            status=status,
            start_time=start_ms,
            end_time=start_ms + 5000 if status == "FINISHED" else None,
            run_name=f"run-{run_id}",
        ),
        data=SimpleNamespace(
            tags=tags if tags is not None else {},
            metrics=metrics if metrics is not None else {},
        ),
    )


def _client(user: AuthenticatedUser, cfg: Settings, org_names: Any = None) -> TestClient:
    app = FastAPI()
    install_authz(app)
    app.include_router(pdr.router)
    app.dependency_overrides[current_user] = lambda: user
    app.dependency_overrides[settings_dependency] = lambda: cfg
    app.dependency_overrides[org_names_dependency] = lambda: org_names
    return TestClient(app)


# ── Authz & boundary tests ───────────────────────────────────────────────────


def test_platform_drift_routes_refuse_non_supervisors(monkeypatch, eval_policy_store):
    cfg = _settings()
    import ai_engineer_lab.authz.platform as platform_authz

    monkeypatch.setattr(platform_authz, "_settings", lambda: cfg)

    org_admin = AuthenticatedUser(user_id="user_ADMIN", tenant_id=ORG_A, role="admin")
    org_member = AuthenticatedUser(user_id="user_MEM", tenant_id=ORG_A, role="member")
    unlisted_in_platform = AuthenticatedUser(user_id="user_OTHER", tenant_id=PLATFORM_ORG, role="admin")
    supervisor_in_customer_org = AuthenticatedUser(user_id=SUPERVISOR_ID, tenant_id=ORG_A, role="admin")

    for caller in (org_admin, org_member, unlisted_in_platform, supervisor_in_customer_org):
        c = _client(caller, cfg)
        assert c.get("/platform/drift/overview").status_code == 403
        assert c.get(f"/platform/drift/organizations/{ORG_A}/runs").status_code == 403
        assert c.get(f"/platform/drift/organizations/{ORG_A}/runs/run-1").status_code == 403
        assert c.get(f"/platform/drift/organizations/{ORG_A}/evals?kind=agents").status_code == 403


def test_eval_policy_store_blocks_cross_tenant_listing_when_tenant_bound():
    store = EvalPolicyStore(connection=SimpleNamespace(), tenant_id=ORG_A)
    with pytest.raises(ValueError, match="unbound store"):
        store.list_all_policies()


def test_resolve_drift_workspace_and_run_id_validation():
    cfg = _settings()
    assert dh.resolve_drift_workspace(cfg, "platform") == "default"
    assert dh.resolve_drift_workspace(cfg, ORG_A) == "org-aaa111"
    for bad in ("default", "../etc", "org_bad-chars", ""):
        with pytest.raises(dh.DriftHistoryError) as exc:
            dh.resolve_drift_workspace(cfg, bad)
        assert exc.value.status == 422

    supervisor = AuthenticatedUser(user_id=SUPERVISOR_ID, tenant_id=PLATFORM_ORG, role="supervisor")
    c = _client(supervisor, cfg)
    import ai_engineer_lab.authz.platform as platform_authz

    original = platform_authz._settings
    platform_authz._settings = lambda: cfg
    try:
        assert c.get("/platform/drift/organizations/default/runs").status_code == 422
        assert c.get(f"/platform/drift/organizations/{ORG_A}/runs/bad%20id!").status_code == 422
    finally:
        platform_authz._settings = original


# ── Overview edge cases ──────────────────────────────────────────────────────


def test_overview_orders_regressions_first_degrades_names_and_fails_closed_on_db_outage(monkeypatch, eval_policy_store):
    cfg = _settings()
    import ai_engineer_lab.authz.platform as platform_authz

    monkeypatch.setattr(platform_authz, "_settings", lambda: cfg)
    eval_policy_store[(ORG_A, "qa")] = _policy(ORG_A, "qa", "pass", mean=0.92, delta=0.05)
    eval_policy_store[(ORG_B, "qa")] = _policy(ORG_B, "qa", "regression", mean=0.45, delta=-0.30)

    class BrokenOrgNames:
        async def listing(self):
            raise RuntimeError("WorkOS down")

    supervisor = AuthenticatedUser(user_id=SUPERVISOR_ID, tenant_id=PLATFORM_ORG, role="supervisor")
    c = _client(supervisor, cfg, org_names=BrokenOrgNames())
    resp = c.get("/platform/drift/overview")
    assert resp.status_code == 200
    body = resp.json()
    assert body["names_complete"] is False
    assert body["judge_configured"] is True
    # Regression org first, then healthy org, then platform defaults pinned last.
    ids = [o["org_id"] for o in body["organizations"]]
    assert ids == [ORG_B, ORG_A, "platform"]
    assert body["organizations"][0]["regressions"] == 1
    assert body["organizations"][0]["worst_delta"] == pytest.approx(-0.30)

    # Postgres outage fails closed with 503.
    @contextmanager
    def broken_db(*_a, **_k):
        raise RuntimeError("db offline")
        yield  # pragma: no cover

    monkeypatch.setattr(pdr, "postgres_eval_policy_store", broken_db)
    err = c.get("/platform/drift/overview")
    assert err.status_code == 503


# ── MLflow history edge cases ────────────────────────────────────────────────


def test_list_drift_runs_handles_missing_and_deleted_experiment_and_mlflow_outage(monkeypatch):
    cfg = _settings()

    @contextmanager
    def fake_ws(_ws):
        yield

    monkeypatch.setattr(dh, "named_mlflow_workspace", fake_ws)

    # Workspace/experiment does not exist yet.
    monkeypatch.setattr(
        dh,
        "MlflowClient",
        lambda tracking_uri: SimpleNamespace(
            get_experiment_by_name=lambda _n: (_ for _ in ()).throw(
                MlflowException("missing", error_code=RESOURCE_DOES_NOT_EXIST)
            )
        ),
    )
    res = dh.list_drift_runs(cfg, ORG_A)
    assert res.experiment_state == "missing" and res.runs == []

    # Experiment soft-deleted.
    monkeypatch.setattr(
        dh,
        "MlflowClient",
        lambda tracking_uri: SimpleNamespace(
            get_experiment_by_name=lambda _n: SimpleNamespace(experiment_id="e1", lifecycle_stage="deleted")
        ),
    )
    res = dh.list_drift_runs(cfg, ORG_A)
    assert res.experiment_state == "deleted" and res.runs == []

    # Unreachable MLflow maps to 503 in the route.
    import ai_engineer_lab.authz.platform as platform_authz

    monkeypatch.setattr(platform_authz, "_settings", lambda: cfg)
    monkeypatch.setattr(
        dh,
        "MlflowClient",
        lambda tracking_uri: SimpleNamespace(
            get_experiment_by_name=lambda _n: (_ for _ in ()).throw(ConnectionError("refused"))
        ),
    )
    supervisor = AuthenticatedUser(user_id=SUPERVISOR_ID, tenant_id=PLATFORM_ORG, role="supervisor")
    assert _client(supervisor, cfg).get(f"/platform/drift/organizations/{ORG_A}/runs").status_code == 503


def test_list_drift_runs_sanitizes_non_finite_handles_running_runs_filters_and_flags_mixed_sets(monkeypatch):
    cfg = _settings()

    @contextmanager
    def fake_ws(_ws):
        yield

    runs = [
        _run(
            "r1",
            status="RUNNING",
            tags={"drift_prompt": "qa", "drift_mode": "candidate", "drift_dataset": "ds-a", "drift_dataset_id": "id-a", "drift_model": "m1"},
            metrics={"mean_score": float("nan"), "mean_delta": float("inf")},
        ),
        _run(
            "r2",
            status="FINISHED",
            tags={
                "drift_prompt": "qa",
                "drift_mode": "candidate",
                "drift_outcome": "regression",
                "drift_prompt_version": "2",
                "drift_baseline_version": "1",
                "drift_dataset": "ds-b",
                "drift_dataset_id": "id-b",
                "drift_model": "m2",
                "drift_baseline_model": "m1",
                "drift_judge_model": "judge-model",
            },
            metrics={"mean_score": 0.4, "pass_rate": 0.5, "mean_delta": -0.35, "cases": 4.0, "paired_cases": 4.0},
        ),
        _run(
            "r3",
            status="FINISHED",
            tags={
                "drift_prompt": "summary",
                "drift_mode": "production",
                "drift_outcome": "pass",
                "drift_prompt_version": "1",
                "drift_dataset": "ds-a",
                "drift_dataset_id": "id-a",
                "drift_model": "m1",
            },
            metrics={"mean_score": 0.9, "pass_rate": 1.0, "cases": 4.0},
        ),
    ]
    monkeypatch.setattr(dh, "named_mlflow_workspace", fake_ws)
    monkeypatch.setattr(
        dh,
        "MlflowClient",
        lambda tracking_uri: SimpleNamespace(
            get_experiment_by_name=lambda _n: SimpleNamespace(experiment_id="exp-drift", lifecycle_stage="active"),
            search_runs=lambda *_a, **_k: runs,
        ),
    )

    all_res = dh.list_drift_runs(cfg, ORG_A, limit=10)
    assert all_res.mixed_datasets is True
    assert all_res.mixed_models is True
    assert all_res.runs[0].mean_score is None
    assert all_res.runs[0].mean_delta is None
    assert all_res.runs[1].prompt_version == 2 and all_res.runs[1].baseline_version == 1

    filtered = dh.list_drift_runs(cfg, ORG_A, prompt_name="qa", outcome="regression")
    assert [r.run_id for r in filtered.runs] == ["r2"]
    assert filtered.mixed_datasets is False
    assert filtered.prompts == ["qa", "summary"]


# ── Per-case report artifact edge cases ──────────────────────────────────────


def test_get_drift_run_report_blocks_cross_experiment_and_handles_missing_oversized_malformed_artifacts(monkeypatch):
    cfg = _settings()

    @contextmanager
    def fake_ws(_ws):
        yield

    monkeypatch.setattr(dh, "named_mlflow_workspace", fake_ws)

    # IDOR guard: run exists in another experiment inside the workspace -> 404.
    monkeypatch.setattr(
        dh,
        "MlflowClient",
        lambda tracking_uri: SimpleNamespace(
            get_experiment_by_name=lambda _n: SimpleNamespace(experiment_id="exp-drift", lifecycle_stage="active"),
            get_run=lambda _rid: _run("other-run", exp_id="exp-chat"),
        ),
    )
    with pytest.raises(dh.DriftHistoryError) as wrong_exp:
        dh.get_drift_run_report(cfg, ORG_A, "other-run")
    assert wrong_exp.value.status == 404

    # Missing artifact -> 404.
    monkeypatch.setattr(
        dh,
        "MlflowClient",
        lambda tracking_uri: SimpleNamespace(
            get_experiment_by_name=lambda _n: SimpleNamespace(experiment_id="exp-drift", lifecycle_stage="active"),
            get_run=lambda _rid: _run("r-no-art"),
            download_artifacts=lambda *_a, **_k: (_ for _ in ()).throw(
                MlflowException("no artifact", error_code=RESOURCE_DOES_NOT_EXIST)
            ),
        ),
    )
    with pytest.raises(dh.DriftHistoryError) as no_art:
        dh.get_drift_run_report(cfg, ORG_A, "r-no-art")
    assert no_art.value.status == 404

    # Oversized artifact -> 413.
    def write_huge(_rid, _name, dst_path):
        p = Path(dst_path) / "evaluation.json"
        p.write_bytes(b" " * (dh.MAX_REPORT_BYTES + 1))
        return str(p)

    monkeypatch.setattr(
        dh,
        "MlflowClient",
        lambda tracking_uri: SimpleNamespace(
            get_experiment_by_name=lambda _n: SimpleNamespace(experiment_id="exp-drift", lifecycle_stage="active"),
            get_run=lambda _rid: _run("r-huge"),
            download_artifacts=write_huge,
        ),
    )
    with pytest.raises(dh.DriftHistoryError) as huge:
        dh.get_drift_run_report(cfg, ORG_A, "r-huge")
    assert huge.value.status == 413

    # Malformed JSON -> 502.
    def write_bad(_rid, _name, dst_path):
        p = Path(dst_path) / "evaluation.json"
        p.write_text("{not-json", encoding="utf-8")
        return str(p)

    monkeypatch.setattr(
        dh,
        "MlflowClient",
        lambda tracking_uri: SimpleNamespace(
            get_experiment_by_name=lambda _n: SimpleNamespace(experiment_id="exp-drift", lifecycle_stage="active"),
            get_run=lambda _rid: _run("r-bad"),
            download_artifacts=write_bad,
        ),
    )
    with pytest.raises(dh.DriftHistoryError) as bad:
        dh.get_drift_run_report(cfg, ORG_A, "r-bad")
    assert bad.value.status == 502


def test_get_drift_run_report_diffs_paired_and_unmatched_cases_sorted_worst_first(monkeypatch):
    cfg = _settings()

    @contextmanager
    def fake_ws(_ws):
        yield

    payload = {
        "previous_run_id": "prev-1",
        "pending_review": 2,
        "summary": {
            "reasons": ["Mean score regressed on the paired cases."],
            "resolved_models": ["m2"],
            "resolved_judge_models": ["judge-model"],
        },
        "cases": [
            {"case_id": "c1", "question": "Refund window?"},
            {"case_id": "c2", "question": "Shipping time?"},
            {"case_id": "c3", "question": "New question?"},
        ],
        "current": {
            "c1": {"score": 0.2, "answer": "7 days", "rationale": "Wrong"},
            "c2": {"score": 0.8, "answer": "3 days", "rationale": "Good"},
            "c3": {"score": 1.0, "answer": "Yes", "rationale": "Added case"},
        },
        "baseline": {
            "c1": {"score": 1.0, "answer": "30 days", "rationale": "Exact"},
            "c2": {"score": 0.6, "answer": "3-5 days", "rationale": "Vague"},
            "c4": {"score": 0.8, "answer": "Old", "rationale": "Removed case"},
        },
    }

    def write_report(_rid, _name, dst_path):
        p = Path(dst_path) / "evaluation.json"
        p.write_text(json.dumps(payload), encoding="utf-8")
        return str(p)

    monkeypatch.setattr(dh, "named_mlflow_workspace", fake_ws)
    monkeypatch.setattr(
        dh,
        "MlflowClient",
        lambda tracking_uri: SimpleNamespace(
            get_experiment_by_name=lambda _n: SimpleNamespace(experiment_id="exp-drift", lifecycle_stage="active"),
            get_run=lambda _rid: _run("r-ok"),
            download_artifacts=write_report,
        ),
    )

    report = dh.get_drift_run_report(cfg, ORG_A, "r-ok")
    assert report.previous_run_id == "prev-1"
    assert report.pending_review == 2
    # Privacy policy: NO raw question, answer, or rationale fields exposed.
    assert not hasattr(report.cases[0], "question")
    assert not hasattr(report.cases[0], "current_answer")
    assert not hasattr(report.cases[0], "baseline_answer")
    assert not hasattr(report.cases[0], "rationale")
    # Worst regression (c1: -0.8) comes first, then improvement (c2: +0.2), then unmatched cases.
    assert [c.case_id for c in report.cases[:2]] == ["c1", "c2"]
    assert report.cases[0].match == "paired" and report.cases[0].delta == pytest.approx(-0.8)
    assert report.cases[1].match == "paired" and report.cases[1].delta == pytest.approx(0.2)
    by_id = {c.case_id: c for c in report.cases}
    assert by_id["c3"].match == "current_only" and by_id["c3"].delta is None
    assert by_id["c4"].match == "baseline_only" and by_id["c4"].delta is None


# ── Per-org evals (agents, judge, scorers, retrieval) & policy tests ─────────


def _eval_run(
    run_id: str,
    *,
    status: str = "FINISHED",
    metrics: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    tags: dict[str, Any] | None = None,
) -> Any:
    return SimpleNamespace(
        info=SimpleNamespace(
            run_id=run_id,
            experiment_id="exp-eval",
            status=status,
            start_time=1_700_000_000_000,
            end_time=1_700_000_005_000 if status == "FINISHED" else None,
            run_name=f"eval-{run_id}",
        ),
        data=SimpleNamespace(
            metrics=metrics or {},
            params=params or {},
            tags=tags or {},
        ),
    )


def test_list_org_eval_runs_agents_allow_lists_fields_and_flags_partial_runs(monkeypatch):
    cfg = _settings()

    @contextmanager
    def fake_ws(_ws):
        yield

    agent_runs = [
        _eval_run(
            "a1",
            metrics={
                "candidate.mean_score": 0.72,
                "candidate.pass_rate": 0.8,
                "candidate.n": 4.0,
                "delta": -0.1,
                "wins": 1.0,
                "losses": 2.0,
                "ties": 1.0,
                "secret_metric": 99.0,  # not allow-listed
            },
            params={"agent": "support", "version": "2", "questions": "10", "prompt_text": "SECRET PROMPT"},
            tags={"eval.baseline": "None", "model": "gpt-test", "user_answer": "SECRET ANSWER"},
        ),
        _eval_run(
            "a2",
            metrics={"candidate.mean_score": 0.9, "candidate.n": 5.0},
            params={"agent": "billing", "version": "1", "questions": "5"},
            tags={"eval.baseline": "1"},
        ),
    ]
    monkeypatch.setattr(dh, "named_mlflow_workspace", fake_ws)
    monkeypatch.setattr(
        dh,
        "MlflowClient",
        lambda tracking_uri: SimpleNamespace(
            get_experiment_by_name=lambda _n: SimpleNamespace(experiment_id="exp-eval", lifecycle_stage="active"),
            search_runs=lambda *_a, **_k: agent_runs,
        ),
    )

    res = dh.list_org_eval_runs(cfg, ORG_A, kind="agents")
    assert res.mixed_subjects is True
    assert res.subjects == ["billing", "support"]
    first = res.runs[0]
    assert first.baseline_version is None  # normalized from "None"
    assert first.incomplete is True
    assert any("Partial run (4/10" in w for w in first.warnings)
    assert "prompt_text" not in first.params and "user_answer" not in first.tags
    assert "secret_metric" not in first.metrics

    only_support = dh.list_org_eval_runs(cfg, ORG_A, kind="agents", subject="support")
    assert [r.run_id for r in only_support.runs] == ["a1"]
    assert only_support.mixed_subjects is False


def test_list_org_eval_runs_judge_caps_metrics_and_blocks_prose_in_prompt_tags(monkeypatch):
    cfg = _settings()

    @contextmanager
    def fake_ws(_ws):
        yield

    metrics = {"mean_score": 0.85, "pass_rate": 0.9, "sample_count": 20.0}
    for i in range(80):
        metrics[f"mean_score.agent_v{i}"] = 0.5
    run = _eval_run(
        "j1",
        metrics=metrics,
        tags={
            "async_job_id": "job-1",
            "prompt.qa": "v1,v2",
            "prompt.leaked": "What is our secret refund policy?",
            "raw_transcript": "Customer said hi",
        },
    )
    monkeypatch.setattr(dh, "named_mlflow_workspace", fake_ws)
    monkeypatch.setattr(
        dh,
        "MlflowClient",
        lambda tracking_uri: SimpleNamespace(
            get_experiment_by_name=lambda _n: SimpleNamespace(experiment_id="exp-eval", lifecycle_stage="active"),
            search_runs=lambda *_a, **_k: [run],
        ),
    )

    res = dh.list_org_eval_runs(cfg, ORG_A, kind="judge")
    item = res.runs[0]
    assert item.metrics_truncated is True
    assert len(item.metrics) == dh.MAX_METRICS_PER_RUN
    assert item.metrics["mean_score"] == pytest.approx(0.85)
    assert item.metrics["pass_rate"] == pytest.approx(0.9)
    assert item.tags == {"async_job_id": "job-1", "prompt.qa": "v1,v2"}


def test_list_org_eval_runs_scorers_and_retrieval_edge_cases(monkeypatch):
    cfg = _settings()

    @contextmanager
    def fake_ws(_ws):
        yield

    monkeypatch.setattr(dh, "named_mlflow_workspace", fake_ws)
    monkeypatch.setattr(
        dh,
        "MlflowClient",
        lambda tracking_uri: SimpleNamespace(
            get_experiment_by_name=lambda _n: SimpleNamespace(experiment_id="exp-eval", lifecycle_stage="active"),
            search_runs=lambda *_a, **_k: [
                _eval_run(
                    "s1",
                    metrics={"factuality/mean": 0.41, "bad_nan": float("nan"), "bad_bool": True},
                    tags={"user_input": "drop me"},
                )
            ],
        ),
    )
    scorers = dh.list_org_eval_runs(cfg, ORG_A, kind="scorers")
    assert scorers.runs[0].primary_metric_name == "factuality/mean"
    assert scorers.runs[0].metrics == {"factuality/mean": 0.41}
    assert scorers.runs[0].tags == {}

    monkeypatch.setattr(
        dh,
        "MlflowClient",
        lambda tracking_uri: SimpleNamespace(
            get_experiment_by_name=lambda _n: SimpleNamespace(experiment_id="exp-eval", lifecycle_stage="active"),
            search_runs=lambda *_a, **_k: [
                _eval_run(
                    "ret1",
                    metrics={"precision": 0.2, "recall": 0.8, "mrr": 0.7, "ndcg": 0.75, "hit_rate": 0.9, "chunk_dump": 1.0},
                    params={"k": "10", "limit": "5", "query_count": "15", "query": "private doc query"},
                )
            ],
        ),
    )
    ret = dh.list_org_eval_runs(cfg, ORG_A, kind="retrieval")
    assert ret.runs[0].primary_metric_name == "mrr"
    assert "chunk_dump" not in ret.runs[0].metrics
    assert "query" not in ret.runs[0].params
    assert any("k (10) exceeds retrieval limit (5)" in w for w in ret.runs[0].warnings)

    # Missing experiment and invalid kind via route.
    monkeypatch.setattr(
        dh,
        "MlflowClient",
        lambda tracking_uri: SimpleNamespace(
            get_experiment_by_name=lambda _n: (_ for _ in ()).throw(
                MlflowException("missing", error_code=RESOURCE_DOES_NOT_EXIST)
            )
        ),
    )
    missing = dh.list_org_eval_runs(cfg, ORG_A, kind="agents")
    assert missing.experiment_state == "missing" and missing.runs == []

    import ai_engineer_lab.authz.platform as platform_authz

    monkeypatch.setattr(platform_authz, "_settings", lambda: cfg)
    supervisor = AuthenticatedUser(user_id=SUPERVISOR_ID, tenant_id=PLATFORM_ORG, role="supervisor")
    c = _client(supervisor, cfg)
    assert c.get(f"/platform/drift/organizations/{ORG_A}/evals?kind=invalid").status_code == 422
    assert c.get("/platform/drift/organizations/bad-org/evals?kind=agents").status_code == 422
