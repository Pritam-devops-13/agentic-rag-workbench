"""Regression tests for jobs hardening, outbox consistency, tenant scoping, and shared handler helpers."""

from __future__ import annotations

import json
import uuid
import zlib
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.jobs import context, envelope, errors, repository, specs
from ai_engineer_lab.jobs.handlers import _common, agent_eval, judge, prompt_eval
from ai_engineer_lab.jobs.states import JobState

pytestmark = pytest.mark.unit


class RecordingCursor:
    def __init__(self, responses: list[list[dict[str, Any]]]) -> None:
        self.executed: list[tuple[str, tuple[Any, ...] | list[Any] | None]] = []
        self._responses = list(responses)
        self._current: list[dict[str, Any]] = []

    def __enter__(self) -> RecordingCursor:
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def execute(self, sql: str, params: Any = None) -> None:
        self.executed.append((sql, params))
        self._current = self._responses.pop(0) if self._responses else []

    def fetchone(self) -> dict[str, Any] | None:
        return self._current[0] if self._current else None

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._current)


class RecordingDB:
    def __init__(self, responses: list[list[dict[str, Any]]]) -> None:
        self.cursor = RecordingCursor(responses)

    @contextmanager
    def connection(self):
        yield SimpleNamespace(cursor=lambda: self.cursor)


def test_events_and_blob_scope_by_tenant_when_provided() -> None:
    now = datetime.now(UTC)
    db = RecordingDB(
        [
            [
                {
                    "seq": 1,
                    "ts": now,
                    "event_type": "created",
                    "from_state": None,
                    "to_state": "PENDING",
                    "attempt": 1,
                    "actor": "u1",
                    "detail": {},
                }
            ],
            [{"content": b"abc"}],
        ]
    )
    repo = repository.JobRepository(db)  # type: ignore[arg-type]

    assert repo.events("j1", tenant_id="org_1")[0]["ts"] == now.isoformat()
    assert repo.blob("j1", tenant_id="org_1") == b"abc"
    events_sql, events_params = db.cursor.executed[0]
    blob_sql, blob_params = db.cursor.executed[1]
    assert "JOIN async_jobs j USING (job_id)" in events_sql
    assert "j.tenant_id = %s" in events_sql
    assert events_params == ["j1", "org_1", 0, 200]
    assert "JOIN async_jobs j USING (job_id)" in blob_sql
    assert "j.tenant_id = %s" in blob_sql
    assert blob_params == ["j1", "org_1"]


def test_expire_leases_cancel_and_close_paths_clear_outbox_locked_until() -> None:
    job_id = str(uuid.uuid4())
    # expire_leases cancel branch
    db = RecordingDB(
        [
            [
                {
                    "job_id": job_id,
                    "attempt": 1,
                    "cancel_requested": True,
                    "correlation_id": "c1",
                }
            ],
        ]
    )
    repo = repository.JobRepository(db)  # type: ignore[arg-type]
    assert repo.expire_leases() == [(job_id, JobState.CANCELLED)]
    outbox_sqls = [sql for sql, _ in db.cursor.executed if "UPDATE async_outbox" in sql]
    assert len(outbox_sqls) == 1
    assert "locked_until = NULL" in outbox_sqls[0]

    # record_dead_letter uses _close_outbox (clears locked_until)
    db2 = RecordingDB([[{"correlation_id": "c2"}]])
    repo2 = repository.JobRepository(db2)  # type: ignore[arg-type]
    assert (
        repo2.record_dead_letter(
            job_id=job_id,
            attempt=1,
            reason="expired",
            queue="q.ingest.fast",
            routing_key="ingest.fast",
            headers={},
            body="{}",
        )
        == "job_failed"
    )
    dlq_outbox_sqls = [sql for sql, _ in db2.cursor.executed if "UPDATE async_outbox" in sql]
    assert len(dlq_outbox_sqls) == 1
    assert "locked_until = NULL" in dlq_outbox_sqls[0]


