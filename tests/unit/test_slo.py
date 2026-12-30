from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.main import app
from ai_engineer_lab.api.slo import compute_percentiles, get_recent_latencies, should_degrade
from ai_engineer_lab.authz import AuthenticatedUser


@pytest.fixture(autouse=True)
def _admin_principal():
    # Authorization itself is covered in tests/unit/test_authz*.py.
    app.dependency_overrides[current_user] = lambda: AuthenticatedUser(
        user_id="alice", tenant_id="org_test", role="admin"
    )
    yield
    app.dependency_overrides.clear()


class TestComputePercentiles:
    def test_empty_is_all_zero(self) -> None:
        assert compute_percentiles([]) == {"p50": 0.0, "p95": 0.0, "p99": 0.0}

    def test_single_value_is_that_value_everywhere(self) -> None:
        assert compute_percentiles([1.5]) == {"p50": 1.5, "p95": 1.5, "p99": 1.5}

    def test_uniform_distribution(self) -> None:
        latencies = [float(i) for i in range(1, 101)]  # 1..100

        percentiles = compute_percentiles(latencies)

        assert percentiles["p50"] == pytest.approx(50.5, abs=1.0)
        assert percentiles["p95"] == pytest.approx(95.5, abs=1.0)
        assert percentiles["p99"] == pytest.approx(99.5, abs=1.0)

    def test_order_does_not_matter(self) -> None:
        assert compute_percentiles([3.0, 1.0, 2.0]) == compute_percentiles([1.0, 2.0, 3.0])


class TestShouldDegrade:
    def test_no_data_is_not_degraded(self) -> None:
        assert should_degrade([]) is False

    def test_fast_latencies_are_not_degraded(self) -> None:
        assert should_degrade([0.1, 0.2, 0.3, 0.2, 0.1], p95_threshold_s=2.0) is False

    def test_slow_p95_is_degraded(self) -> None:
        # 80% fast, 20% slow puts the 95th percentile in the slow tail.
        latencies = [0.1] * 8 + [5.0] * 2

        assert should_degrade(latencies, p95_threshold_s=2.0) is True

    def test_custom_threshold(self) -> None:
        assert should_degrade([1.0, 1.0, 1.0], p95_threshold_s=0.5) is True
        assert should_degrade([1.0, 1.0, 1.0], p95_threshold_s=1.5) is False


class TestGetRecentLatencies:
    def test_returns_empty_for_unknown_experiment(self, monkeypatch) -> None:
        import ai_engineer_lab.api.slo as module

        monkeypatch.setattr(module.mlflow, "get_experiment_by_name", lambda name: None)

        assert get_recent_latencies("does-not-exist") == []

    def test_extracts_latency_metric_from_runs(self, monkeypatch) -> None:
        import ai_engineer_lab.api.slo as module

        class FakeExperiment:
            experiment_id = "exp-1"

        class FakeRunData:
            def __init__(self, metrics: dict) -> None:
                self.metrics = metrics

        class FakeRun:
            def __init__(self, metrics: dict) -> None:
                self.data = FakeRunData(metrics)

        monkeypatch.setattr(module.mlflow, "get_experiment_by_name", lambda name: FakeExperiment())
        monkeypatch.setattr(
            module.mlflow,
            "search_runs",
            lambda **kwargs: [
                FakeRun({"latency_s": 0.5, "ttft_ms": 100.0}),
                FakeRun({"ttft_ms": 100.0}),  # no latency_s — e.g. a failed run
                FakeRun({"latency_s": 1.2}),
            ],
        )

        assert get_recent_latencies("api-chat") == [0.5, 1.2]


