"""Tests for scripts/verify_apisix_gateway.py using an in-memory httpx transport.

The script itself needs a running Compose stack; these tests make sure each check
reaches the right verdict, so a PASS from the real run means something.
"""

from __future__ import annotations

import hashlib
import threading
import time
import uuid
from collections.abc import Callable, Iterator

import httpx
import pytest
import scripts.verify_apisix_gateway as verify
from ai_engineer_lab.authentication.repository import token_hash

pytestmark = pytest.mark.unit


def make_client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(
        base_url="http://gateway.test",
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    )


# ── credentials ──────────────────────────────────────────────────────────────


def test_cookie_credentials_add_the_csrf_token_only_for_unsafe_methods() -> None:
    auth = verify.Auth(cookie="session-value")

    assert auth.headers("GET") == {"Cookie": "app_session=session-value"}
    post = auth.headers("POST")
    assert post["X-CSRF-Token"] == hashlib.sha256(b"session-value").hexdigest()
    assert "X-CSRF-Token" not in auth.headers("POST", csrf=False)


def test_csrf_derivation_matches_the_app() -> None:
    assert verify.Auth(cookie="abc").headers("POST")["X-CSRF-Token"] == token_hash("abc")


def test_bearer_credentials_and_anonymous() -> None:
    assert verify.Auth(bearer="tok").headers("POST") == {"Authorization": "Bearer tok"}
    assert verify.Auth().headers() == {}
    assert verify.Auth().present is False


# ── unauthenticated checks ───────────────────────────────────────────────────


def test_gateway_check_fails_clearly_when_unreachable() -> None:
    def refuse(request):
        raise httpx.ConnectError("refused")

    result = verify.check_gateway_serves_the_api(make_client(refuse))

    assert result.status == "FAIL"
    assert "Is the stack up" in result.detail


def test_run_checks_stops_after_the_first_failure_when_there_is_no_gateway() -> None:
    def refuse(request):
        raise httpx.ConnectError("refused")

    results = verify.run_checks(make_client(refuse), verify.Auth(), failover=False, skip_chat=True)

    assert [r.status for r in results] == ["FAIL"]


@pytest.mark.parametrize(("status", "expected"), [(404, "PASS"), (200, "FAIL")])
def test_livez_must_not_be_public(status, expected) -> None:
    client = make_client(lambda request: httpx.Response(status))
    assert verify.check_livez_is_not_public(client).status == expected


@pytest.mark.parametrize(("status", "expected"), [(404, "PASS"), (200, "FAIL")])
def test_replica_metrics_must_not_be_public(status, expected) -> None:
    client = make_client(lambda request: httpx.Response(status))
    assert verify.check_replica_metrics_are_not_public(client).status == expected


def _request_id_handler(*, sanitize: bool = True, issue: bool = True):
    def handler(request: httpx.Request) -> httpx.Response:
        inbound = request.headers.get("x-request-id")
        if inbound and (not sanitize or inbound.replace("-", "").isalnum()):
            value = inbound
        elif issue:
            value = str(uuid.uuid4())
        else:
            return httpx.Response(200)
        return httpx.Response(200, headers={"x-request-id": value})

    return handler


def test_request_id_check_passes_for_a_well_behaved_api() -> None:
    assert verify.check_request_ids(make_client(_request_id_handler())).status == "PASS"


def test_request_id_check_fails_when_hostile_ids_are_reflected() -> None:
    result = verify.check_request_ids(make_client(_request_id_handler(sanitize=False)))
    assert result.status == "FAIL"
    assert "unsafe" in result.detail


def test_request_id_check_fails_when_nothing_is_issued() -> None:
    result = verify.check_request_ids(make_client(_request_id_handler(issue=False)))
    assert result.status == "FAIL"


def _served_by(sequence: list[str | None]):
    remaining = iter(sequence)

    def handler(request: httpx.Request) -> httpx.Response:
        replica = next(remaining)
        headers = {"x-served-by": replica} if replica else {}
        return httpx.Response(200, headers=headers)

    return handler


