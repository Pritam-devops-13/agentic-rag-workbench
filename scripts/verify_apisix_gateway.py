"""Verify the APISIX gateway against a running Compose stack.

Start the stack first (needs Docker Desktop's WSL integration):

    docker compose -f docker/docker-compose.mlflow.yml --env-file .env up -d --build

Then, from the repository root:

    python scripts/verify_apisix_gateway.py

Checks that need a signed-in user (SSE streaming, CSRF through the gateway, upload
limits, header spoofing, background jobs) are skipped unless you pass credentials. Copy the value of
the ``app_session`` cookie from your browser (DevTools > Application > Cookies for
localhost) and pass it with ``--session-cookie``, or pass a WorkOS access token with
``--bearer``:

    python scripts/verify_apisix_gateway.py --session-cookie <value>

The failover check needs you to stop and start a replica, so it is opt-in:

    python scripts/verify_apisix_gateway.py --failover

The background-job checks need the messaging overlay (docker/docker-compose.messaging.yml) to
run a job; without it they SKIP. The async-upload check really indexes one small document, named
``gateway-check.docx`` and containing a random marker so that it can never collide with yours, and
deletes it again before it reports.

Exit status is 1 if any check FAILS (skips do not fail the run).
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
import time
import uuid
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import httpx

UUID_PATTERN = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
COMPOSE = "docker compose -f docker/docker-compose.mlflow.yml --env-file .env"
MIB = 1024 * 1024
# The app's own upload limit (RAG_MAX_FILE_BYTES) and the gateway's, in MiB.
APP_UPLOAD_LIMIT_MIB = 20
GATEWAY_UPLOAD_LIMIT_MIB = 22
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
# How long a one-paragraph document may take to be accepted, queued, indexed and reported.
ASYNC_JOB_TIMEOUT_SECONDS = 90.0
HEALTH_PATH = "/health"
CREDS_REQUIRED = "needs --session-cookie or --bearer"


@dataclass
class Result:
    name: str
    status: str  # PASS | FAIL | SKIP
    detail: str = ""


@dataclass(frozen=True)
class Auth:
    """Credentials in the two forms the API accepts."""

    cookie: str | None = None
    bearer: str | None = None

    @property
    def present(self) -> bool:
        return bool(self.cookie or self.bearer)

    def headers(self, method: str = "GET", *, csrf: bool = True) -> dict[str, str]:
        if self.bearer:
            return {"Authorization": f"Bearer {self.bearer}"}
        if self.cookie:
            headers = {"Cookie": f"app_session={self.cookie}"}
            if csrf and method.upper() not in {"GET", "HEAD", "OPTIONS"}:
                # Same derivation as ai_engineer_lab.authentication.repository.token_hash.
                headers["X-CSRF-Token"] = hashlib.sha256(self.cookie.encode()).hexdigest()
            return headers
        return {}


def passed(name: str, detail: str = "") -> Result:
    return Result(name, "PASS", detail)


def failed(name: str, detail: str) -> Result:
    return Result(name, "FAIL", detail)


def skipped(name: str, detail: str) -> Result:
    return Result(name, "SKIP", detail)


def _error_text(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"HTTP {response.status_code} (non-JSON body)"
    if isinstance(body, dict) and "detail" in body:
        return f"HTTP {response.status_code}: {body['detail']}"
    return f"HTTP {response.status_code}"


# ── checks that need no credentials ──────────────────────────────────────────


def check_gateway_serves_the_api(client: httpx.Client) -> Result:
    name = "gateway proxies the API"
    try:
        response = client.get(HEALTH_PATH)
    except httpx.HTTPError as exc:
        return failed(name, f"cannot reach the gateway: {exc}. Is the stack up?")
    if response.status_code != 200:
        return failed(name, _error_text(response))
    return passed(name, f"{HEALTH_PATH} -> 200 via {response.headers.get('x-served-by', '?')}")


def check_livez_is_not_public(client: httpx.Client) -> Result:
    name = "/livez is not exposed publicly"
    response = client.get("/livez")
    if response.status_code != 404:
        return failed(name, f"expected 404 at the gateway, got {response.status_code}")
    return passed(name)


def check_replica_metrics_are_not_public(client: httpx.Client) -> Result:
    name = "/metrics (replica metrics) is not exposed publicly"
    response = client.get("/metrics")
    if response.status_code != 404:
        return failed(
            name,
            f"expected 404 at the gateway, got {response.status_code}: the replicas serve"
            " /metrics without authentication, so it must not be reachable here",
        )
    return passed(name)


def check_request_ids(client: httpx.Client) -> Result:
    name = "X-Request-Id is issued, honoured and sanitized"
    issued = client.get(HEALTH_PATH).headers.get("x-request-id", "")
    if not UUID_PATTERN.match(issued):
        return failed(name, f"no generated id on a plain request (got {issued!r})")

    mine = f"verify-{int(time.time())}"
    echoed = client.get(HEALTH_PATH, headers={"X-Request-Id": mine}).headers.get("x-request-id")
    if echoed != mine:
        return failed(name, f"a well-formed inbound id was not preserved (got {echoed!r})")

    hostile = client.get(HEALTH_PATH, headers={"X-Request-Id": "has spaces; inject"}).headers.get(
        "x-request-id", ""
    )
    if hostile == "has spaces; inject" or not UUID_PATTERN.match(hostile):
        return failed(name, f"an unsafe inbound id was not replaced (got {hostile!r})")
    return passed(name)


def check_round_robin(client: httpx.Client, *, requests: int = 10, interval: float = 0.6) -> Result:
    """Requests should alternate between the replicas (X-Served-By shows which).

    Paced below the /health limit (2 requests per second per client address).
    """
    name = "requests alternate across both replicas"
    served: Counter[str] = Counter()
    for _ in range(requests):
        response = client.get(HEALTH_PATH)
        if response.status_code != 200:
            return failed(name, _error_text(response))
        replica = response.headers.get("x-served-by")
        if not replica:
            return failed(
                name,
                "no X-Served-By header; rebuild so API_INSTANCE_NAME reaches the replicas",
            )
        served[replica] += 1
        time.sleep(interval)
    if len(served) < 2:
        return failed(name, f"only one replica answered: {dict(served)}")
    spread = max(served.values()) - min(served.values())
    if spread > 2:
        return failed(name, f"uneven split {dict(served)}")
    return passed(name, f"{dict(served)}")


def check_burst_is_limited_with_a_readable_429(client: httpx.Client, *, burst: int = 25) -> Result:
    """A flood from one address must hit a limit and be told so in a message a person can read.

    APISIX answers a limit rejection with {"error_msg": "<rejected_msg>"}. The message must be
    plain text: if apisix.yaml carried JSON there, it would arrive double-encoded.
    """
    name = "a request burst is limited with a readable 429"
    with ThreadPoolExecutor(max_workers=burst) as pool:
        responses = list(pool.map(lambda _: client.get(HEALTH_PATH), range(burst)))
    rejected = [r for r in responses if r.status_code == 429]
    if not rejected:
        codes = dict(Counter(r.status_code for r in responses))
        return failed(name, f"no 429 in {burst} simultaneous requests: {codes}")
    try:
        message = rejected[0].json()["error_msg"]
    except (ValueError, KeyError, TypeError):
        return failed(name, "the 429 body is not APISIX's JSON shape ({'error_msg': ...})")
    if not isinstance(message, str) or not message.strip():
        return failed(name, f"the 429 message is empty: {message!r}")
    if message.lstrip().startswith(("{", "[")):
        return failed(name, f"the 429 message is double-encoded JSON, not text: {message!r}")
    return passed(name, f"{len(rejected)}/{burst} rejected: {message!r}")


# ── checks that need a signed-in user ────────────────────────────────────────


def check_spoofed_user_id_is_ignored(client: httpx.Client, auth: Auth) -> Result:
    name = "a spoofed X-User-Id does not change identity"
    if not auth.present:
        return skipped(name, CREDS_REQUIRED)
    me = client.get("/auth/me", headers=auth.headers())
    if me.status_code != 200:
        return failed(name, f"/auth/me failed: {_error_text(me)}")
    user_id = me.json().get("workos_id") or me.json().get("id")
    if not user_id:
        return skipped(name, "/auth/me did not return a user id")
    headers = {**auth.headers(), "X-User-Id": "someone-else"}
    own = client.get(f"/budget/{user_id}", headers=headers)
    other = client.get("/budget/someone-else", headers=headers)
    if own.status_code != 200:
        return failed(name, f"own budget should be 200, got {own.status_code}")
    if other.status_code != 404:
        return failed(name, f"another user's budget should be 404, got {other.status_code}")
    return passed(name)


def check_csrf_survives_the_gateway(client: httpx.Client, auth: Auth) -> Result:
    name = "cookie auth and CSRF both pass through the gateway"
    if not auth.cookie:
        return skipped(name, "needs --session-cookie (CSRF applies to cookie sessions)")
    body = {"question": "ping", "use_cache": True}
    # Cookie but no CSRF token: the app must refuse, proving the cookie arrived
    # and the CSRF rule is still enforced behind the gateway.
    without = client.post("/chat", json=body, headers=auth.headers("POST", csrf=False))
    if without.status_code != 403:
        return failed(name, f"POST without X-CSRF-Token should be 403, got {without.status_code}")
    return passed(
        name, "403 without the CSRF token: the cookie reached the app and CSRF is enforced"
    )


def _read_sse_stream(
    response: httpx.Response, started: float
) -> tuple[list[float], int, tuple[str, str] | None]:
    """Read an SSE response and record token arrival times, event count, and any error/blocked event."""
    arrivals: list[float] = []
    events = 0
    problem: tuple[str, str] | None = None  # an `error` or `blocked` event and its data
    current = ""
    for line in response.iter_lines():
        if line.startswith("event:"):
            current = line.split(":", 1)[1].strip()
            events += 1
            if current == "token":
                arrivals.append(time.perf_counter() - started)
        elif line.startswith("data:") and current in {"error", "blocked"} and not problem:
            problem = (current, line.split(":", 1)[1].strip())
    return arrivals, events, problem


def check_sse_streams_incrementally(client: httpx.Client, auth: Auth) -> Result:
    name = "/chat streams tokens without buffering"
    if not auth.present:
        return skipped(name, CREDS_REQUIRED)
    started = time.perf_counter()
    try:
        with client.stream(
            "POST",
            "/chat",
            json={"question": "Count from one to twenty, one number per line.", "use_cache": False},
            headers=auth.headers("POST"),
            timeout=httpx.Timeout(10.0, read=180.0),
        ) as response:
            if response.status_code != 200:
                response.read()
                return failed(name, _error_text(response))
            arrivals, events, problem = _read_sse_stream(response, started)
    except httpx.HTTPError as exc:
        return failed(name, f"stream failed: {exc}")
    if problem and problem[0] == "error":
        return failed(
            name, f"the chat ended with an error event instead of tokens: {problem[1][:300]}"
        )
    if problem:
        return skipped(
            name, f"the prompt was blocked, so streaming cannot be judged: {problem[1][:200]}"
        )
    if events == 0:
        return failed(
            name, "the stream ended with no events at all: the server cut the response off"
        )
    if len(arrivals) < 3:
        return skipped(name, f"only {len(arrivals)} token events; answer too short to judge")
    spread = arrivals[-1] - arrivals[0]
    if spread < 0.3:
        return failed(
            name,
            f"all {len(arrivals)} tokens arrived within {spread:.2f}s: the response looks buffered",
        )
    return passed(name, f"{len(arrivals)} tokens over {spread:.1f}s, first at {arrivals[0]:.1f}s")


def check_upload_limits(client: httpx.Client, auth: Auth) -> Result:
    name = "upload limits: app 413 at 20 MiB, gateway 413 above 22 MiB"
    if not auth.present:
        return skipped(name, CREDS_REQUIRED)

    def upload(size_mib: float) -> httpx.Response:
        content = b"%PDF-1.4\n" + b"0" * int(size_mib * MIB)
        return client.post(
            "/rag/documents",
            files={"file": ("limit-test.pdf", content, "application/pdf")},
            headers=auth.headers("POST"),
            timeout=httpx.Timeout(10.0, read=120.0),
        )

    within_gateway = upload(APP_UPLOAD_LIMIT_MIB + 1)
    if within_gateway.status_code != 413:
        return failed(
            name, f"21 MiB should be refused by the app (413), got {within_gateway.status_code}"
        )
    try:
        app_detail = str(within_gateway.json().get("detail", ""))
    except ValueError:
        return failed(name, "21 MiB was refused with a non-JSON body: the gateway, not the app")
    if "upload limit" not in app_detail:
        return failed(name, f"21 MiB refusal did not come from the app: {app_detail!r}")

    try:
        over_gateway = upload(GATEWAY_UPLOAD_LIMIT_MIB + 1)
    except httpx.TransportError:
        # nginx may close the connection while the client is still sending a body
        # it has already decided to refuse; that is still a refusal.
        return passed(name, "app refused 21 MiB; gateway closed the connection on 23 MiB")
    if over_gateway.status_code != 413:
        return failed(
            name,
            f"23 MiB should be refused by the gateway (413), got {over_gateway.status_code}",
        )
    try:
        refused_by_app = "upload limit" in str(over_gateway.json().get("detail", ""))
    except ValueError:
        refused_by_app = False
    if refused_by_app:
        # The app's own limit would also answer 413, so a 413 alone proves nothing.
        return failed(name, "23 MiB reached the app: the gateway body limit is not in effect")
    return passed(name, "app answered the 21 MiB upload, gateway the 23 MiB one")


# ── background jobs ──────────────────────────────────────────────────────────


def _tiny_docx(marker: str) -> bytes:
    """A real one-paragraph .docx. The marker makes its content, and so its document id, unique to this run."""
    import io

    import docx

    document = docx.Document()
    document.add_paragraph(f"Gateway verification document. {marker}")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _delete_document(client: httpx.Client, auth: Auth, document_id: object) -> bool:
    if not isinstance(document_id, str) or not document_id:
        return False
    response = client.delete(f"/rag/documents/{document_id}", headers=auth.headers("DELETE"))
    return response.status_code == 204


def check_async_upload(client: httpx.Client, auth: Auth) -> Result:
    name = "async upload: 202 and Location through the gateway, indexed by a worker, then removed"
    if not auth.present:
        return skipped(name, CREDS_REQUIRED)

    content = _tiny_docx(f"run {uuid.uuid4()}")
    started = time.monotonic()
    response = client.post(
        "/rag/documents",
        files={"file": ("gateway-check.docx", content, DOCX_TYPE)},
        headers={**auth.headers("POST"), "Prefer": "respond-async"},
        timeout=httpx.Timeout(10.0, read=60.0),
    )
    if response.status_code == 201:
        # Jobs are off: the deployment ignored the preference, as it should, and indexed the file at once.
        _delete_document(client, auth, response.json().get("document_id"))
        return skipped(
            name,
            "background jobs are off here, so the upload was indexed synchronously (removed again)",
        )
    if response.status_code != 202:
        return failed(name, _error_text(response))

    accepted_after = time.monotonic() - started
    location = response.headers.get("location", "")
    if not re.fullmatch(r"/jobs/[0-9a-f-]{36}", location):
        return failed(name, f"the Location header did not survive the gateway intact: {location!r}")
    if response.headers.get("preference-applied", "").lower() != "respond-async":
        return failed(name, "the Preference-Applied header did not reach the client")

    job = response.json()
    deadline = time.monotonic() + ASYNC_JOB_TIMEOUT_SECONDS
    while (
        job.get("state") not in {"COMPLETED", "FAILED", "CANCELLED"} and time.monotonic() < deadline
    ):
        time.sleep(1.0)
        polled = client.get(location, headers=auth.headers())
        if polled.status_code != 200:
            return failed(name, f"reading {location}: {_error_text(polled)}")
        job = polled.json()

    if job.get("state") == "COMPLETED":
        removed = _delete_document(client, auth, (job.get("result") or {}).get("document_id"))
        took = time.monotonic() - started
        if not removed:
            return failed(
                name,
                "indexed, but the test document could not be removed: delete gateway-check.docx by hand",
            )
        return passed(
            name,
            f"202 after {accepted_after:.2f}s, indexed after {took:.1f}s, test document removed",
        )
    if job.get("state") == "FAILED":
        return failed(
            name,
            f"the worker failed the job: {(job.get('error') or {}).get('message', 'no reason given')}",
        )
    client.post(f"{location}/cancel", headers=auth.headers("POST"))  # leave nothing queued behind
    return failed(
        name,
        f"the job was still {job.get('state')} after {ASYNC_JOB_TIMEOUT_SECONDS:.0f}s (cancelled): "
        "are the job relay and a worker running?",
    )


def check_job_polling_survives_the_gateway(
    client: httpx.Client, auth: Auth, *, attempts: int = 3
) -> Result:
    name = "job polling: ETag and a bodiless 304 survive the gateway"
    if not auth.present:
        return skipped(name, CREDS_REQUIRED)
    for _ in range(attempts):  # the list can change between two calls; try again with the new tag
        first = client.get("/jobs", params={"active": "true"}, headers=auth.headers())
        if first.status_code == 503:
            return skipped(name, "background jobs are not enabled on this deployment")
        if first.status_code != 200:
            return failed(name, _error_text(first))
        etag = first.headers.get("etag")
        if not etag:
            return failed(name, "the ETag header did not survive the gateway")
        second = client.get(
            "/jobs", params={"active": "true"}, headers={**auth.headers(), "If-None-Match": etag}
        )
        if second.status_code == 304:
            if second.content:
                return failed(name, "a 304 carried a body")
            return passed(name, "a conditional poll costs a 304 with no body")
        if second.status_code != 200:
            return failed(name, _error_text(second))
    return failed(
        name,
        "the same ETag was never answered with a 304: conditional requests are not reaching the app",
    )


# ── interactive failover ─────────────────────────────────────────────────────


def check_failover(
    client: httpx.Client,
    *,
    ask: Callable[[str], str] = input,
    attempts: int = 20,
    interval: float = 1.0,
) -> Result:
    name = "traffic fails over when a replica stops"
    ask(
        "\nStop one replica in another terminal:\n"
        f"    {COMPOSE} stop api-2\n"
        "Then press Enter here..."
    )
    survivors: Counter[str] = Counter()
    consecutive_ok = 0
    for _ in range(attempts):
        try:
            response = client.get(HEALTH_PATH)
            status = response.status_code
            replica = response.headers.get("x-served-by", "?")
        except httpx.HTTPError:
            status, replica = 0, "?"
        if status == 200:
            consecutive_ok += 1
            survivors[replica] += 1
            if consecutive_ok >= 5:
                break
        else:
            consecutive_ok = 0
            survivors.clear()
        time.sleep(interval)
    else:
        return failed(name, "the gateway never settled on healthy responses after the stop")
    if len(survivors) != 1:
        return failed(name, f"expected one surviving replica, saw {dict(survivors)}")
    ask(
        "\nStart it again:\n"
        f"    {COMPOSE} start api-2\n"
        "Wait until it is healthy, then press Enter..."
    )
    return passed(name, f"5 consecutive 200s, all from {next(iter(survivors))}")


# ── runner ───────────────────────────────────────────────────────────────────


def run_checks(
    client: httpx.Client, auth: Auth, *, failover: bool, skip_chat: bool
) -> list[Result]:
    results = [check_gateway_serves_the_api(client)]
    if results[0].status != "PASS":
        return results  # nothing else is meaningful without a gateway
    results += [
        check_livez_is_not_public(client),
        check_replica_metrics_are_not_public(client),
        check_request_ids(client),
        check_round_robin(client),
        check_burst_is_limited_with_a_readable_429(client),
        check_spoofed_user_id_is_ignored(client, auth),
        check_csrf_survives_the_gateway(client, auth),
        check_upload_limits(client, auth),
        check_job_polling_survives_the_gateway(client, auth),
        check_async_upload(client, auth),
    ]
    results.append(
        skipped("/chat streams tokens without buffering", "skipped by --skip-chat")
        if skip_chat
        else check_sse_streams_incrementally(client, auth)
    )
    if failover:
        results.append(check_failover(client))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify the APISIX gateway in front of the API.")
    parser.add_argument("--base-url", default="http://localhost:8000", help="gateway URL")
    parser.add_argument("--session-cookie", help="value of the app_session cookie")
    parser.add_argument("--bearer", help="a WorkOS access token")
    parser.add_argument(
        "--failover", action="store_true", help="run the interactive failover check"
    )
    parser.add_argument(
        "--skip-chat", action="store_true", help="skip the SSE check (needs the model)"
    )
    args = parser.parse_args(argv)

    auth = Auth(cookie=args.session_cookie, bearer=args.bearer)
    with httpx.Client(base_url=args.base_url, timeout=15.0, follow_redirects=False) as client:
        results = run_checks(client, auth, failover=args.failover, skip_chat=args.skip_chat)

    width = max(len(result.name) for result in results)
    for result in results:
        print(f"[{result.status:<4}] {result.name:<{width}}  {result.detail}")
    counts = Counter(result.status for result in results)
    print(f"\n{counts['PASS']} passed, {counts['FAIL']} failed, {counts['SKIP']} skipped")
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
