"""Regression tests for messaging hardening, resource cleanup, bounded labels, and lane-limit safety."""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aio_pika
import httpx
import psycopg
import pytest
from job_fakes import make_job

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.jobs.envelope import dispatch_body
from ai_engineer_lab.jobs.repository import OutboxRow
from ai_engineer_lab.messaging import dlq, metrics, provisioning, publisher, relay, worker

pytestmark = pytest.mark.unit


def _run(coro):
    return asyncio.run(coro)


def _outbox_row() -> OutboxRow:
    return OutboxRow(
        id=1,
        message_id="m1",
        job_id=str(uuid.uuid4()),
        exchange="jobs",
        routing_key="ingest.fast",
        body=dispatch_body(
            job_id=str(uuid.uuid4()),
            job_type="ingest.document",
            attempt=1,
            correlation_id="c1",
            message_id="m1",
        ),
        headers={"correlation_id": "c1"},
        attempts=0,
    )


def test_dlq_describe_handles_missing_job_id_and_bool_or_float_attempt() -> None:
    future_missing = json.dumps({"schema_version": 2, "attempt": True}).encode()
    assert dlq.describe(future_missing) == (None, None, "unsupported_schema")

    future_float = json.dumps({"schema_version": 2, "job_id": "j1", "attempt": 1.9}).encode()
    assert dlq.describe(future_float) == ("j1", None, "unsupported_schema")

    future_valid = json.dumps({"schema_version": 2, "job_id": "j1", "attempt": 3}).encode()
    assert dlq.describe(future_valid) == ("j1", 3, "unsupported_schema")


def test_dlq_recorder_bounds_metric_label_and_stops_immediately() -> None:
    repo = Mock()
    repo.record_dead_letter.return_value = "stored"
    recorder = dlq.DeadLetterRecorder(repo)
    msg = SimpleNamespace(
        headers={"x-first-death-reason": "unbounded-custom-header"},
        body=json.dumps(
            dispatch_body(
                job_id=str(uuid.uuid4()),
                job_type="ingest.document",
                attempt=1,
                correlation_id=None,
            )
        ).encode(),
        routing_key="ingest.fast",
    )
    _run(recorder.handle(msg))
    assert repo.record_dead_letter.call_args.kwargs["reason"] == "unknown"

    # run() wakes immediately when stop is set during backoff wait
    failing_repo = Mock()
    failing_repo.record_dead_letter.side_effect = RuntimeError("db down")
    failing_recorder = dlq.DeadLetterRecorder(failing_repo)
    bad_msg = SimpleNamespace(
        headers={},
        body=b"{}",
        routing_key="ingest.fast",
        nack=AsyncMock(),
        ack=AsyncMock(),
    )
    stop = asyncio.Event()

    async def exercise() -> None:
        class SingleQueue:
            def iterator(self):
                class _Iter:
                    async def __aenter__(self):
                        async def gen():
                            yield bad_msg

                        return gen()

                    async def __aexit__(self, *args):
                        return False

                return _Iter()

        channel = SimpleNamespace(
            set_qos=AsyncMock(),
            get_queue=AsyncMock(return_value=SingleQueue()),
        )

        async def stop_soon() -> None:
            await asyncio.sleep(0.05)
            stop.set()

        await asyncio.wait_for(
            asyncio.gather(failing_recorder.run(channel, stop), stop_soon()),
            timeout=1.0,
        )

    _run(exercise())
    bad_msg.nack.assert_awaited_once_with(requeue=True)


def test_publisher_resets_channel_on_non_no_route_publish_error_and_close() -> None:
    from pamqp.commands import Basic

    delivery = Basic.Return(
        reply_code=312, reply_text="INTERNAL", exchange="jobs", routing_key="ingest.fast"
    )
    exchange = SimpleNamespace(
        publish=AsyncMock(
            side_effect=aio_pika.exceptions.PublishError(
                SimpleNamespace(delivery=delivery), None  # type: ignore[arg-type]
            )
        )
    )
    channel = SimpleNamespace(
        is_closed=False,
        close=AsyncMock(),
        get_exchange=AsyncMock(return_value=exchange),
    )
    conn = SimpleNamespace(channel=AsyncMock(return_value=channel))
    pub = publisher.JobPublisher(conn)  # type: ignore[arg-type]

    outcome = _run(pub.publish(_outbox_row()))
    assert outcome is publisher.PublishOutcome.UNKNOWN
    assert pub.channel is None

    pub._channel = channel
    pub._exchange = exchange
    _run(pub.close())
    channel.close.assert_awaited_once()
    assert pub.channel is None
    assert pub._exchange is None


def test_relay_try_lead_closes_broken_lock_conn_and_survives_declare_topology_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r = relay.Relay(Settings(), Mock())
    broken_conn = Mock(closed=False)
    broken_conn.execute.side_effect = psycopg.OperationalError("gone")
    r._lock_conn = broken_conn
    fresh_conn = Mock()
    fresh_conn.execute.side_effect = psycopg.OperationalError("still down")
    monkeypatch.setattr(relay.psycopg, "connect", lambda *a, **k: fresh_conn)

    assert r._try_lead() is False
    broken_conn.close.assert_called_once()
    assert r._lock_conn is None

    row1 = _outbox_row()
    row2 = _outbox_row()
    repo = Mock()
    repo.claim_outbox.return_value = [row1, row2]
    r2 = relay.Relay(Settings(), repo)
    pub = SimpleNamespace(
        publish=AsyncMock(
            side_effect=[relay.PublishOutcome.UNROUTABLE, relay.PublishOutcome.CONFIRMED]
        ),
        channel=object(),
    )
    monkeypatch.setattr(
        relay,
        "declare_topology",
        AsyncMock(side_effect=aio_pika.exceptions.AMQPError("boom")),
    )
    assert _run(r2.pump_once(pub)) == 2  # type: ignore[arg-type]
    repo.outbox_failed.assert_called_once()
    repo.mark_published.assert_called_once_with(row2)


def test_worker_uses_queue_name_for_lane_limit_and_avoids_double_release_metric() -> None:
    repo = Mock()
    repo.claim.return_value = None
    w = worker.Worker(Settings(), repo, queues=["q.eval.judge"], concurrency=1)
    msg = SimpleNamespace(
        body=json.dumps(
            dispatch_body(
                job_id=str(uuid.uuid4()),
                job_type="eval.judge",
                attempt=1,
                correlation_id=None,
            )
        ).encode(),
        routing_key="",
        ack=AsyncMock(),
        nack=AsyncMock(),
        reject=AsyncMock(),
    )
    _run(w._process(msg, queue_name="q.eval.judge"))
    assert repo.claim.call_args.kwargs["lane_limit"] == 1

    # _drain() does not increment released when repo.release() returns False
    job = make_job(job_type="eval.judge")
    before = metrics.JOBS_PROCESSED.labels(job_type="eval.judge", outcome="released")._value.get()
    repo.release.return_value = False
    w._running[job.job_id] = SimpleNamespace(job=job, attempt=1)  # type: ignore[assignment]
    _run(w._drain([]))
    after = metrics.JOBS_PROCESSED.labels(job_type="eval.judge", outcome="released")._value.get()
    assert after == before


def test_management_client_supports_context_manager() -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={}))
    with provisioning.ManagementClient("http://broker", "admin", "secret", transport=transport) as client:
        assert client.request("GET", "/overview").status_code == 200
    assert client._http.is_closed
