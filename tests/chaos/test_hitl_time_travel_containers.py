"""Approval threads and the end of time travel on real containers: both API replicas, the job relay, PostgreSQL.

The stack runs with a time-travel window of about three minutes (``HITL_TIME_TRAVEL_DAYS=0.002``, checked every five
seconds; see tests/chaos/conftest.py) instead of seven days. What these show, which the unit and PostgreSQL tests
cannot:

* a thread begun on one replica is seen, replayed and finished on the other, and survives restarting both;
* the *relay* container, with nobody asking anything, ends the time travel of a thread that ran out of days: its
  checkpoints are gone, its ledger row says ``expired`` and logs the number of days, the replicas answer 410, and a
  pending approval was never executed;
* an administrator can see the tenant's threads and cannot decide them.

The requests are made inside the API containers against the real application, supplying only who is asking.
"""

from __future__ import annotations

import base64
import json
import time
from types import SimpleNamespace

import psycopg
import pytest

pytestmark = pytest.mark.chaos

TENANT = "org_01CHAOSHITL"
RISKY = "publish report"  # classified high risk: waits for a human
WINDOW_DAYS = 0.002

_IN_CONTAINER = r"""
import base64, json, sys
from fastapi.testclient import TestClient
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import tenant_id_dependency
from ai_engineer_lab.api.main import app

request = json.loads(base64.b64decode(sys.argv[1]))
user = AuthenticatedUser(
    request["user"][0], request["tenant"], request["user"][1], email=f"{request['user'][0]}@example.com"
)
app.dependency_overrides[current_user] = lambda: user
app.dependency_overrides[tenant_id_dependency] = lambda: request["tenant"]
response = TestClient(app, raise_server_exceptions=False).request(
    request["method"], request["path"], json=request.get("json"), params=request.get("params")
)
print("@@RESULT@@" + json.dumps({"status": response.status_code, "body": base64.b64encode(response.content).decode()}))
"""


def call(
    stack, service, method, path, *, body=None, params=None, user=("alice", "member")
) -> SimpleNamespace:
    request = {
        "method": method,
        "path": path,
        "json": body,
        "params": params,
        "tenant": TENANT,
        "user": list(user),
    }
    encoded = base64.b64encode(json.dumps(request).encode()).decode()
    run = stack.compose(
        "exec", "-T", service, "python", "-c", _IN_CONTAINER, encoded, check=False, timeout=180
    )
    marker = [line for line in run.stdout.splitlines() if line.startswith("@@RESULT@@")]
    assert marker, f"in-container request failed:\n{run.stdout[-1500:]}\n{run.stderr[-1500:]}"
    result = json.loads(marker[-1][len("@@RESULT@@") :])
    content = base64.b64decode(result["body"])
    return SimpleNamespace(
        status_code=result["status"],
        text=content.decode(errors="replace"),
        json=lambda: json.loads(content),
    )


def propose(stack, service="api", request=RISKY, user=("alice", "member")) -> str:
    reply = call(
        stack, service, "POST", "/agents/hitl/propose", body={"request": request}, user=user
    )
    assert reply.status_code == 200, reply.text
    return reply.json()["thread_id"]


def one(stack, query: str, *args):
    with psycopg.connect(stack.dsn) as conn:
        return conn.execute(query, args or None).fetchone()


def checkpoints(stack, thread_id: str) -> int:
    return one(stack, "select count(*) from checkpoints where thread_id = %s", thread_id)[0]


def status(stack, thread_id: str) -> str | None:
    row = one(stack, "select status from hitl_threads where thread_id = %s", thread_id)
    return row[0] if row else None


def test_a_thread_is_continued_on_the_other_replica_and_survives_restarting_both(healthy) -> None:
    stack = healthy
    thread_id = propose(stack, "api")
    row = one(
        stack,
        "select status, owner_id, owner_role, risk_level, time_travel_days, time_travel_expires_at "
        "from hitl_threads where thread_id = %s",
        thread_id,
    )
    assert row[:4] == ("awaiting_approval", "alice", "member", "high")
    assert row[4] == pytest.approx(WINDOW_DAYS), (
        "the window in force is on the row, as the replica was told"
    )

    history = call(stack, "api-2", "GET", "/agents/hitl/history", params={"thread_id": thread_id})
    assert history.status_code == 200
    checkpoints_seen = history.json()["checkpoints"]
    assert len(checkpoints_seen) >= 2 and all("parent_checkpoint_id" in c for c in checkpoints_seen)

    before = one(
        stack, "select time_travel_expires_at from hitl_threads where thread_id = %s", thread_id
    )[0]
    time.sleep(6)
    approved = call(
        stack,
        "api-2",
        "POST",
        "/agents/hitl/resume",
        body={"thread_id": thread_id, "decision": "approve"},
    )
    assert approved.status_code == 200, approved.text
    after, state = one(
        stack,
        "select time_travel_expires_at, status from hitl_threads where thread_id = %s",
        thread_id,
    )
    assert state == "completed"
    assert (after - before).total_seconds() >= 5, "a decision renews the window from that moment"

    stack.compose("restart", "api", "api-2")
    stack.wait_healthy("api", "api-2")

    detail = call(stack, "api", "GET", f"/agents/hitl/threads/{thread_id}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["thread"]["status"] == "completed" and body["thread"][
        "time_travel_days"
    ] == pytest.approx(WINDOW_DAYS)
    assert [e["event"] for e in body["events"]] == ["proposed", "decision", "completed"]
    assert [e["actor_id"] for e in body["events"]][1] == "alice"

    again = call(
        stack,
        "api",
        "POST",
        "/agents/hitl/resume",
        body={"thread_id": thread_id, "decision": "approve"},
    )
    assert again.status_code == 409 and "already completed" in again.text, (
        "a finished thread says so instead of silently doing nothing"
    )


