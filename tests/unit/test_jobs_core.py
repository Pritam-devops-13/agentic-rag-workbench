"""The pure parts of the async-jobs core: states, errors, backoff, envelope, lanes, migrations."""

from __future__ import annotations

import json

import httpx
import pytest
from openai import APIConnectionError, InternalServerError, RateLimitError

from ai_engineer_lab.clients.provider_limits import (
    ProviderBusy,
    ProviderHTTPError,
    ProviderUnreachable,
)
from ai_engineer_lab.jobs import migrations
from ai_engineer_lab.jobs.backoff import retry_delay
from ai_engineer_lab.jobs.envelope import (
    MalformedMessage,
    UnsupportedSchema,
    dispatch_body,
    parse_dispatch,
)
from ai_engineer_lab.jobs.errors import (
    ErrorClass,
    JobError,
    PermanentError,
    TransientError,
    classify,
    spends_attempt,
)
from ai_engineer_lab.jobs.lanes import Lane, ingest_lane, queue_name
from ai_engineer_lab.jobs.states import (
    ACTIVE_STATES,
    CLAIMABLE_STATES,
    TERMINAL_STATES,
    TRANSITIONS,
    JobState,
    can_transition,
)

pytestmark = pytest.mark.unit


# ── states ───────────────────────────────────────────────────────────────────


def test_every_state_has_a_transition_entry() -> None:
    assert set(TRANSITIONS) == set(JobState)


def test_completed_and_cancelled_are_final() -> None:
    for state in TERMINAL_STATES:
        assert TRANSITIONS[state] == frozenset()


def test_failed_can_only_go_back_through_a_replay() -> None:
    assert TRANSITIONS[JobState.FAILED] == {JobState.PENDING}


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("PENDING", "QUEUED"),
        ("PENDING", "RUNNING"),  # a worker may beat the relay's own confirmation
        ("QUEUED", "RUNNING"),
        ("RUNNING", "COMPLETED"),
        ("RUNNING", "RETRY_WAIT"),
        ("RETRY_WAIT", "QUEUED"),
        ("RETRY_WAIT", "RUNNING"),
        ("FAILED", "PENDING"),
    ],
)
def test_legal_moves(old, new) -> None:
    assert can_transition(old, new)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("COMPLETED", "RUNNING"),
        ("COMPLETED", "FAILED"),
        ("CANCELLED", "PENDING"),
        ("PENDING", "COMPLETED"),
        ("QUEUED", "COMPLETED"),
        ("FAILED", "RUNNING"),
        ("RUNNING", "QUEUED"),
        ("RUNNING", "PENDING"),
    ],
)
def test_illegal_moves(old, new) -> None:
    assert not can_transition(old, new)


def test_a_job_is_claimable_exactly_while_it_waits_for_a_worker() -> None:
    assert set(CLAIMABLE_STATES) == {JobState.PENDING, JobState.QUEUED, JobState.RETRY_WAIT}
    assert set(ACTIVE_STATES) == {*CLAIMABLE_STATES, JobState.RUNNING}
    for state in CLAIMABLE_STATES:
        assert can_transition(state, JobState.RUNNING)


# ── migrations ───────────────────────────────────────────────────────────────


def test_the_database_trigger_allows_exactly_the_python_transitions() -> None:
    sql = migrations.MIGRATIONS[0].sql
    for old, targets in TRANSITIONS.items():
        for new in targets:
            assert f"('{old.value}','{new.value}')" in sql
    assert sql.count("('COMPLETED',") == 0 and sql.count("('CANCELLED',") == 0


def test_every_table_is_prefixed_so_it_cannot_collide_with_mlflows_own() -> None:
    sql = "".join(m.sql for m in migrations.MIGRATIONS)
    import re

    created = re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", sql)
    assert created and all(name.startswith("async_") for name in created)
    assert "jobs" not in created  # MLflow already owns public.jobs in the shared database


def test_migrations_are_numbered_consecutively_and_checksummed() -> None:
    versions = [m.version for m in migrations.MIGRATIONS]
    assert versions == list(range(1, len(versions) + 1))
    assert len({m.checksum for m in migrations.MIGRATIONS}) == len(versions)