def test_round_robin_passes_when_replicas_alternate() -> None:
    client = make_client(_served_by(["api", "api-2"] * 5))
    result = verify.check_round_robin(client, requests=10, interval=0)
    assert result.status == "PASS"


def test_round_robin_fails_when_a_single_replica_answers() -> None:
    client = make_client(_served_by(["api"] * 6))
    result = verify.check_round_robin(client, requests=6, interval=0)
    assert result.status == "FAIL"
    assert "only one replica" in result.detail


def test_round_robin_fails_on_a_lopsided_split() -> None:
    client = make_client(_served_by(["api"] * 9 + ["api-2"]))
    assert verify.check_round_robin(client, requests=10, interval=0).status == "FAIL"


def test_round_robin_explains_a_missing_replica_header() -> None:
    client = make_client(_served_by([None]))
    result = verify.check_round_robin(client, requests=1, interval=0)
    assert result.status == "FAIL"
    assert "API_INSTANCE_NAME" in result.detail


def _limited_after(allowed: int, *, json_body: bool = True, message: str = "Too many requests."):
    lock = threading.Lock()
    seen = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal seen
        with lock:
            seen += 1
            over = seen > allowed
        if not over:
            return httpx.Response(200)
        if json_body:
            return httpx.Response(429, json={"error_msg": message})
        return httpx.Response(429, text="<html>429</html>")

    return handler


def test_burst_check_passes_when_the_excess_gets_a_readable_429() -> None:
    result = verify.check_burst_is_limited_with_a_readable_429(
        make_client(_limited_after(6)), burst=20
    )
    assert result.status == "PASS"
    assert "14/20" in result.detail


def test_burst_check_fails_without_any_limit() -> None:
    result = verify.check_burst_is_limited_with_a_readable_429(
        make_client(_limited_after(10**6)), burst=10
    )
    assert result.status == "FAIL"


def test_burst_check_fails_when_the_429_is_not_json() -> None:
    client = make_client(_limited_after(2, json_body=False))
    assert verify.check_burst_is_limited_with_a_readable_429(client, burst=8).status == "FAIL"


def test_burst_check_fails_when_the_message_is_double_encoded_json() -> None:
    # What a live gateway returned when rejected_msg in apisix.yaml was itself a JSON string.
    client = make_client(
        _limited_after(2, message='{"detail":"Too many requests. Please slow down."}')
    )
    result = verify.check_burst_is_limited_with_a_readable_429(client, burst=8)
    assert result.status == "FAIL"
    assert "double-encoded" in result.detail


def _static_sse(body: str):
    return lambda request: httpx.Response(
        200, content=body.encode(), headers={"content-type": "text/event-stream"}
    )


def _stream_check(body: str):
    return verify.check_sse_streams_incrementally(
        make_client(_static_sse(body)), verify.Auth(cookie="session")
    )


def test_streaming_check_fails_when_the_chat_ends_with_an_error_event() -> None:
    result = _stream_check(
        'event: error\ndata: {"message": "Cannot set a deleted experiment \'api-chat\'"}\n\n'
    )
    assert result.status == "FAIL"
    assert "deleted experiment" in result.detail


def test_streaming_check_fails_when_the_stream_has_no_events_at_all() -> None:
    # What a server-side crash after the response headers looks like to the client.
    result = _stream_check("")
    assert result.status == "FAIL"
    assert "no events" in result.detail


def test_streaming_check_is_skipped_not_failed_for_a_blocked_prompt() -> None:
    result = _stream_check('event: blocked\ndata: {"reason": "prompt_injection"}\n\n')
    assert result.status == "SKIP"
    assert "blocked" in result.detail


# ── authenticated checks ─────────────────────────────────────────────────────


