"""Unit tests for SaaS tenant evaluation datasets, policies, prompt gating, and eval.prompt jobs."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import RESOURCE_DOES_NOT_EXIST

from ai_engineer_lab.api.authz_deps import current_user, install_authz
from ai_engineer_lab.api.dependencies import settings_dependency, tenant_id_dependency
from ai_engineer_lab.api.eval_dataset_routes import router as eval_dataset_router
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.datasets import tenant_datasets as td
from ai_engineer_lab.evaluation import prompt_drift as drift
from ai_engineer_lab.jobs.errors import PermanentError
from ai_engineer_lab.jobs.handlers import prompt_eval as prompt_eval_handler
from ai_engineer_lab.jobs.specs import InvalidParams, creatable_specs
from ai_engineer_lab.messaging.relay import enqueue_due_prompt_evals
from ai_engineer_lab.prompts.admin import PromptAdmin, PromptAdminError, PromptDraft, PromptPreviewRequest
from ai_engineer_lab.prompts.mlflow_backend import StoredPrompt
from ai_engineer_lab.tracking.workspaces import tenant_workspace_name

pytestmark = pytest.mark.unit

ORG_A = "org_AAA111"
ORG_B = "org_BBB222"


def _settings(**overrides: Any) -> Settings:
    return Settings(
        _env_file=None,
        llm_model="gpt-test",
        llm_endpoints=["gpt-test", "alt-model"],
        prompt_drift_judge_model="judge-model",
        prompt_drift_min_cases=2,
        prompt_platform_workspace="default",
        prompt_promotion_datasets={"qa": "qa-v3"},
        **overrides,
    )


class _FakeMlflowDataset:
    def __init__(self, dataset_id: str, name: str, tags: dict[str, str] | None = None, rows: list[dict[str, Any]] | None = None) -> None:
        self.dataset_id = dataset_id
        self.name = name
        self.tags = dict(tags or {})
        self._rows: list[dict[str, Any]] = list(rows or [])
        self._seq = len(self._rows)

    def to_df(self) -> pd.DataFrame:
        return pd.DataFrame(self._rows)

    def merge_records(self, records: list[dict[str, Any]]) -> None:
        for rec in records:
            inputs = dict(rec.get("inputs") or {})
            expectations = dict(rec.get("expectations") or {})
            found = next((r for r in self._rows if dict(r.get("inputs") or {}) == inputs), None)
            if found is not None:
                found["expectations"] = expectations
            else:
                self._seq += 1
                self._rows.append(
                    {
                        "dataset_record_id": f"rec-{self._seq}",
                        "inputs": inputs,
                        "expectations": expectations,
                        "tags": dict(rec.get("tags") or {}),
                    }
                )

    def delete_records(self, record_ids: list[str]) -> None:
        remove = set(record_ids)
        self._rows = [r for r in self._rows if str(r.get("dataset_record_id")) not in remove]


class _FakeDatasetStore:
    """Workspace-isolated in-memory MLflow dataset backend."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.workspaces: dict[str, dict[str, _FakeMlflowDataset]] = {}
        self.current_ws = "default"
        self._counter = 0

        @contextmanager
        def fake_org_experiment(_settings, tenant_id, _exp_name):
            prev = self.current_ws
            self.current_ws = tenant_workspace_name(tenant_id) if tenant_id else "default"
            try:
                yield self.current_ws, f"exp-{self.current_ws}"
            finally:
                self.current_ws = prev

        def fake_ensure_workspace(_settings, tenant_id):
            ws = tenant_workspace_name(tenant_id)
            self.workspaces.setdefault(ws, {})
            return ws

        def fake_get_dataset(name: str | None = None, dataset_id: str | None = None):
            bucket = self.workspaces.get(self.current_ws, {})
            if name is not None:
                if name not in bucket:
                    raise MlflowException(f"Dataset '{name}' not found", error_code=RESOURCE_DOES_NOT_EXIST)
                return bucket[name]
            for ds in bucket.values():
                if ds.dataset_id == dataset_id:
                    return ds
            raise MlflowException("Dataset not found", error_code=RESOURCE_DOES_NOT_EXIST)

        def fake_create_dataset(name: str, experiment_id: str, tags: dict[str, str] | None = None):
            self._counter += 1
            ds = _FakeMlflowDataset(f"ds-{self.current_ws}-{self._counter}", name, tags)
            self.workspaces.setdefault(self.current_ws, {})[name] = ds
            return ds

        def fake_search_datasets(experiment_ids: list[str], max_results: int = 200):
            return list(self.workspaces.get(self.current_ws, {}).values())[:max_results]

        monkeypatch.setattr(td, "org_experiment", fake_org_experiment)
        monkeypatch.setattr(td, "ensure_tenant_workspace", fake_ensure_workspace)
        monkeypatch.setattr(td, "get_dataset", fake_get_dataset)
        monkeypatch.setattr(td, "create_dataset", fake_create_dataset)
        monkeypatch.setattr(td, "search_datasets", fake_search_datasets)
        monkeypatch.setattr(td.mlflow, "set_tracking_uri", lambda _uri: None)