def test_advisory_lock_ids_do_not_collide_with_the_ones_already_in_use() -> None:
    taken = {714028691, 714028692, 714028693, 714028694}
    assert not taken & {migrations.MIGRATION_LOCK_ID, migrations.RECONCILER_LOCK_ID}
    assert migrations.MIGRATION_LOCK_ID != migrations.RECONCILER_LOCK_ID


# ── backoff ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("failures", [1, 2, 3, 4, 6, 10])
def test_the_delay_stays_between_half_and_all_of_the_nominal_delay(failures) -> None:
    nominal = min(300.0, 5.0 * 2 ** (failures - 1))
    low = retry_delay(failures, rng=lambda: 0.0)
    high = retry_delay(failures, rng=lambda: 1.0)

    assert low == pytest.approx(nominal / 2)
    assert high == pytest.approx(nominal)


def test_the_delay_grows_and_is_capped() -> None:
    delays = [retry_delay(n, rng=lambda: 1.0) for n in range(1, 12)]

    assert delays == sorted(delays)
    assert max(delays) == 300.0


def test_jitter_spreads_retries_out() -> None:
    samples = {round(retry_delay(3), 3) for _ in range(50)}

    assert len(samples) > 20  # not a thundering herd at one instant


def test_a_servers_retry_after_is_honoured_but_bounded() -> None:
    assert retry_delay(1, rng=lambda: 0.0, retry_after=60) == 60
    assert retry_delay(1, rng=lambda: 0.0, retry_after=10_000) == 300  # never longer than the cap


# ── errors ───────────────────────────────────────────────────────────────────


def test_a_permanent_error_never_exposes_its_detail_to_clients() -> None:
    error = PermanentError(
        "document_unreadable", "The file is damaged.", detail="/srv/secret/path.pdf: bad xref"
    )

    assert error.error_class is ErrorClass.PERMANENT
    assert "secret" not in error.safe_message


def test_classification() -> None:
    import psycopg

    from ai_engineer_lab.rag.documents import DocumentExtractionError
    from ai_engineer_lab.tracking.workspaces import ExperimentUnavailableError

    assert classify(psycopg.OperationalError("down")).code == "database_unavailable"
    assert classify(TimeoutError()).error_class is ErrorClass.TRANSIENT
    assert classify(ConnectionResetError()).code == "io_error"
    assert classify(DocumentExtractionError("not a pdf")).error_class is ErrorClass.PERMANENT
    unavailable = classify(ExperimentUnavailableError("experiment 'x' is deleted"))
    assert (
        unavailable.error_class is ErrorClass.PERMANENT
        and "deleted" not in unavailable.safe_message
    )
    assert classify(ValueError("bad")).error_class is ErrorClass.PERMANENT
    unknown = classify(RuntimeError("???"))
    assert unknown.error_class is ErrorClass.TRANSIENT and unknown.code == "unexpected"


def test_an_existing_job_error_is_kept_as_it_is() -> None:
    original = TransientError("slow", "Try later.", retry_after=30)

    assert classify(original) is original
    assert isinstance(original, JobError)


# ── a model that is busy, or not answering ───────────────────────────────────

_REQUEST = httpx.Request("POST", "http://gateway/chat/completions")


def _response(status: int, **headers: str) -> httpx.Response:
    return httpx.Response(status, headers=headers, request=_REQUEST)


@pytest.mark.parametrize(
    ("raised", "retry_after"),
    [
        (ProviderBusy("Haiku_model", "rpm", 17), 17),  # this application's own figure for the model
        (RateLimitError("slow", response=_response(429, **{"retry-after": "7"}), body=None), 7),
        (ProviderHTTPError(429, "", "12"), 12),  # the passthrough routes (web search)
        (ProviderHTTPError(500, "rate limit exceeded"), 10),  # a gateway that wraps a 429 in a 5xx
    ],
)
def test_a_busy_model_is_a_transient_error_that_keeps_its_retry_after_and_costs_no_attempt(
    raised, retry_after
) -> None:
    error = classify(raised)

    assert error.error_class is ErrorClass.TRANSIENT and error.code == "provider_busy"
    assert error.retry_after == retry_after
    assert error.spends_attempt is False
    assert "Haiku_model" not in error.safe_message  # shown to the person who started the job


