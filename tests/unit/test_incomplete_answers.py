"""An answer that is empty or cut off is told to the person and is never reused; a thinking model gets room to write.

A model that thinks before it writes spends the style's length cap on that hidden thinking, so a Precise answer (1024 tokens)
can come back with no text at all, or stop mid-sentence. The ``done`` event says which (``incomplete``), the answer is kept
out of the cache (and an empty one out of the saved conversation), and ``LLM_MIN_OUTPUT_TOKENS`` raises a preset's cap for
the models that need it.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from ai_engineer_lab.api import routes
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.core.reply_style import PRESETS, ReplyStyle

pytestmark = pytest.mark.unit


def settings(**extra):
    return SimpleNamespace(
        llm_model="model-a",
        llm_endpoints=["model-a"],
        mlflow_tracking_uri="http://mlflow",
        guardrails_mode="enforce",
        guardrails_output_pii="redact",
        **extra,
    )


def chunk(text=None, finish=None):
    choice = SimpleNamespace(delta=SimpleNamespace(content=text))
    if finish is not None:
        choice.finish_reason = finish
    return SimpleNamespace(choices=[choice], usage=None)


def usage(prompt, completion):
    return SimpleNamespace(
        choices=[],
        usage=SimpleNamespace(
            prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion
        ),
    )


class Model:
    """Answers with the chunks it was given, and keeps what it was asked."""

    def __init__(self, chunks) -> None:
        self.chunks = chunks
        self.kwargs: dict = {}
        self.calls = 0

    def create(self, **kwargs):
        self.kwargs = kwargs
        self.calls += 1
        return iter(self.chunks)


class Cache:
    def __init__(self, entry: str | None = None) -> None:
        self.entry = entry
        self.stores: list[str] = []

    def lookup(self, request, *, semantic_query, semantic_scope):
        if self.entry is None:
            return None
        return SimpleNamespace(
            entry=SimpleNamespace(response=self.entry), source="exact", similarity=1.0
        )

    def store(self, request, entry, *, semantic_query, semantic_scope):
        self.stores.append(entry.response)


class Session:
    key = "c" * 32

    def __init__(self) -> None:
        self.saved: list[tuple[str, str]] = []

    def save(self, question, answer, *, source, answer_metadata):
        self.saved.append((question, answer))
        return {"conversation_id": self.key, "history_saved": True, "message_seq": 2}


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    class Tracking:
        def __getattr__(self, name):
            return lambda *a, **k: self

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    t = Tracking()
    monkeypatch.setattr(routes, "org_experiment", lambda *a, **k: t)
    monkeypatch.setattr(routes, "mlflow", t)
    monkeypatch.setattr(routes, "log_request", lambda **fields: None)


def ask(model, *, style="precise", cache=None, session=None, settings_=None, name="model-a"):
    chosen = PRESETS[style] if isinstance(style, str) else style
    events = list(
        routes._stream_chat(
            "write 400 words",
            tenant_id=None,
            request_id="req-1",
            user_id="user-1",
            settings=settings_ or settings(),
            llm_client=SimpleNamespace(chat=SimpleNamespace(completions=model)),
            tracker=None,
            cache=cache,
            use_cache=cache is not None,
            model=name,
            history_session=session,
            style=chosen,
        )
    )
    done = [
        json.loads(e.data) if isinstance(e.data, str) else e.data
        for e in events
        if e.event == "done"
    ]
    tokens = "".join(
        (json.loads(e.data) if isinstance(e.data, str) else e.data)["content"]
        for e in events
        if e.event == "token"
    )
    return done[-1], tokens


# ── told to the person ───────────────────────────────────────────────────────


def test_an_answer_that_finishes_is_not_flagged() -> None:
    done, text = ask(Model([chunk("Hello"), chunk(None, "stop"), usage(10, 5)]))

    assert done["incomplete"] is None and text == "Hello"


def test_an_answer_with_no_visible_text_is_empty() -> None:
    # The whole cap went on thinking: tokens were billed and no word came back.
    done, text = ask(Model([chunk(None), chunk(None, "length"), usage(15, 1024)]))

    assert done["incomplete"] == "empty" and text == ""
    assert done["output_tokens"] == 1024  # still shown: they were spent


def test_a_stream_with_nothing_in_it_is_empty() -> None:
    done, _ = ask(Model([]))

    assert done["incomplete"] == "empty"


def test_an_answer_that_stops_at_the_length_cap_is_cut_off() -> None:
    done, text = ask(Model([chunk("The gateway is"), chunk(None, "length"), usage(15, 1024)]))

    assert done["incomplete"] == "length" and text == "The gateway is"


def test_without_a_finish_reason_an_answer_that_used_the_whole_cap_is_taken_as_cut_off() -> None:
    cap = PRESETS["precise"].max_tokens
    done, _ = ask(Model([chunk("Half a sent"), usage(15, cap)]))

    assert done["incomplete"] == "length" and done["output_cap"] == cap


def test_without_a_finish_reason_an_answer_under_the_cap_is_whole() -> None:
    done, _ = ask(Model([chunk("All of it."), usage(15, 300)]))

    assert done["incomplete"] is None


def test_a_model_that_refused_the_cap_has_none_to_run_into() -> None:
    class RefusesCap(Model):
        def create(self, **kwargs):
            if "max_tokens" in kwargs:
                self.kwargs = kwargs
                raise RuntimeError("Unsupported parameter: max_tokens is not supported")
            return super().create(**kwargs)

    done, _ = ask(RefusesCap([chunk("Fine."), usage(10, 1024)]))

    assert done["ignored_settings"] == ["max_tokens"]
    assert done["incomplete"] is None and done["output_cap"] is None


# ── never reused ─────────────────────────────────────────────────────────────


def test_a_finished_answer_is_cached() -> None:
    cache = Cache()
    ask(Model([chunk("Hello"), chunk(None, "stop"), usage(10, 5)]), cache=cache)

    assert cache.stores == ["Hello"]


@pytest.mark.parametrize(
    "chunks",
    [
        [chunk(None), chunk(None, "length"), usage(15, 1024)],
        [chunk("Cut o"), chunk(None, "length"), usage(15, 1024)],
    ],
    ids=["empty", "cut-off"],
)
def test_an_empty_or_cut_off_answer_is_not_cached(chunks) -> None:
    cache = Cache()
    ask(Model(chunks), cache=cache)

    assert cache.stores == []


def test_an_empty_entry_already_in_the_cache_is_not_replayed() -> None:
    model = Model([chunk("A real answer."), chunk(None, "stop"), usage(10, 5)])
    done, text = ask(model, cache=Cache(entry="  "))

    assert model.calls == 1 and text == "A real answer." and done["cached"] is False


def test_a_cached_answer_that_has_text_is_still_replayed() -> None:
    model = Model([chunk("not asked")])
    done, text = ask(model, cache=Cache(entry="From the cache."))

    assert model.calls == 0 and text == "From the cache." and done["cached"] is True


# ── saved conversations ──────────────────────────────────────────────────────


def test_an_empty_answer_is_not_added_to_the_conversation_and_says_so() -> None:
    session = Session()
    done, _ = ask(Model([chunk(None), chunk(None, "length"), usage(15, 1024)]), session=session)

    assert session.saved == []
    assert done["history_saved"] is False and "conversation_id" not in done


def test_a_cut_off_answer_is_still_saved() -> None:
    # What was written is worth keeping; the page says it was cut off.
    session = Session()
    done, _ = ask(Model([chunk("Cut o"), chunk(None, "length"), usage(15, 1024)]), session=session)

    assert session.saved == [("write 400 words", "Cut o")]
    assert done["history_saved"] is True and done["incomplete"] == "length"


def test_without_a_saved_conversation_nothing_changes_for_an_empty_answer() -> None:
    done, _ = ask(Model([chunk(None), usage(15, 1024)]))

    assert done["incomplete"] == "empty" and "history_saved" not in done


# ── room for a thinking model ────────────────────────────────────────────────


def test_a_floor_raises_a_presets_cap_and_never_lowers_it() -> None:
    assert routes._style_kwargs(PRESETS["precise"], 8192)["max_tokens"] == 8192
    assert routes._style_kwargs(PRESETS["balanced"], 8192)["max_tokens"] == 8192
    assert routes._style_kwargs(PRESETS["balanced"], 1000)["max_tokens"] == 2048
    assert routes._style_kwargs(PRESETS["precise"], None)["max_tokens"] == 1024


def test_a_floor_leaves_a_persons_own_custom_length_alone() -> None:
    custom = ReplyStyle("custom", temperature=0.5, max_tokens=300)

    assert routes._style_kwargs(custom, 8192)["max_tokens"] == 300


def test_a_floor_adds_no_cap_where_none_was_set() -> None:
    assert routes._style_kwargs(None, 8192) == {}
    assert "max_tokens" not in routes._style_kwargs(ReplyStyle("custom", temperature=0.5), 8192)


def test_the_floor_is_sent_to_the_model_it_is_set_for_and_to_no_other() -> None:
    config = settings(llm_min_output_tokens={"model-a": 8192})

    listed = Model([chunk("ok"), chunk(None, "stop"), usage(1, 1)])
    done, _ = ask(listed, settings_=config)
    other = Model([chunk("ok"), chunk(None, "stop"), usage(1, 1)])
    ask(other, settings_=config, name="model-b")

    assert listed.kwargs["max_tokens"] == 8192 and done["output_cap"] == 8192
    assert other.kwargs["max_tokens"] == PRESETS["precise"].max_tokens


def test_a_settings_object_without_the_floor_changes_nothing() -> None:
    model = Model([chunk("ok"), chunk(None, "stop"), usage(1, 1)])
    ask(model)

    assert model.kwargs["max_tokens"] == PRESETS["precise"].max_tokens


# ── the setting ──────────────────────────────────────────────────────────────


def test_the_floor_is_read_as_json_and_a_blank_is_not_set(monkeypatch) -> None:
    monkeypatch.setenv("LLM_MIN_OUTPUT_TOKENS", '{"Luna_model": 8192}')
    assert Settings(_env_file=None).llm_min_output_tokens == {"Luna_model": 8192}

    monkeypatch.setenv("LLM_MIN_OUTPUT_TOKENS", "")
    assert Settings(_env_file=None).llm_min_output_tokens == {}


def test_a_floor_of_zero_or_less_is_refused(monkeypatch) -> None:
    monkeypatch.setenv("LLM_MIN_OUTPUT_TOKENS", '{"Luna_model": 0}')

    with pytest.raises(ValidationError):
        Settings(_env_file=None)