class _Registry:
    def __init__(self) -> None:
        self._data: dict[tuple[str | None, str], dict[int, tuple[str, dict[str, str]]]] = {}
        self._aliases: dict[tuple[str | None, str], dict[str, int]] = {}
        self.invalidated: list[str | None] = []

    @staticmethod
    def _ws(tenant_id: str | None) -> str | None:
        return tenant_workspace_name(tenant_id) if tenant_id else None

    def seed(self, workspace: str | None, name: str, text: str, description: str = "", *, production: bool = True) -> int:
        tags = {"kind": "template", **({"template.description": description} if description else {})}
        versions = self._data.setdefault((workspace, name), {})
        number = max(versions, default=0) + 1
        versions[number] = (text, tags)
        if production:
            self._aliases.setdefault((workspace, name), {})["production"] = number
        return number

    def prompt_kind(self, tenant_id, name):
        versions = self._data.get((self._ws(tenant_id), name))
        return versions[max(versions)][1].get("kind", "") if versions else None

    def template_names(self, tenant_id):
        ws = self._ws(tenant_id)
        return sorted(n for (w, n), v in self._data.items() if w == ws and v[max(v)][1].get("kind") == "template")

    def version_numbers(self, tenant_id, name):
        return sorted(self._data.get((self._ws(tenant_id), name), {}))

    def register(self, tenant_id, name, template, description):
        return self.seed(self._ws(tenant_id), name, template, description, production=False)

    def set_alias(self, tenant_id, name, alias, version):
        self._aliases.setdefault((self._ws(tenant_id), name), {})[alias] = version

    def delete_template(self, tenant_id, name):
        ws = self._ws(tenant_id)
        count = len(self._data.pop((ws, name), {}))
        self._aliases.pop((ws, name), None)
        return count

    def names(self, workspace, kind="template"):
        return sorted(n for (w, n), v in self._data.items() if w == workspace and v[max(v)][1].get("kind") == kind)

    def versions(self, name, workspace):
        return {f"v{n}": n for n in self._data.get((workspace, name), {})}

    def load(self, name, number, workspace):
        versions = self._data.get((workspace, name))
        if not versions:
            return None
        if number is None:
            number = self._aliases.get((workspace, name), {}).get("production")
        if number not in versions:
            return None
        text, tags = versions[number]
        return StoredPrompt(label=f"v{number}", description=tags.get("template.description", ""), template=text, number=number, tags=dict(tags))

    def alias_version(self, name, alias, workspace):
        return self._aliases.get((workspace, name), {}).get(alias)


def _user(tenant_id: str, role: str) -> AuthenticatedUser:
    return AuthenticatedUser(
        user_id="user_1",
        tenant_id=tenant_id,
        role=role,
        email="admin@example.com",
    )


# ── tenant_datasets unit tests ───────────────────────────────────────────────


@pytest.mark.parametrize("bad", ["", "A", "1bad", "qa-sync", "trace-sync", "policies", "onboarding", "options", "a b"])
def test_validate_dataset_name_rejects_invalid_and_reserved(bad: str):
    with pytest.raises(td.DatasetError) as exc:
        td.validate_dataset_name(bad)
    assert exc.value.status == 422


