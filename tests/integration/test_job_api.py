"""The job API on a real PostgreSQL, with a real relay and worker behind it (disposable stack, see conftest.py).

The unit tests prove the routes against an in-memory repository; these prove that the SQL under them keeps
the same promises: tenant isolation, idempotency under concurrency, a job that really runs and shows up.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from job_api_support import (
    ADMIN,
    MEMBER,
    OTHER_ORG_ADMIN,
    api_scenario,
    wait_for_state,
)

from ai_engineer_lab.jobs.states import JobState

pytestmark = pytest.mark.integration


@api_scenario
async def test_a_job_queued_through_the_api_is_run_by_a_worker_and_reported_back(
    harness, api
) -> None:
    created = await api.call(ADMIN, "POST", "/jobs", json={"type": "test.echo", "params": {"n": 7}})
    assert created.status_code == 202
    job_id = created.json()["job_id"]
    assert created.json()["state"] == "PENDING"

    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    finished = await wait_for_state(api, job_id, "COMPLETED")

    assert finished["result"] is not None and finished["error"] is None
    events = (await api.call(ADMIN, "GET", f"/jobs/{job_id}/events")).json()
    assert [e["event"] for e in events][:2] == ["created", "queued"] and events[-1][
        "event"
    ] == "completed"


@api_scenario
async def test_jobs_are_accepted_while_nothing_is_running_behind_them(harness, api) -> None:
    """No relay, no worker, no broker traffic: the API only needs the database."""
    created = await api.call(ADMIN, "POST", "/jobs", json={"type": "test.echo"})

    assert created.status_code == 202
    listed = (await api.call(ADMIN, "GET", "/jobs", params={"active": "true"})).json()
    assert [j["job_id"] for j in listed] == [created.json()["job_id"]]
    assert harness.repo.stats()["outbox_pending"] == 1  # waiting for a relay, not lost


@api_scenario
async def test_one_organization_never_sees_or_touches_another_organizations_jobs(
    harness, api
) -> None:
    job_id = (await api.call(ADMIN, "POST", "/jobs", json={"type": "test.echo"})).json()["job_id"]

    for method, path in [
        ("GET", f"/jobs/{job_id}"),
        ("GET", f"/jobs/{job_id}/events"),
        ("POST", f"/jobs/{job_id}/cancel"),
        ("POST", f"/jobs/{job_id}/replay"),
    ]:
        response = await api.call(OTHER_ORG_ADMIN, method, path)
        assert response.status_code == 404, (method, path, response.status_code)
        assert response.json() == {"detail": "Not found."}
    assert (await api.call(OTHER_ORG_ADMIN, "GET", "/jobs")).json() == []
    assert harness.repo.get_job(job_id).state is JobState.PENDING  # untouched


@api_scenario
async def test_a_member_sees_only_their_own_jobs_and_cannot_cancel_a_colleagues(
    harness, api
) -> None:
    mine = harness.create(created_by="alice", tenant_id="org_it")
    theirs = harness.create(created_by="bob", tenant_id="org_it")

    listed = (await api.call(MEMBER, "GET", "/jobs")).json()
    refused = await api.call(MEMBER, "POST", f"/jobs/{theirs.job_id}/cancel")
    everyone = (await api.call(ADMIN, "GET", "/jobs")).json()

    assert [j["job_id"] for j in listed] == [mine.job_id]
    assert (
        refused.status_code == 404 and harness.repo.get_job(theirs.job_id).state is JobState.PENDING
    )
    assert {j["job_id"] for j in everyone} == {mine.job_id, theirs.job_id}


@api_scenario
async def test_twenty_simultaneous_requests_with_one_key_make_exactly_one_job(harness, api) -> None:
    async def post():
        return await api.call(
            ADMIN,
            "POST",
            "/jobs",
            json={"type": "test.echo"},
            headers={"Idempotency-Key": "double-click"},
        )

    responses = await asyncio.gather(*(post() for _ in range(20)))

    assert {r.status_code for r in responses} <= {200, 202}
    assert len({r.json()["job_id"] for r in responses}) == 1
    assert sum(1 for r in responses if r.status_code == 202) == 1
    with harness.repo.database.connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM async_jobs")
        assert cur.fetchone()["n"] == 1


@api_scenario
async def test_a_finished_job_frees_its_key_so_the_same_request_runs_again(harness, api) -> None:
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    headers = {"Idempotency-Key": "nightly"}
    first = (
        await api.call(ADMIN, "POST", "/jobs", json={"type": "test.echo"}, headers=headers)
    ).json()
    await wait_for_state(api, first["job_id"], "COMPLETED")

    second = await api.call(ADMIN, "POST", "/jobs", json={"type": "test.echo"}, headers=headers)

    assert second.status_code == 202 and second.json()["job_id"] != first["job_id"]


@api_scenario
async def test_cancelling_through_the_api_stops_a_running_job(harness, api) -> None:
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    job_id = (
        await api.call(
            ADMIN, "POST", "/jobs", json={"type": "test.sleep", "params": {"seconds": 60}}
        )
    ).json()["job_id"]
    await wait_for_state(api, job_id, "RUNNING")

    asked = await api.call(ADMIN, "POST", f"/jobs/{job_id}/cancel")
    finished = await wait_for_state(api, job_id, "CANCELLED", timeout=10)

    assert asked.status_code == 200 and asked.json()["cancel_requested"] is True
    assert finished["finished_at"] is not None


@api_scenario
async def test_an_administrator_replays_a_failed_job_and_it_runs_again(harness, api) -> None:
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    job = harness.create("test.fail", payload={"permanent": True})
    failed = await wait_for_state(api, job.job_id, "FAILED")
    assert failed["error"]["class"] == "permanent"

    by_member = await api.call(MEMBER, "POST", f"/jobs/{job.job_id}/replay")
    replayed = await api.call(ADMIN, "POST", f"/jobs/{job.job_id}/replay")
    refailed = await wait_for_state(api, job.job_id, "FAILED")

    assert by_member.status_code in (403, 404)
    assert replayed.status_code == 202 and replayed.json()["state"] == "PENDING"
    assert refailed["attempt"] == failed["attempt"] + 1  # it really ran again
    assert (await api.call(ADMIN, "POST", f"/jobs/{job.job_id}/cancel")).json()["state"] == "FAILED"


@api_scenario
async def test_a_malformed_job_id_is_a_404_not_a_database_error(harness, api) -> None:
    for bad in ["not-a-uuid", "1' OR '1'='1", "%00", "x" * 500, str(uuid.uuid4())]:
        response = await api.call(ADMIN, "GET", f"/jobs/{bad}")
        assert response.status_code == 404, bad


@api_scenario
async def test_polling_the_active_list_is_a_304_until_a_job_changes(harness, api) -> None:
    await api.call(ADMIN, "POST", "/jobs", json={"type": "test.echo"})
    first = await api.call(ADMIN, "GET", "/jobs", params={"active": "true"})
    etag = first.headers["etag"]

    same = await api.call(
        ADMIN, "GET", "/jobs", params={"active": "true"}, headers={"If-None-Match": etag}
    )
    await api.call(ADMIN, "POST", "/jobs", json={"type": "test.echo"})
    changed = await api.call(
        ADMIN, "GET", "/jobs", params={"active": "true"}, headers={"If-None-Match": etag}
    )

    assert same.status_code == 304
    assert changed.status_code == 200 and len(changed.json()) == 2


@api_scenario
async def test_missing_job_tables_make_the_service_unavailable_not_broken(harness, api) -> None:
    """The relay creates the tables; an API that starts first must say 'try again', not 500."""
    from psycopg.conninfo import make_conninfo

    from ai_engineer_lab.jobs.repository import ConnectingDatabase, JobRepository

    with harness.repo.database.connection() as conn:
        conn.execute("CREATE SCHEMA empty_schema")
    bare = JobRepository(
        ConnectingDatabase(
            make_conninfo(harness.database.dsn, options="-c search_path=empty_schema")
        )
    )
    api.app.dependency_overrides[api.repository_dependency] = lambda: bare
    try:
        response = await api.call(ADMIN, "GET", "/jobs")
    finally:
        with harness.repo.database.connection() as conn:
            conn.execute("DROP SCHEMA empty_schema CASCADE")

    assert response.status_code == 503 and response.headers["retry-after"] == "5"
