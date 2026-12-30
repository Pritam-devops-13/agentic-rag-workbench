"""A person's stop reaching a run that is going (core/cancellation.py, api/run_control.py, POST /chat/agent/runs/{id}/stop).

Four levels, each of which would let a regression through if the others were the only test: the question a run asks at its
boundaries, the record of runs and stop flags (over a fake Redis), the two places that ask it (a model call, a tool), and the
whole thing through the stream route.
"""

from __future__ import annotations

import contextvars
import json
import re
import threading

import pytest
from test_builtin_agent_guards import ANSWER, CALCULATE, Watched
from test_chat_agent_stream import events, kinds
from test_chat_agent_stream import stream as stream_api  # noqa: F401  (the fixture)
from test_chat_agent_version import api  # noqa: F401  (the fixture the stream fixture is built on)
from test_supervisor import ANSWER as SUPERVISOR_ANSWER
from test_supervisor import FakeCatalog, agent, tool
from test_token_allowance import Model, breaker  # noqa: F401  (the fixture is used by name)

from ai_engineer_lab.api import routes as routes_module
from ai_engineer_lab.api.run_control import RunControl, stoppable_run
from ai_engineer_lab.core import cancellation
from ai_engineer_lab.core.cancellation import RUN_CANCELLED, RunCancelled, cancellable, checkpoint
from ai_engineer_lab.graphs import agent as built_in
from ai_engineer_lab.graphs import guards
from ai_engineer_lab.graphs.supervisor import build_supervisor_graph

pytestmark = pytest.mark.unit

RUN = "a" * 32