def test_parse_csv_and_jsonl_validation_and_limits():
    csv_rows = td.parse_csv_cases("question,expected_answer,needs_review\nRefund?,30 days,false\nDraft?,,true\n")
    assert len(csv_rows) == 2
    assert not csv_rows[0].needs_review and csv_rows[0].expected_answer == "30 days"
    assert csv_rows[1].needs_review and csv_rows[1].expected_answer == ""

    with pytest.raises(td.DatasetError, match="header"):
        td.parse_csv_cases("prompt,answer\nHi,Bye\n")
    with pytest.raises(td.DatasetError, match="expected_answer is required"):
        td.parse_csv_cases("question,expected_answer,needs_review\nRefund?,,false\n")
    with pytest.raises(td.DatasetError, match="500 rows"):
        header = "question,expected_answer\n"
        body = "".join(f"q{i},a{i}\n" for i in range(td.MAX_IMPORT_ROWS + 1))
        td.parse_csv_cases(header + body)
    with pytest.raises(td.DatasetError, match="1024 KiB"):
        td.parse_csv_cases("question,expected_answer\n" + "x" * (td.MAX_IMPORT_BYTES + 10) + ",ok\n")

    jsonl_rows = td.parse_jsonl_cases(
        '{"inputs":{"question":"Q1"},"expectations":{"expected_answer":"A1"}}\n'
        '{"question":"Q2"}\n'
    )
    assert jsonl_rows[0].expected_answer == "A1" and not jsonl_rows[0].needs_review
    assert jsonl_rows[1].expected_answer == "" and jsonl_rows[1].needs_review
    with pytest.raises(td.DatasetError, match="invalid JSON"):
        td.parse_jsonl_cases("{bad json")


def test_onboarding_crud_and_starter_import_never_copies_platform_answers(monkeypatch):
    store = _FakeDatasetStore(monkeypatch)
    cfg = _settings()

    first = td.ensure_eval_onboarding(cfg, ORG_A)
    second = td.ensure_eval_onboarding(cfg, ORG_A)
    assert first == second
    assert first["review_queue_name"] == td.REVIEW_QUEUE_NAME

    created = td.create_tenant_dataset(cfg, ORG_A, name="org-qa", prompt_name="qa")
    assert created.name == "org-qa"
    with pytest.raises(td.DatasetError) as dup:
        td.create_tenant_dataset(cfg, ORG_A, name="org-qa")
    assert dup.value.status == 409

    # Starter questions import ONLY questions marked needs_review=True (no platform expected answers).
    fake_starter = SimpleNamespace(id="q001", question="What is our refund policy?", category="policy", difficulty="easy", expected_answer="30 days")
    monkeypatch.setattr(td, "load_dataset_records", lambda _ver: (None, [fake_starter]))
    summary, count = td.import_starter_draft_questions(cfg, ORG_A, "org-qa", dataset_version="v3")
    assert count == 1 and summary.pending_review == 1 and summary.reviewed_records == 0
    _, records = td.get_tenant_dataset(cfg, ORG_A, "org-qa")
    assert records[0].expected_answer == ""
    assert records[0].needs_review is True

    # Edit & approve the case with the tenant's own answer.
    updated = td.add_or_update_record(
        cfg,
        ORG_A,
        "org-qa",
        question="What is our refund policy?",
        expected_answer="7 days",
        needs_review=False,
        replacing_record_id=records[0].record_id,
    )
    assert updated.expected_answer == "7 days" and updated.needs_review is False

    # Tenant B cannot see Tenant A's dataset.
    assert td.list_tenant_datasets(cfg, ORG_B) == []
    with pytest.raises(td.DatasetError) as missing:
        td.get_tenant_dataset(cfg, ORG_B, "org-qa")
    assert missing.value.status == 404

    td.delete_record(cfg, ORG_A, "org-qa", updated.record_id)
    summary_after, _ = td.get_tenant_dataset(cfg, ORG_A, "org-qa")
    assert summary_after.total_records == 0
    with pytest.raises(td.DatasetError) as del_missing:
        td.delete_record(cfg, ORG_A, "org-qa", "does-not-exist")
    assert del_missing.value.status == 404
    assert tenant_workspace_name(ORG_A) in store.workspaces


# ── eval_dataset_routes API tests ────────────────────────────────────────────


def _client_for(monkeypatch: pytest.MonkeyPatch, user: AuthenticatedUser, cfg: Settings) -> TestClient:
    app = FastAPI()
    install_authz(app)
    app.include_router(eval_dataset_router)
    app.dependency_overrides[current_user] = lambda: user
    app.dependency_overrides[tenant_id_dependency] = lambda: user.tenant_id
    app.dependency_overrides[settings_dependency] = lambda: cfg
    return TestClient(app)


