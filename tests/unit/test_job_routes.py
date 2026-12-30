"""The job routes: who may do what, what they see, and what a client can rely on.

An in-memory repository stands in for PostgreSQL (the real one is exercised in
``tests/integration/test_job_api.py``). The authorization seam, the route policies and the real
request pipeline are the genuine article.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import psycopg
import pytest
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import job_repository_dependency, settings_dependency
from ai_engineer_lab.api.main import app
from fastapi.testclient import TestClient
from job_fakes import FakeRepository

from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.jobs.states import JobState

pytestmark = pytest.mark.unit


def user(user_id: str, role: str = "member", tenant: str = "org_a") -> AuthenticatedUser:
    return AuthenticatedUser(user_id=user_id, tenant_id=tenant, role=role)


class Caller:
    def __init__(self) -> None:
        self.current = user("alice")
        app.dependency_overrides[current_user] = lambda: self.current

    def as_(self, who: AuthenticatedUser) -> TestClient:
        self.current = who
        return TestClient(app)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def repo() -> FakeRepository:
    repository = FakeRepository()
    app.dependency_overrides[job_repository_dependency] = lambda: repository
    return repository


@pytest.fixture
def enabled(repo):
    settings = get_settings().model_copy(
        update={
            "jobs_enabled": True,
            "jobs_enable_test_handlers": True,
            "jobs_max_active_per_tenant": 20,
        }
    )
    app.dependency_overrides[settings_dependency] = lambda: settings
    return settings


@pytest.fixture
def caller(repo, enabled) -> Caller:
    return Caller()


ADMIN = user("root", "admin")
BODY = {"type": "test.echo", "params": {"hello": "world"}}


# ── off by default ───────────────────────────────────────────────────────────


def test_every_job_route_says_503_when_jobs_are_not_enabled(repo) -> None:
    job = repo.add()
    app.dependency_overrides[settings_dependency] = lambda: get_settings().model_copy(
        update={"jobs_enabled": False}
    )
    caller = Caller()
    client = caller.as_(ADMIN)

    responses = [
        client.post("/jobs", json=BODY),
        client.get("/jobs"),
        client.get(f"/jobs/{job.job_id}"),
        client.get(f"/jobs/{job.job_id}/events"),
        client.post(f"/jobs/{job.job_id}/cancel"),
        client.post(f"/jobs/{job.job_id}/replay"),
    ]

    assert {r.status_code for r in responses} == {503}
    assert "not enabled" in responses[0].json()["detail"]


# ── creating ─────────────────────────────────────────────────────────────────


def test_an_administrator_queues_a_job_and_gets_202_with_its_location(caller, repo) -> None:
    response = caller.as_(ADMIN).post("/jobs", json=BODY)

    assert response.status_code == 202
    body = response.json()
    assert body["state"] == "PENDING" and body["type"] == "test.echo" and body["attempt"] == 1
    assert response.headers["location"] == f"/jobs/{body['job_id']}"
    made = repo.created[0]
    assert made["tenant_id"] == "org_a" and made["created_by"] == "root"
    assert made["lane"] == "ingest.fast" and made["payload"] == {"hello": "world"}
    assert made["correlation_id"], "the request id must travel with the job"


def test_the_tenant_and_owner_come_from_the_session_never_from_the_body(caller, repo) -> None:
    response = caller.as_(ADMIN).post(
        "/jobs", json={**BODY, "params": {"tenant_id": "org_b", "created_by": "mallory"}}
    )

    assert response.status_code == 202
    assert repo.created[0]["tenant_id"] == "org_a" and repo.created[0]["created_by"] == "root"


def test_being_allowed_to_create_jobs_is_not_enough_the_type_needs_its_own_permission(
    caller, repo
) -> None:
    response = caller.as_(user("m", "member")).post("/jobs", json=BODY)

    assert response.status_code == 403
    assert repo.created == []


def test_an_unknown_job_type_and_unacceptable_parameters_are_422(caller, repo) -> None:
    client = caller.as_(ADMIN)

    assert client.post("/jobs", json={"type": "rm.rf", "params": {}}).status_code == 422
    too_long = client.post("/jobs", json={"type": "test.sleep", "params": {"seconds": 9999}})
    assert too_long.status_code == 422 and "between 0 and 120" in too_long.json()["detail"]
    assert client.post("/jobs", json={"params": {}}).status_code == 422
    assert repo.created == []


def test_test_job_types_do_not_exist_unless_explicitly_enabled(repo) -> None:
    app.dependency_overrides[settings_dependency] = lambda: get_settings().model_copy(
        update={"jobs_enabled": True, "jobs_enable_test_handlers": False}
    )

    response = Caller().as_(ADMIN).post("/jobs", json=BODY)

    assert response.status_code == 422 and "Unknown job type" in response.json()["detail"]


def test_the_same_idempotency_key_returns_the_job_already_in_flight(caller, repo) -> None:
    client = caller.as_(ADMIN)

    first = client.post("/jobs", json=BODY, headers={"Idempotency-Key": "abc-123"})
    second = client.post("/jobs", json=BODY, headers={"Idempotency-Key": "abc-123"})

    assert first.status_code == 202 and second.status_code == 200
    assert second.json()["job_id"] == first.json()["job_id"]
    assert second.headers["idempotent-replay"] == "true"
    assert len(repo.jobs) == 1


@pytest.mark.parametrize("key", ["has space", "x" * 201, "tab\there"])
def test_a_malformed_idempotency_key_is_refused(caller, key) -> None:
    response = caller.as_(ADMIN).post("/jobs", json=BODY, headers={"Idempotency-Key": key})

    assert response.status_code == 422


def test_a_tenant_with_too_many_unfinished_jobs_is_told_to_wait(caller, repo, enabled) -> None:
    for _ in range(enabled.jobs_max_active_per_tenant):
        repo.add(state=JobState.RUNNING, created_by="root")
    repo.add(state=JobState.RUNNING, tenant_id="org_b")  # another tenant's jobs do not count

    full = caller.as_(ADMIN).post("/jobs", json=BODY)
    elsewhere = caller.as_(user("x", "admin", tenant="org_c")).post("/jobs", json=BODY)

    assert full.status_code == 429 and full.headers["retry-after"] == "30"
    assert elsewhere.status_code == 202


# ── listing ──────────────────────────────────────────────────────────────────


def test_a_member_lists_their_own_jobs_and_an_administrator_the_whole_organization(
    caller, repo
) -> None:
    mine = repo.add(created_by="alice")
    theirs = repo.add(created_by="bob")
    repo.add(created_by="alice", tenant_id="org_b")

    as_member = {j["job_id"] for j in caller.as_(user("alice")).get("/jobs").json()}
    as_admin = {j["job_id"] for j in caller.as_(ADMIN).get("/jobs").json()}

    assert as_member == {mine.job_id}
    assert as_admin == {mine.job_id, theirs.job_id}


def test_filters_narrow_the_list_and_a_bad_state_is_422(caller, repo) -> None:
    repo.add(state=JobState.FAILED)
    repo.add(state=JobState.RUNNING)
    repo.add(state=JobState.COMPLETED)
    client = caller.as_(user("alice"))

    failed = client.get("/jobs", params={"state": "failed"}).json()
    active = client.get("/jobs", params={"active": "true"}).json()
    either = client.get("/jobs", params=[("state", "FAILED"), ("state", "COMPLETED")]).json()

    assert [j["state"] for j in failed] == ["FAILED"]
    assert [j["state"] for j in active] == ["RUNNING"]
    assert {j["state"] for j in either} == {"FAILED", "COMPLETED"}
    assert client.get("/jobs", params={"state": "BOGUS"}).status_code == 422


def test_limit_applies_after_visibility_so_a_busy_colleague_cannot_hide_my_jobs(
    caller, repo
) -> None:
    mine = [repo.add(created_by="alice") for _ in range(3)]
    for _ in range(30):
        repo.add(created_by="bob")  # newer than mine, and more of them

    shown = caller.as_(user("alice")).get("/jobs", params={"limit": 3}).json()

    assert {j["job_id"] for j in shown} == {j.job_id for j in mine}


def test_polling_the_active_list_costs_a_304_until_something_changes(caller, repo) -> None:
    job = repo.add(state=JobState.RUNNING)
    client = caller.as_(user("alice"))

    first = client.get("/jobs", params={"active": "true"})
    etag = first.headers["etag"]
    unchanged = client.get("/jobs", params={"active": "true"}, headers={"If-None-Match": etag})
    repo._replace(job, progress={"percent": 50})
    changed = client.get("/jobs", params={"active": "true"}, headers={"If-None-Match": etag})

    assert first.status_code == 200 and unchanged.status_code == 304 and unchanged.content == b""
    assert changed.status_code == 200 and changed.headers["etag"] != etag
    assert first.headers["cache-control"] == "private, no-cache"


def test_an_etag_is_never_valid_for_someone_who_may_see_something_different(caller, repo) -> None:
    repo.add(state=JobState.RUNNING, created_by="alice")
    etag = caller.as_(user("alice")).get("/jobs", params={"active": "true"}).headers["etag"]

    other = caller.as_(user("bob")).get(
        "/jobs", params={"active": "true"}, headers={"If-None-Match": etag}
    )

    assert other.status_code == 200 and other.json() == []


# ── one job ──────────────────────────────────────────────────────────────────


def test_a_job_is_visible_to_its_owner_and_to_administrators_only(caller, repo) -> None:
    job = repo.add(created_by="alice")

    assert caller.as_(user("alice")).get(f"/jobs/{job.job_id}").status_code == 200
    assert caller.as_(ADMIN).get(f"/jobs/{job.job_id}").status_code == 200
    stranger = caller.as_(user("bob")).get(f"/jobs/{job.job_id}")
    assert stranger.status_code == 404 and stranger.json() == {"detail": "Not found."}


def test_another_organizations_job_and_a_missing_one_look_identical(caller, repo) -> None:
    foreign = repo.add(tenant_id="org_b", created_by="alice")
    client = caller.as_(ADMIN)

    other_tenant = client.get(f"/jobs/{foreign.job_id}")
    missing = client.get(f"/jobs/{uuid.uuid4()}")
    malformed = client.get("/jobs/not-a-uuid")

    assert other_tenant.status_code == missing.status_code == malformed.status_code == 404
    assert other_tenant.json() == missing.json() == malformed.json()


def test_a_job_never_exposes_internal_fields(caller, repo) -> None:
    job = repo.add(
        created_by="alice",
        state=JobState.FAILED,
        error={
            "code": "x",
            "message": "m",
            "class": "permanent",
            "reference": "r",
            "stack": "boom",
        },
    )

    body = caller.as_(user("alice")).get(f"/jobs/{job.job_id}").json()

    assert set(body) == {
        "job_id", "type", "title", "state", "attempt", "max_attempts", "progress", "result", "error",
        "cancel_requested", "created_at", "started_at", "finished_at", "next_run_at", "version",
    }  # fmt: skip
    assert body["error"] == {"code": "x", "message": "m", "class": "permanent"}
    assert "worker-secret-name" not in str(body) and "org_a" not in str(body)


def test_events_hide_who_and_why_but_show_what_happened(caller, repo) -> None:
    job = repo.add(created_by="alice")
    client = caller.as_(user("alice"))

    events = client.get(f"/jobs/{job.job_id}/events").json()
    later = client.get(f"/jobs/{job.job_id}/events", params={"after": 1}).json()

    assert [e["event"] for e in events] == ["created", "started"]
    assert set(events[0]) == {"seq", "ts", "event", "from_state", "to_state", "attempt"}
    assert "worker-secret-name" not in str(events) and "internal" not in str(events)
    assert [e["seq"] for e in later] == [2]
    assert caller.as_(user("bob")).get(f"/jobs/{job.job_id}/events").status_code == 404


# ── cancelling ───────────────────────────────────────────────────────────────


def test_a_waiting_job_is_cancelled_at_once_and_a_running_one_is_asked_to_stop(
    caller, repo
) -> None:
    waiting = repo.add(created_by="alice", state=JobState.QUEUED)
    running = repo.add(created_by="alice", state=JobState.RUNNING)
    client = caller.as_(user("alice"))

    first = client.post(f"/jobs/{waiting.job_id}/cancel").json()
    second = client.post(f"/jobs/{running.job_id}/cancel").json()

    assert first["state"] == "CANCELLED"
    assert second["state"] == "RUNNING" and second["cancel_requested"] is True


def test_cancelling_a_finished_job_changes_nothing_and_is_not_an_error(caller, repo) -> None:
    done = repo.add(created_by="alice", state=JobState.COMPLETED)

    response = caller.as_(user("alice")).post(f"/jobs/{done.job_id}/cancel")

    assert response.status_code == 200 and response.json()["state"] == "COMPLETED"


def test_nobody_cancels_a_colleagues_job_but_an_administrator_can(caller, repo) -> None:
    job = repo.add(created_by="alice", state=JobState.QUEUED)

    denied = caller.as_(user("bob")).post(f"/jobs/{job.job_id}/cancel")
    allowed = caller.as_(ADMIN).post(f"/jobs/{job.job_id}/cancel")

    assert denied.status_code == 404 and repo.jobs[job.job_id].state is JobState.CANCELLED
    assert allowed.status_code == 200


# ── replaying ────────────────────────────────────────────────────────────────


def test_only_an_administrator_replays_a_failed_job(caller, repo) -> None:
    job = repo.add(created_by="alice", state=JobState.FAILED)

    by_owner = caller.as_(user("alice")).post(f"/jobs/{job.job_id}/replay")
    by_admin = caller.as_(ADMIN).post(f"/jobs/{job.job_id}/replay")

    assert by_owner.status_code in (403, 404) and by_owner.status_code != 202
    assert by_admin.status_code == 202
    assert by_admin.json()["state"] == "PENDING" and by_admin.json()["attempt"] == 2


def test_replaying_a_job_that_did_not_fail_is_a_conflict(caller, repo) -> None:
    job = repo.add(created_by="alice", state=JobState.RUNNING)

    response = caller.as_(ADMIN).post(f"/jobs/{job.job_id}/replay")

    assert response.status_code == 409 and "failed job" in response.json()["detail"]


def test_replay_explains_when_the_uploaded_file_is_no_longer_kept(caller, repo) -> None:
    job = repo.add(created_by="alice", state=JobState.FAILED)
    repo.blob_expired.add(job.job_id)

    response = caller.as_(ADMIN).post(f"/jobs/{job.job_id}/replay")

    assert response.status_code == 409 and "Upload it again" in response.json()["detail"]


# ── failure modes ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "error",
    [
        psycopg.OperationalError("connection refused"),
        psycopg.errors.UndefinedTable("no such table"),
    ],
)
def test_a_database_outage_is_503_with_a_retry_hint_not_a_stack_trace(caller, repo, error) -> None:
    repo.fail_with = error
    client = caller.as_(ADMIN)

    for response in (
        client.get("/jobs"),
        client.post("/jobs", json=BODY),
        client.get(f"/jobs/{uuid.uuid4()}"),
    ):
        assert response.status_code == 503, response.text
        assert response.headers["retry-after"] == "5"
        assert "connection refused" not in response.text and "no such table" not in response.text


def test_an_unexpected_database_error_is_not_disguised_as_unavailability(caller, repo) -> None:
    repo.fail_with = psycopg.errors.SyntaxError("a bug")

    with pytest.raises(psycopg.errors.SyntaxError):
        caller.as_(ADMIN).get("/jobs")


# ── evaluation jobs ──────────────────────────────────────────────────────────


def judge(run_id="nightly", **params):
    return {"type": "eval.judge", "params": {"run_id": run_id, **params}}


def test_an_administrator_queues_an_evaluation_in_the_serial_lane_with_a_deadline(
    caller, repo
) -> None:
    response = caller.as_(ADMIN).post("/jobs", json=judge("nightly", max_results=50))

    assert response.status_code == 202
    body = response.json()
    assert body["type"] == "eval.judge" and body["title"] == "Judge run nightly"
    made = repo.created[0]
    assert made["lane"] == "eval.judge" and made["deadline_seconds"] >= 3600
    assert made["payload"] == {"title": "Judge run nightly", "run_id": "nightly", "max_results": 50}


def test_a_member_cannot_start_an_evaluation_even_though_members_may_create_jobs(
    caller, repo
) -> None:
    response = caller.as_(user("m", "member")).post("/jobs", json=judge())

    assert response.status_code == 403 and repo.created == []


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"run_id": " "},
        {"run_id": "r", "max_results": 5000},
        {"run_id": "r", "tenant_id": "org_b"},
    ],
)
def test_an_evaluation_with_bad_parameters_is_422_and_nothing_is_queued(
    caller, repo, params
) -> None:
    response = caller.as_(ADMIN).post("/jobs", json={"type": "eval.judge", "params": params})

    assert response.status_code == 422 and repo.created == []


def test_a_run_name_in_use_is_409_until_that_job_finishes(caller, repo) -> None:
    client = caller.as_(ADMIN)
    first = client.post("/jobs", json=judge("contested"))
    second = client.post("/jobs", json=judge("contested"))
    repo._replace(repo.jobs[first.json()["job_id"]], state=JobState.COMPLETED)
    third = client.post("/jobs", json=judge("contested"))

    assert first.status_code == 202 and third.status_code == 202
    assert second.status_code == 409 and "already in progress" in second.json()["detail"]
    assert len(repo.created) == 2, "the refused request created nothing"


def test_another_organizations_run_names_do_not_collide_with_mine(caller, repo) -> None:
    caller.as_(ADMIN).post("/jobs", json=judge("shared-name"))

    elsewhere = caller.as_(user("x", "admin", tenant="org_b")).post(
        "/jobs", json=judge("shared-name")
    )

    assert elsewhere.status_code == 202