@pytest.mark.parametrize(
    "raised",
    [
        ProviderUnreachable("no answer"),
        InternalServerError("boom", response=_response(503), body=None),
        APIConnectionError(request=_REQUEST),
    ],
)
def test_a_model_that_is_not_answering_is_transient_and_does_spend_an_attempt(raised) -> None:
    error = classify(raised)

    assert error.error_class is ErrorClass.TRANSIENT and error.code == "provider_unavailable"
    assert error.retry_after is not None
    # it could be a model that is simply wrong or gone: do not wait forever
    assert error.spends_attempt is True


def test_every_other_error_still_spends_an_attempt() -> None:
    for raised in (RuntimeError("?"), TimeoutError(), ConnectionResetError()):
        assert classify(raised).spends_attempt is True
    assert TransientError("x", "y").spends_attempt is True


@pytest.mark.parametrize(
    ("attempt", "failures", "free_retries", "counted"),
    [
        (1, 0, 30, False),
        (30, 0, 30, False),  # 29 free retries used
        (31, 0, 30, True),  # 30 used: the next one counts
        (31, 1, 30, False),  # one retry in between was a counted failure, so only 29 were free
        (1, 0, 0, True),  # off
    ],
)
def test_a_busy_model_is_let_off_only_a_bounded_number_of_times(
    attempt, failures, free_retries, counted
) -> None:
    busy = classify(ProviderBusy("m", "rpm", 5))

    assert (
        spends_attempt(busy, attempt=attempt, failures=failures, free_retries=free_retries)
        is counted
    )


def test_an_error_that_always_spends_an_attempt_does_so_whatever_the_count() -> None:
    assert spends_attempt(TransientError("x", "y"), attempt=1, failures=0, free_retries=30) is True


# ── envelope ─────────────────────────────────────────────────────────────────


def _body(**overrides) -> bytes:
    body = dispatch_body(
        job_id="11111111-1111-1111-1111-111111111111",
        job_type="ingest.document",
        attempt=2,
        correlation_id="req-1",
    )
    body.update(overrides)
    return json.dumps(body).encode()


def test_a_dispatch_message_round_trips() -> None:
    message = parse_dispatch(_body())

    assert (message.job_type, message.attempt, message.correlation_id) == (
        "ingest.document",
        2,
        "req-1",
    )
    assert message.schema_version == 1 and message.message_id


def test_the_message_names_the_job_and_nothing_else_of_substance() -> None:
    assert set(json.loads(_body())) == {
        "schema_version", "message_id", "job_id", "job_type", "attempt", "correlation_id", "enqueued_at",
    }  # fmt: skip


def test_unknown_fields_are_ignored_so_newer_senders_keep_working() -> None:
    assert parse_dispatch(_body(priority="high", extra={"a": 1})).attempt == 2


def test_a_newer_major_version_is_refused_not_guessed() -> None:
    with pytest.raises(UnsupportedSchema) as refused:
        parse_dispatch(_body(schema_version=2))

    assert refused.value.version == 2


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[1, 2]",
        b'{"job_id": "x"}',
        b'{"job_id": "x", "job_type": "t", "attempt": 0, "message_id": "m"}',
        b"",
    ],
)
def test_garbage_is_malformed(body) -> None:
    with pytest.raises(MalformedMessage):
        parse_dispatch(body)


# ── lanes ────────────────────────────────────────────────────────────────────


def test_small_files_take_the_fast_lane() -> None:
    assert ingest_lane(1024, 1_048_576) is Lane.INGEST_FAST
    assert ingest_lane(1_048_576, 1_048_576) is Lane.INGEST_FAST
    assert ingest_lane(1_048_577, 1_048_576) is Lane.INGEST_BULK


def test_a_lane_is_its_routing_key_and_its_queue_name() -> None:
    assert {queue_name(lane) for lane in Lane} == {"q.ingest.fast", "q.ingest.bulk", "q.eval.judge"}