def test_eval_dataset_routes_enforce_admin_authz_and_tenant_isolation(monkeypatch, eval_policy_store):
    _FakeDatasetStore(monkeypatch)
    cfg = _settings()
    member = _user(ORG_A, "member")
    admin_a = _user(ORG_A, "admin")
    admin_b = _user(ORG_B, "admin")

    c_member = _client_for(monkeypatch, member, cfg)
    assert c_member.get("/eval/datasets").status_code == 403
    assert c_member.post("/eval/datasets/onboarding").status_code == 403
    assert c_member.put("/eval/datasets/policies/qa", json={"dataset_name": "org-qa"}).status_code == 403

    c_a = _client_for(monkeypatch, admin_a, cfg)
    opts = c_a.get("/eval/datasets/options")
    assert opts.status_code == 200 and opts.json()["judge_configured"] is True

    onboard = c_a.post("/eval/datasets/onboarding")
    assert onboard.status_code == 200 and onboard.json()["review_queue_name"] == td.REVIEW_QUEUE_NAME

    created = c_a.post("/eval/datasets", json={"name": "org-qa", "prompt_name": "qa"})
    assert created.status_code == 201
    ds_id = created.json()["dataset_id"]

    # Missing dataset rejected on policy upsert.
    assert c_a.put("/eval/datasets/policies/qa", json={"dataset_name": "nope"}).status_code == 404
    # Invalid model rejected.
    assert c_a.put("/eval/datasets/policies/qa", json={"dataset_name": "org-qa", "model": "unknown-model"}).status_code == 422

    pol = c_a.put(
        "/eval/datasets/policies/qa",
        json={"dataset_name": "org-qa", "gate_enabled": True, "evaluation_schedule": "daily", "model": "alt-model"},
    )
    assert pol.status_code == 200
    assert pol.json()["dataset_id"] == ds_id
    assert pol.json()["model"] == "alt-model"
    assert pol.json()["evaluation_schedule"] == "daily"

    # Org B is completely isolated from Org A's datasets and policies.
    c_b = _client_for(monkeypatch, admin_b, cfg)
    assert c_b.get("/eval/datasets").json() == []
    assert c_b.get("/eval/datasets/policies").json() == []
    assert c_b.delete("/eval/datasets/policies/qa").status_code == 404

    assert c_a.delete("/eval/datasets/policies/qa").status_code == 204


# ── prompt_drift unit tests ──────────────────────────────────────────────────


def test_load_snapshot_maps_missing_dataset_and_id_mismatch_to_drift_error(monkeypatch):
    cfg = _settings()

    @contextmanager
    def fake_ws(_ws):
        yield

    monkeypatch.setattr(drift, "named_mlflow_workspace", fake_ws)
    monkeypatch.setattr(
        drift,
        "get_dataset",
        lambda name: (_ for _ in ()).throw(MlflowException("missing", error_code=RESOURCE_DOES_NOT_EXIST)),
    )
    with pytest.raises(drift.DriftError, match="was not found"):
        drift.load_snapshot(cfg, "qa-v3")

    existing = SimpleNamespace(
        dataset_id="ds-new",
        name="qa-v3",
        to_df=lambda: pd.DataFrame(
            [
                {"inputs": {"question": "q1"}, "expectations": {"expected_answer": "a1"}},
                {"inputs": {"question": "q2"}, "expectations": {"expected_answer": "a2"}},
            ]
        ),
    )
    monkeypatch.setattr(drift, "get_dataset", lambda name: existing)
    with pytest.raises(drift.DriftError, match="changed ID"):
        drift.load_snapshot(cfg, "qa-v3", expected_dataset_id="ds-old")


def test_resolve_prompts_supports_inherited_and_cross_workspace_override():
    reg = _Registry()
    ws_a = tenant_workspace_name(ORG_A)
    reg.seed("default", "qa", "Platform Q: {{ question }}")

    # Inherited platform prompt evaluation (no tenant override yet).
    cand, cand_ws, base, base_ws = drift._resolve_prompts(
        reg, "qa", ws_a, None, baseline_workspace="default"
    )
    assert cand_ws == "default" and base_ws == "default"
    assert cand.number == 1 and base.number == 1

    # Tenant v1 override compared against platform v1 baseline (different workspaces!).
    reg.seed(ws_a, "qa", "Tenant Q: {{ question }}", production=False)
    cand, cand_ws, base, base_ws = drift._resolve_prompts(
        reg, "qa", ws_a, 1, baseline_workspace="default"
    )
    assert cand_ws == ws_a and base_ws == "default"
    assert cand.number == 1 and base.number == 1
    assert cand.template != base.template