def test_authenticated_checks_skip_without_credentials() -> None:
    client = make_client(lambda request: httpx.Response(500))
    anonymous = verify.Auth()

    assert verify.check_spoofed_user_id_is_ignored(client, anonymous).status == "SKIP"
    assert verify.check_csrf_survives_the_gateway(client, anonymous).status == "SKIP"
    assert verify.check_sse_streams_incrementally(client, anonymous).status == "SKIP"
    assert verify.check_upload_limits(client, anonymous).status == "SKIP"


def test_csrf_check_needs_a_cookie_not_a_bearer_token() -> None:
    client = make_client(lambda request: httpx.Response(500))
    assert verify.check_csrf_survives_the_gateway(client, verify.Auth(bearer="t")).status == "SKIP"


def test_csrf_check_passes_when_the_app_refuses_a_missing_token() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403 if "x-csrf-token" not in request.headers else 200)

    result = verify.check_csrf_survives_the_gateway(make_client(handler), verify.Auth(cookie="c"))
    assert result.status == "PASS"


def test_csrf_check_fails_when_the_token_is_not_enforced() -> None:
    result = verify.check_csrf_survives_the_gateway(
        make_client(lambda request: httpx.Response(200)), verify.Auth(cookie="c")
    )
    assert result.status == "FAIL"


def _identity_handler(*, honours_header: bool):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/auth/me":
            return httpx.Response(200, json={"workos_id": "user_1"})
        spoofed = request.headers.get("x-user-id")
        caller = spoofed if honours_header and spoofed else "user_1"
        wanted = path.rsplit("/", 1)[-1]
        return httpx.Response(200 if wanted == caller else 404)

    return handler


def test_spoof_check_passes_when_identity_comes_from_the_session() -> None:
    client = make_client(_identity_handler(honours_header=False))
    assert verify.check_spoofed_user_id_is_ignored(client, verify.Auth(cookie="c")).status == "PASS"


def test_spoof_check_fails_when_the_header_changes_identity() -> None:
    client = make_client(_identity_handler(honours_header=True))
    assert verify.check_spoofed_user_id_is_ignored(client, verify.Auth(cookie="c")).status == "FAIL"


class TimedStream(httpx.SyncByteStream):
    """Yields lines with a pause between them, like a streaming server."""

    def __init__(self, lines: list[bytes], pause: float) -> None:
        self.lines = lines
        self.pause = pause

    def __iter__(self) -> Iterator[bytes]:
        for line in self.lines:
            yield line
            time.sleep(self.pause)


def _sse(token_count: int, pause: float):
    lines = [b"event: ttft\ndata: {}\n\n"]
    lines += [b"event: token\ndata: {}\n\n" for _ in range(token_count)]
    lines.append(b"event: done\ndata: {}\n\n")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=TimedStream(lines, pause),
        )

    return handler


def test_sse_check_passes_when_tokens_arrive_over_time() -> None:
    result = verify.check_sse_streams_incrementally(
        make_client(_sse(5, 0.1)), verify.Auth(bearer="t")
    )
    assert result.status == "PASS"


def test_sse_check_fails_when_everything_arrives_at_once() -> None:
    result = verify.check_sse_streams_incrementally(
        make_client(_sse(5, 0)), verify.Auth(bearer="t")
    )
    assert result.status == "FAIL"
    assert "buffered" in result.detail


def test_sse_check_skips_when_the_answer_is_too_short_to_judge() -> None:
    result = verify.check_sse_streams_incrementally(
        make_client(_sse(2, 0.05)), verify.Auth(bearer="t")
    )
    assert result.status == "SKIP"


def test_sse_check_reports_an_error_response() -> None:
    client = make_client(lambda request: httpx.Response(401, json={"detail": "login required"}))
    result = verify.check_sse_streams_incrementally(client, verify.Auth(bearer="t"))
    assert result.status == "FAIL"
    assert "login required" in result.detail


