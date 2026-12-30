"""Unit tests never talk to a real Redis, Postgres or RabbitMQ.

Without this, any test that sends a model-calling request spends tokens from the real daily budget in
Redis and writes a row to the real ``api_usage`` table. A test that exercises the budget itself
patches these again.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_live_token_budget(monkeypatch):
    import ai_engineer_lab.api.dependencies as dependencies
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.api.rate_limit as rate_limit

    def unreachable(*args, **kwargs):
        raise ConnectionError("no Redis in unit tests")

    monkeypatch.setattr(dependencies, "redis_token_budget_tracker", unreachable)
    monkeypatch.setattr(middleware, "redis_token_budget_tracker", unreachable)
    monkeypatch.setattr(rate_limit, "log_usage_event", lambda *args, **kwargs: None)


@pytest.fixture(autouse=True)
def usage_events(monkeypatch):
    """No unit test writes to the real ``usage_daily`` table: what a request would add to it is collected here, and a
    test of what was recorded reads this list. (The SQL is tested in tests/integration/test_usage_ledger.py.)"""
    import ai_engineer_lab.api.rate_limit as rate_limit

    collected: list = []
    monkeypatch.setattr(
        rate_limit, "record_usage", lambda events, **kwargs: collected.extend(events)
    )
    return collected


@pytest.fixture(autouse=True)
def limits(monkeypatch):
    """No unit test reads the real limits or spend tables: every organization has no limits unless the test sets some.
    A test of enforcement replaces what this enforcer loads (``limits.set(tenant, TenantLimits(...))``)."""
    from types import SimpleNamespace

    import ai_engineer_lab.api.limits_enforcement as enforcement
    from ai_engineer_lab.persistence.limits_store import TenantLimits

    rules: dict[str, TenantLimits] = {}
    spend: dict[str, dict[str, float]] = {}
    platform: dict[str, tuple[str, ...] | None] = {"models": None}
    enforcer = enforcement.Enforcer(
        lambda tenant: rules.get(tenant, TenantLimits()),
        lambda tenant: spend.get(tenant, {}),
        load_platform=lambda: platform["models"],
    )
    monkeypatch.setattr(enforcement, "_enforcer", enforcer)

    def set_limits(tenant: str, value: TenantLimits, spent: dict[str, float] | None = None) -> None:
        rules[tenant] = value
        spend[tenant] = spent or {}
        enforcer.invalidate(tenant)

    def set_default_models(models: tuple[str, ...] | None) -> None:
        platform["models"] = models
        enforcer.invalidate_platform()

    return SimpleNamespace(set=set_limits, set_default_models=set_default_models, enforcer=enforcer)


@pytest.fixture(autouse=True)
def _no_live_titles(monkeypatch):
    """No unit test asks a model to title a conversation. A test of titling schedules or runs it explicitly."""
    import ai_engineer_lab.api.chat_history as chat_history

    monkeypatch.setattr(chat_history, "schedule_title", lambda *args, **kwargs: None)


@pytest.fixture(autouse=True)
def _no_live_broker(monkeypatch):
    """No unit test opens a connection to RabbitMQ. A test that needs a broker is an integration test; a test
    of connection handling patches ``aio_pika`` itself, which takes precedence over this."""
    import aio_pika

    async def unreachable(*args, **kwargs):
        raise ConnectionError("no RabbitMQ in unit tests")

    monkeypatch.setattr(aio_pika, "connect_robust", unreachable)
    monkeypatch.setattr(aio_pika, "connect", unreachable)


@pytest.fixture(autouse=True)
def hitl_ledger(monkeypatch):
    """No unit test opens the approval ledger's database: every one gets an in-memory ledger that its requests share,
    with a clock the test can move. (A test of the real SQL is an integration test.)"""
    import ai_engineer_lab.api.dependencies as dependencies
    from hitl_fakes import LedgerBackend

    import ai_engineer_lab.graphs.hitl_retention as retention

    backend = LedgerBackend()
    settings_days = lambda settings: getattr(settings, "hitl_time_travel_days", 7.0)  # noqa: E731

    def open_ledger(tenant_id, settings=None, conn_string=None):
        return backend.ledger(tenant_id, settings_days(settings))

    monkeypatch.setattr(dependencies, "postgres_hitl_ledger", open_ledger)
    monkeypatch.setattr(retention, "postgres_hitl_ledger", open_ledger)
    monkeypatch.setattr(retention, "_last_run", 0.0)
    monkeypatch.setattr(retention, "_adopted_legacy", False)
    return backend


@pytest.fixture(autouse=True)
def hitl_runtime(monkeypatch):
    """No unit test opens Postgres for LangGraph checkpoints or idempotency stores: every test gets shared
    in-memory instances through ``api.dependencies``."""
    from contextlib import contextmanager
    from types import SimpleNamespace

    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore

    import ai_engineer_lab.api.dependencies as dependencies

    saver = InMemorySaver()
    store = InMemoryStore()

    @contextmanager
    def open_saver():
        yield saver

    @contextmanager
    def open_store():
        yield store

    monkeypatch.setattr(dependencies, "postgres_checkpointer", open_saver)
    monkeypatch.setattr(dependencies, "postgres_long_term_store", open_store)
    return SimpleNamespace(saver=saver, store=store)


@pytest.fixture(autouse=True)
def eval_policy_store(monkeypatch):
    """No unit test opens Postgres for tenant eval policies: every test gets a shared in-memory store."""
    from contextlib import contextmanager
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta

    import ai_engineer_lab.api.dependencies as dependencies
    import ai_engineer_lab.api.platform_drift_routes as platform_drift_routes
    import ai_engineer_lab.api.prompt_routes as prompt_routes
    import ai_engineer_lab.jobs.handlers.prompt_eval as prompt_eval_handler
    import ai_engineer_lab.persistence.eval_policy_store as eval_policy_module
    from ai_engineer_lab.persistence.eval_policy_store import TenantEvalPolicy, next_run_for

    rows: dict[tuple[str, str], TenantEvalPolicy] = {}

    class FakePolicyStore:
        def __init__(self, tenant_id: str | None) -> None:
            self.tenant_id = tenant_id

        def _tenant(self) -> str:
            assert self.tenant_id, "not bound to an organization"
            return self.tenant_id

        def get(self, prompt_name: str):
            return rows.get((self._tenant(), prompt_name))

        def list_policies(self):
            return sorted((p for (t, _), p in rows.items() if t == self._tenant()), key=lambda p: p.prompt_name)

        def list_all_policies(self, *, tenant_id: str | None = None, limit: int = 1000):
            if self.tenant_id is not None:
                raise ValueError("cross-tenant policy listing requires an unbound store")
            found = [p for p in rows.values() if tenant_id is None or p.tenant_id == tenant_id]
            found.sort(key=lambda p: (p.tenant_id, p.prompt_name))
            return found[: max(1, min(limit, 2000))]

        def upsert(self, *, prompt_name, dataset_id, dataset_name, gate_enabled=True, evaluation_schedule="off", model=None, updated_by=""):
            now = datetime.now(UTC)
            key = (self._tenant(), prompt_name)
            existing = rows.get(key)
            next_run = (
                None
                if evaluation_schedule == "off"
                else next_run_for(evaluation_schedule, now=now)
                if existing is None or existing.evaluation_schedule != evaluation_schedule or existing.next_run_at is None
                else existing.next_run_at
            )
            policy = TenantEvalPolicy(
                tenant_id=self._tenant(),
                prompt_name=prompt_name,
                dataset_id=dataset_id,
                dataset_name=dataset_name,
                gate_enabled=gate_enabled,
                evaluation_schedule=evaluation_schedule,
                model=model,
                last_eval_job_id=existing.last_eval_job_id if existing else None,
                last_eval_run_id=existing.last_eval_run_id if existing else None,
                last_eval_outcome=existing.last_eval_outcome if existing else None,
                last_eval_mean_score=existing.last_eval_mean_score if existing else None,
                last_eval_delta=existing.last_eval_delta if existing else None,
                last_eval_at=existing.last_eval_at if existing else None,
                next_run_at=next_run,
                updated_by=updated_by,
                updated_at=now,
            )
            rows[key] = policy
            return policy

        def delete(self, prompt_name: str) -> bool:
            return rows.pop((self._tenant(), prompt_name), None) is not None

        def record_outcome(self, prompt_name, *, job_id, run_id, outcome, mean_score, delta):
            key = (self._tenant(), prompt_name)
            if key not in rows:
                return
            rows[key] = replace(
                rows[key],
                last_eval_job_id=job_id,
                last_eval_run_id=run_id,
                last_eval_outcome=outcome,
                last_eval_mean_score=mean_score,
                last_eval_delta=delta,
                last_eval_at=datetime.now(UTC),
            )

        def claim_due_policies(self, limit: int = 50):
            now = datetime.now(UTC)
            due = [
                p
                for p in rows.values()
                if p.evaluation_schedule != "off" and p.next_run_at is not None and p.next_run_at <= now
            ][:limit]
            claimed = []
            for p in due:
                interval = timedelta(days=1) if p.evaluation_schedule == "daily" else timedelta(days=7)
                updated = replace(p, next_run_at=now + interval, updated_at=now)
                rows[(p.tenant_id, p.prompt_name)] = updated
                claimed.append(updated)
            return claimed

    @contextmanager
    def open_store(tenant_id, settings=None, conn_string=None):
        yield FakePolicyStore(tenant_id)

    monkeypatch.setattr(eval_policy_module, "postgres_eval_policy_store", open_store)
    monkeypatch.setattr(dependencies, "postgres_eval_policy_store", open_store)
    monkeypatch.setattr(platform_drift_routes, "postgres_eval_policy_store", open_store)
    monkeypatch.setattr(prompt_routes, "postgres_eval_policy_store", open_store)
    monkeypatch.setattr(prompt_eval_handler, "postgres_eval_policy_store", open_store)
    return rows


@pytest.fixture(autouse=True)
def ci_gate_store(monkeypatch):
    """In-memory replacement for ``postgres_ci_gate_store`` in unit tests."""
    from contextlib import contextmanager
    from datetime import UTC, datetime

    import ai_engineer_lab.api.platform_ci_gate_routes as platform_ci_gate_routes
    import ai_engineer_lab.api.platform_drift_routes as platform_drift_routes
    import ai_engineer_lab.persistence.ci_gate_store as ci_gate_module
    from ai_engineer_lab.persistence.ci_gate_store import CiGateRun

    records: list[CiGateRun] = []

    class FakeCiGateStore:
        def record_run(self, *, git_sha, branch, status, suites, github_run_id=None):
            if github_run_id is not None:
                for idx, existing in enumerate(records):
                    if existing.github_run_id == github_run_id and existing.git_sha == git_sha:
                        updated = CiGateRun(
                            id=existing.id,
                            git_sha=git_sha,
                            branch=branch,
                            status=status,
                            suites=suites,
                            github_run_id=github_run_id,
                            created_at=existing.created_at,
                        )
                        records[idx] = updated
                        return updated, False
            created = CiGateRun(
                id=len(records) + 1,
                git_sha=git_sha,
                branch=branch,
                status=status,
                suites=suites,
                github_run_id=github_run_id,
                created_at=datetime.now(UTC),
            )
            records.append(created)
            return created, True

        def list_runs(self, *, branch=None, status=None, limit=50):
            found = [
                r
                for r in records
                if (branch is None or r.branch == branch) and (status is None or r.status == status)
            ]
            found.sort(key=lambda r: (r.created_at, r.id), reverse=True)
            return found[: max(1, min(limit, 200))]

    @contextmanager
    def open_store(settings=None, conn_string=None):
        yield FakeCiGateStore()

    monkeypatch.setattr(ci_gate_module, "postgres_ci_gate_store", open_store)
    monkeypatch.setattr(platform_ci_gate_routes, "postgres_ci_gate_store", open_store)
    monkeypatch.setattr(platform_drift_routes, "postgres_ci_gate_store", open_store)
    return records


@pytest.fixture(autouse=True)
def _fresh_model_breaker():
    """No unit test inherits another's breaker: a test that fails a model's calls (to see the error it is told as) must not leave
    that model's breaker open, or one that closes, for the next test that calls a model of the same name."""
    from ai_engineer_lab.clients.provider_health import breaker

    breaker.reset()
    breaker.configure(5, 30.0)
    yield
    breaker.reset()
    breaker.configure(5, 30.0)