class TestSloEndpoint:
    def test_returns_percentiles_and_degraded_flag(self, monkeypatch) -> None:
        import ai_engineer_lab.api.slo as module
        from ai_engineer_lab.api.main import app

        monkeypatch.setattr(
            module,
            "get_recent_latencies",
            lambda *args, **kwargs: [0.1] * 8 + [5.0] * 2,
        )

        response = TestClient(app).get("/slo")

        assert response.status_code == 200
        body = response.json()
        assert body["sample_count"] == 10
        assert body["p95_threshold_s"] == 2.0
        assert body["degraded"] is True

    def test_no_data_is_not_degraded(self, monkeypatch) -> None:
        import ai_engineer_lab.api.slo as module
        from ai_engineer_lab.api.main import app

        monkeypatch.setattr(module, "get_recent_latencies", lambda *args, **kwargs: [])

        response = TestClient(app).get("/slo")

        body = response.json()
        assert body["sample_count"] == 0
        assert body["degraded"] is False


# ── per-organization reporting ───────────────────────────────────────────────


def _runs(*latencies):
    return [SimpleNamespace(data=SimpleNamespace(metrics={"latency_s": v})) for v in latencies]


def test_latencies_are_read_from_the_callers_organization_workspace(monkeypatch) -> None:
    import ai_engineer_lab.api.slo as module

    log: list[str] = []

    @contextmanager
    def workspace(settings, tenant_id):
        log.append(f"enter {tenant_id}")
        try:
            yield "ws"
        finally:
            log.append("exit")

    monkeypatch.setattr(module, "tenant_mlflow_workspace", workspace)
    monkeypatch.setattr(
        module, "find_experiment_id", lambda name: log.append(f"find {name}") or "7"
    )
    monkeypatch.setattr(
        module.mlflow,
        "search_runs",
        lambda **kw: log.append(f"search {kw['experiment_ids']}") or _runs(0.4),
    )

    assert module.get_recent_latencies(tenant_id="org_01ABC") == [0.4]
    # Everything that talks to MLflow happens inside the workspace, and nothing after it.
    assert log == ["enter org_01ABC", "find experiment-chat", "search ['7']", "exit"]


def test_without_an_organization_no_workspace_is_entered(monkeypatch) -> None:
    import ai_engineer_lab.api.slo as module

    def never(settings, tenant_id):
        raise AssertionError("no workspace expected")

    monkeypatch.setattr(module, "tenant_mlflow_workspace", never)
    monkeypatch.setattr(module, "find_experiment_id", lambda name: "7")
    monkeypatch.setattr(module.mlflow, "search_runs", lambda **kw: _runs(1.0))

    assert module.get_recent_latencies(tenant_id=None) == [1.0]


def test_a_missing_or_deleted_experiment_is_no_data_and_is_never_created(monkeypatch) -> None:
    import ai_engineer_lab.api.slo as module

    def never(*args, **kwargs):
        raise AssertionError("a report must not create or restore an experiment")

    monkeypatch.setattr(module, "find_experiment_id", lambda name: None)
    monkeypatch.setattr(module.mlflow, "create_experiment", never)
    monkeypatch.setattr(module.mlflow, "restore_experiment", never, raising=False)
    monkeypatch.setattr(module.mlflow, "search_runs", never)

    assert module.get_recent_latencies(tenant_id=None) == []


def test_the_endpoint_reports_for_the_callers_organization_and_a_fixed_experiment(
    monkeypatch,
) -> None:
    import ai_engineer_lab.api.slo as module

    seen: dict = {}

    def fake(experiment_name, max_results=200, *, tenant_id=None):
        seen.update(experiment_name=experiment_name, tenant_id=tenant_id)
        return [0.2, 0.3]

    monkeypatch.setattr(module, "get_recent_latencies", fake)
    user = SimpleNamespace(tenant_id="org_01XYZ")

    response = module.get_slo(user, max_results=50)  # type: ignore[arg-type]

    assert seen == {"experiment_name": "experiment-chat", "tenant_id": "org_01XYZ"}
    assert response.experiment_name == "experiment-chat"
    assert response.sample_count == 2