def _upload_handler(monkeypatch, *, app_limit_enforced=True, gateway_limit_enforced=True):
    # Use kilobytes instead of mebibytes so the test stays small and fast.
    monkeypatch.setattr(verify, "MIB", 1024)

    def handler(request: httpx.Request) -> httpx.Response:
        size = int(request.headers["content-length"])
        if gateway_limit_enforced and size > verify.GATEWAY_UPLOAD_LIMIT_MIB * 1024:
            return httpx.Response(413, text="<html>413</html>")
        if app_limit_enforced and size > verify.APP_UPLOAD_LIMIT_MIB * 1024:
            return httpx.Response(413, json={"detail": "Document exceeds the 20-MiB upload limit."})
        return httpx.Response(201, json={})

    return make_client(handler)


def test_upload_check_passes_when_each_layer_refuses_its_own_limit(monkeypatch) -> None:
    client = _upload_handler(monkeypatch)
    assert verify.check_upload_limits(client, verify.Auth(bearer="t")).status == "PASS"


def test_upload_check_fails_when_the_gateway_refuses_before_the_app(monkeypatch) -> None:
    client = _upload_handler(monkeypatch, app_limit_enforced=False)
    # The app never gets to answer: a 21 MiB upload is accepted, not refused.
    assert verify.check_upload_limits(client, verify.Auth(bearer="t")).status == "FAIL"


def test_upload_check_fails_when_the_gateway_has_no_limit(monkeypatch) -> None:
    client = _upload_handler(monkeypatch, gateway_limit_enforced=False)
    assert verify.check_upload_limits(client, verify.Auth(bearer="t")).status == "FAIL"


def test_upload_check_treats_a_closed_connection_as_a_refusal(monkeypatch) -> None:
    monkeypatch.setattr(verify, "MIB", 1024)

    def handler(request: httpx.Request) -> httpx.Response:
        size = int(request.headers["content-length"])
        if size > verify.GATEWAY_UPLOAD_LIMIT_MIB * 1024:
            raise httpx.WriteError("connection closed")
        return httpx.Response(413, json={"detail": "Document exceeds the 20-MiB upload limit."})

    result = verify.check_upload_limits(make_client(handler), verify.Auth(bearer="t"))
    assert result.status == "PASS"


# ── failover ─────────────────────────────────────────────────────────────────


def test_failover_passes_when_one_replica_keeps_answering() -> None:
    client = make_client(lambda request: httpx.Response(200, headers={"x-served-by": "api"}))
    prompts: list[str] = []

    result = verify.check_failover(client, ask=lambda text: prompts.append(text) or "", interval=0)

    assert result.status == "PASS"
    assert "stop api-2" in prompts[0]
    assert "start api-2" in prompts[1]


def test_failover_fails_when_both_replicas_still_answer() -> None:
    replicas = iter(["api", "api-2"] * 20)
    client = make_client(
        lambda request: httpx.Response(200, headers={"x-served-by": next(replicas)})
    )

    result = verify.check_failover(client, ask=lambda text: "", interval=0)

    assert result.status == "FAIL"


def test_failover_fails_when_the_gateway_never_recovers() -> None:
    client = make_client(lambda request: httpx.Response(502))
    result = verify.check_failover(client, ask=lambda text: "", attempts=3, interval=0)
    assert result.status == "FAIL"


def test_main_exit_status_reflects_failures(monkeypatch) -> None:
    monkeypatch.setattr(
        verify, "run_checks", lambda *a, **k: [verify.passed("a"), verify.failed("b", "broken")]
    )
    assert verify.main(["--base-url", "http://gateway.test"]) == 1

    monkeypatch.setattr(
        verify, "run_checks", lambda *a, **k: [verify.passed("a"), verify.skipped("b", "no creds")]
    )
    assert verify.main(["--base-url", "http://gateway.test"]) == 0


# ── background jobs ──────────────────────────────────────────────────────────

