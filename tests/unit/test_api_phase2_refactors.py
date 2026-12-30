"""Unit tests for Phase 2-5 API refactors, extracted modules, and contract fixes."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from ai_engineer_lab.api import (
    access_inspector,
    access_request_routes,
    agent_stream_limiter,
    channel_routes,
    chat_schemas,
    collection_routes,
    conversation_routes,
    dependencies,
    eval_dataset_routes,
    health_routes,
    org_routes,
    platform_ci_gate_routes,
    platform_common,
    workos_errors,
)
from ai_engineer_lab.api.agent_stream_limiter import AgentStreamLimiter
from ai_engineer_lab.api.document_schemas import document_response
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.clients import openai_stream, redis_state
from ai_engineer_lab.persistence.ci_gate_store import CiGateRun
from ai_engineer_lab.persistence.usage_ledger import UsageLedger

pytestmark = pytest.mark.unit


def test_platform_common_known_organization_rejects_platform_and_unknown() -> None:
    supervisor = AuthenticatedUser("sup_1", "org_platform", "supervisor")
    ledger = MagicMock(spec=UsageLedger)
    ledger.has_usage.return_value = False
    names = SimpleNamespace(names=lambda ids: {"org_known": "Acme"})

    with pytest.raises(HTTPException) as exc:
        platform_common.known_organization("org_platform", supervisor, ledger, names)
    assert exc.value.status_code == 404

    with pytest.raises(HTTPException) as exc:
        platform_common.known_organization("org_missing", supervisor, ledger, names)
    assert exc.value.status_code == 404

    async def async_names(ids: list[str]) -> dict[str, str]:
        return {"org_known": "Acme"}

    assert (
        platform_common.known_organization(
            "org_known", supervisor, ledger, SimpleNamespace(names=async_names)
        )
        == "Acme"
    )


def test_call_workos_logs_status_without_leaking_body(caplog: pytest.LogCaptureFixture) -> None:
    class Boom(RuntimeError):
        status = 502

    with caplog.at_level("WARNING"), pytest.raises(HTTPException) as exc:
        workos_errors.call_workos(
            lambda: (_ for _ in ()).throw(Boom("secret-payload-token")),
            "Temporarily unavailable.",
            log_prefix="test call",
        )
    assert exc.value.status_code == 503
    assert exc.value.headers == {"Retry-After": "5"}
    assert "secret-payload-token" not in exc.value.detail
    assert "secret-payload-token" not in caplog.text
    assert "WorkOS status 502" in caplog.text


def test_agent_stream_limiter_enforces_bound_and_never_goes_negative() -> None:
    limiter = AgentStreamLimiter()
    assert limiter.try_acquire(2) is True
    assert limiter.try_acquire(2) is True
    assert limiter.is_full(2) is True
    assert limiter.try_acquire(2) is False
    limiter.release()
    limiter.release()
    limiter.release()
    assert limiter.active == 0
    assert agent_stream_limiter.AGENT_STREAMS_BUSY


def test_redis_state_health_and_guarded_metric_hook() -> None:
    now = [10.0]
    health = redis_state.RedisHealth(clock=lambda: now[0])
    events: list[str] = []

    class FakeClient:
        def get(self, key: str) -> str:
            if key == "boom":
                raise TimeoutError("hung")
            return "ok"

    guarded = redis_state.GuardedRedis(
        FakeClient(), health, 15.0, on_call=lambda outcome, _elapsed: events.append(outcome)
    )
    assert guarded.get("a") == "ok"
    with pytest.raises(TimeoutError):
        guarded.get("boom")
    assert health.is_open() is True
    with pytest.raises(redis_state.RedisUnavailable):
        health.check()
    assert events == ["ok", "unreachable"]
    now[0] = 26.0
    assert health.is_open() is False


def test_openai_stream_retries_without_top_p_on_conflict() -> None:
    calls: list[dict] = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if "top_p" in kwargs:
                err = RuntimeError("Cannot set both 'temperature' and 'top_p' parameters.")
                err.status_code = 422  # type: ignore[attr-defined]
                raise err
            return iter([SimpleNamespace(choices=[])])

    client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    from ai_engineer_lab.core.reply_style import ReplyStyle

    style = ReplyStyle(name="custom", temperature=0.5, top_p=0.9)
    stream, ignored = openai_stream.open_stream(
        client,  # type: ignore[arg-type]
        model="m",
        messages=[{"role": "user", "content": "hi"}],
        style=style,
    )
    assert list(stream)
    assert "top_p" in ignored
    assert len(calls) == 2


def test_document_response_maps_explicit_fields_without_vars() -> None:
    now = datetime.now(UTC)
    doc = SimpleNamespace(
        document_id="doc_1",
        filename="notes.md",
        content_sha256="abc",
        size_bytes=42,
        chunk_count=3,
        created_by="u1",
        created_at=now,
        latest_version=2,
        published_version=2,
        page_count=1,
        file_type="md",
        uploaded_by_role="admin",
        updated_by="u1",
        updated_at=now,
        blob_key="blob/1",
        collection_id="col_1",
        change="updated",
        version=2,
        chunks_reused=1,
        chunks_embedded=2,
        extra_internal_field="must-not-leak",
    )
    resp = document_response(doc, workspace="ws_1")  # type: ignore[arg-type]
    assert resp.document_id == "doc_1"
    assert resp.mlflow_workspace == "ws_1"
    assert resp.original_stored is True
    assert "extra_internal_field" not in resp.model_dump()


def test_ci_gate_read_view_ignores_unknown_future_fields() -> None:
    run = CiGateRun(
        id=1,
        git_sha="abcdef1234",
        branch="main",
        status="pass",
        suites=[
            {
                "name": "scorers",
                "status": "pass",
                "metrics": {"acc": 1.0},
                "future_field": "kept-out-without-500",
            }
        ],
        github_run_id="99",
        created_at=datetime.now(UTC),
    )
    view = platform_ci_gate_routes._ci_run_view(run)
    assert view.suites[0].name == "scorers"
    assert view.suites[0].metrics == {"acc": 1.0}


def test_access_inspector_summarize_uses_collections_total() -> None:
    item = access_inspector.WorkspaceAccess(
        id="p1",
        kind="project",
        name="Alpha",
        has_access=True,
        collections=[],
        collections_total=250,
    )
    summary = access_inspector.summarize([item], groups=2)
    assert summary.collections_total == 250


def test_org_group_schemas_reject_whitespace_only_names() -> None:
    with pytest.raises(ValidationError):
        org_routes.GroupCreate(name="   ")
    assert org_routes.GroupCreate(name="  Ops  ").name == "Ops"
    with pytest.raises(ValidationError):
        org_routes.GroupUpdate(name="\t\n")


def test_access_request_submit_rejects_unrelated_fields() -> None:
    with pytest.raises(ValidationError, match="Unexpected field"):
        access_request_routes.SubmitRequest(
            kind="add_member",
            reason="Need workspace access",
            subject_email="alice@example.com",
            agent_name="bad-extra",
        )


def test_eval_dataset_record_caps_variables() -> None:
    with pytest.raises(ValidationError, match="at most 50 variables"):
        eval_dataset_routes.RecordRequest(
            question="Q",
            variables={f"k{i}": "v" for i in range(51)},
        )


def test_chat_schemas_style_validator() -> None:
    with pytest.raises(ValidationError, match="custom settings go with style 'custom'"):
        chat_schemas.ChatRequest(question="hi", style="precise", custom={"temperature": 0.2})


def test_health_routes_livez_and_public_shape() -> None:
    assert health_routes.LivezResponse(status="ok").status == "ok"


def test_open_postgres_dependency_forwards_exception_to_exit() -> None:
    seen: list[object] = []

    class FakeCM:
        def __enter__(self) -> str:
            return "conn"

        def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
            seen.append(exc_type)
            return False

    gen = dependencies._open_postgres_dependency(FakeCM, "down")
    assert next(gen) == "conn"
    with pytest.raises(RuntimeError):
        gen.throw(RuntimeError("boom"))
    assert seen == [RuntimeError]


def test_channel_delete_restores_workos_resource_on_db_failure() -> None:
    restored: list[tuple] = []
    deleted_workos: list[tuple] = []

    class FakeChat:
        def get_conversation(self, cid: str):
            return SimpleNamespace(id=cid, title="General", project_id="p1")

        def delete(self, cid: str):
            raise RuntimeError("db boom")

    class FakeAccess:
        async def delete_resource(self, tenant_id: str, cid: str):
            deleted_workos.append((tenant_id, cid))

        async def ensure_resource(self, tenant_id: str, cid: str, title: str, parent):
            restored.append((tenant_id, cid, title, parent))

    user = AuthenticatedUser("u1", "org_1", "admin")
    with pytest.raises(RuntimeError, match="db boom"):
        channel_routes.delete_channel("ch_1", user, FakeChat(), FakeAccess())  # type: ignore[arg-type]
    assert deleted_workos == [("org_1", "ch_1")]
    assert restored == [("org_1", "ch_1", "General", ("project", "p1"))]


def test_conversation_delete_skips_audit_log_when_row_missing(monkeypatch) -> None:
    audited: list[str] = []
    monkeypatch.setattr(
        conversation_routes,
        "record_admin_deletion",
        lambda *args, **kwargs: audited.append("called"),
    )

    class FakeStore:
        tenant_id = "org_1"
        connection = None

        def get_conversation(self, cid: str):
            return SimpleNamespace(
                id=cid, owner_id="other", shared=False, message_count=4
            )

        def delete(self, cid: str) -> bool:
            return False

    admin = AuthenticatedUser("admin_1", "org_1", "admin")
    with pytest.raises(HTTPException) as exc:
        conversation_routes.delete_conversation(
            "c1", admin, FakeStore(), SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))  # type: ignore[arg-type]
        )
    assert exc.value.status_code == 404
    assert audited == []


def test_collection_noop_update_skips_audit_log(caplog: pytest.LogCaptureFixture) -> None:
    class FakeStore:
        def get_collection(self, cid: str):
            return SimpleNamespace(
                collection_id=cid,
                name="Docs",
                visibility="restricted",
                project_id="p1",
                document_count=0,
            )

    user = AuthenticatedUser("u1", "org_1", "admin")
    with caplog.at_level("INFO"):
        collection_routes.update_collection(
            "col_1", collection_routes.UpdateCollectionRequest(), user, FakeStore()  # type: ignore[arg-type]
        )
    assert "collection_updated" not in caplog.text