def test_require_passing_evaluation_does_not_skip_cross_workspace_v1_override(monkeypatch):
    reg = _Registry()
    ws_a = tenant_workspace_name(ORG_A)
    reg.seed("default", "qa", "Platform Q: {{ question }}")
    reg.seed(ws_a, "qa", "Tenant Q: {{ question }}", production=False)
    cfg = _settings()

    @contextmanager
    def fake_ws(_ws):
        yield

    fake_ds = SimpleNamespace(
        dataset_id="ds-1",
        name="qa-v3",
        to_df=lambda: pd.DataFrame(
            [
                {"inputs": {"question": "q1"}, "expectations": {"expected_answer": "a1"}},
                {"inputs": {"question": "q2"}, "expectations": {"expected_answer": "a2"}},
            ]
        ),
    )
    monkeypatch.setattr(drift, "named_mlflow_workspace", fake_ws)
    monkeypatch.setattr(drift, "get_dataset", lambda name: fake_ds)
    monkeypatch.setattr(drift, "MlflowClient", lambda tracking_uri: SimpleNamespace(get_experiment_by_name=lambda _n: None))

    with pytest.raises(drift.DriftError, match="Run a passing candidate evaluation"):
        drift.require_passing_evaluation(
            cfg,
            workspace=ws_a,
            name="qa",
            version=1,
            store=reg,
            dataset_name="qa-v3",
            baseline_workspace="default",
        )


# ── PromptAdmin gating & override tests ──────────────────────────────────────


def test_gated_platform_override_stages_v1_and_supports_preview_and_policy_override():
    reg = _Registry()
    reg.seed("default", "qa", "Platform: {{ question }}")
    cfg = _settings()
    policies: dict[tuple[str, str], SimpleNamespace] = {}

    def lookup(tenant_id: str | None, name: str):
        return policies.get((tenant_id or "", name))

    admin = PromptAdmin(cfg, reg, reg, reg.invalidated.append, policy_lookup=lookup)

    # Creating an override of gated platform prompt 'qa' lands on staging, NOT production.
    created = admin.create(ORG_A, "qa", PromptDraft(template="Org A: {{ question }}", description="Custom"))
    assert created.override_pending is True
    assert created.gate_enabled is True
    assert created.gate_dataset == "qa-v3"
    assert created.editable is True
    assert len(created.versions) == 1
    assert created.versions[0].production is False and created.versions[0].staging is True
    assert reg.alias_version("qa", "production", tenant_workspace_name(ORG_A)) is None
    assert reg.alias_version("qa", "staging", tenant_workspace_name(ORG_A)) == 1

    # Preview renders the pending override rather than falling back to the platform template.
    preview = admin.preview(ORG_A, "qa", PromptPreviewRequest(variables={"question": "Hi"}))
    assert preview.rendered_prompt == "Org A: Hi"

    # Tenant policy can explicitly disable gating for a globally gated prompt.
    policies[(ORG_A, "qa")] = SimpleNamespace(gate_enabled=False, dataset_name="qa-v3", dataset_id="ds-1", model=None)
    promoted = admin.promote(ORG_A, "qa", 1)
    assert promoted.override_pending is False
    assert promoted.gate_enabled is False
    assert promoted.versions[0].production is True


def test_create_fails_closed_before_registering_when_policy_store_is_unavailable():
    reg = _Registry()
    reg.seed("default", "qa", "Platform: {{ question }}")
    cfg = _settings()

    def broken_lookup(_tenant_id, _name):
        raise RuntimeError("postgres down")

    admin = PromptAdmin(cfg, reg, reg, reg.invalidated.append, policy_lookup=broken_lookup)
    with pytest.raises(PromptAdminError) as exc:
        admin.create(ORG_A, "qa", PromptDraft(template="Org A: {{ question }}"))
    assert exc.value.status == 503
    # No orphaned version was registered in the tenant workspace.
    assert reg.version_numbers(ORG_A, "qa") == []


# ── eval.prompt job spec, handler & scheduler tests ──────────────────────────