JOB_ID = "11111111-1111-1111-1111-111111111111"
DOCUMENT_ID = "d" * 32


def _job(state: str, **extra) -> dict:
    return {"job_id": JOB_ID, "state": state, "error": None, "result": None, **extra}


class JobGateway:
    """A stand-in gateway + API for the async-upload check: scripted job states, and a record of every call."""

    def __init__(
        self, *, states, post_status=202, location=f"/jobs/{JOB_ID}", applied="respond-async"
    ):
        self.states = list(states)
        self.post_status, self.location, self.applied = post_status, location, applied
        self.calls: list[tuple[str, str]] = []
        self.bodies: list[bytes] = []
        self.delete_status = 204

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path == "/rag/documents":
            self.bodies.append(request.content)
            assert request.headers["prefer"] == "respond-async"
            if self.post_status == 201:
                return httpx.Response(201, json={"document_id": DOCUMENT_ID})
            if self.post_status != 202:
                return httpx.Response(self.post_status, json={"detail": "refused"})
            headers = {"Location": self.location}
            if self.applied:
                headers["Preference-Applied"] = self.applied
            return httpx.Response(202, json=_job("PENDING"), headers=headers)
        if request.method == "GET" and request.url.path == f"/jobs/{JOB_ID}":
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            return httpx.Response(200, json=state)
        if request.method == "POST" and request.url.path.endswith("/cancel"):
            return httpx.Response(200, json=_job("CANCELLED"))
        if request.method == "DELETE":
            return httpx.Response(self.delete_status)
        return httpx.Response(404)


@pytest.fixture
def no_real_waiting(monkeypatch):
    """The job checks poll once a second; these tests do not need to wait for that."""
    monkeypatch.setattr(verify.time, "sleep", lambda seconds: None)


def _done(**kw):
    return _job("COMPLETED", result={"document_id": DOCUMENT_ID}, **kw)


@pytest.mark.usefixtures("no_real_waiting")
def test_async_upload_check_passes_when_a_worker_indexes_it_and_the_test_document_is_removed() -> (
    None
):
    gateway = JobGateway(states=[_job("QUEUED"), _job("RUNNING"), _done()])

    result = verify.check_async_upload(make_client(gateway.handler), verify.Auth(bearer="t"))

    assert result.status == "PASS", result.detail
    assert ("DELETE", f"/rag/documents/{DOCUMENT_ID}") in gateway.calls
    assert b"gateway-check.docx" in gateway.bodies[0]


@pytest.mark.usefixtures("no_real_waiting")
def test_every_run_uploads_different_content_so_it_can_never_replace_a_real_document() -> None:
    first, second = JobGateway(states=[_done()]), JobGateway(states=[_done()])

    verify.check_async_upload(make_client(first.handler), verify.Auth(bearer="t"))
    verify.check_async_upload(make_client(second.handler), verify.Auth(bearer="t"))

    assert first.bodies[0] != second.bodies[0]


@pytest.mark.usefixtures("no_real_waiting")
def test_async_upload_check_is_skipped_not_failed_when_jobs_are_off_and_cleans_up() -> None:
    gateway = JobGateway(states=[_done()], post_status=201)

    result = verify.check_async_upload(make_client(gateway.handler), verify.Auth(bearer="t"))

    assert result.status == "SKIP" and "synchronously" in result.detail
    assert ("DELETE", f"/rag/documents/{DOCUMENT_ID}") in gateway.calls


@pytest.mark.parametrize(
    ("kwargs", "words"),
    [
        ({"location": ""}, "Location"),
        ({"location": "/jobs/not-a-uuid"}, "Location"),
        ({"applied": ""}, "Preference-Applied"),
        ({"post_status": 422}, "refused"),
    ],
)
@pytest.mark.usefixtures("no_real_waiting")
def test_async_upload_check_fails_when_the_gateway_mangles_or_the_app_refuses(
    kwargs, words
) -> None:
    gateway = JobGateway(states=[_done()], **kwargs)

    result = verify.check_async_upload(make_client(gateway.handler), verify.Auth(bearer="t"))

    assert result.status == "FAIL" and words in result.detail


