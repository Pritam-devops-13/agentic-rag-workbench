"""A streamed answer that breaks off after part of it was sent is not "the model could not answer".

Before any text reaches the person, a failure is an ``error`` and nothing is kept (that has not changed). After some has, the
person has seen part of an answer, the provider has produced (and bills) it, and asking the model again would not continue it.
So what was sent is kept and counted, they are told it was cut off (an ``error`` event with ``interrupted: true``, so a page that
has not been updated still shows an error), and the metrics tell it from a stream that never started.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from openai import APIConnectionError

from ai_engineer_lab.api import routes
from ai_engineer_lab.clients.provider_limits import ProviderCircuitOpen
from ai_engineer_lab.core.reply_style import PRESETS

pytestmark = pytest.mark.unit

QUESTION = "explain the gateway"
PARTIAL = "The gateway receives every request and "


def settings():
    return SimpleNamespace(
        llm_model="model-a",
        llm_endpoints=["model-a"],
        mlflow_tracking_uri="http://mlflow",
        guardrails_mode="enforce",
        guardrails_output_pii="redact",
    )


def chunk(text=None, usage=None):
    choice = SimpleNamespace(delta=SimpleNamespace(content=text))
    return SimpleNamespace(choices=[choice], usage=usage)


class Breaks:
    """A model whose stream gives ``chunks`` and then fails with ``error`` (or fails to start, with no chunks and ``at_start``)."""

    def __init__(self, chunks, error, *, at_start: bool = False) -> None:
        self.chunks = chunks
        self.error = error
        self.at_start = at_start
        self.calls = 0

    def create(self, **kwargs):
        self.calls += 1
        if self.at_start:
            raise self.error

        def stream():
            yield from self.chunks
            raise self.error

        return stream()


class Cache:
    def __init__(self, *, fails_on_store: bool = False) -> None:
        self.stores: list[str] = []
        self.fails_on_store = fails_on_store

    def lookup(self, request, *, semantic_query, semantic_scope):
        return None

    def store(self, request, entry, *, semantic_query, semantic_scope):
        if self.fails_on_store:
            raise RuntimeError("cache is down")
        self.stores.append(entry.response)


class Session:
    key = "c" * 32

    def __init__(self, *, fails: bool = False) -> None:
        self.saved: list[dict] = []
        self.fails = fails

    def save(self, question, answer, *, source, answer_metadata):
        if self.fails:
            raise RuntimeError("store is down")
        self.saved.append({"question": question, "answer": answer, "metadata": answer_metadata})
        return {"conversation_id": self.key, "history_saved": True, "message_seq": 2}


@pytest.fixture
def counted(monkeypatch):
    """What the route counts: the tokens spent, and how each chat ended."""
    state = SimpleNamespace(spent=[], outcomes=[])

    def record_tokens(tracker, user_id, tokens, request_id, tenant_id=None, usage=None):
        state.spent.append({"tokens": tokens, "usage": usage, "tenant_id": tenant_id})

    def record_chat_outcome(outcome, model, settings, *, tokens=0):
        state.outcomes.append((outcome, tokens))

    monkeypatch.setattr(routes, "record_tokens", record_tokens)
    monkeypatch.setattr(routes, "record_chat_outcome", record_chat_outcome)
    monkeypatch.setattr(routes, "log_request", lambda **fields: None)
    return state


def run(model, *, cache=None, session=None, tenant_id=None):
    events = list(
        routes._stream_chat(
            QUESTION,
            tenant_id=tenant_id,
            request_id="req-1",
            user_id="user-1",
            settings=settings(),
            llm_client=SimpleNamespace(chat=SimpleNamespace(completions=model)),
            tracker=None,
            cache=cache,
            use_cache=cache is not None,
            model="model-a",
            history_session=session,
            style=PRESETS["precise"],
        )
    )
    return [(e.event, json.loads(e.data) if isinstance(e.data, str) else e.data) for e in events]


def kinds(events) -> list[str]:
    return [kind for kind, _ in events]


def text_of(events) -> str:
    return "".join(data["content"] for kind, data in events if kind == "token")


def half_an_answer(error=None, **kwargs):
    return Breaks(
        [chunk("The gateway receives "), chunk("every request and ")],
        error or RuntimeError("connection reset by peer"),
        **kwargs,
    )


# ── told to the person ───────────────────────────────────────────────────────


def test_a_stream_that_breaks_after_text_ends_in_an_interrupted_error_not_a_done(counted) -> None:
    events = run(half_an_answer())

    assert kinds(events)[-1] == "error" and "done" not in kinds(events)
    _, data = events[-1]
    assert data["interrupted"] is True
    assert data["partial_chars"] == len(PARTIAL)
    assert data["message"] == routes.INTERRUPTED_MESSAGE
    assert text_of(events) == PARTIAL  # what the person was sent is what is counted as theirs


def test_the_event_carries_what_the_footer_of_an_answer_shows(counted) -> None:
    _, data = run(half_an_answer())[-1]

    assert data["model"] == "model-a"
    assert data["total_tokens"] > 0 and data["tokens_estimated"] is True
    assert data["latency_s"] >= 0
    assert (
        data["input_tokens"] is None and data["output_tokens"] is None
    )  # the provider reported no split


def test_the_message_says_what_to_do_and_names_no_cause(counted) -> None:
    _, data = run(half_an_answer(RuntimeError("provider said password=hunter2")))[-1]

    assert "hunter2" not in json.dumps(data) and "RuntimeError" not in json.dumps(data)
    assert "Ask again" in data["message"]


def test_a_provider_that_stopped_answering_carries_a_time_to_try_again(counted) -> None:
    gone = APIConnectionError(request=httpx.Request("POST", "http://gateway/v1/chat/completions"))

    _, data = run(half_an_answer(gone))[-1]

    assert data["interrupted"] is True and data["status"] == 503 and data["retry_after"] == 10


def test_a_failure_that_is_not_the_providers_has_no_retry_time(counted) -> None:
    _, data = run(half_an_answer())[-1]

    assert data["status"] == 500 and "retry_after" not in data


def test_nothing_is_asked_of_the_model_again(counted) -> None:
    model = half_an_answer()

    run(model)

    assert (
        model.calls == 1
    )  # a second generation would not continue the first: it can differ, contradict it, and is billed again


# ── counted ──────────────────────────────────────────────────────────────────


def test_what_was_sent_is_counted_once_as_an_estimate_when_the_provider_reported_nothing(
    counted,
) -> None:
    run(half_an_answer(), tenant_id="org_x")

    expected = len(QUESTION) // 4 + len(PARTIAL) // 4
    assert [s["tokens"] for s in counted.spent] == [expected]
    (event,) = counted.spent[0]["usage"]
    assert (event.tenant_id, event.model, event.source) == ("org_x", "model-a", "chat")
    assert (
        event.total_tokens == expected and event.estimated_tokens == expected
    )  # flagged as an estimate in the ledger


def test_the_providers_own_count_is_used_when_it_gave_one_before_the_stream_broke(counted) -> None:
    usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    model = Breaks([chunk("The gateway receives ", usage=usage)], RuntimeError("reset"))

    _, data = run(model)[-1]

    assert [s["tokens"] for s in counted.spent] == [15]
    assert data["total_tokens"] == 15 and data["tokens_estimated"] is False
    assert (data["input_tokens"], data["output_tokens"]) == (10, 5)


def test_it_has_its_own_outcome_in_the_metrics_and_is_not_an_error_or_a_done(counted) -> None:
    run(half_an_answer())

    assert [outcome for outcome, _ in counted.outcomes] == ["interrupted"]
    assert counted.outcomes[0][1] > 0  # its tokens count against the budget like any other's


# ── kept, and never reused ───────────────────────────────────────────────────


def test_what_was_sent_is_saved_to_the_conversation_flagged_as_interrupted(counted) -> None:
    session = Session()

    events = run(half_an_answer(), session=session)

    (turn,) = session.saved
    assert (turn["question"], turn["answer"]) == (QUESTION, PARTIAL)
    assert turn["metadata"]["interrupted"] is True and turn["metadata"]["tokens_estimated"] is True
    _, data = events[-1]
    # the page continues this conversation with its next question, as it does after a finished answer
    assert (data["history_saved"], data["conversation_id"], data["message_seq"]) == (
        True,
        "c" * 32,
        2,
    )


def test_a_conversation_that_cannot_be_saved_still_tells_the_person_what_happened(counted) -> None:
    events = run(half_an_answer(), session=Session(fails=True))

    _, data = events[-1]
    assert data["interrupted"] is True and data["history_saved"] is False


def test_without_a_saved_conversation_nothing_is_said_about_one(counted) -> None:
    _, data = run(half_an_answer())[-1]

    assert "history_saved" not in data and "conversation_id" not in data


def test_a_partial_answer_is_never_cached(counted) -> None:
    cache = Cache()

    run(half_an_answer(), cache=cache)

    assert (
        cache.stores == []
    )  # the next person who asks the same question must not be handed half an answer


# ── what has not changed ─────────────────────────────────────────────────────


def test_a_failure_before_any_text_is_still_an_error_and_keeps_and_counts_nothing(counted) -> None:
    session = Session()
    model = Breaks([], RuntimeError("could not connect"), at_start=True)

    events = run(model, session=session, tenant_id="org_x")

    assert kinds(events) == ["error"]
    assert "interrupted" not in events[0][1]
    assert "Reference:" in events[0][1]["message"]
    assert counted.spent == [] and session.saved == []
    assert counted.outcomes == [("error", 0)]


def test_a_model_that_is_busy_before_it_starts_is_still_told_with_a_time_to_retry(counted) -> None:
    model = Breaks([], ProviderCircuitOpen("model-a", 20), at_start=True)

    events = run(model)

    assert kinds(events) == ["error"]
    assert events[0][1]["status"] == 503 and events[0][1]["retry_after"] == 20
    assert "interrupted" not in events[0][1]


def test_a_failure_after_the_whole_answer_was_sent_is_not_an_interrupted_stream(counted) -> None:
    # The model finished and every word was sent: what fails here (the cache) is not the stream. It is reported as it always was,
    # and the answer is not counted a second time as a partial one.
    model = SimpleNamespace(
        create=lambda **kwargs: iter([chunk("Done. ")])
    )  # a stream that ends normally

    events = run(model, cache=Cache(fails_on_store=True))

    assert kinds(events)[-1] == "error" and "interrupted" not in events[-1][1]
    assert text_of(events) == "Done. "
    assert counted.spent == [] and counted.outcomes == [("error", 0)]