def test_prompt_eval_job_spec_validation_and_conflict():
    cfg = _settings()
    spec = creatable_specs(cfg)["eval.prompt"]
    validated = spec.validate({"prompt_name": "qa", "dataset_name": "org-qa", "dataset_id": "ds-1", "version": 2, "model": "alt-model"})
    assert validated["prompt_name"] == "qa" and validated["version"] == 2
    with pytest.raises(InvalidParams):
        spec.validate({"prompt_name": "qa", "dataset_name": "org-qa", "extra": True})
    with pytest.raises(InvalidParams):
        spec.validate({"prompt_name": "INVALID", "dataset_name": "org-qa"})

    active_job = SimpleNamespace(payload={"prompt_name": "qa"})
    repo = SimpleNamespace(list_jobs=lambda **kwargs: [active_job])
    assert spec.conflict is not None
    assert "already running" in spec.conflict(repo, ORG_A, {"prompt_name": "qa"})
    assert spec.conflict(repo, ORG_A, {"prompt_name": "other"}) is None


def test_evaluate_prompt_handler_records_outcome_and_maps_drift_error(monkeypatch, eval_policy_store):
    cfg = _settings()
    with prompt_eval_handler.postgres_eval_policy_store(ORG_A, cfg) as store:
        store.upsert(
            prompt_name="qa",
            dataset_id="ds-1",
            dataset_name="org-qa",
            gate_enabled=True,
            evaluation_schedule="daily",
        )

    captured: dict[str, Any] = {}

    def fake_run_eval(_settings, **kwargs):
        captured.update(kwargs)
        return {"run_id": "run-123", "summary": {"status": "pass", "mean_score": 0.91, "mean_delta": 0.05}}

    monkeypatch.setattr(prompt_eval_handler, "get_settings", lambda: cfg)
    monkeypatch.setattr(prompt_eval_handler, "ensure_tenant_workspace", lambda _s, tid: tenant_workspace_name(tid))
    monkeypatch.setattr(prompt_eval_handler, "run_evaluation", fake_run_eval)

    job = SimpleNamespace(
        job_id="job-1",
        tenant_id=ORG_A,
        job_type="eval.prompt",
        lane="eval_judge",
        state="RUNNING",
        payload={"prompt_name": "qa", "dataset_name": "org-qa", "dataset_id": "ds-1", "model": "alt-model"},
        created_by="user_1",
        idempotency_key=None,
        attempt=1,
        max_attempts=3,
        version=1,
        created_at=datetime.now(UTC),
    )
    ctx = SimpleNamespace(job=job, payload=job.payload, progress=lambda *a, **k: None)
    result = prompt_eval_handler.evaluate_prompt(ctx)
    assert result["status"] == "pass" and result["run_id"] == "run-123"
    assert captured["baseline_workspace"] == "default"
    assert captured["expected_dataset_id"] == "ds-1"
    saved = eval_policy_store[(ORG_A, "qa")]
    assert saved.last_eval_job_id == "job-1"
    assert saved.last_eval_outcome == "pass"
    assert saved.last_eval_mean_score == pytest.approx(0.91)

    monkeypatch.setattr(
        prompt_eval_handler,
        "run_evaluation",
        lambda *a, **k: (_ for _ in ()).throw(drift.DriftError("dataset missing")),
    )
    with pytest.raises(PermanentError, match="dataset missing"):
        prompt_eval_handler.evaluate_prompt(ctx)


def test_enqueue_due_prompt_evals_claims_and_enqueues(eval_policy_store):
    cfg = _settings()
    with prompt_eval_handler.postgres_eval_policy_store(ORG_A, cfg) as store:
        pol = store.upsert(
            prompt_name="qa",
            dataset_id="ds-9",
            dataset_name="org-qa",
            gate_enabled=True,
            evaluation_schedule="daily",
            model="alt-model",
        )
    # Force next_run_at into the past so the scheduler claims it.
    from dataclasses import replace

    eval_policy_store[(ORG_A, "qa")] = replace(pol, next_run_at=datetime.now(UTC) - timedelta(minutes=5))
    created_jobs: list[dict[str, Any]] = []
    repo = SimpleNamespace(create_job=lambda **kwargs: created_jobs.append(kwargs) or SimpleNamespace(job_id="j1"))

    queued = enqueue_due_prompt_evals(cfg, repo)
    assert queued == 1
    assert created_jobs[0]["tenant_id"] == ORG_A
    assert created_jobs[0]["job_type"] == "eval.prompt"
    assert created_jobs[0]["payload"]["dataset_id"] == "ds-9"
    assert created_jobs[0]["payload"]["model"] == "alt-model"
    # Second call claims nothing because next_run_at advanced.
    assert enqueue_due_prompt_evals(cfg, repo) == 0
