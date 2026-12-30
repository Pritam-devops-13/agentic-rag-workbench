"""The UI helpers for background jobs: plain-language status, progress, and the cheap poll."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from ai_engineer_lab.clients.jobs import (
    JobsApi,
    JobsUnavailable,
    describe,
    is_active,
    label,
    progress_fraction,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 10, 22, 12, 0, tzinfo=UTC)


def job(state="RUNNING", **overrides):
    base = {
        "job_id": "j1", "type": "ingest.document", "title": "report.docx", "state": state,
        "attempt": 1, "max_attempts": 4, "progress": {}, "result": None, "error": None,
        "cancel_requested": False, "next_run_at": None,
    }  # fmt: skip
    return {**base, **overrides}


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"state": "PENDING"}, "Waiting for a worker"),
        ({"state": "QUEUED"}, "Waiting for a worker"),
        ({"state": "RUNNING"}, "Working"),
        ({"progress": {"stage": "extracting"}}, "Reading the file"),
        ({"progress": {"stage": "indexing", "done": 3, "total": 12}}, "Indexing: 3 of 12"),
        ({"progress": {"stage": "something-new"}}, "Working"),
        ({"cancel_requested": True}, "Stopping…"),
        ({"state": "CANCELLED"}, "Cancelled"),
        ({"state": "COMPLETED", "result": {"chunk_count": 7}}, "Indexed 7 passages"),
        (
            {
                "state": "COMPLETED",
                "result": {"chunk_count": 5, "version": 1, "change": "created", "published": True},
            },
            "Indexed 5 passages as version 1",
        ),
        (
            {
                "state": "COMPLETED",
                "result": {
                    "chunk_count": 5,
                    "version": 2,
                    "change": "updated",
                    "chunks_reused": 4,
                    "published": True,
                },
            },
            "Indexed 5 passages as version 2 (4 unchanged passages reused)",
        ),
        (
            {
                "state": "COMPLETED",
                "result": {"chunk_count": 5, "version": 3, "change": "updated", "published": False},
            },
            "Indexed 5 passages as version 3; a draft: an administrator must publish it",
        ),
        (
            {
                "state": "COMPLETED",
                "result": {"chunk_count": 5, "version": 2, "change": "unchanged"},
            },
            "Unchanged: identical to version 2, nothing was re-indexed",
        ),
        ({"state": "COMPLETED", "result": {"summary": "x"}}, "Done"),
        (
            {"state": "FAILED", "error": {"message": "The file is damaged."}},
            "Failed: The file is damaged.",
        ),
        ({"state": "FAILED"}, "Failed: the job did not finish"),
    ],
)
def test_describe_says_what_is_happening_in_plain_words(overrides, expected) -> None:
    assert describe(job(**overrides), now=NOW) == expected


def test_a_job_waiting_to_retry_counts_down_and_says_which_attempt_is_next() -> None:
    waiting = job("RETRY_WAIT", attempt=2, next_run_at=(NOW + timedelta(seconds=40)).isoformat())

    assert describe(waiting, now=NOW) == (
        "Hit a temporary problem; trying again in 40 s (attempt 2 of 4)"
    )
    overdue = job("RETRY_WAIT", next_run_at=(NOW - timedelta(seconds=5)).isoformat())
    assert "in 0 s" in describe(overdue, now=NOW)
    assert "shortly" in describe(job("RETRY_WAIT", next_run_at=None), now=NOW)
    assert "shortly" in describe(job("RETRY_WAIT", next_run_at="garbage"), now=NOW)


@pytest.mark.parametrize(
    ("progress", "expected"),
    [
        ({"percent": 40}, 0.4),
        ({"percent": 250}, 1.0),
        ({"percent": -3}, 0.0),
        ({"done": 5, "total": 20}, 0.25),
        ({"done": 5, "total": 0}, None),
        ({"stage": "extracting"}, None),
        ({}, None),
    ],
)
def test_progress_is_a_fraction_only_when_the_job_reports_how_far_it_is(progress, expected) -> None:
    assert progress_fraction(job(progress=progress)) == expected


def test_a_job_is_labelled_by_what_it_is_about() -> None:
    assert label(job(title="report.docx")) == "report.docx"
    assert label(job(title=None, result={"filename": "done.docx"})) == "done.docx"
    assert label(job(title=None)) == "ingest.document"


def test_only_unfinished_jobs_count_as_active() -> None:
    assert [is_active(job(s)) for s in ("PENDING", "QUEUED", "RUNNING", "RETRY_WAIT")] == [True] * 4
    assert [is_active(job(s)) for s in ("COMPLETED", "FAILED", "CANCELLED")] == [False] * 3


# ── the HTTP calls ───────────────────────────────────────────────────────────


def api_with(handler) -> tuple[JobsApi, httpx.AsyncClient]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return JobsApi(client, "http://gateway/"), client


def run(coro):
    return asyncio.run(coro)


def test_polling_sends_the_last_etag_and_a_304_means_nothing_changed() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            (request.url.path, dict(request.url.params), request.headers.get("if-none-match"))
        )
        if request.headers.get("if-none-match") == 'W/"v1"':
            return httpx.Response(304, headers={"ETag": 'W/"v1"'})
        return httpx.Response(200, json=[job()], headers={"ETag": 'W/"v1"'})

    async def scenario():
        api, client = api_with(handler)
        async with client:
            first = await api.poll_active(None)
            second = await api.poll_active(first[1])
        return first, second

    first, second = run(scenario())

    assert first == ([job()], 'W/"v1"')
    assert second == (None, 'W/"v1"')
    assert seen[0] == ("/jobs", {"active": "true"}, None) and seen[1][2] == 'W/"v1"'


@pytest.mark.parametrize("failure", ["503", "transport"])
def test_a_deployment_without_jobs_or_a_dead_service_is_reported_not_crashed_on(failure) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if failure == "transport":
            raise httpx.ConnectError("refused")
        return httpx.Response(
            503, json={"detail": "Background jobs are not enabled on this deployment."}
        )

    async def scenario():
        api, client = api_with(handler)
        async with client:
            await api.poll_active(None)

    with pytest.raises(JobsUnavailable):
        run(scenario())


def test_recent_asks_for_the_requested_states_and_count() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params.multi_items())
        return httpx.Response(200, json=[job("FAILED")])

    async def scenario():
        api, client = api_with(handler)
        async with client:
            return await api.recent(5, states=["FAILED", "CANCELLED"])

    assert run(scenario())[0]["state"] == "FAILED"
    assert seen[0] == [("limit", "5"), ("state", "FAILED"), ("state", "CANCELLED")]


def test_cancel_and_replay_post_to_the_job_and_surface_a_refusal_to_the_caller() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/replay"):
            return httpx.Response(409, json={"detail": "Only a failed job can be run again."})
        return httpx.Response(200, json=job("CANCELLED"))

    async def scenario():
        api, client = api_with(handler)
        async with client:
            cancelled = await api.cancel("j1")
            with pytest.raises(httpx.HTTPStatusError) as refused:
                await api.replay("j1")
        return cancelled, refused.value.response.json()["detail"]

    cancelled, detail = run(scenario())

    assert cancelled["state"] == "CANCELLED" and "failed job" in detail
    assert calls == [("POST", "/jobs/j1/cancel"), ("POST", "/jobs/j1/replay")]


# ── uploads ──────────────────────────────────────────────────────────────────


def test_an_upload_asks_to_respond_asynchronously_and_reports_which_way_it_went() -> None:
    from ai_engineer_lab.clients.jobs import upload_document

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["prefer"] = request.headers.get("prefer")
        seen["path"] = request.url.path
        seen["body"] = request.content
        if seen.get("sync"):
            return httpx.Response(201, json={"filename": "a.docx", "chunk_count": 3})
        return httpx.Response(202, json=job("PENDING"))

    async def scenario(sync: bool):
        seen["sync"] = sync
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        async with client:
            return await upload_document(client, "http://gateway/", "a.docx", b"DOC", None)

    queued = run(scenario(False))
    indexed = run(scenario(True))

    assert seen["prefer"] == "respond-async" and seen["path"] == "/rag/documents"
    assert b"application/octet-stream" in seen["body"] and b"DOC" in seen["body"]
    assert queued[0] == 202 and queued[1]["state"] == "PENDING"
    assert indexed == (201, {"filename": "a.docx", "chunk_count": 3})


def test_a_refused_upload_raises_with_the_servers_explanation() -> None:
    from ai_engineer_lab.clients.jobs import upload_document

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"detail": "unsupported file type"})

    async def scenario():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        async with client:
            await upload_document(
                client, "http://gateway", "x.exe", b"MZ", "application/x-msdownload"
            )

    with pytest.raises(httpx.HTTPStatusError) as caught:
        run(scenario())

    assert caught.value.response.json()["detail"] == "unsupported file type"


# ── evaluation jobs ──────────────────────────────────────────────────────────


def judged(**overrides):
    result = {
        "run_id": "r", "sample_count": 40, "mean_score": 0.78, "pass_rate": 0.85,
        "resumed_from": 0, "drift": None,
    }  # fmt: skip
    return job("COMPLETED", type="eval.judge", title="Judge run r", result={**result, **overrides})


def test_a_finished_evaluation_is_summarized_in_a_sentence() -> None:
    assert describe(judged(), now=NOW) == "Judged 40 chats: average score 0.78, 85% passed"


def test_the_summary_mentions_an_interruption_and_a_drift_when_there_was_one() -> None:
    text = describe(
        judged(
            resumed_from=12, drift={"drifted": True, "explanation": "mean score dropped by 0.20"}
        ),
        now=NOW,
    )

    assert "12 had already been judged before an interruption" in text
    assert "Drift: mean score dropped by 0.20" in text
    assert "Drift" not in describe(
        judged(drift={"drifted": False, "explanation": "stable"}), now=NOW
    )


def test_an_evaluation_with_no_chats_says_so_instead_of_reporting_zeros() -> None:
    assert "no chats were recorded" in describe(judged(sample_count=0), now=NOW)


def test_a_running_evaluation_shows_how_many_chats_are_done() -> None:
    running = job(progress={"stage": "judging", "done": 12, "total": 40, "percent": 30})

    assert describe(running, now=NOW) == "Judging: 12 of 40" and progress_fraction(running) == 0.3
    assert describe(job(progress={"stage": "reading"}), now=NOW) == "Reading the recorded chats"


def test_creating_a_job_posts_the_type_and_parameters_and_forwards_the_idempotency_key() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen.update(
            method=request.method, path=request.url.path, body=json.loads(request.content),
            key=request.headers.get("idempotency-key"),
        )  # fmt: skip
        return httpx.Response(202, json=job("PENDING"))

    async def scenario():
        api, client = api_with(handler)
        async with client:
            return await api.create("eval.judge", {"run_id": "r"}, idempotency_key="k-1")

    created = run(scenario())

    assert created["state"] == "PENDING"
    assert seen == {
        "method": "POST", "path": "/jobs", "body": {"type": "eval.judge", "params": {"run_id": "r"}},
        "key": "k-1",
    }  # fmt: skip


def test_a_refused_job_raises_with_the_reason() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"detail": "A judge run named 'r' is already in progress."})

    async def scenario():
        api, client = api_with(handler)
        async with client:
            await api.create("eval.judge", {"run_id": "r"})

    with pytest.raises(httpx.HTTPStatusError) as caught:
        run(scenario())

    assert "already in progress" in caught.value.response.json()["detail"]
