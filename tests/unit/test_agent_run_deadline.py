"""An interactive agent run has one time limit in all (AGENT_RUN_DEADLINE_SECONDS, core/deadline.py): what the route does with it.

The run's model calls and tools are what enforce the deadline (tests/unit/test_deadline.py); here the supervisor is a fake that
raises ``DeadlineExceeded`` the way a call without time left does, so these tests are about what the route does next: the person
is told the run took too long (504, or an ``error`` event on the stream) and what the run had already spent is still counted.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from prometheus_client import REGISTRY
from tests.unit.test_chat_agent_version import api  # noqa: F401  (the fixture of the sibling tests)

from ai_engineer_lab.api import routes as routes_module
from ai_engineer_lab.clients import usage as usage_module
from ai_engineer_lab.core import deadline
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.core.deadline import RUN_TIMED_OUT, DeadlineExceeded

pytestmark = pytest.mark.unit


def deadline_hits() -> float:
    return REGISTRY.get_sample_value("agent_run_deadline_exceeded_total") or 0.0


def events(client) -> list[tuple[str, dict]]:
    """The events of one streamed run, in order."""
    found: list[tuple[str, dict]] = []
    kind = None
    with client.stream(
        "POST", "/chat/agent/stream", json={"question": "hi", "agent": "billing"}
    ) as response:
        assert response.status_code == 200, response.read()
        for line in response.iter_lines():
            if line.startswith("event:"):
                kind = line.split(":", 1)[1].strip()
            elif line.startswith("data:") and kind:
                found.append((kind, json.loads(line.split(":", 1)[1])))
                kind = None
    return found


@pytest.fixture
def spent(monkeypatch) -> list[dict]:
    """What the route counts against the budget and the ledger, instead of Redis and Postgres."""
    found: list[dict] = []

    def record_tokens(tracker, user_id, tokens, request_id, tenant_id=None, usage=None):
        found.append({"tokens": tokens, "tenant_id": tenant_id, "usage": usage})

    monkeypatch.setattr(routes_module, "record_tokens", record_tokens)
    return found


def runs_out_of_time(monkeypatch, *, spends: tuple[int, int] | None = None) -> None:
    """A supervisor whose run spends ``spends`` (prompt, completion) tokens and then has no time left for its next call."""

    def run(question, **kwargs):
        if spends:
            usage_module.record(
                SimpleNamespace(prompt_tokens=spends[0], completion_tokens=spends[1]), model="m"
            )
        raise DeadlineExceeded("model call to m")

    monkeypatch.setattr(routes_module, "run_supervisor", run)


# ── told to the person ───────────────────────────────────────────────────────


def test_a_run_that_uses_up_its_time_is_a_504_that_says_so(api, spent, monkeypatch) -> None:  # noqa: F811
    runs_out_of_time(monkeypatch)

    response = api.as_role("member").post(
        "/chat/agent", json={"question": "hi", "agent": "billing"}
    )

    assert response.status_code == 504
    assert response.json() == {"detail": RUN_TIMED_OUT}  # names no provider, no setting, no model


def test_on_the_stream_it_is_an_error_event_with_the_same_words_and_no_done(
    api, spent, monkeypatch
) -> None:  # noqa: F811
    runs_out_of_time(monkeypatch)

    found = events(api.as_role("member"))

    kinds = [kind for kind, _ in found]
    assert kinds[-1] == "error" and "done" not in kinds
    assert found[-1][1] == {"message": RUN_TIMED_OUT, "status": 504}


def test_it_is_counted(api, spent, monkeypatch) -> None:  # noqa: F811
    runs_out_of_time(monkeypatch)
    before = deadline_hits()

    api.as_role("member").post("/chat/agent", json={"question": "hi", "agent": "billing"})

    assert deadline_hits() == before + 1


# ── what it had spent is not lost ────────────────────────────────────────────


def test_what_the_stopped_run_had_spent_is_still_counted(api, spent, monkeypatch) -> None:  # noqa: F811
    runs_out_of_time(monkeypatch, spends=(100, 50))

    api.as_role("member").post("/chat/agent", json={"question": "hi", "agent": "billing"})

    assert [s["tokens"] for s in spent] == [150]  # once, as a finished run's would be


def test_a_run_that_spent_nothing_records_nothing(api, spent, monkeypatch) -> None:  # noqa: F811
    runs_out_of_time(monkeypatch)

    api.as_role("member").post("/chat/agent", json={"question": "hi", "agent": "billing"})

    assert spent == []


def test_the_spend_is_counted_before_the_person_is_told(api, spent, monkeypatch) -> None:  # noqa: F811
    runs_out_of_time(monkeypatch, spends=(10, 5))

    found = events(api.as_role("member"))

    assert found[-1][0] == "error" and [s["tokens"] for s in spent] == [15]


# ── what the route hands the run ─────────────────────────────────────────────


def test_the_run_is_given_the_time_the_setting_names(api, monkeypatch) -> None:  # noqa: F811
    asked: list[float | None] = []
    seen: list[float | None] = []
    real = routes_module.run_deadline

    @contextmanager
    def spy(seconds):
        asked.append(seconds)
        with real(seconds):
            yield

    def run(question, **kwargs):
        seen.append(deadline.remaining())  # what the run's own model calls and tools would read
        return {
            "final_answer": "ok",
            "trace": [],
            "chain": [kwargs["requested_agent"]],
            "agent_versions": {},
            "prompt_versions": {},
            "total_tokens": 0,
        }

    monkeypatch.setattr(routes_module, "run_deadline", spy)
    monkeypatch.setattr(routes_module, "run_supervisor", run)

    response = api.as_role("member").post(
        "/chat/agent", json={"question": "hi", "agent": "billing"}
    )

    limit = get_settings().agent_run_deadline_seconds
    assert response.status_code == 200
    assert asked == [limit]
    # 0 means no limit; otherwise the run saw a deadline no later than the setting says
    assert seen[0] is None if not limit else 0 < seen[0] <= limit


def test_the_deadline_is_not_left_set_after_the_run(api, monkeypatch) -> None:  # noqa: F811
    def run(question, **kwargs):
        return {
            "final_answer": "ok",
            "trace": [],
            "chain": [kwargs["requested_agent"]],
            "agent_versions": {},
            "prompt_versions": {},
            "total_tokens": 0,
        }

    monkeypatch.setattr(routes_module, "run_supervisor", run)

    api.as_role("member").post("/chat/agent", json={"question": "hi", "agent": "billing"})

    assert deadline.remaining() is None  # one request's limit is never another's


# ── the helper that counts a stopped run ─────────────────────────────────────


def meter(*, tokens: int, calls: int, models: dict | None = None):
    return SimpleNamespace(total_tokens=tokens, calls=calls, by_model=models or {})


def used(calls: int, prompt: int, completion: int):
    return SimpleNamespace(
        calls=calls,
        input_tokens=prompt,
        output_tokens=completion,
        unpriced_calls=0,
        cost_usd=0.001,
    )


@pytest.fixture
def counted(monkeypatch) -> list[dict]:
    found: list[dict] = []
    monkeypatch.setattr(
        routes_module,
        "record_tokens",
        lambda tracker, user_id, tokens, request_id, tenant_id=None, usage=None: found.append(
            {"tokens": tokens, "usage": usage, "user": user_id, "request": request_id}
        ),
    )
    monkeypatch.setattr(routes_module, "_agent_workspace", lambda tenant_id, agent: None)
    return found


def test_the_models_calls_and_a_web_searchs_tokens_are_both_counted(counted) -> None:
    routes_module._spend_of_stopped_run(
        None,
        meter(tokens=150, calls=2, models={"m": used(2, 100, 50)}),
        SimpleNamespace(tokens=20),
        "org_x",
        "u1",
        "req-1",
        "billing",
    )

    assert len(counted) == 1 and counted[0]["tokens"] == 170
    events_ = counted[0]["usage"]
    assert [(e.tenant_id, e.model, e.source, e.total_tokens) for e in events_] == [
        ("org_x", "m", "agent", 150)
    ]  # the ledger gets the model calls; the web search is the budget's, as for a finished run


def test_without_an_organization_the_budget_is_counted_and_the_ledger_is_not(counted) -> None:
    routes_module._spend_of_stopped_run(
        None,
        meter(tokens=30, calls=1, models={"m": used(1, 20, 10)}),
        SimpleNamespace(tokens=0),
        None,
        "u1",
        "req-1",
        "billing",
    )

    assert counted[0]["tokens"] == 30 and counted[0]["usage"] == []


def test_a_run_that_spent_nothing_counts_nothing(counted) -> None:
    routes_module._spend_of_stopped_run(
        None,
        meter(tokens=0, calls=0),
        SimpleNamespace(tokens=0),
        "org_x",
        "u1",
        "req-1",
        "billing",
    )

    assert counted == []