def test_an_administrator_sees_the_tenants_threads_and_cannot_decide_them(healthy) -> None:
    stack = healthy
    thread_id = propose(stack, "api", user=("bob", "member"))
    admin = ("root", "admin")

    listing = call(stack, "api-2", "GET", "/admin/hitl/threads", user=admin)
    assert listing.status_code == 200 and thread_id in {t["thread_id"] for t in listing.json()}
    assert (
        call(stack, "api-2", "GET", "/admin/hitl/threads", user=("bob", "member")).status_code
        == 403
    )
    assert (
        call(stack, "api", "GET", f"/agents/hitl/threads/{thread_id}", user=admin).status_code
        == 200
    )

    for path, body in (
        ("/agents/hitl/resume", {"thread_id": thread_id, "decision": "approve"}),
        (
            "/agents/hitl/rewind",
            {"thread_id": thread_id, "checkpoint_id": "x", "decision": "approve"},
        ),
    ):
        refused = call(stack, "api-2", "POST", path, body=body, user=admin)
        assert refused.status_code == 404, (path, refused.text)
    assert status(stack, thread_id) == "awaiting_approval", (
        "view only: the admin's attempts changed nothing"
    )


def test_the_relay_ends_time_travel_of_a_thread_that_ran_out_of_days(healthy) -> None:
    stack = healthy
    thread_id = propose(stack, "api")
    assert checkpoints(stack, thread_id) >= 2
    started = time.monotonic()

    # Nobody asks anything now: only the relay container can be doing this (a propose would let an API replica do it).
    stack.wait_until(
        lambda: status(stack, thread_id) == "expired",
        timeout=300,
        what="the relay to end the thread's time travel",
        interval=3,
    )

    waited = time.monotonic() - started
    assert waited > 60, (
        f"it cannot end before its days are up (it took {waited:.0f}s of a ~170s window)"
    )
    assert checkpoints(stack, thread_id) == 0
    row = one(
        stack,
        "select executed_action, result, expired_at is not null, time_travel_days from hitl_threads "
        "where thread_id = %s",
        thread_id,
    )
    assert row[:3] == (None, None, True), "an approval nobody gave never ran"
    assert row[3] == pytest.approx(WINDOW_DAYS)

    log = stack.logs("job-relay", tail=300)
    assert f"hitl time travel ended: days={WINDOW_DAYS}" in log and "awaiting_approval=" in log, (
        log[-1500:]
    )
    metrics = stack.compose(
        "exec", "-T", "job-relay", "python", "-c",
        "import urllib.request; print(urllib.request.urlopen('http://localhost:9465/metrics').read().decode())",
    ).stdout  # fmt: skip
    count = [ln for ln in metrics.splitlines() if ln.startswith("hitl_threads_expired_total")]
    assert count and float(count[0].split()[-1]) >= 1, metrics[-800:]
    assert 'reconciler_actions_total{action="hitl' not in metrics, (
        "routine upkeep is not a recovery"
    )

    # Both replicas now refuse what needs the checkpoints, and still show the record.
    for service in ("api", "api-2"):
        assert (
            call(
                stack, service, "GET", "/agents/hitl/history", params={"thread_id": thread_id}
            ).status_code
            == 410
        )
        resumed = call(
            stack,
            service,
            "POST",
            "/agents/hitl/resume",
            body={"thread_id": thread_id, "decision": "approve"},
        )
        assert resumed.status_code == 410, resumed.text
        assert f"time-travel window of this thread ({WINDOW_DAYS} days) has ended" in resumed.text
        rewound = call(
            stack, service, "POST", "/agents/hitl/rewind",
            body={"thread_id": thread_id, "checkpoint_id": "x"},
        )  # fmt: skip
        assert rewound.status_code == 410
    detail = call(stack, "api-2", "GET", f"/agents/hitl/threads/{thread_id}").json()
    assert detail["thread"]["status"] == "expired" and detail["thread"]["days_left"] == 0
    expired = [e for e in detail["events"] if e["event"] == "expired"]
    assert len(expired) == 1 and expired[0]["detail"]["days"] == pytest.approx(WINDOW_DAYS)
    assert expired[0]["detail"]["was"] == "awaiting_approval"