def test_prompt_eval_lets_rate_limit_error_reach_classify(monkeypatch: pytest.MonkeyPatch) -> None:
    request = httpx.Request("POST", "http://gateway.local/v1/chat/completions")
    response = httpx.Response(429, headers={"Retry-After": "12"}, request=request)
    rate_err = openai.RateLimitError("busy", response=response, body=None)

    monkeypatch.setattr(prompt_eval, "get_settings", lambda: Settings())
    monkeypatch.setattr(
        prompt_eval, "run_evaluation", lambda *a, **k: (_ for _ in ()).throw(rate_err)
    )
    ctx = SimpleNamespace(
        job=SimpleNamespace(job_id="j1", tenant_id="dev-tenant"),
        payload={"prompt_name": "qa", "dataset_name": "org-qa"},
        progress=lambda *a, **k: None,
    )
    with pytest.raises(openai.RateLimitError):
        prompt_eval.evaluate_prompt(ctx)  # type: ignore[arg-type]
    classified = errors.classify(rate_err)
    assert classified.code == "provider_busy"
    assert classified.spends_attempt is False
    assert classified.retry_after == 12.0


def test_parse_dispatch_rejects_bool_and_float_schema_versions() -> None:
    base = {"message_id": "m1", "job_id": "j1", "job_type": "eval.judge", "attempt": 1}
    for bad in (True, False, 1.5, 1.0, "2"):
        with pytest.raises(envelope.MalformedMessage):
            envelope.parse_dispatch(json.dumps({**base, "schema_version": bad}))
    for newer in (2, 2.0):
        with pytest.raises(envelope.UnsupportedSchema):
            envelope.parse_dispatch(json.dumps({**base, "schema_version": newer}))


def test_job_context_progress_clamps_negative_percent() -> None:
    recorded: list[dict[str, Any]] = []

    class FakeRepo:
        def set_progress(self, job_id: str, attempt: int, data: dict[str, Any], event: str | None) -> bool:
            recorded.append(data)
            return True

    job = SimpleNamespace(job_id="j1", attempt=1, payload={})
    ctx = context.JobContext(job, FakeRepo(), min_progress_interval=0.0)  # type: ignore[arg-type]
    ctx.progress("working", done=-5, total=10)
    assert recorded[-1]["percent"] == 0


def test_specs_reject_bool_sleep_and_deduplicate_agent_questions() -> None:
    spec_map = specs.creatable_specs(Settings(jobs_enable_test_handlers=True))
    with pytest.raises(specs.InvalidParams):
        spec_map["test.sleep"].validate({"seconds": True})
    validated = spec_map["eval.agent"].validate(
        {"agent": "alpha", "version": 2, "questions": [" q1 ", "q2", "q1", "   ", "q3"]}
    )
    assert validated["questions"] == ["q1", "q2", "q3"]


def test_snapshot_helpers_and_agent_eval_hardening(monkeypatch: pytest.MonkeyPatch) -> None:
    blob = _common.encode_snapshot(1, {"samples": [{"sample_id": "s1", "question": "q", "response": "r"}]})
    assert judge._decode(blob) == [{"sample_id": "s1", "question": "q", "response": "r"}]
    assert judge._decode(b"not-zlib") is None

    # agent_eval snapshot missing baseline is rejected
    missing_baseline = zlib.compress(json.dumps({"v": 1, "cand": [], "base": []}).encode())
    assert agent_eval._decode(missing_baseline) is None

    # agent_eval _log_run escapes filter quotes and skips bool metrics
    captured: dict[str, Any] = {}

    class FakeRun:
        info = SimpleNamespace(run_id="r1")

        def __enter__(self) -> FakeRun:
            return self

        def __exit__(self, *args: object) -> bool:
            return False

    monkeypatch.setattr(
        agent_eval.mlflow,
        "search_runs",
        lambda **kw: captured.setdefault("filter", kw["filter_string"]) and [],
    )
    monkeypatch.setattr(agent_eval.mlflow, "start_run", lambda **kw: FakeRun())
    monkeypatch.setattr(agent_eval.mlflow, "set_tags", lambda tags: None)
    monkeypatch.setattr(agent_eval.mlflow, "log_params", lambda params: None)
    monkeypatch.setattr(
        agent_eval.mlflow,
        "log_metrics",
        lambda metrics: captured.setdefault("metrics", metrics),
    )
    monkeypatch.setattr(agent_eval.mlflow, "log_dict", lambda data, name: None)

    agent_eval._log_run(
        experiment_id="exp-1",
        job_id="id'with'quotes",
        name="alpha",
        version=1,
        state={"cand": [], "base": []},
        summary={
            "baseline_version": None,
            "planned": 1,
            "candidate": {"score": 0.8, "flag": True},
            "baseline": None,
            "delta": None,
            "wins": None,
            "losses": None,
            "ties": None,
            "warnings": [],
        },
        provenance={},
    )
    assert captured["filter"] == "tags.async_job_id = 'id\\'with\\'quotes'"
    assert captured["metrics"] == {"candidate.score": 0.8}