@pytest.mark.usefixtures("no_real_waiting")
def test_async_upload_check_reports_a_job_the_worker_failed() -> None:
    failed_job = _job("FAILED", error={"message": "Could not reach MLflow."})
    gateway = JobGateway(states=[_job("RUNNING"), failed_job])

    result = verify.check_async_upload(make_client(gateway.handler), verify.Auth(bearer="t"))

    assert result.status == "FAIL" and "Could not reach MLflow." in result.detail


@pytest.mark.usefixtures("no_real_waiting")
def test_a_job_that_never_starts_fails_the_check_and_is_cancelled_rather_than_left_queued(
    monkeypatch,
) -> None:
    monkeypatch.setattr(verify, "ASYNC_JOB_TIMEOUT_SECONDS", 0.0)
    gateway = JobGateway(states=[_job("QUEUED")])

    result = verify.check_async_upload(make_client(gateway.handler), verify.Auth(bearer="t"))

    assert result.status == "FAIL" and "relay and a worker" in result.detail
    assert ("POST", f"/jobs/{JOB_ID}/cancel") in gateway.calls


@pytest.mark.usefixtures("no_real_waiting")
def test_a_test_document_that_cannot_be_removed_is_a_failure_with_instructions() -> None:
    gateway = JobGateway(states=[_done()])
    gateway.delete_status = 500

    result = verify.check_async_upload(make_client(gateway.handler), verify.Auth(bearer="t"))

    assert result.status == "FAIL" and "gateway-check.docx" in result.detail


def test_job_checks_are_skipped_without_credentials() -> None:
    client = make_client(lambda request: httpx.Response(500))
    anonymous = verify.Auth()

    assert verify.check_async_upload(client, anonymous).status == "SKIP"
    assert verify.check_job_polling_survives_the_gateway(client, anonymous).status == "SKIP"


def _polling_gateway(*, etag='W/"a"', second=304, second_body=b"", changes=0):
    state = {"calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"] += 1
        if "if-none-match" not in request.headers:
            headers = {"ETag": etag} if etag else {}
            return httpx.Response(200, json=[], headers=headers)
        if state["calls"] <= 2 * changes:  # the list changed between the two calls
            return httpx.Response(200, json=[], headers={"ETag": etag})
        return httpx.Response(second, content=second_body)

    return make_client(handler)


def test_polling_check_passes_when_a_conditional_poll_is_a_bodiless_304() -> None:
    result = verify.check_job_polling_survives_the_gateway(
        _polling_gateway(), verify.Auth(bearer="t")
    )

    assert result.status == "PASS"


def test_polling_check_tries_again_when_the_list_changed_in_between() -> None:
    gateway = _polling_gateway(changes=1)

    assert (
        verify.check_job_polling_survives_the_gateway(gateway, verify.Auth(bearer="t")).status
        == "PASS"
    )


@pytest.mark.parametrize(
    ("gateway", "words"),
    [
        (_polling_gateway(etag=None), "ETag"),
        (_polling_gateway(second=200), "never answered with a 304"),
        (_polling_gateway(second_body=b"x"), "carried a body"),
    ],
)
def test_polling_check_fails_when_the_gateway_breaks_conditional_requests(gateway, words) -> None:
    result = verify.check_job_polling_survives_the_gateway(gateway, verify.Auth(bearer="t"))

    assert result.status == "FAIL" and words in result.detail


def test_polling_check_is_skipped_when_jobs_are_not_enabled() -> None:
    client = make_client(lambda request: httpx.Response(503, json={"detail": "not enabled"}))

    assert (
        verify.check_job_polling_survives_the_gateway(client, verify.Auth(bearer="t")).status
        == "SKIP"
    )