class Redis:
    """The few Redis calls the run records use, in memory; ``down`` makes every call fail as an unreachable Redis does."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}
        self.down = False

    def _up(self) -> None:
        if self.down:
            raise ConnectionError("redis is away")

    def set(self, key, value, ex=None, nx=False):
        self._up()
        self.data[key] = value
        self.ttls[key] = ex
        return True

    def get(self, key):
        self._up()
        return self.data.get(key)

    def exists(self, key):
        self._up()
        return int(key in self.data)

    def delete(self, key):
        self._up()
        return int(self.data.pop(key, None) is not None)


# ── the question a run asks ──────────────────────────────────────────────────


def test_outside_a_stoppable_run_a_checkpoint_does_nothing() -> None:
    checkpoint("anything")


def test_a_checkpoint_raises_only_once_the_run_has_been_told_to_stop() -> None:
    told = {"stop": False}
    with cancellable(lambda: told["stop"]):
        checkpoint("first step")
        told["stop"] = True
        with pytest.raises(RunCancelled, match="the run was stopped before it started"):
            checkpoint("second step")


def test_the_question_is_forgotten_when_the_block_ends() -> None:
    with cancellable(lambda: True):
        pass

    checkpoint("after")


def test_a_thread_that_copies_the_runs_context_is_stopped_too() -> None:
    seen: list[str] = []

    def body() -> None:
        try:
            checkpoint("tool")
        except RunCancelled:
            seen.append("stopped")

    with cancellable(lambda: True):
        context = contextvars.copy_context()
        thread = threading.Thread(target=context.run, args=(body,))
        thread.start()
        thread.join()

    assert seen == ["stopped"]


# ── the records ──────────────────────────────────────────────────────────────


@pytest.fixture
def redis() -> Redis:
    return Redis()


@pytest.fixture
def control(redis) -> RunControl:
    return RunControl(redis, ttl_seconds=120)


def test_the_person_who_started_a_run_can_stop_it_and_the_run_sees_it(control) -> None:
    assert control.start(RUN, "u1", "org_a")
    assert not control.is_stopped(RUN)

    assert control.request_stop(RUN, "u1", "org_a")

    assert control.is_stopped(RUN)


def test_records_and_flags_expire_by_themselves(control, redis) -> None:
    control.start(RUN, "u1", "org_a")
    control.request_stop(RUN, "u1", "org_a")

    assert set(redis.ttls.values()) == {120}


@pytest.mark.parametrize(
    ("user", "tenant"),
    [("u2", "org_a"), ("u1", "org_b"), ("u1", None)],
    ids=["another person", "another organization", "no organization"],
)
def test_nobody_else_can_stop_it_and_the_flag_stays_down(control, user, tenant) -> None:
    control.start(RUN, "u1", "org_a")

    assert control.request_stop(RUN, user, tenant) is False
    assert not control.is_stopped(RUN)


def test_a_run_that_does_not_exist_or_is_over_is_the_same_answer_as_someone_elses(control) -> None:
    assert control.request_stop(RUN, "u1", "org_a") is False
    control.start(RUN, "u1", "org_a")
    control.finish(RUN)

    assert control.request_stop(RUN, "u1", "org_a") is False


def test_a_record_that_cannot_be_read_is_not_a_run_that_can_be_stopped(control, redis) -> None:
    redis.data[f"agent:run:{RUN}"] = "not json"

    assert control.request_stop(RUN, "u1", "org_a") is False


def test_finishing_removes_both_keys(control, redis) -> None:
    control.start(RUN, "u1", "org_a")
    control.request_stop(RUN, "u1", "org_a")

    control.finish(RUN)

    assert redis.data == {}


def test_an_unreachable_redis_is_not_stopped_not_an_error_at_the_boundary(control, redis) -> None:
    control.start(RUN, "u1", "org_a")
    redis.down = True

    assert control.is_stopped(RUN) is False
    control.finish(RUN)  # never raises


def test_a_run_whose_record_cannot_be_written_says_it_cannot_be_stopped(control, redis) -> None:
    redis.down = True

    assert control.start(RUN, "u1", "org_a") is False


def test_a_stop_that_cannot_be_written_is_an_error_the_person_is_told_of(control, redis) -> None:
    control.start(RUN, "u1", "org_a")
    redis.down = True

    with pytest.raises(ConnectionError):
        control.request_stop(RUN, "u1", "org_a")


def test_a_stoppable_run_sees_its_flag_and_leaves_nothing_behind(control, redis) -> None:
    with stoppable_run(control, RUN, "u1", "org_a") as stoppable:
        assert stoppable is True
        checkpoint("before the stop")
        control.request_stop(RUN, "u1", "org_a")
        with pytest.raises(RunCancelled):
            checkpoint("after the stop")

    assert redis.data == {}
    checkpoint("outside")


def test_the_records_are_removed_when_the_run_fails_too(control, redis) -> None:
    with pytest.raises(RuntimeError), stoppable_run(control, RUN, "u1", "org_a"):
        raise RuntimeError("the run broke")

    assert redis.data == {}


def test_a_run_with_no_control_or_no_record_runs_unstoppable_and_unchanged(redis) -> None:
    with stoppable_run(None, RUN, "u1", "org_a") as stoppable:
        assert stoppable is False
        checkpoint("fine")

    redis.down = True
    with stoppable_run(RunControl(redis), RUN, "u1", "org_a") as stoppable:
        assert stoppable is False
        checkpoint("fine")


# ── the two places that ask ──────────────────────────────────────────────────


def test_a_stopped_run_sends_no_model_call_and_the_breaker_is_not_told(breaker) -> None:  # noqa: F811
    model = Model(SUPERVISOR_ANSWER)

    with cancellable(lambda: True), pytest.raises(RunCancelled):
        model([{"role": "user", "content": "hi"}])

    assert model.sent == 0
    model([{"role": "user", "content": "hi"}])  # the same client, once the run is no longer stopped
    assert model.sent == 1


def test_a_stopped_run_starts_no_tool() -> None:
    started: list[str] = []

    with cancellable(lambda: True), pytest.raises(RunCancelled):
        guards.safe_run_tool(lambda value: started.append(value) or "x", "input")

    assert started == []


def test_a_run_that_is_not_stopped_runs_its_tool_as_before() -> None:
    with cancellable(lambda: False):
        assert guards.safe_run_tool(lambda value: value.upper(), "ok") == "OK"


# ── whole runs ───────────────────────────────────────────────────────────────


def test_the_supervisor_stops_before_the_step_after_the_stop_and_has_spent_only_what_it_sent(breaker) -> None:  # noqa: F811
    model = Model(tool("calculator", "1+1"), SUPERVISOR_ANSWER)
    told = {"stop": False}

    def chat(messages):
        reply = model(messages)
        told["stop"] = True  # the person presses Stop while the first call is being answered
        return reply

    graph = build_supervisor_graph(FakeCatalog(agent("math", tools=["calculator"], max_steps=10)), chat)

    with cancellable(lambda: told["stop"]), pytest.raises(RunCancelled):
        graph.invoke({"user_input": "q", "trace": [], "total_tokens": 0, "requested_agent": "math"})

    assert model.sent == 1, "the tool and the second model call never started"


def test_the_built_in_agent_stops_the_same_way(monkeypatch) -> None:
    told = {"stop": False}
    chat = Watched(CALCULATE, ANSWER, after={1: lambda: told.update(stop=True)})
    calls: list[str] = []
    monkeypatch.setattr(built_in, "_chat", lambda messages: _call(chat, messages))
    monkeypatch.setattr(built_in, "run_tool", lambda name, value: calls.append(name) or "42")

    def _call(chat, messages):
        cancellation.checkpoint("model call")  # what _guarded does before every call
        return chat(messages)

    with cancellable(lambda: told["stop"]), pytest.raises(RunCancelled):
        built_in.build_graph().invoke({"user_input": "q", "retry_count": 0, "trace": [], "total_tokens": 0})

    assert len(chat.prompts) == 1 and calls == [], "the tool the router chose never ran"


# ── through the stream route ─────────────────────────────────────────────────


@pytest.fixture
def redis_in_routes(monkeypatch, redis) -> Redis:
    monkeypatch.setattr(routes_module, "state_redis", lambda: redis)
    return redis


def test_a_streamed_run_starts_with_its_id_and_says_it_cannot_be_stopped_when_there_is_no_redis(stream_api) -> None:  # noqa: F811
    found = events(stream_api.as_role("member"))

    run = found[0]
    assert run[0] == "run" and re.fullmatch(r"[0-9a-f]{32}", run[1]["run_id"])
    assert run[1]["cancellable"] is False
    assert kinds(found)[-1] == "done"


def test_a_streamed_run_is_stoppable_when_its_record_was_written(stream_api, redis_in_routes, monkeypatch) -> None:  # noqa: F811
    seen: dict = {}

    def run(question, **kwargs):
        seen["keys"] = set(redis_in_routes.data)
        return {"final_answer": "ok", "trace": [], "chain": ["billing"], "agent_versions": {}, "prompt_versions": {}}

    monkeypatch.setattr(routes_module, "run_supervisor", run)
    found = events(stream_api.as_role("member"))

    run_id = found[0][1]["run_id"]
    assert found[0][1]["cancellable"] is True
    assert seen["keys"] == {f"agent:run:{run_id}"}
    assert redis_in_routes.data == {}, "the record is gone once the run is over"


def test_a_stop_while_the_run_goes_ends_it_with_cancelled_not_done_or_error(stream_api, redis_in_routes, monkeypatch) -> None:  # noqa: F811
    def run(question, **kwargs):
        (key,) = redis_in_routes.data  # the run's own record: stop it as the stop route would
        redis_in_routes.set(key.replace("agent:run:", "agent:cancel:"), "1")
        checkpoint("model call")  # the next boundary
        raise AssertionError("the run went on after the stop")

    monkeypatch.setattr(routes_module, "run_supervisor", run)

    found = events(stream_api.as_role("member"))

    assert kinds(found)[0] == "run" and kinds(found)[-1] == "cancelled"
    assert found[-1][1] == {"message": RUN_CANCELLED}
    assert "done" not in kinds(found) and "error" not in kinds(found)
    assert redis_in_routes.data == {}


def test_the_stop_route_stops_a_run_of_the_same_person(stream_api, redis_in_routes, monkeypatch) -> None:  # noqa: F811
    user, tenant = _identity(stream_api, redis_in_routes, monkeypatch)
    client = stream_api.as_role("member")
    redis_in_routes.set(f"agent:run:{RUN}", json.dumps({"user": user, "tenant": tenant}))

    response = client.post(f"/chat/agent/runs/{RUN}/stop")

    assert response.status_code == 202 and response.json() == {"stopping": True}
    assert f"agent:cancel:{RUN}" in redis_in_routes.data


def test_the_stop_route_says_not_found_for_someone_elses_run_and_for_none(stream_api, redis_in_routes, monkeypatch) -> None:  # noqa: F811
    _, tenant = _identity(stream_api, redis_in_routes, monkeypatch)
    client = stream_api.as_role("member")
    redis_in_routes.set(f"agent:run:{RUN}", json.dumps({"user": "somebody-else", "tenant": tenant}))

    assert client.post(f"/chat/agent/runs/{RUN}/stop").status_code == 404
    assert client.post(f"/chat/agent/runs/{'b' * 32}/stop").status_code == 404
    assert f"agent:cancel:{RUN}" not in redis_in_routes.data


@pytest.mark.parametrize("run_id", ["short", "A" * 32, "g" * 32, "a" * 33])
def test_the_stop_route_refuses_an_id_that_is_not_one_the_server_makes(stream_api, redis_in_routes, run_id) -> None:  # noqa: F811
    assert stream_api.as_role("member").post(f"/chat/agent/runs/{run_id}/stop").status_code == 422


def test_the_stop_route_says_so_when_the_stop_could_not_be_written(stream_api, redis_in_routes) -> None:  # noqa: F811
    client = stream_api.as_role("member")
    redis_in_routes.down = True

    response = client.post(f"/chat/agent/runs/{RUN}/stop")

    assert response.status_code == 503 and "Try again" in response.json()["detail"]


def _identity(harness, redis, monkeypatch) -> tuple[str, str | None]:
    """Who the routes take the caller to be, as a started run records it: read from the record a streamed run writes."""
    seen: dict = {}

    def run(question, **kwargs):
        (raw,) = redis.data.values()
        seen.update(json.loads(raw))
        return {"final_answer": "ok", "trace": [], "chain": ["billing"], "agent_versions": {}, "prompt_versions": {}}

    monkeypatch.setattr(routes_module, "run_supervisor", run)
    events(harness.as_role("member"))
    return seen["user"], seen["tenant"]


def test_the_run_records_work_over_the_real_guarded_redis_not_only_a_fake() -> None:
    # The fake above has set/exists/delete by construction, which once hid that the guarded client state_redis() returns did
    # not: every run then logged "cannot be stopped ... (AttributeError)" and Stop could never work.
    from ai_engineer_lab.api.rate_limit import _Guarded, _Health

    control = RunControl(_Guarded(Redis(), _Health(), 1.0))

    assert control.start(RUN, "alice", "org_a") is True
    assert control.request_stop(RUN, "alice", "org_a") is True
